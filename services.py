from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import unicodedata
import uuid
import zipfile
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import requests

QUARK_BASE = "https://drive-pc.quark.cn/1/clouddrive"
QUARK_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) quark-cloud-drive/2.5.20 Chrome/100.0.4896.160 "
    "Electron/18.3.5.4-b478491100 Safari/537.36 Channel/pckk_other_ch")
VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".ts", ".avi", ".mov", ".iso", ".m2ts", ".mts", ".flv", ".webm", ".wmv", ".rmvb", ".mpg", ".mpeg", ".vob"}
DISGUISED_EXTENSIONS = {".zip", ".rar", ".7z", ".bin", ".dat", ".pak", ".mkv1", ".mp41", ".ts1", ".txt", ""}
COMMON_WORDS = {"the", "and", "for", "with", "from", "part", "movie", "season"}
TV_RE = re.compile(r"(?:S\d{1,2}E\d{1,3}|(?:^|[\s._\-\[\(])E\d{2,3}(?:$|[\s._\-\]\)])|第\s*\d+\s*[集季话期]|全\s*\d+\s*集|\d+\s*集全|Season\s*\d+|电视剧|剧集)", re.I)


def nas_root_for(config, media_type="movie"):
    movie_root = str(config.get("nas_destination", "/NAS/影视/电影")).rstrip("/")
    if media_type != "tv":
        return movie_root
    explicit = str(config.get("nas_tv_destination") or "").strip().rstrip("/")
    if explicit:
        return explicit
    if movie_root.endswith("/电影"):
        return movie_root[:-3] + "/电视剧"
    return movie_root


def detect_media_type(candidate=None, folder_name="", explicit="", is_batch=False):
    if explicit in {"movie", "tv"}:
        return explicit
    if is_batch:
        return "tv"
    if isinstance(candidate, dict):
        if candidate.get("media_type") in {"movie", "tv"}:
            return candidate["media_type"]
        hay = " ".join(str(candidate.get(k) or "") for k in ("title", "filename", "source"))
        if TV_RE.search(hay):
            return "tv"
    if folder_name and TV_RE.search(str(folder_name)):
        return "tv"
    return "movie"


def natural_sort_key(name):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", str(name or ""))]


class ServiceError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def normalize(value):
    return re.sub(r"[^a-z0-9\u3400-\u9fff]", "", unicodedata.normalize("NFKC", value).lower())


def safe_folder(value):
    value = re.sub(r'[\x00-\x1f<>:"/\\|?*]', " ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")[:75]
    if not value or value in {".", ".."}:
        raise ServiceError("请填写有效片名")
    return value


def validate_filename(value):
    if not value or value in {".", ".."} or re.search(r"[\x00-\x1f/\\]", value):
        raise ServiceError("片源文件名无效")
    return value


def quality(name):
    if re.search(r"2160|\b4k\b|uhd", name, re.I):
        return "4K"
    if re.search(r"1080", name, re.I):
        return "1080P"
    if re.search(r"720", name, re.I):
        return "720P"
    return "未标注"


def matches_title(name, meta, context=""):
    haystack = normalize(name + " " + context)
    return any(needle in haystack for alias in meta["aliases"]
        if (needle := normalize(alias)) and needle not in COMMON_WORDS
        and (len(needle) >= 3 or re.search(r"[\u3400-\u9fff]", needle)))


def parse_share(text, password=""):
    match = re.search(r"https?://pan\.quark\.cn/s/[A-Za-z0-9]+[^\s<>]*", text)
    if not match:
        raise ServiceError("请输入夸克网盘的分享链接")
    url = urlparse(match.group(0).rstrip("，。；);]"))
    if url.hostname != "pan.quark.cn" or url.username or url.password:
        raise ServiceError("只支持夸克网盘分享链接")
    sid = re.fullmatch(r"/s/([A-Za-z0-9]{6,40})/?", url.path)
    if not sid:
        raise ServiceError("分享链接格式不正确")
    code = password.strip() or (parse_qs(url.query).get("pwd", [""])[0])
    if not code:
        found = re.search(r"(?:提取码|密码)[：:\s]*([A-Za-z0-9]{4,8})", text)
        if found:
            code = found.group(1)
    if code and not re.fullmatch(r"[A-Za-z0-9]{1,12}", code):
        raise ServiceError("提取码格式不正确")
    return sid.group(1), code


class HTTP:
    def __init__(self):
        self.local = threading.local()

    def session(self):
        if not hasattr(self.local, "session"):
            self.local.session = requests.Session()
            self.local.session.trust_env = False
        return self.local.session

    def json(self, method, url, **kwargs):
        try:
            response = self.session().request(method, url, timeout=(6, 22), **kwargs)
            try:
                result = response.json()
            except ValueError:
                raise ServiceError("上游服务暂时没有返回可用数据") from None
            return result
        except requests.RequestException:
            raise ServiceError("连接片源服务超时，请稍后重试") from None


class Quark:
    def __init__(self, cookie_path):
        self.cookie_path = Path(cookie_path)
        self.http = HTTP()
        self.lock = threading.Lock()
        self.share_cache = {}

    def cookie(self):
        try:
            value = self.cookie_path.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if "__puus=" not in value or "\n" in value or "\r" in value:
            raise ServiceError("请先连接夸克网盘", "login_required")
        return value

    def request(self, path, payload=None, params=None):
        query = {"pr": "ucpro", "fr": "pc", "uc_param_str": ""}
        query.update(params or {})
        result = self.http.json("POST" if payload is not None else "GET", QUARK_BASE + path,
            params=query, json=payload, headers={"Cookie": self.cookie(),
                "User-Agent": QUARK_UA, "Referer": "https://pan.quark.cn/"})
        code = result.get("code", 0)
        if code != 0 or result.get("status", 200) not in (200, 0):
            messages = {41010: "分享已被夸克停用", 41011: "分享链接已失效",
                41002: "分享提取码不正确", 31001: "夸克登录已过期，请重新连接"}
            message = messages.get(code, result.get("message") or "夸克请求失败")
            message = re.sub(r"https?://\S+", "", str(message))[:200]
            raise ServiceError(message, code)
        return result

    def connected(self):
        self.request("/config")
        return True

    def search(self, keyword):
        result = self.request("/file/search", params={"q": keyword, "_page": 1, "_size": 50,
            "_fetch_total": 1, "_sort": "file_name:asc", "_is_hl": 0})
        return result.get("data", {}).get("list") or []

    def files(self, parent):
        items = []
        for page in range(1, 6):
            result = self.request("/file/sort", params={"pdir_fid": parent, "_page": page,
                "_size": 100, "_fetch_total": 1, "_sort": "file_name:asc"})
            batch = result.get("data", {}).get("list") or []
            items.extend(batch)
            if len(batch) < 100:
                break
        return items

    def share_token(self, sid, password="", refresh=False):
        key = (sid, password)
        with self.lock:
            cached = self.share_cache.get(key)
        if not refresh and cached and time.time() - cached[0] < 600:
            return cached[1]
        result = self.request("/share/sharepage/token", {"pwd_id": sid, "passcode": password})
        token = result.get("data", {}).get("stoken")
        if not token:
            raise ServiceError("分享暂时不可用")
        with self.lock:
            self.share_cache[key] = (time.time(), token)
        return token

    def shared_files(self, sid, stoken, parent="0"):
        return self.shared_page(sid, stoken, parent, 1)

    def shared_page(self, sid, stoken, parent="0", page=1):
        result = self.request("/share/sharepage/detail", params={"pwd_id": sid,
            "stoken": stoken, "pdir_fid": parent, "_page": page, "_size": 100,
            "_fetch_total": 1, "force": 0})
        return result.get("data", {}).get("list") or []

    def files_page(self, parent="0", page=1):
        result = self.request('/file/sort', params={'pdir_fid':parent, '_page':page,
            '_size':100, '_fetch_total':1, '_sort':'file_name:asc'})
        return result.get('data', {}).get('list') or []

    def mkdir(self, name, parent="0"):
        found = next((x for x in self.files(parent) if x.get("dir") and x.get("file_name") == name), None)
        if found:
            return found["fid"]
        result = self.request("/file", {"pdir_fid": parent, "file_name": name,
            "dir_init_lock": False, "dir_path": ""})
        data = result.get("data") or {}
        if data.get("fid"):
            return data["fid"]
        found = next((x for x in self.files(parent) if x.get("file_name") == name), None)
        if not found:
            raise ServiceError("无法建立夸克转存目录")
        return found["fid"]

    def save_selected(self, candidate):
        folder = self.mkdir("亚瑟影视下载")
        existing = next((x for x in self.files(folder) if x.get("file_name") == candidate["filename"]
            and x.get("size") == candidate["size"] and not x.get("dir")), None)
        if existing:
            return existing["fid"], folder, existing["file_name"]
        sid = candidate["share_id"]
        # A queued film may start hours after search. Its file token belongs to
        # the earlier share session, so renew both tokens together at transfer.
        token = self.share_token(sid, candidate.get("password", ""), refresh=True)
        parent = candidate.get("parent_fid", "0")
        page = candidate.get('share_page', 1)
        page_files = self.shared_page(sid, token, parent, page) if page != 1 else self.shared_files(sid, token, parent)
        fresh = next((x for x in page_files
            if x.get('fid') == candidate['fid'] and not x.get('dir')), None)
        if fresh is None and page != 1:
            first_page = self.shared_files(sid, token, parent)
            fresh = next((x for x in first_page
                if x.get('fid') == candidate['fid'] and not x.get('dir')), None)
            more = len(first_page) == 100
        else:
            more = len(page_files) == 100
        if fresh is None and more:
            for extra_page in range(2, 6):
                if extra_page == page:
                    continue
                batch = self.shared_page(sid, token, parent, extra_page)
                fresh = next((x for x in batch
                    if x.get('fid') == candidate['fid'] and not x.get('dir')), None)
                if fresh is not None or len(batch) < 100:
                    break
        if not fresh or fresh.get('size') != candidate['size']:
            raise ServiceError('分享文件已删除或大小已变化，请重新搜索并选择版本')
        if not fresh.get('share_fid_token'):
            raise ServiceError('无法取得这个文件的转存授权，请选择其他片源')
        result = self.request("/share/sharepage/save", {"fid_list": [candidate["fid"]],
            "fid_token_list": [fresh['share_fid_token']], "to_pdir_fid": folder,
            "pwd_id": sid, "stoken": token, "pdir_fid": parent,
            "scene": "link"})
        data = result.get("data") or {}
        task_id = data.get("task_id")
        saved = data.get("save_as") or {}
        ids = saved.get("save_as_top_fids") or saved.get("save_as_select_top_fids") or []
        if task_id:
            for retry in range(30):
                task = self.request("/task", params={"task_id": task_id, "retry_index": retry})
                td = task.get("data") or {}
                saved = td.get("save_as") or {}
                ids = saved.get("save_as_top_fids") or saved.get("save_as_select_top_fids") or []
                if ids or td.get("status") == 2:
                    break
                time.sleep(1)
            else:
                raise ServiceError("夸克转存尚未完成，请稍后重试")
        files = self.files(folder)
        selected = next((x for x in files if x.get("fid") in ids), None)
        if selected is None:
            selected = next((x for x in files if x.get("file_name") == candidate["filename"]
                and x.get("size") == candidate["size"]), None)
        if selected is None:
            raise ServiceError("转存后未找到选中的影片")
        return selected["fid"], folder, selected["file_name"]

    def delete_file(self, fid):
        """Delete a single temporary transferred file from the user's Quark relay folder."""
        if not fid or not isinstance(fid, str):
            return False
        self.request("/file/delete", {"action_type": 2, "filelist": [fid], "exclude_fids": []})
        return True


class OpenList:
    def __init__(self, base, token):
        self.base = base.rstrip("/")
        self.token = token
        self.http = HTTP()

    def request(self, path, payload=None):
        result = self.http.json("POST" if payload is not None else "GET", self.base + path,
            json=payload, headers={"Authorization": self.token})
        if result.get("code") != 200:
            message = re.sub(r"https?://\S+", "", str(result.get("message", "NAS 服务请求失败")))
            raise ServiceError(message[:240])
        return result.get("data")

    def files(self, path):
        data = self.request("/api/fs/list", {"path": path, "password": "", "page": 1,
            "per_page": 0, "refresh": True})
        return data.get("content") or []

    def ensure_nas_ready(self, nas_root):
        try:
            self.files(nas_root)
            return True
        except ServiceError:
            pass
        storages = self.request("/api/admin/storage/list")["content"] or []
        target = next(
            (x for x in storages if x.get("mount_path") and (nas_root == x["mount_path"] or nas_root.startswith(x["mount_path"].rstrip("/") + "/"))),
            None,
        )
        if target:
            try:
                storage = self.request("/api/admin/storage/get?id=" + str(target["id"]))
                if storage.get("disabled"):
                    storage["disabled"] = False
                self.request("/api/admin/storage/update", storage)
                time.sleep(2.0)
            except ServiceError:
                pass
        self.files(nas_root)
        return True

    def verify_readable(self, source, filename):
        path = source.rstrip("/") + "/" + filename
        info = self.request("/api/fs/get", {"path": path, "password": ""})
        raw_url = str((info or {}).get("raw_url") or "").strip()
        if not raw_url:
            raise ServiceError("片源暂时无法取得下载地址")
        hdr = {}
        raw_hdr = (info or {}).get("header")
        if isinstance(raw_hdr, dict):
            for k, v in raw_hdr.items():
                hdr[k] = v[0] if isinstance(v, list) and v else str(v)
        hdr["Range"] = "bytes=0-0"
        try:
            with self.http.session().get(raw_url, headers=hdr, timeout=(5, 10), stream=True) as resp:
                if resp.status_code not in {200, 206}:
                    raise ServiceError(f"片源直链校验未通过（HTTP {resp.status_code}）")
        except requests.RequestException:
            raise ServiceError("片源直链连通性检查失败，请稍后重试") from None
        return True

    def ensure_folder(self, parent, name):
        for attempt in range(2):
            try:
                items = self.files(parent)
                break
            except ServiceError:
                if attempt == 1:
                    raise
                time.sleep(1.5)
        item = next((x for x in items if x["name"] == name), None)
        if item:
            if not item["is_dir"]:
                raise ServiceError("保存目录与现有文件重名")
        else:
            self.request("/api/fs/mkdir", {"path": parent + "/" + name})
        return parent + "/" + name

    def find_file(self, source, filename, expected_size, attempts=4, delay=1.5):
        found = None
        for attempt in range(max(1, attempts)):
            items = self.files(source)
            found = next((x for x in items if x["name"] == filename), None)
            if found and not found["is_dir"] and found["size"] == expected_size:
                return found
            if attempt + 1 < attempts:
                time.sleep(delay)
        return found

    def ensure_quark(self, parent_fid, cookie, force_cookie=False):
        if not re.fullmatch(r"[A-Za-z0-9]{1,80}", parent_fid):
            raise ServiceError("片源目录信息无效")
        mount = "/影视下载源/" + parent_fid[:16]
        storages = self.request("/api/admin/storage/list")["content"] or []
        existing = next((x for x in storages if x["mount_path"] == mount), None)
        addition = {"cookie": cookie, "root_folder_id": parent_fid,
            "order_by": "file_name", "order_direction": "asc",
            "use_transcoding_address": False, "only_list_video_file": False}
        reloaded = False
        if existing:
            storage = self.request("/api/admin/storage/get?id=" + str(existing["id"]))
            if storage.get("remark") != "arthur-movie-web":
                raise ServiceError("下载源目录已存在，请联系管理员")
            current = json.loads(storage["addition"])
            # OpenList's Quark driver rotates __puus internally during long
            # downloads. Do not clobber a healthy storage with an older file
            # cookie or force a reload between queued jobs unless needed.
            needs_update = (
                force_cookie
                or storage.get("status") != "work"
                or current.get("root_folder_id") != parent_fid
                or (not current.get("cookie") and bool(cookie))
            )
            if needs_update:
                storage["addition"] = json.dumps(addition, ensure_ascii=False)
                self.request("/api/admin/storage/update", storage)
                reloaded = True
        else:
            self.request("/api/admin/storage/create", {"mount_path": mount, "driver": "Quark",
                "remark": "arthur-movie-web", "order": 99, "cache_expiration": 5,
                "addition": json.dumps(addition), "disabled": False, "web_proxy": True,
                "webdav_policy": "native_proxy", "enable_sign": True,
                "order_by": "name", "order_direction": "asc", "extract_folder": "front"})
            reloaded = True
        if reloaded:
            time.sleep(1.5)
        return mount

    def ensure_115(self, parent_cid, cookie, force_cookie=False):
        if not re.fullmatch(r"[0-9]{1,30}", str(parent_cid)):
            raise ServiceError("115 片源目录信息无效")
        cid = str(parent_cid)
        mount = "/影视下载源/115_" + cid[:24]
        storages = self.request("/api/admin/storage/list")["content"] or []
        existing = next((x for x in storages if x["mount_path"] == mount), None)
        addition = {
            "cookie": cookie,
            "qrcode_token": "",
            "qrcode_source": "alipaymini",
            "page_size": 1000,
            "limit_rate": 2,
            "root_folder_id": cid,
        }
        reloaded = False
        if existing:
            storage = self.request("/api/admin/storage/get?id=" + str(existing["id"]))
            if storage.get("remark") != "arthur-movie-web":
                raise ServiceError("下载源目录已存在，请联系管理员")
            current = json.loads(storage["addition"])
            needs_update = (
                force_cookie
                or storage.get("status") != "work"
                or str(current.get("root_folder_id", "")) != cid
                or (not current.get("cookie") and bool(cookie))
            )
            if needs_update:
                storage["addition"] = json.dumps(addition, ensure_ascii=False)
                self.request("/api/admin/storage/update", storage)
                reloaded = True
        else:
            self.request("/api/admin/storage/create", {"mount_path": mount, "driver": "115 Cloud",
                "remark": "arthur-movie-web", "order": 99, "cache_expiration": 5,
                "addition": json.dumps(addition, ensure_ascii=False), "disabled": False, "web_proxy": True,
                "webdav_policy": "native_proxy", "enable_sign": True,
                "order_by": "name", "order_direction": "asc", "extract_folder": "front"})
            reloaded = True
        if reloaded:
            time.sleep(1.5)
        return mount

    def ensure_baidu(self, root_path, refresh_token):
        from baidu import validate_baidu_path
        root = validate_baidu_path(root_path)
        if not refresh_token or "\n" in refresh_token or "\r" in refresh_token:
            raise ServiceError("请先配置百度网盘 OpenList 刷新令牌")
        mount = "/影视下载源/bd_" + hashlib.sha256(root.encode()).hexdigest()[:12]
        storages = self.request("/api/admin/storage/list")["content"] or []
        existing = next((x for x in storages if x["mount_path"] == mount), None)
        addition = {
            "root_folder_path": root,
            "order_by": "name",
            "order_direction": "asc",
            "download_api": "official",
            "use_online_api": True,
            "api_url_address": "https://api.oplist.org/baiduyun/renewapi",
            "client_id": "",
            "client_secret": "",
            "custom_crack_ua": "netdisk",
            "refresh_token": refresh_token,
            "only_list_video_file": False,
        }
        if existing:
            storage = self.request("/api/admin/storage/get?id=" + str(existing["id"]))
            if storage.get("remark") != "arthur-movie-web":
                raise ServiceError("下载源目录已存在，请联系管理员")
            current = json.loads(storage["addition"])
            if current.get("refresh_token") != refresh_token or current.get("root_folder_path") != root or current.get("download_api") != "official":
                storage["addition"] = json.dumps(addition, ensure_ascii=False)
                self.request("/api/admin/storage/update", storage)
        else:
            self.request("/api/admin/storage/create", {"mount_path": mount, "driver": "BaiduNetdisk",
                "remark": "arthur-movie-web", "order": 99, "cache_expiration": 5,
                "addition": json.dumps(addition, ensure_ascii=False), "disabled": False, "web_proxy": True,
                "webdav_policy": "native_proxy", "enable_sign": True,
                "order_by": "name", "order_direction": "asc", "extract_folder": "front"})
        return mount

    def copy(self, source, destination, filename):
        return self.copy_many(source, destination, [filename])[0]

    def copy_many(self, source, destination, names):
        data = self.request("/api/fs/copy", {"src_dir": source, "dst_dir": destination,
            "names": [validate_filename(name) for name in names]})
        tasks = (data or {}).get("tasks") or []
        if not tasks:
            raise ServiceError("下载任务未能创建")
        return [task['id'] for task in tasks]

    def task(self, tid):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", tid):
            raise ServiceError("任务编号无效")
        return self.request("/api/task/copy/info?tid=" + tid, {})

    def done(self):
        return self.request("/api/task/copy/done") or []


class Searcher:
    def __init__(self, config, quark, baidu=None, p115=None):
        self.config = config
        self.quark = quark
        self.baidu = baidu
        self.p115 = p115
        self.http = HTTP()
        self.pansou_token = ""
        self.pansou_token_at = 0
        self.pansou_auth_lock = threading.Lock()
        self.catalog = None
        self.catalog_stamp = None

    def metadata(self, query):
        clean = re.sub(r"^(请|帮我|给我|我想|想看|下载|搜索|找一下|搜一下|帮忙)+", "", query).strip()
        clean = re.sub(r"\s*(4K|1080P|2160P|720P)\s*", " ", clean, flags=re.I).strip()
        year = re.search(r"\b((?:19|20)\d{2})\b", clean)
        result = {"query": clean, "title": clean, "year": year.group(1) if year else "",
            "poster": "", "media_type": "tv" if TV_RE.search(clean) else "movie", "aliases": [clean], "subjects": []}
        try:
            data = self.http.json("GET", "https://movie.douban.com/j/subject_suggest",
                params={"q": re.sub(r'\s+(?:19|20)\d{2}$', '', clean) or clean},
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://movie.douban.com/"})
            subjects = [{"title": x.get("title", ""), "year": x.get("year", ""),
                "english": x.get("sub_title", ""), "poster": x.get("img", ""),
                "media_type": "tv" if x.get("type") == "tv" or re.search(r"第[一二三四五六七八九十百\d]+季", x.get("title", "")) else "movie"}
                for x in data if x.get("type") in {"movie", "tv"}][:5]
            result["subjects"] = subjects
            if subjects:
                selected = next((x for x in subjects if x["year"] == result["year"]), subjects[0])
                if result["year"] and selected["year"] != result["year"]:
                    return result
                result.update(title=selected["title"], poster=selected["poster"], media_type=selected.get("media_type", "movie"))
                if len(subjects) == 1:
                    result["year"] = selected["year"]
                english = (selected["english"] or "").strip()
                result["original_title"] = english
                result["aliases"] += [selected["title"]]
                words = [word for word in re.findall(r"[A-Za-z]{3,}", english)
                    if word.lower() not in COMMON_WORDS]
                result["aliases"] += [words[0] if words else "", english, " ".join(words[:2])]
        except (ServiceError, TypeError):
            pass
        if "阿凡达" in clean and "Avatar" not in result["aliases"]:
            result["aliases"].append("Avatar")
        result["aliases"] = list(dict.fromkeys(x.strip() for x in result["aliases"] if x.strip()))[:5]
        return result

    def candidate(self, item, meta, source, **private):
        provider = private.pop("provider", "quark")
        provider_name = "115 网盘" if provider == "115" else "百度网盘" if provider == "baidu" else "夸克"
        raw_name = item.get("file_name") if "file_name" in item else item.get("server_filename", "")
        is_dir = bool(item.get("dir")) if "dir" in item else bool(int(item.get("isdir", 0)))
        name = validate_filename(raw_name)
        size = int(item.get("size", 0) or 0)
        suffix = Path(name).suffix.lower()
        manual = private.pop('manual_selection', False)
        is_video = suffix in VIDEO_EXTENSIONS and size >= 1024 * 1024
        is_disguised = (
            (manual and size >= 50 * 1024 * 1024)
            or (suffix in DISGUISED_EXTENSIONS and size >= 150 * 1024 * 1024)
        )
        if is_dir or not (is_video or is_disguised):
            return None
        found_year = re.search(r"(?:^|[^0-9])((?:19|20)\d{2})(?:[^0-9]|$)", name)
        year = found_year.group(1) if found_year else meta.get("year", "")
        year_matches = not (meta.get('year') and found_year and year != meta['year'])
        if not manual and not year_matches:
            return None
        context = private.pop("context", "")
        title_matches = matches_title(name, meta, context)
        if not manual and not title_matches:
            return None
        subject = next((subject for subject in meta.get("subjects", []) if year and subject["year"] == year), None)
        fid = str(item.get("fid") if "fid" in item else item.get("fs_id", ""))
        key_prefix = (provider + ":" if provider != "quark" else "") + private.get("share_id", "own")
        key = (key_prefix + ":" + fid).encode()
        matching = title_matches and year_matches
        title = (subject['title'] if subject else meta['title']) if matching or not manual else Path(name).stem[:100]
        extra_tags = list(private.pop("tags", None) or [])
        if not is_video and is_disguised:
            tag = "改后缀/压缩包" if suffix in {".zip", ".rar", ".7z"} else "改后缀大文件"
            if tag not in extra_tags:
                extra_tags.append(tag)
        result = {"id": hashlib.sha256(key).hexdigest()[:24], "title": title,
            "year": year, "filename": name, "size": size, "quality": quality(name + " " + context),
            "media_type": "tv" if (meta.get("media_type") == "tv" or TV_RE.search(name + " " + context)) else "movie",
            "source": source, "provider": provider, "provider_name": provider_name,
            "poster": meta.get("poster", "") if matching or not manual else '', "fid": fid,
            "parent_fid": item.get("pdir_fid", "/" if provider == "baidu" else "0"),
            "share_fid_token": item.get("share_fid_token", ""),
            **({"tags": extra_tags} if extra_tags else {}),
            **private}
        if provider == "baidu" and item.get("path") and "remote_path" not in result:
            result["remote_path"] = item["path"]
        return result

    def browse_files(self, meta, parent='0', page=1, link=None, provider=None):
        target_provider = provider or (link.get('provider') if link else 'quark')
        if type(page) is not int or not 1 <= page <= 100:
            raise ServiceError('网盘页码无效')
        if target_provider == 'baidu':
            if self.baidu is None:
                raise ServiceError('百度网盘服务尚未初始化')
            from baidu import validate_baidu_path
            parent_dir = validate_baidu_path(parent)
            extra = {}
            if link:
                sid = link['share_id']
                randsk = self.baidu.verify_share(sid, link.get('password', ''))
                listing = self.baidu.shared_page(sid, randsk, parent_dir, page)
                items = listing['items']
                extra = {'share_id': sid, 'password': link.get('password', ''),
                    'baidu_share_id': listing.get('share_id', ''), 'baidu_uk': listing.get('uk', '')}
            else:
                items = self.baidu.files_page(parent_dir, page)
            folders, files = [], []
            for item in items:
                try:
                    name = validate_filename(item.get('server_filename', ''))
                    if int(item.get('isdir', 0)) == 1:
                        folders.append({'id': validate_baidu_path(item.get('path') or (parent_dir.rstrip('/') + '/' + name)), 'name': name})
                        continue
                    selected = self.candidate({**item, 'pdir_fid': parent_dir}, meta,
                        link['source'] if link else '我的百度网盘', kind='share' if link else 'personal',
                        provider='baidu', manual_selection=True, **extra)
                    if selected:
                        if link:
                            selected['share_page'] = page
                        files.append(selected)
                except ServiceError:
                    continue
            folders.sort(key=lambda x: natural_sort_key(x['name']))
            files.sort(key=lambda x: natural_sort_key(x['filename']))
            return {'folders': folders, 'files': files, 'page': page, 'has_more': len(items) == 100}
        if target_provider == '115':
            if self.p115 is None:
                raise ServiceError('115 网盘服务尚未初始化')
            parent_cid = str(parent or '0')
            if not re.fullmatch(r'[0-9]{1,30}', parent_cid):
                raise ServiceError('115 目录标识无效')
            if link:
                sid = link['share_id']
                items = self.p115.shared_page(sid, link.get('password', ''), parent_cid, page)
            else:
                items = self.p115.files_page(parent_cid, page)
            folders, files = [], []
            for item in items:
                try:
                    name = validate_filename(item.get('file_name', ''))
                    if item.get('dir'):
                        folders.append({'id': str(item['fid']), 'name': name})
                        continue
                    selected = self.candidate({**item, 'pdir_fid': parent_cid}, meta,
                        link['source'] if link else '我的 115', kind='share' if link else 'personal',
                        provider='115', manual_selection=True,
                        **({'share_id': sid, 'password': link.get('password', '')} if link else {}))
                    if selected:
                        if link:
                            selected['share_page'] = page
                        files.append(selected)
                except ServiceError:
                    continue
            folders.sort(key=lambda x: natural_sort_key(x['name']))
            files.sort(key=lambda x: natural_sort_key(x['filename']))
            return {'folders': folders, 'files': files, 'page': page, 'has_more': len(items) == 100}
        if not isinstance(parent, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,120}', parent):
            raise ServiceError('网盘目录标识无效')
        if link:
            sid = link['share_id']
            token = self.quark.share_token(sid, link.get('password', ''))
            items = self.quark.shared_page(sid, token, parent, page)
        else:
            items = self.quark.files_page(parent, page)
        folders, files = [], []
        for item in items:
            try:
                name = validate_filename(item.get('file_name', ''))
                if item.get('dir'):
                    folders.append({'id':item['fid'], 'name':name})
                    continue
                selected = self.candidate({**item, 'pdir_fid':parent}, meta,
                    link['source'] if link else '我的夸克', kind='share' if link else 'personal',
                    manual_selection=True, **({'share_id':sid, 'password':link.get('password', '')} if link else {}))
                if selected:
                    if link:
                        selected['share_page'] = page
                    files.append(selected)
            except ServiceError:
                continue
        folders.sort(key=lambda x: natural_sort_key(x['name']))
        files.sort(key=lambda x: natural_sort_key(x['filename']))
        return {'folders':folders, 'files':files, 'page':page, 'has_more':len(items) == 100}

    def personal(self, meta):
        result = []
        seen = set()
        for query in meta["aliases"][:4]:
            for item in self.quark.search(query):
                if item.get("dir"):
                    for child in self.quark.files(item["fid"])[:120]:
                        child["pdir_fid"] = item["fid"]
                        candidate = self.candidate(child, meta, "我的夸克", kind="personal",
                            context=item.get("file_name", ""), group_label=str(item.get("file_name", ""))[:100])
                        if candidate and candidate["id"] not in seen:
                            result.append(candidate)
                            seen.add(candidate["id"])
                else:
                    candidate = self.candidate(item, meta, "我的夸克", kind="personal")
                    if candidate and candidate["id"] not in seen:
                        result.append(candidate)
                        seen.add(candidate["id"])
        if self.p115 is not None and self.p115.is_configured():
            for query in meta["aliases"][:3]:
                try:
                    for item in self.p115.search(query):
                        if item.get("dir"):
                            continue
                        candidate = self.candidate(item, meta, "我的 115", kind="personal", provider="115")
                        if candidate and candidate["id"] not in seen:
                            result.append(candidate)
                            seen.add(candidate["id"])
                except ServiceError:
                    break
        return result

    def pansou_health(self):
        base = self.config.get("pansou_url", "").rstrip("/")
        if not base:
            return {"ok": False, "plugin_count": 0, "tg_reachable": False}
        now = time.time()
        cached = getattr(self, "_pansou_health_cache", None)
        if cached and now - cached[0] < 60:
            return cached[1]
        try:
            data = self.http.json("GET", base + "/api/health")
            info = {
                "ok": data.get("status") == "ok",
                "plugin_count": int(data.get("plugin_count") or 0),
                "channels_count": int(data.get("channels_count") or 0),
                "tg_reachable": bool((data.get("tg") or {}).get("reachable")),
            }
        except ServiceError:
            info = {"ok": False, "plugin_count": 0, "channels_count": 0, "tg_reachable": False}
        self._pansou_health_cache = (now, info)
        return info

    def pansou(self, meta, *, channels=()):
        base = self.config.get("pansou_url", "").rstrip("/")
        if not base:
            return []
        with self.pansou_auth_lock:
            if time.time() - self.pansou_token_at > 3600:
                auth = self.http.json("POST", base + "/api/auth/login", json={
                    "username": self.config["pansou_username"], "password": self.config["pansou_password"]})
                self.pansou_token = auth.get("token", "")
                if not self.pansou_token:
                    raise ServiceError("网盘搜索服务尚未就绪")
                self.pansou_token_at = time.time()
        from media import resource
        english = meta.get("original_title") or next((a for a in meta.get('aliases', []) if re.fullmatch(r'[A-Za-z0-9 :.,!\x27-]+', a) and ' ' in a), '')
        # Strip trailing 4-digit year for PanSou keyword queries because many Chinese
        # netdisk search plugins do exact substring matching and miss "片名 2022".
        raw_kw = (meta.get("title") or meta.get("query") or "").strip()
        clean_kw = re.sub(r"\s+(?:19|20)\d{2}$", "", raw_kw).strip() or meta["query"]
        out = []
        seen = set()

        def _collect(kw, conc=10, extra=None):
            payload = {"kw": kw, "conc": conc, "res": "merge", "src": "all", "ext": {"title_en": english}}
            if extra:
                payload.update(extra)
            result = self.http.json("POST", base + "/api/search", json=payload,
                headers={"Authorization": "Bearer " + self.pansou_token})
            if result.get("error"):
                raise ServiceError("聚合搜索服务暂时不可用")
            data = result.get("data", result) if isinstance(result, dict) else {}
            merged = data.get("merged_by_type", data)
            if not isinstance(merged, dict):
                return
            for provider, links in merged.items():
                if not isinstance(links, list):
                    continue
                for link in links[:50]:
                    if not isinstance(link, dict):
                        continue
                    if channels and str(link.get('source', '')).removeprefix('tg:') not in channels:
                        continue
                    try:
                        candidate = resource(link, provider, meta)
                    except (ValueError, TypeError, OverflowError):
                        continue
                    if candidate and candidate['id'] not in seen:
                        out.append(candidate)
                        seen.add(candidate['id'])

        if channels:
            # Explicit channels override PanSou's defaults for this query only.
            _collect(re.sub(r'\s*第[一二三四五六七八九十百\d]+季$', '', clean_kw) or clean_kw, conc=5,
                     extra={'src':'tg', 'channels':list(channels), 'cloud_types':['quark','115','baidu','magnet']})
            return out[:90]

        # PanSou responds early while slow plugins continue. Repeat the cached
        # query once so slower providers can contribute without unbounded waits.
        for attempt in range(2):
            if attempt:
                time.sleep(3)
            try:
                _collect(clean_kw, conc=12)
            except ServiceError:
                if not out:
                    raise
                break
            if len(out) >= 30:
                break
        if len(out) < 10 and meta.get("query") and meta["query"].strip() != clean_kw:
            try:
                _collect(meta["query"].strip(), conc=8)
            except ServiceError:
                if not out:
                    raise
        if english and english.casefold() != clean_kw.casefold() and sum(1 for c in out if c['kind'] == 'magnet') < 5:
            try:
                _collect(english, conc=6, extra={'src': 'plugin', 'cloud_types': ['magnet']})
            except ServiceError:
                if not out:
                    raise
        return out[:240]

    def xiaoya(self, meta):
        try:
            stamp = (Path(self.config["xiaoya_shares"]).stat().st_mtime_ns,
                Path(self.config["xiaoya_index"]).stat().st_mtime_ns)
        except (OSError, KeyError):
            return []
        if self.catalog is None or self.catalog_stamp != stamp:
            try:
                shares = []
                for line in Path(self.config["xiaoya_shares"]).read_text(encoding="utf-8").splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2 and not line.startswith("#"):
                        shares.append({"mount": parts[0], "share_id": parts[1],
                            "root_fid": parts[2] if len(parts) > 2 and parts[2] != "root" else "0",
                            "password": parts[3] if len(parts) > 3 else ""})
                with zipfile.ZipFile(self.config["xiaoya_index"]) as archive:
                    text = archive.read("index.quark.txt", pwd=b"abcd").decode("utf-8", errors="replace")
                self.catalog = (shares, text.splitlines())
                self.catalog_stamp = stamp
            except (OSError, KeyError, zipfile.BadZipFile):
                return []
        shares, lines = self.catalog
        needles = [normalize(x) for x in meta["aliases"] if len(normalize(x)) >= 2]
        result = []
        used = set()
        for line in lines:
            if not any(q in normalize(line) for q in needles):
                continue
            relative = line.removeprefix("./🌀我的夸克分享/")
            matches = [s for s in shares if relative == s["mount"] or relative.startswith(s["mount"] + "/")]
            if not matches:
                continue
            share = max(matches, key=lambda s: len(s["mount"]))
            if share["share_id"] in used:
                continue
            rest = relative[len(share["mount"]):].strip("/")
            result.append({**share, "segments": rest.split("/") if rest else [],
                "source": "小雅目录", "label": share["mount"]})
            used.add(share["share_id"])
            if len(result) >= 4:
                break
        return result

    def resolve_share(self, link, meta):
        if link.get("provider") == "baidu":
            return self._resolve_baidu_share(link, meta)
        if link.get("provider") == "115":
            return self._resolve_115_share(link, meta)
        deadline = time.monotonic() + 35
        sid = link["share_id"]
        token = self.quark.share_token(sid, link.get("password", ""))
        root = link.get("root_fid", "0")
        segments = link.get("segments") or []
        resolved_context = []
        for segment in segments:
            if time.monotonic() > deadline:
                raise ServiceError('分享目录较大，请稍后单独展开')
            children = self.quark.shared_files(sid, token, root)
            exact = next((x for x in children if x.get("file_name") == segment), None)
            if exact is None:
                break
            if not exact.get("dir"):
                exact["pdir_fid"] = root
                candidate = self.candidate(exact, meta, link["source"], kind="share", share_id=sid,
                    password=link.get("password", ""), context=" ".join(resolved_context))
                return [candidate] if candidate else []
            root = exact["fid"]
            resolved_context.append(segment)
        context = " ".join(resolved_context)
        if link["source"] == "添加的分享":
            context += " " + meta["query"]
        queue = deque([(root, 0, context, (resolved_context[-1] if resolved_context else link.get("label", ""))[:100])])
        result = []
        scanned = 0
        needles = [normalize(q) for q in meta["aliases"]]
        while queue and scanned < 700 and len(result) < 120:
            if time.monotonic() > deadline:
                break
            folder, depth, context, folder_label = queue.popleft()
            children = self.quark.shared_files(sid, token, folder)
            dir_count = sum(1 for x in children if x.get("dir"))
            if depth == 0 and ((dir_count == 0 and len(children) <= 100) or (dir_count <= 3 and len(children) <= 10)):
                context += " " + link.get("label", "")
            scanned += len(children)
            folders = []
            for item in children:
                if item.get("dir"):
                    if depth < 3:
                        fname = item.get("file_name", "")
                        score = sum(q in normalize(fname) for q in needles if q)
                        folders.append((score, item["fid"], depth + 1, context + " " + fname, fname[:100]))
                else:
                    item["pdir_fid"] = folder
                    candidate = self.candidate(item, meta, link["source"], kind="share",
                        share_id=sid, password=link.get("password", ""), context=context,
                        group_label=(folder_label or link.get("label") or meta["title"])[:100])
                    if candidate:
                        result.append(candidate)
            folders.sort(reverse=True)
            if depth == 0 and len(folders) > 4:
                folders = [x for x in folders if x[0] > 0][:4]
            queue.extend((fid, d, ctx, flbl) for _, fid, d, ctx, flbl in folders[:4])
        result.sort(key=lambda x: natural_sort_key(x["filename"]))
        return result

    def _resolve_baidu_share(self, link, meta):
        if self.baidu is None:
            raise ServiceError("百度网盘服务尚未初始化")
        from baidu import validate_baidu_path
        deadline = time.monotonic() + 35
        surl = link["share_id"]
        password = link.get("password", "")
        randsk = self.baidu.verify_share(surl, password)
        root = validate_baidu_path(link.get("root_fid", "/"))
        context = meta["query"] if link["source"] == "添加的分享" else ""
        queue = deque([(root, 0, context, (link.get("label") or meta["title"])[:100])])
        result = []
        scanned = 0
        needles = [normalize(q) for q in meta["aliases"]]
        while queue and scanned < 700 and len(result) < 120:
            if time.monotonic() > deadline:
                break
            folder, depth, context, folder_label = queue.popleft()
            listing = self.baidu.shared_page(surl, randsk, folder, 1)
            children = listing["items"]
            dir_count = sum(1 for x in children if int(x.get("isdir", 0)) == 1)
            if depth == 0 and ((dir_count == 0 and len(children) <= 100) or (dir_count <= 3 and len(children) <= 10)):
                context += " " + link.get("label", "")
            scanned += len(children)
            folders = []
            for item in children:
                if int(item.get("isdir", 0)) == 1:
                    if depth < 3:
                        fname = item.get("server_filename", "")
                        score = sum(q in normalize(fname) for q in needles if q)
                        fpath = validate_baidu_path(item.get("path") or (folder.rstrip("/") + "/" + fname))
                        folders.append((score, fpath, depth + 1, context + " " + fname, fname[:100]))
                else:
                    candidate = self.candidate(
                        {**item, "pdir_fid": folder}, meta, link["source"],
                        kind="share", provider="baidu", share_id=surl, password=password,
                        baidu_share_id=listing.get("share_id", ""), baidu_uk=listing.get("uk", ""),
                        share_page=1, context=context,
                        group_label=(folder_label or link.get("label") or meta["title"])[:100],
                    )
                    if candidate:
                        result.append(candidate)
            folders.sort(reverse=True)
            if depth == 0 and len(folders) > 4:
                folders = [x for x in folders if x[0] > 0][:4]
            queue.extend((fpath, d, ctx, flbl) for _, fpath, d, ctx, flbl in folders[:4])
        result.sort(key=lambda x: natural_sort_key(x["filename"]))
        return result

    def _resolve_115_share(self, link, meta):
        if self.p115 is None:
            raise ServiceError("115 网盘服务尚未初始化")
        deadline = time.monotonic() + 35
        sid = link["share_id"]
        password = link.get("password", "")
        root = str(link.get("root_fid", "0") or "0")
        context = meta["query"] if link["source"] == "添加的分享" else ""
        queue = deque([(root, 0, context, (link.get("label") or meta["title"])[:100])])
        result = []
        scanned = 0
        needles = [normalize(q) for q in meta["aliases"]]
        while queue and scanned < 700 and len(result) < 120:
            if time.monotonic() > deadline:
                break
            folder, depth, context, folder_label = queue.popleft()
            children = self.p115.shared_page(sid, password, folder, 1)
            dir_count = sum(1 for x in children if x.get("dir"))
            if depth == 0 and ((dir_count == 0 and len(children) <= 100) or (dir_count <= 3 and len(children) <= 10)):
                context += " " + link.get("label", "")
            scanned += len(children)
            folders = []
            for item in children:
                if item.get("dir"):
                    if depth < 3:
                        fname = item.get("file_name", "")
                        score = sum(q in normalize(fname) for q in needles if q)
                        folders.append((score, str(item["fid"]), depth + 1, context + " " + fname, fname[:100]))
                else:
                    candidate = self.candidate(
                        {**item, "pdir_fid": folder}, meta, link["source"],
                        kind="share", provider="115", share_id=sid, password=password,
                        share_page=1, context=context,
                        group_label=(folder_label or link.get("label") or meta["title"])[:100],
                    )
                    if candidate:
                        result.append(candidate)
            folders.sort(reverse=True)
            if depth == 0 and len(folders) > 4:
                folders = [x for x in folders if x[0] > 0][:4]
            queue.extend((cid, d, ctx, flbl) for _, cid, d, ctx, flbl in folders[:4])
        result.sort(key=lambda x: natural_sort_key(x["filename"]))
        return result
