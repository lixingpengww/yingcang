"""115 Cloud Drive share parsing, QR login, browsing, single-file transfer."""
from __future__ import annotations

import io
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import qrcode
import qrcode.image.svg
import requests
from services import HTTP, ServiceError, validate_filename

P115_HOSTS = {"115.com", "115cdn.com", "anxia.com"}
P115_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def parse_115_share(text, password=""):
    if not isinstance(text, str) or len(text) > 1500:
        raise ServiceError("115 网盘分享链接格式不正确")
    match = re.search(r"https?://(?:115\.com|115cdn\.com|anxia\.com)/s/[A-Za-z0-9]+[^\s<>]*", text)
    if not match:
        raise ServiceError("请输入 115 网盘的分享链接")
    raw_url = match.group(0).rstrip("，。；);]\"'")
    if any(ord(c) < 32 for c in raw_url):
        raise ServiceError("115 网盘分享链接包含无效字符")
    url = urlparse(raw_url)
    if (
        url.scheme not in {"http", "https"}
        or url.hostname not in P115_HOSTS
        or url.port not in {None, 80, 443}
        or url.username
        or url.password
    ):
        raise ServiceError("只支持 115 网盘分享链接")
    sid = re.fullmatch(r"/s/([A-Za-z0-9]{6,40})/?", url.path)
    if not sid:
        raise ServiceError("115 分享链接格式不正确")
    share_code = sid.group(1)
    query = parse_qs(url.query)
    code = (
        (password.strip() if isinstance(password, str) else "")
        or (query.get("password") or [""])[0].strip()
        or (query.get("pwd") or [""])[0].strip()
    )
    if not code:
        found = re.search(r"(?:访问码|提取码|密码)[：:\s]*([^\s，。；);\]\"']+)", text)
        if found:
            code = found.group(1)
    if code and not re.fullmatch(r"[A-Za-z0-9]{1,12}", code):
        raise ServiceError("115 访问码格式不正确")
    canonical = f"https://115cdn.com/s/{share_code}"
    return share_code, code, canonical


def parse_115_cookie_input(raw):
    if not isinstance(raw, str) or not 15 <= len(raw.strip()) <= 8000:
        raise ServiceError("请输入包含 UID、CID、SEID 的 115 网盘 Cookie")
    cleaned = raw.strip()
    if "\n" in cleaned or "\r" in cleaned or any(ord(c) < 32 for c in cleaned):
        raise ServiceError("Cookie 不能包含换行或控制字符")
    pairs = {}
    for segment in cleaned.split(";"):
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        key = k.strip()
        val = v.strip()
        if key in {"UID", "CID", "SEID", "KID"} and val:
            pairs[key] = val
    if not {"UID", "CID", "SEID"}.issubset(pairs):
        raise ServiceError("115 Cookie 中必须同时包含 UID、CID 和 SEID")
    return "; ".join(f"{k}={pairs[k]}" for k in ("UID", "CID", "SEID", "KID") if k in pairs)


def _p115_error(result, fallback="115 网盘请求失败"):
    errno = result.get("errno") or result.get("errNo") or result.get("code")
    msg = str(result.get("error") or result.get("message") or "").strip()
    if errno in {99, 990001, 40101012} or "登录" in msg or "重新登录" in msg:
        return ServiceError("115 网盘登录已过期，请重新扫码连接", "p115_login_required")
    if "访问码" in msg or "密码" in msg or errno in {4100008, 4100012}:
        return ServiceError("115 分享访问码不正确", errno)
    if "失效" in msg or "取消" in msg or "不存在" in msg or errno in {4100010, 4100011, 4100024}:
        return ServiceError("115 分享链接已失效或已取消", errno)
    clean = re.sub(r"https?://\S+", "", msg)[:200] if msg else fallback
    return ServiceError(clean or fallback, errno)


def _normalize_item(item, parent_cid="0"):
    # In 115 APIs, files carry a non-empty `fid`; directories carry only `cid`.
    fid = str(item.get("fid") or "").strip()
    is_dir = not fid
    item_id = str(item.get("cid") or "").strip() if is_dir else fid
    name = str(item.get("n") or item.get("file_name") or "").strip()
    size = int(item.get("s") or item.get("size") or 0)
    parent = str(item.get("cid") if not is_dir else item.get("pid") or parent_cid or "0")
    return {
        "fid": item_id,
        "file_name": name,
        "dir": is_dir,
        "size": size,
        "pdir_fid": parent,
        "pc": str(item.get("pc") or ""),
    }


class P115:
    def __init__(self, cookie_path):
        self.cookie_path = Path(cookie_path)
        self.http = HTTP()
        self.lock = threading.Lock()

    def cookie(self):
        try:
            value = self.cookie_path.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if "UID=" not in value or "CID=" not in value or "SEID=" not in value or "\n" in value or "\r" in value:
            raise ServiceError("请先连接 115 网盘", "p115_login_required")
        return value

    def is_configured(self):
        try:
            self.cookie()
            return True
        except ServiceError:
            return False

    def save_cookie(self, cookie_str):
        normalized = parse_115_cookie_input(cookie_str)
        self.cookie_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.cookie_path.with_suffix(".tmp")
        temp.write_text(normalized, encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, self.cookie_path)

    def _headers(self, referer="https://115.com/"):
        return {"Cookie": self.cookie(), "User-Agent": P115_UA, "Referer": referer}

    def connected(self):
        result = self.http.json(
            "GET",
            "https://webapi.115.com/files",
            params={"aid": 1, "cid": "0", "limit": 1, "show_dir": 1},
            headers=self._headers(),
        )
        if not result.get("state"):
            raise _p115_error(result, "无法验证 115 网盘登录状态")
        return True

    def files_page(self, parent_cid="0", page=1):
        if not isinstance(parent_cid, str) or not re.fullmatch(r"[0-9]{1,30}", parent_cid):
            raise ServiceError("115 目录标识无效")
        if type(page) is not int or not 1 <= page <= 100:
            raise ServiceError("网盘页码无效")
        params = {
            "aid": 1,
            "cid": parent_cid,
            "o": "file_name",
            "asc": 1,
            "offset": (page - 1) * 100,
            "limit": 100,
            "show_dir": 1,
            "snap": 0,
            "record_open_time": 0,
            "format": "json",
        }
        result = self.http.json("GET", "https://webapi.115.com/files", params=params, headers=self._headers())
        if not result.get("state") and result.get("errNo") == 20130827:
            result = self.http.json("GET", "https://aps.115.com/natsort/files.php", params=params, headers=self._headers())
        if not result.get("state"):
            raise _p115_error(result, "读取 115 网盘目录失败")
        return [_normalize_item(x, parent_cid) for x in (result.get("data") or [])]

    def files(self, parent_cid="0"):
        items = []
        for page in range(1, 6):
            batch = self.files_page(parent_cid, page)
            items.extend(batch)
            if len(batch) < 100:
                break
        return items

    def search(self, keyword):
        if not self.is_configured():
            return []
        result = self.http.json(
            "GET",
            "https://webapi.115.com/files/search",
            params={"search_value": keyword, "offset": 0, "limit": 50, "type": 4, "format": "json"},
            headers=self._headers(),
        )
        if not result.get("state"):
            raise _p115_error(result, "个人 115 搜索失败")
        return [_normalize_item(x, str(x.get("cid") or "0")) for x in (result.get("data") or [])]

    def shared_page(self, share_code, receive_code="", parent_cid="0", page=1):
        if not isinstance(parent_cid, str) or not re.fullmatch(r"[0-9]{1,30}", parent_cid):
            raise ServiceError("115 分享目录标识无效")
        if type(page) is not int or not 1 <= page <= 100:
            raise ServiceError("网盘页码无效")
        params = {
            "share_code": share_code,
            "receive_code": receive_code or "",
            "offset": (page - 1) * 100,
            "limit": 100,
            "cid": "" if parent_cid == "0" else parent_cid,
        }
        result = self.http.json(
            "GET",
            "https://webapi.115.com/share/snap",
            params=params,
            headers=self._headers(referer=f"https://115cdn.com/s/{share_code}"),
        )
        if not result.get("state"):
            raise _p115_error(result, "读取 115 分享目录失败")
        raw_list = (result.get("data") or {}).get("list") or []
        return [_normalize_item(x, parent_cid) for x in raw_list]

    def mkdir(self, name="亚瑟影视下载", parent_cid="0"):
        found = next((x for x in self.files(parent_cid) if x["dir"] and x["file_name"] == name), None)
        if found:
            return found["fid"]
        result = self.http.json(
            "POST",
            "https://webapi.115.com/files/add",
            data={"pid": parent_cid, "cname": name},
            headers=self._headers(),
        )
        if not result.get("state"):
            found = next((x for x in self.files(parent_cid) if x["dir"] and x["file_name"] == name), None)
            if found:
                return found["fid"]
            raise _p115_error(result, "无法建立 115 转存目录")
        cid = str(result.get("cid") or "").strip()
        if cid:
            return cid
        found = next((x for x in self.files(parent_cid) if x["dir"] and x["file_name"] == name), None)
        if not found:
            raise ServiceError("无法建立 115 转存目录")
        return found["fid"]

    def save_selected(self, candidate):
        folder = self.mkdir("亚瑟影视下载")
        existing = next(
            (
                x
                for x in self.files(folder)
                if not x["dir"] and x["file_name"] == candidate["filename"] and x["size"] == candidate["size"]
            ),
            None,
        )
        if existing:
            return existing["fid"], folder, existing["file_name"]
        share_code = candidate["share_id"]
        receive_code = candidate.get("password", "")
        parent = str(candidate.get("parent_fid", "0") or "0")
        page = candidate.get("share_page", 1)
        page_files = self.shared_page(share_code, receive_code, parent, page)
        fresh = next((x for x in page_files if x["fid"] == str(candidate["fid"]) and not x["dir"]), None)
        more = len(page_files) == 100
        if fresh is None and page != 1:
            first_page = self.shared_page(share_code, receive_code, parent, 1)
            fresh = next((x for x in first_page if x["fid"] == str(candidate["fid"]) and not x["dir"]), None)
            more = len(first_page) == 100
        if fresh is None and more:
            for extra in range(2, 6):
                if extra == page:
                    continue
                batch = self.shared_page(share_code, receive_code, parent, extra)
                fresh = next((x for x in batch if x["fid"] == str(candidate["fid"]) and not x["dir"]), None)
                if fresh is not None or len(batch) < 100:
                    break
        if not fresh or fresh["size"] != candidate["size"]:
            raise ServiceError("分享文件已删除或大小已变化，请重新搜索并选择版本")
        result = self.http.json(
            "POST",
            "https://webapi.115.com/share/receive",
            data={
                "share_code": share_code,
                "receive_code": receive_code,
                "file_id": str(fresh["fid"]),
                "cid": folder,
            },
            headers=self._headers(referer=f"https://115cdn.com/s/{share_code}"),
        )
        if not result.get("state"):
            raise _p115_error(result, "115 网盘转存失败")
        for _ in range(5):
            owned = self.files(folder)
            selected = next(
                (
                    x
                    for x in owned
                    if not x["dir"] and x["file_name"] == candidate["filename"] and x["size"] == candidate["size"]
                ),
                None,
            )
            if selected:
                return selected["fid"], folder, selected["file_name"]
            time.sleep(1)
        raise ServiceError("115 转存后未找到选中的影片，请稍后重试")

    def delete_file(self, fid):
        """Move a single temporary transferred file in 115 relay folder to recycle bin."""
        if not fid:
            return False
        result = self.http.json(
            "POST",
            "https://webapi.115.com/rb/delete",
            data={"fid[0]": str(fid), "ignore_warn": "1"},
            headers=self._headers(),
        )
        return bool(result.get("state"))

    def _uid(self):
        m = re.search(r"(?:^|;\s*)UID=([0-9]+)_", self.cookie())
        if not m:
            raise ServiceError("无法从 115 凭据中识别用户编号，请重新扫码连接", "p115_login_required")
        return m.group(1)

    def add_offline_magnet(self, magnet):
        from media import magnet_info
        parsed = magnet_info(magnet)
        uid = self._uid()
        folder = self.mkdir("亚瑟离线下载")
        sign_res = self.http.json(
            "GET",
            "https://115.com/",
            params={"ct": "offline", "ac": "space", "_": int(time.time() * 1000)},
            headers=self._headers(referer="https://115.com/?tab=offline&mode=wangpan"),
        )
        sign = str(sign_res.get("sign") or "").strip()
        ts = sign_res.get("time")
        if not sign or not ts:
            if sign_res.get("state") is False or sign_res.get("errno") in {99, 990001}:
                raise _p115_error(sign_res, "115 登录状态已过期，请重新扫码连接")
            raise ServiceError("暂时无法获取 115 离线签名，请稍后重试")
        result = self.http.json(
            "POST",
            "https://115.com/web/lixian/",
            params={"ct": "lixian", "ac": "add_task_url"},
            data={
                "url": parsed["magnet"],
                "savepath": "",
                "wp_path_id": folder,
                "uid": uid,
                "sign": sign,
                "time": ts,
            },
            headers=self._headers(referer="https://115.com/?tab=offline&mode=wangpan"),
        )
        errcode = result.get("errcode") or result.get("errno")
        if result.get("state") or errcode == 10008:
            return {
                "ok": True,
                "reused": errcode == 10008,
                "folder_cid": folder,
                "folder_name": "亚瑟离线下载",
                "info_hash": parsed["hash"],
            }
        raise _p115_error(result, "提交 115 离线任务失败，请确认账号有可用离线配额")


class P115QRAuth:
    def __init__(self, p115: P115):
        self.p115 = p115
        self.lock = threading.Lock()
        self.sessions = {}

    def start(self):
        session = requests.Session()
        session.trust_env = False
        headers = {"User-Agent": P115_UA}
        try:
            resp = session.get("https://qrcodeapi.115.com/api/1.0/web/1.0/token/", headers=headers, timeout=(6, 15))
            data = resp.json()
        except Exception:
            raise ServiceError("115 扫码二维码暂时未能生成，请稍后重试") from None
        info = data.get("data") or {}
        uid = str(info.get("uid") or "").strip()
        ts = info.get("time")
        sign = str(info.get("sign") or "").strip()
        qr_url = str(info.get("qrcode") or (f"https://115.com/scan/dg-{uid}" if uid else "")).strip()
        if data.get("state") != 1 or not uid or not sign or not qr_url:
            raise ServiceError("115 扫码二维码暂时未能生成，请稍后重试")
        image = qrcode.make(qr_url, image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        image.save(buf)
        svg_bytes = buf.getvalue()

        qid = secrets.token_urlsafe(16)
        now = time.time()
        entry = {"created": now, "status": "waiting", "error": "", "image": svg_bytes}
        with self.lock:
            for old in [k for k, v in self.sessions.items() if now - v["created"] > 240]:
                self.sessions.pop(old, None)
            self.sessions[qid] = entry
        threading.Thread(
            target=self._poll, args=(qid, uid, ts, sign, session), name="p115-qr-poll", daemon=True
        ).start()
        return qid

    def image(self, qid):
        with self.lock:
            entry = self.sessions.get(qid)
            if not entry or time.time() - entry["created"] > 240:
                return None
            return entry["image"]

    def status(self, qid):
        with self.lock:
            entry = self.sessions.get(qid)
            if not entry or time.time() - entry["created"] > 240:
                return {"status": "expired"}
            return {"status": entry["status"], **({"error": entry["error"]} if entry["error"] else {})}

    def _set(self, qid, status, error=""):
        with self.lock:
            entry = self.sessions.get(qid)
            if entry:
                entry["status"] = status
                entry["error"] = error

    def _poll(self, qid, uid, ts, sign, session):
        headers = {"User-Agent": P115_UA}
        deadline = time.time() + 235
        while time.time() < deadline:
            with self.lock:
                if qid not in self.sessions:
                    return
            try:
                resp = session.get(
                    "https://qrcodeapi.115.com/get/status/",
                    params={"uid": uid, "time": ts, "sign": sign},
                    headers=headers,
                    timeout=(6, 15),
                )
                data = resp.json()
            except requests.Timeout:
                continue
            except Exception:
                time.sleep(2)
                continue
            if data.get("state") == 0:
                self._set(qid, "expired")
                return
            st = (data.get("data") or {}).get("status")
            if st == 1:
                self._set(qid, "scanned")
                continue
            if st == 2:
                try:
                    self._finish_login(session, uid)
                    self._set(qid, "connected")
                except ServiceError as exc:
                    self._set(qid, "failed", str(exc))
                except Exception:
                    self._set(qid, "failed", "扫码确认后未能完成 115 登录，请重试或粘贴 Cookie")
                return
            if st in {-1, -2}:
                self._set(qid, "expired")
                return
            time.sleep(1.5)
        self._set(qid, "expired")

    def _finish_login(self, session, uid):
        headers = {"User-Agent": P115_UA}
        # 115 retired desktop (linux/windows/mac) QR login slots; try active non-phone slots
        # (mini-program / TV / web) in order so phone 115 App sessions stay signed in.
        last_error = "115 扫码换取凭证失败"
        data = None
        for app_slot in ("alipaymini", "wechatmini", "tv", "web"):
            resp = session.post(
                f"https://passportapi.115.com/app/1.0/{app_slot}/1.0/login/qrcode/",
                data={"account": uid, "app": app_slot},
                headers=headers,
                timeout=(6, 15),
            )
            data = resp.json()
            if data.get("state") == 1:
                break
            last_error = str(data.get("message") or data.get("error") or last_error)
        if not data or data.get("state") != 1:
            raise ServiceError(last_error)
        jar = {}
        cookie_dict = (data.get("data") or {}).get("cookie")
        if isinstance(cookie_dict, dict):
            for k in ("UID", "CID", "SEID", "KID"):
                if cookie_dict.get(k):
                    jar[k] = str(cookie_dict[k])
        for c in session.cookies:
            if c.name in {"UID", "CID", "SEID", "KID"} and c.value:
                jar.setdefault(c.name, c.value)
        if not {"UID", "CID", "SEID"}.issubset(jar):
            raise ServiceError("未能取得完整的 115 登录凭证（UID/CID/SEID），请重试")
        cookie_str = "; ".join(f"{k}={jar[k]}" for k in ("UID", "CID", "SEID", "KID") if k in jar)
        self.p115.save_cookie(cookie_str)
        self.p115.connected()
