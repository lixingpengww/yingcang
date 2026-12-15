"""Baidu Netdisk share parsing, browsing, transfer, QR auth, and resumable NAS workflow."""
from __future__ import annotations

import json
import os
import random
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import requests
from services import HTTP, ServiceError, nas_root_for, safe_folder, validate_filename

BAIDU_WEB_BASE = "https://pan.baidu.com"
BAIDU_PCS_URL = "https://d.pcs.baidu.com/rest/2.0/pcs/file"
BAIDU_WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
BAIDU_PCS_UA = "pan.baidu.com"
BAIDU_HOSTS = {"pan.baidu.com", "yun.baidu.com"}
BAIDU_SAVE_DIR = "/亚瑟影视下载"


def parse_baidu_share(text, password=""):
    if not isinstance(text, str) or len(text) > 1500:
        raise ServiceError("百度网盘分享链接格式不正确")
    match = re.search(r"https?://(?:pan|yun)\.baidu\.com/(?:s/[A-Za-z0-9_-]+|share/init\?[^\s<>]+)", text)
    if not match:
        raise ServiceError("请输入百度网盘的分享链接")
    raw_url = match.group(0).rstrip("，。；);]\"'")
    if any(ord(c) < 32 for c in raw_url):
        raise ServiceError("百度网盘分享链接包含无效字符")
    url = urlparse(raw_url)
    if (
        url.scheme not in {"http", "https"}
        or url.hostname not in BAIDU_HOSTS
        or url.port not in {None, 80, 443}
        or url.username
        or url.password
    ):
        raise ServiceError("只支持百度网盘分享链接")
    query = parse_qs(url.query)
    if url.path.rstrip("/") == "/share/init":
        raw_surl = (query.get("surl") or [""])[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{5,40}", raw_surl):
            raise ServiceError("百度网盘分享链接格式不正确")
        surl = raw_surl[1:] if raw_surl.startswith("1") and len(raw_surl) > 6 else raw_surl
        canonical = "https://pan.baidu.com/s/1" + surl
    else:
        sid = re.fullmatch(r"/s/([A-Za-z0-9_-]{6,40})/?", url.path)
        if not sid:
            raise ServiceError("百度网盘分享链接格式不正确")
        token = sid.group(1)
        if token.startswith("1") and len(token) >= 6:
            surl = token[1:]
            canonical = "https://pan.baidu.com/s/1" + surl
        else:
            surl = token
            canonical = "https://pan.baidu.com/s/" + surl
    code = (
        (password.strip() if isinstance(password, str) else "")
        or (query.get("pwd") or [""])[0].strip()
        or (query.get("password") or [""])[0].strip()
    )
    if not code:
        found = re.search(r"(?:提取码|密码)[：:\s]*([^\s，。；);\]\"']+)", text)
        if found:
            code = found.group(1)
    if code and not re.fullmatch(r"[A-Za-z0-9]{1,12}", code):
        raise ServiceError("提取码格式不正确")
    return surl, code, canonical


def validate_baidu_path(value):
    if value in {"", "0", "/"}:
        return "/"
    if (
        not isinstance(value, str)
        or len(value) > 500
        or not value.startswith("/")
        or "\\" in value
        or any(ord(c) < 32 for c in value)
    ):
        raise ServiceError("百度网盘目录路径无效")
    parts = [p for p in value.split("/") if p]
    if any(p in {".", ".."} for p in parts):
        raise ServiceError("百度网盘目录路径无效")
    return "/" + "/".join(parts)


def parse_cookie_input(raw):
    if not isinstance(raw, str) or not 10 <= len(raw.strip()) <= 8000:
        raise ServiceError("请输入包含 BDUSS 和 STOKEN 的百度网盘 Cookie")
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
        if key in {"BDUSS", "STOKEN", "PANPSC", "BAIDUID", "PTOKEN"} and val:
            pairs[key] = val
    if "BDUSS" not in pairs or "STOKEN" not in pairs:
        raise ServiceError("Cookie 中必须同时包含 BDUSS 和 STOKEN")
    return "; ".join(f"{k}={pairs[k]}" for k in ("BDUSS", "STOKEN", "PANPSC", "BAIDUID", "PTOKEN") if k in pairs)


def _baidu_error(errno, fallback="百度网盘请求失败"):
    messages = {
        -6: ("百度网盘登录已过期，请重新连接", "baidu_login_required"),
        -7: ("百度分享链接已失效或不存在", -7),
        -9: ("百度分享提取码不正确", -9),
        -12: ("百度分享链接已失效", -12),
        -62: ("百度网盘触发安全验证，请稍后重试", -62),
        2: ("百度网盘参数无效，请重试", 2),
        4: ("百度网盘空间不足或转存数量超限", 4),
        12: ("百度网盘空间不足或目录转存失败", 12),
        105: ("百度分享链接已失效或已取消", 105),
        115: ("百度分享文件禁止访问", 115),
        120: ("普通账号单次转存文件数超限，请只选择单个文件", 120),
        31034: ("百度网盘请求过于频繁，请稍后再试", 31034),
    }
    if errno in messages:
        msg, code = messages[errno]
        return ServiceError(msg, code)
    return ServiceError(f"{fallback}（错误码 {errno}）", errno)


class Baidu:
    def __init__(self, cookie_path, refresh_token_path=None):
        self.cookie_path = Path(cookie_path)
        self.refresh_token_path = Path(refresh_token_path) if refresh_token_path else self.cookie_path.with_name("baidu_refresh_token.txt")
        self.http = HTTP()
        self.lock = threading.Lock()
        self.share_cache = {}
        self._bdstoken_cache = (0.0, "", "")

    def cookie(self):
        try:
            value = self.cookie_path.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if "BDUSS=" not in value or "STOKEN=" not in value or "\n" in value or "\r" in value:
            raise ServiceError("请先连接百度网盘", "baidu_login_required")
        return value

    def is_configured(self):
        try:
            self.cookie()
            return True
        except ServiceError:
            return False

    def refresh_token(self):
        try:
            value = self.refresh_token_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        if not value or "\n" in value or "\r" in value or len(value) > 512:
            return ""
        return value

    def save_cookie(self, cookie_str):
        normalized = parse_cookie_input(cookie_str)
        self.cookie_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.cookie_path.with_suffix(".tmp")
        temp.write_text(normalized, encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, self.cookie_path)
        with self.lock:
            self.share_cache.clear()
            self._bdstoken_cache = (0.0, "", "")

    def save_refresh_token(self, token):
        if not isinstance(token, str):
            raise ServiceError("OpenList 刷新令牌格式无效")
        cleaned = token.strip()
        if cleaned:
            if len(cleaned) > 512 or any(ord(c) <= 32 for c in cleaned):
                raise ServiceError("OpenList 刷新令牌格式无效")
            self.refresh_token_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.refresh_token_path.with_suffix(".tmp")
            temp.write_text(cleaned, encoding="utf-8")
            os.chmod(temp, 0o600)
            os.replace(temp, self.refresh_token_path)
        elif self.refresh_token_path.exists():
            self.refresh_token_path.unlink()

    def _headers(self, referer=None, extra_cookie=""):
        cookie = self.cookie()
        if extra_cookie:
            cookie = cookie + "; " + extra_cookie
        return {
            "Cookie": cookie,
            "User-Agent": BAIDU_WEB_UA,
            "Referer": referer or "https://pan.baidu.com/disk/main",
        }

    def bdstoken(self, refresh=False):
        with self.lock:
            ts, token, username = self._bdstoken_cache
        if not refresh and token and time.time() - ts < 300:
            return token, username
        result = self.http.json(
            "GET",
            BAIDU_WEB_BASE + "/api/gettemplatevariable",
            params={"fields": '["bdstoken","username"]', "channel": "chunlei", "web": 1, "app_id": 250528},
            headers=self._headers(),
        )
        errno = result.get("errno", -1)
        if errno != 0:
            raise _baidu_error(errno, "无法验证百度网盘登录状态")
        info = result.get("result") or {}
        token = str(info.get("bdstoken") or "").strip()
        username = str(info.get("username") or "").strip()
        if not token:
            raise ServiceError("百度网盘登录已过期，请重新连接", "baidu_login_required")
        with self.lock:
            self._bdstoken_cache = (time.time(), token, username)
        return token, username

    def connected(self):
        token, username = self.bdstoken(refresh=True)
        return {"connected": bool(token), "username": username}

    def verify_share(self, surl, password="", refresh=False):
        self.cookie()
        if not password:
            return ""
        key = (surl, password)
        with self.lock:
            cached = self.share_cache.get(key)
        if not refresh and cached and time.time() - cached[0] < 600:
            return cached[1]
        session = self.http.session()
        try:
            response = session.post(
                BAIDU_WEB_BASE + "/share/verify",
                params={"surl": surl, "t": int(time.time() * 1000), "channel": "chunlei", "web": 1, "app_id": 250528},
                data={"pwd": password, "vcode": "", "vcode_str": ""},
                headers=self._headers(referer=f"https://pan.baidu.com/share/init?surl={surl}"),
                timeout=(6, 22),
            )
            data = response.json()
        except ValueError:
            raise ServiceError("百度分享服务暂时没有返回可用数据") from None
        except requests.RequestException:
            raise ServiceError("连接百度网盘超时，请稍后重试") from None
        errno = data.get("errno", -1)
        if errno != 0:
            raise _baidu_error(errno, "百度分享提取码验证失败")
        randsk = str(data.get("randsk") or response.cookies.get("BDCLND") or "").strip()
        if not randsk:
            raise ServiceError("未能获取百度分享访问凭证，请稍后重试")
        with self.lock:
            self.share_cache[key] = (time.time(), randsk)
        return randsk

    def shared_page(self, surl, randsk="", parent_dir="/", page=1):
        parent = validate_baidu_path(parent_dir)
        if type(page) is not int or not 1 <= page <= 100:
            raise ServiceError("网盘页码无效")
        params = {
            "shorturl": surl,
            "page": page,
            "num": 100,
            "order": "name",
            "desc": 0,
            "web": 1,
            "channel": "chunlei",
            "app_id": 250528,
            "root": 1 if parent == "/" else 0,
        }
        if parent != "/":
            params["dir"] = parent
        if randsk:
            params["sekey"] = unquote(randsk)
        extra_cookie = f"BDCLND={randsk}" if randsk else ""
        result = self.http.json(
            "GET",
            BAIDU_WEB_BASE + "/share/list",
            params=params,
            headers=self._headers(referer=f"https://pan.baidu.com/s/1{surl}", extra_cookie=extra_cookie),
        )
        errno = result.get("errno", -1)
        if errno != 0:
            raise _baidu_error(errno, "读取百度分享目录失败")
        return {
            "share_id": str(result.get("share_id") or ""),
            "uk": str(result.get("uk") or ""),
            "items": result.get("list") or [],
        }

    def files_page(self, parent_dir="/", page=1):
        parent = validate_baidu_path(parent_dir)
        if type(page) is not int or not 1 <= page <= 100:
            raise ServiceError("网盘页码无效")
        result = self.http.json(
            "GET",
            BAIDU_WEB_BASE + "/api/list",
            params={
                "dir": parent,
                "page": page,
                "num": 100,
                "order": "name",
                "desc": 0,
                "web": 1,
                "channel": "chunlei",
                "app_id": 250528,
            },
            headers=self._headers(),
        )
        errno = result.get("errno", -1)
        if errno != 0:
            raise _baidu_error(errno, "读取百度网盘目录失败")
        return result.get("list") or []

    def files(self, parent_dir="/"):
        items = []
        for page in range(1, 6):
            batch = self.files_page(parent_dir, page)
            items.extend(batch)
            if len(batch) < 100:
                break
        return items

    def mkdir(self, path=BAIDU_SAVE_DIR):
        target = validate_baidu_path(path)
        if target == "/":
            return "/"
        parent = target.rsplit("/", 1)[0] or "/"
        name = target.rsplit("/", 1)[1]
        existing = next((x for x in self.files(parent) if int(x.get("isdir", 0)) == 1 and x.get("server_filename") == name), None)
        if existing:
            return target
        token, _ = self.bdstoken()
        result = self.http.json(
            "POST",
            BAIDU_WEB_BASE + "/api/create",
            params={"a": "commit", "channel": "chunlei", "web": 1, "app_id": 250528, "bdstoken": token},
            data={"path": target, "isdir": 1, "block_list": "[]"},
            headers=self._headers(),
        )
        errno = result.get("errno", -1)
        if errno not in {0, -8}:
            raise _baidu_error(errno, "无法建立百度网盘转存目录")
        return target

    def save_selected(self, candidate):
        folder = self.mkdir(BAIDU_SAVE_DIR)
        existing = next(
            (
                x
                for x in self.files(folder)
                if int(x.get("isdir", 0)) == 0
                and x.get("server_filename") == candidate["filename"]
                and int(x.get("size", -1)) == int(candidate["size"])
            ),
            None,
        )
        if existing:
            return str(existing["fs_id"]), folder, existing["server_filename"], existing.get("path") or (folder + "/" + existing["server_filename"])
        surl = candidate["share_id"]
        password = candidate.get("password", "")
        randsk = self.verify_share(surl, password, refresh=True)
        parent = validate_baidu_path(candidate.get("parent_fid", "/"))
        page = candidate.get("share_page", 1)
        listing = self.shared_page(surl, randsk, parent, page)
        fresh = next(
            (
                x
                for x in listing["items"]
                if str(x.get("fs_id")) == str(candidate["fid"]) and int(x.get("isdir", 0)) == 0
            ),
            None,
        )
        if fresh is None and page != 1:
            listing = self.shared_page(surl, randsk, parent, 1)
            fresh = next(
                (
                    x
                    for x in listing["items"]
                    if str(x.get("fs_id")) == str(candidate["fid"]) and int(x.get("isdir", 0)) == 0
                ),
                None,
            )
        if not fresh or int(fresh.get("size", -1)) != int(candidate["size"]):
            raise ServiceError("分享文件已删除或大小已变化，请重新搜索并选择版本")
        share_id = listing.get("share_id") or candidate.get("baidu_share_id")
        uk = listing.get("uk") or candidate.get("baidu_uk")
        if not share_id or not uk:
            raise ServiceError("无法取得百度分享转存参数，请重新核验分享")
        token, _ = self.bdstoken(refresh=True)
        extra_cookie = f"BDCLND={randsk}" if randsk else ""
        result = self.http.json(
            "POST",
            BAIDU_WEB_BASE + "/share/transfer",
            params={
                "shareid": share_id,
                "from": uk,
                "ondup": "newcopy",
                "async": 1,
                "channel": "chunlei",
                "web": 1,
                "app_id": 250528,
                "bdstoken": token,
            },
            data={"fsidlist": json.dumps([int(fresh["fs_id"])]), "path": folder},
            headers=self._headers(referer=f"https://pan.baidu.com/s/1{surl}", extra_cookie=extra_cookie),
        )
        errno = result.get("errno", -1)
        if errno != 0:
            raise _baidu_error(errno, "百度网盘转存失败")
        transferred = ((result.get("extra") or {}).get("list") or [{}])[0]
        dest_path = transferred.get("to") or ""
        dest_name = dest_path.rsplit("/", 1)[-1] if dest_path else candidate["filename"]
        # Refresh destination folder to confirm the saved file and exact name.
        for _ in range(5):
            owned = self.files(folder)
            selected = next(
                (
                    x
                    for x in owned
                    if int(x.get("isdir", 0)) == 0
                    and x.get("server_filename") == dest_name
                    and int(x.get("size", -1)) == int(candidate["size"])
                ),
                None,
            )
            if selected is None:
                selected = next(
                    (
                        x
                        for x in owned
                        if int(x.get("isdir", 0)) == 0
                        and x.get("server_filename") == candidate["filename"]
                        and int(x.get("size", -1)) == int(candidate["size"])
                    ),
                    None,
                )
            if selected:
                return str(selected["fs_id"]), folder, selected["server_filename"], selected.get("path") or (folder + "/" + selected["server_filename"])
            time.sleep(1)
        raise ServiceError("百度网盘转存后未找到选中的影片，请稍后重试")

    def download_link(self, remote_path):
        path = validate_baidu_path(remote_path)
        if path == "/":
            raise ServiceError("百度网盘文件路径无效")
        cookie = self.cookie()
        result = self.http.json(
            "GET",
            BAIDU_PCS_URL,
            params={"method": "locatedownload", "ver": "4.0", "app_id": "250528", "path": path},
            headers={"Cookie": cookie, "User-Agent": BAIDU_PCS_UA},
        )
        if result.get("error_code"):
            code = int(result.get("error_code"))
            if code in {110, 111, 31023, -6}:
                raise ServiceError("百度网盘登录已过期，请重新连接", "baidu_login_required")
            raise ServiceError(f"无法获取百度官方下载地址（错误码 {code}）", code)
        urls = result.get("urls") or []
        raw_url = ""
        for entry in urls:
            if isinstance(entry, dict) and entry.get("url"):
                raw_url = str(entry["url"])
                break
        if not raw_url and result.get("dlink"):
            raw_url = str(result["dlink"])
        if not raw_url:
            raise ServiceError("百度官方接口暂未返回下载地址，请稍后重试")
        parsed = urlparse(raw_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not (host.endswith(".baidupcs.com") or host.endswith(".baidu.com")):
            raise ServiceError("百度下载地址校验未通过")
        return raw_url, {"Cookie": cookie, "User-Agent": BAIDU_PCS_UA}


class BaiduQRAuth:
    def __init__(self, baidu: Baidu):
        self.baidu = baidu
        self.lock = threading.Lock()
        self.sessions = {}

    @staticmethod
    def _gid():
        part = lambda: f"{random.randint(0, 0xFFFF):04X}"
        return f"{part()}{part()}-{part()}-{part()}-{part()}-{part()}{part()}{part()}"

    @staticmethod
    def _parse_jsonp(text):
        text = text.strip()
        match = re.match(r"^[A-Za-z0-9_]+\((.*)\);?$", text, re.S)
        return json.loads(match.group(1) if match else text)

    def start(self):
        session = requests.Session()
        session.trust_env = False
        headers = {"User-Agent": BAIDU_WEB_UA, "Referer": "https://pan.baidu.com/"}
        gid = self._gid()
        ts = int(time.time() * 1000)
        try:
            resp = session.get(
                "https://passport.baidu.com/v2/api/getqrcode",
                params={"lp": "pc", "qrloginfrom": "pc", "gid": gid, "apiver": "v3", "tt": ts, "tpl": "netdisk", "_": ts},
                headers=headers,
                timeout=(6, 15),
            )
            data = self._parse_jsonp(resp.text)
        except Exception:
            raise ServiceError("百度扫码二维码暂时未能生成，请稍后重试") from None
        sign = str(data.get("sign") or "").strip()
        imgurl = str(data.get("imgurl") or "").strip()
        if not sign or not imgurl:
            raise ServiceError("百度扫码二维码暂时未能生成，请稍后重试")
        full_img = "https://" + imgurl.lstrip("/") if not imgurl.startswith("http") else imgurl
        p = urlparse(full_img)
        if p.scheme != "https" or p.hostname != "passport.baidu.com":
            raise ServiceError("百度二维码地址校验未通过")
        try:
            img_resp = session.get(full_img, headers=headers, timeout=(6, 15), allow_redirects=False)
            if img_resp.status_code != 200 or not img_resp.headers.get("Content-Type", "").startswith("image/"):
                raise ServiceError("百度二维码图片加载失败")
            image_bytes = img_resp.content
            image_mime = img_resp.headers.get("Content-Type", "image/png").split(";")[0]
        except ServiceError:
            raise
        except Exception:
            raise ServiceError("百度二维码图片加载失败，请稍后重试") from None

        qid = secrets.token_urlsafe(16)
        now = time.time()
        entry = {
            "sign": sign,
            "gid": gid,
            "created": now,
            "status": "waiting",
            "error": "",
            "image": image_bytes,
            "mime": image_mime,
        }
        with self.lock:
            for old in [k for k, v in self.sessions.items() if now - v["created"] > 240]:
                self.sessions.pop(old, None)
            self.sessions[qid] = entry
        threading.Thread(target=self._poll, args=(qid, sign, gid, session), name="baidu-qr-poll", daemon=True).start()
        return qid

    def image(self, qid):
        with self.lock:
            entry = self.sessions.get(qid)
            if not entry or time.time() - entry["created"] > 240:
                return None, None
            return entry["image"], entry["mime"]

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

    def _poll(self, qid, sign, gid, session):
        headers = {"User-Agent": BAIDU_WEB_UA, "Referer": "https://passport.baidu.com/"}
        deadline = time.time() + 235
        while time.time() < deadline:
            with self.lock:
                if qid not in self.sessions:
                    return
            ts = int(time.time() * 1000)
            try:
                resp = session.get(
                    "https://passport.baidu.com/channel/unicast",
                    params={
                        "channel_id": sign,
                        "tpl": "netdisk",
                        "gid": gid,
                        "callback": f"tangram_guid_{ts}",
                        "apiver": "v3",
                        "tt": ts,
                        "_": ts,
                    },
                    headers=headers,
                    timeout=(6, 15),
                )
                data = self._parse_jsonp(resp.text)
            except requests.Timeout:
                continue
            except Exception:
                time.sleep(2)
                continue
            errno = data.get("errno")
            if errno == 1:
                continue
            if errno not in {0, None}:
                self._set(qid, "expired")
                return
            channel_v = data.get("channel_v")
            if not channel_v:
                continue
            try:
                inner = json.loads(channel_v) if isinstance(channel_v, str) else channel_v
            except ValueError:
                continue
            st = inner.get("status")
            if st == 1:
                self._set(qid, "scanned")
                continue
            if st == 0 and inner.get("v"):
                try:
                    self._finish_login(session, inner["v"])
                    self._set(qid, "connected")
                except ServiceError as exc:
                    self._set(qid, "failed", str(exc))
                except Exception:
                    self._set(qid, "failed", "扫码确认后未能完成登录，请重试或改用 Cookie 连接")
                return
            if st in {2, 3}:
                self._set(qid, "expired")
                return
        self._set(qid, "expired")

    def _finish_login(self, session, temp_bduss):
        headers = {"User-Agent": BAIDU_WEB_UA, "Referer": "https://pan.baidu.com/"}
        ts = int(time.time() * 1000)
        session.get(
            "https://passport.baidu.com/v3/login/main/qrbdusslogin",
            params={
                "v": ts,
                "bduss": temp_bduss,
                "u": "https://pan.baidu.com/disk/main",
                "qrcode": 1,
                "tpl": "netdisk",
                "apiver": "v3",
                "tt": ts,
                "alg": "v3",
            },
            headers=headers,
            timeout=(6, 15),
        )
        # Trigger netdisk-domain STOKEN issuance.
        session.get(
            "https://passport.baidu.com/v3/login/api/auth/",
            params={"tpl": "netdisk", "return_type": "5", "u": "https://pan.baidu.com/disk/main"},
            headers=headers,
            timeout=(6, 15),
        )
        session.get("https://pan.baidu.com/disk/main", headers=headers, timeout=(6, 15))
        jar = {}
        for c in session.cookies:
            if "baidu.com" in c.domain and c.name in {"BDUSS", "STOKEN", "PANPSC", "BAIDUID"}:
                # Prefer pan.baidu.com STOKEN if multiple domains set it.
                if c.name == "STOKEN" and c.name in jar and "pan.baidu.com" not in c.domain:
                    continue
                jar[c.name] = c.value
        if "BDUSS" not in jar or "STOKEN" not in jar:
            raise ServiceError("未能获取百度网盘完整会话（BDUSS/STOKEN），请重试或粘贴 Cookie 连接")
        cookie_str = "; ".join(f"{k}={jar[k]}" for k in ("BDUSS", "STOKEN", "PANPSC", "BAIDUID") if k in jar)
        self.baidu.save_cookie(cookie_str)
        self.baidu.connected()


class BaiduWorkflow:
    """Resumable single-thread official PCS download -> Arthur cache -> OpenList -> NAS."""

    def __init__(self, config, baidu: Baidu, openlist, update_job):
        self.config = config
        self.baidu = baidu
        self.openlist = openlist
        self.update = update_job
        self.operation_lock = threading.RLock()
        self._cancel_events = {}
        self._running = set()

    def _cache_root(self):
        configured = self.config.get("baidu_cache")
        if configured:
            root = Path(configured)
        else:
            root = Path(self.config.get("torrent_cache", "/app/torrent-cache")) / "baidu"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _openlist_root(self):
        configured = self.config.get("baidu_openlist_root")
        if configured:
            return configured.rstrip("/")
        return self.config.get("torrent_openlist_root", "/local/movie-web/torrent-cache").rstrip("/") + "/baidu"

    def cache(self, job):
        jid = job.get("id", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,40}", jid):
            raise ServiceError("任务编号无效")
        root = self._cache_root().resolve()
        target = (root / jid).resolve()
        if target.parent != root:
            raise ServiceError("百度缓存路径无效")
        return target

    def is_running(self, jid):
        with self.operation_lock:
            return jid in self._running

    def request_cancel(self, jid):
        with self.operation_lock:
            ev = self._cancel_events.get(jid)
            if ev:
                ev.set()

    def check_space(self, job):
        size = int(job.get("size") or 0)
        limit = int(self.config.get("baidu_max_bytes", self.config.get("torrent_max_bytes", 90 * 1024 ** 3)))
        if size <= 0 or size > limit:
            raise ServiceError("单个文件超过当前缓存上限（90 GiB）或大小无效")
        folder = self.cache(job)
        folder.mkdir(parents=True, exist_ok=True)
        filename = validate_filename(job["filename"])
        part = folder / (filename + ".part")
        final = folder / filename
        existing = final.stat().st_size if final.exists() else (part.stat().st_size if part.exists() else 0)
        remaining = max(0, size - existing)
        free = shutil.disk_usage(self._cache_root()).free
        reserve = int(self.config.get("baidu_min_free_bytes", 2 * 1024 ** 3))
        if free - remaining < reserve:
            self.update(job, queue_note="亚瑟缓存空间不足（至少预留 2 GiB），等待释放空间后再下载")
            return False
        return True

    def start_download(self, job):
        with self.operation_lock:
            if job["id"] in self._running:
                return False
            if not self.check_space(job):
                return False
            ev = threading.Event()
            self._cancel_events[job["id"]] = ev
            self._running.add(job["id"])
            self.update(job, status="downloading", queue_note="", error="", started_at=job.get("started_at") or time.time(), cache_retained=True)
        threading.Thread(target=self._download_worker, args=(job, ev), name="baidu-download", daemon=True).start()
        return True

    def _download_worker(self, job, cancel_event: threading.Event):
        try:
            folder = self.cache(job)
            folder.mkdir(parents=True, exist_ok=True)
            filename = validate_filename(job["filename"])
            expected_size = int(job["size"])
            final = folder / filename
            part = folder / (filename + ".part")
            if final.exists() and final.stat().st_size == expected_size:
                self.update(job, status="export_wait", progress=100.0, speed=0, eta=0, downloaded_bytes=expected_size, cache_retained=True)
                return
            remote_path = job.get("baidu_remote_path") or (BAIDU_SAVE_DIR + "/" + filename)
            attempts = 0
            while attempts < 6:
                if cancel_event.is_set():
                    self.update(job, status="cancelled", speed=0, cache_retained=True)
                    return
                offset = part.stat().st_size if part.exists() else 0
                if offset == expected_size:
                    break
                if offset > expected_size:
                    part.unlink(missing_ok=True)
                    offset = 0
                url, base_headers = self.baidu.download_link(remote_path)
                headers = dict(base_headers)
                if offset > 0:
                    headers["Range"] = f"bytes={offset}-"
                session = requests.Session()
                session.trust_env = False
                try:
                    with session.get(url, headers=headers, stream=True, timeout=(10, 45)) as resp:
                        if resp.status_code in {401, 403, 410}:
                            attempts += 1
                            time.sleep(2)
                            continue
                        if resp.status_code == 416:
                            if part.exists() and part.stat().st_size == expected_size:
                                break
                            part.unlink(missing_ok=True)
                            attempts += 1
                            continue
                        if resp.status_code not in {200, 206}:
                            raise ServiceError(f"百度下载返回状态码 {resp.status_code}")
                        mode = "ab" if (resp.status_code == 206 and offset > 0) else "wb"
                        if mode == "wb":
                            offset = 0
                        written = offset
                        last_report = time.monotonic()
                        last_bytes = written
                        with open(part, mode) as fh:
                            for chunk in resp.iter_content(131072):
                                if cancel_event.is_set():
                                    self.update(
                                        job,
                                        status="cancelled",
                                        speed=0,
                                        downloaded_bytes=written,
                                        progress=round(min(99.9, written * 100.0 / expected_size), 2),
                                        cache_retained=True,
                                    )
                                    return
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                written += len(chunk)
                                now_mono = time.monotonic()
                                if now_mono - last_report >= 2.0:
                                    dt = max(0.5, now_mono - last_report)
                                    speed = max(0.0, (written - last_bytes) / dt)
                                    pct = min(99.9, written * 100.0 / expected_size)
                                    eta = (expected_size - written) / speed if speed > 0 else None
                                    self.update(
                                        job,
                                        progress=round(pct, 2),
                                        speed=speed,
                                        eta=eta,
                                        downloaded_bytes=written,
                                        last_data_at=time.time(),
                                        cache_retained=True,
                                    )
                                    last_report = now_mono
                                    last_bytes = written
                        if written >= expected_size:
                            break
                        attempts += 1
                except requests.RequestException:
                    attempts += 1
                    if attempts >= 6:
                        raise ServiceError("百度下载连接多次中断，已保留断点缓存，可点击重试继续下载") from None
                    time.sleep(3)
            actual = part.stat().st_size if part.exists() else 0
            if actual != expected_size:
                raise ServiceError(f"百度下载文件大小未完整（已下载 {actual} / {expected_size}），可重试继续")
            os.replace(part, final)
            self.update(
                job,
                status="export_wait",
                progress=100.0,
                speed=0,
                eta=0,
                downloaded_bytes=expected_size,
                last_data_at=time.time(),
                cache_retained=True,
            )
        except Exception as exc:
            if not cancel_event.is_set():
                msg = str(exc) if isinstance(exc, ServiceError) else "百度下载没有完成，可保留缓存后重试"
                self.update(job, status="failed", error=msg, speed=0, cache_retained=True)
        finally:
            with self.operation_lock:
                self._running.discard(job["id"])
                self._cancel_events.pop(job["id"], None)

    def start_export(self, job):
        self.update(job, status="export_preparing", queue_note="")
        filename = validate_filename(job["filename"])
        expected_size = int(job["size"])
        folder = self.cache(job)
        local_file = folder / filename
        if not local_file.is_file() or local_file.stat().st_size != expected_size:
            raise ServiceError("亚瑟本地缓存文件不完整，请重试下载")
        custom = str(job.get("destination_folder") or "").strip()
        if custom:
            label = safe_folder(custom)
        else:
            label = safe_folder(job["title"])
            if job.get("year") and job["year"] not in label:
                label += "（" + job["year"] + "）"
        destination = self.openlist.ensure_folder(nas_root_for(self.config, job.get("media_type", "movie")), label)
        existing = next((x for x in self.openlist.files(destination) if x["name"] == filename), None)
        if existing:
            if not existing["is_dir"] and existing["size"] == expected_size:
                self.update(
                    job,
                    status="complete",
                    progress=100.0,
                    export_progress=100.0,
                    destination=destination,
                    finished_at=time.time(),
                    nas_verified=True,
                )
                self.cleanup(job)
                return
            raise ServiceError("NAS 中已有同名文件，已保留，请先检查该文件")
        source = self._openlist_root() + "/" + job["id"]
        tid = self.openlist.copy(source, destination, filename)
        self.update(
            job,
            status="exporting",
            destination=destination,
            export_tasks=[tid],
            task_id=tid,
            export_progress=0.0,
            cache_retained=True,
        )

    def poll_export(self, job):
        tid = (job.get("export_tasks") or [job.get("task_id")])[0]
        if not tid:
            raise ServiceError("缺少 NAS 转存任务编号，请重试")
        task = self.openlist.task(tid)
        progress = min(100.0, max(0.0, float(task.get("progress", 0))))
        if task["state"] == 2 and not task.get("error"):
            target = next((x for x in self.openlist.files(job["destination"]) if x["name"] == job["filename"]), None)
            if not target or target["is_dir"] or target["size"] != int(job["size"]):
                raise ServiceError("NAS 文件大小核对未通过，已保留亚瑟缓存，请检查 NAS")
            self.update(
                job,
                status="complete",
                progress=100.0,
                export_progress=100.0,
                speed=0,
                eta=0,
                finished_at=time.time(),
                nas_verified=True,
            )
            self.cleanup(job)
            return
        if task.get("error") or task["state"] not in {0, 1}:
            done = self.openlist.done()
            if any(x["id"] == tid for x in done):
                error = re.sub(r"https?://\S+", "[下载地址]", task.get("error") or "NAS 转存失败")
                raise ServiceError(error[:240])
        self.update(job, export_progress=progress)

    def cleanup(self, job):
        folder = self.cache(job)
        if folder.exists():
            shutil.rmtree(folder)
        self.update(job, cache_retained=False)

    def discard(self, job):
        self.request_cancel(job["id"])
        folder = self.cache(job)
        if folder.exists():
            shutil.rmtree(folder)
        self.update(job, cache_retained=False)
