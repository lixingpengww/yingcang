from __future__ import annotations

import functools
import io
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

import qrcode
import qrcode.image.svg
from flask import Flask, Response, jsonify, redirect, render_template, request, send_file, session
from werkzeug.security import check_password_hash, generate_password_hash

from services import HTTP, OpenList, Quark, Searcher, ServiceError, detect_media_type, nas_root_for, normalize, safe_folder, parse_share, validate_filename, VIDEO_EXTENSIONS
from baidu import Baidu, BaiduQRAuth, BaiduWorkflow, parse_baidu_share
from p115 import P115, P115QRAuth, parse_115_cookie_input, parse_115_share
from indexers import (
    IndexerStore,
    boost_magnet,
    parse_batch_magnets,
    parse_release_tags,
    parse_torrent_bytes,
    quality_score,
)
from media import MediaCatalog, PROVIDERS, magnet_info, resource
from mcp_server import handle_mcp_request
from notifier import Notifier
from organizer import (
    SUBTITLE_EXTENSIONS,
    build_strm_url,
    clean_subtitle_bytes,
    fetch_subtitle_bytes,
    parse_episode_info,
    search_subtitles,
    srt_to_vtt,
    standardize_media_filename,
    strm_filename_for,
    upload_text_to_openlist,
    write_nfo_and_poster,
)
from torrents import QBittorrent, TorrentWorkflow
from scheduling import BAIDU_ACTIVE, BT_ACTIVE, next_download, next_export, next_start, queue_details
from studio import StudioStore, StudioEngine, register_studio
import extra_sources

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("movie-web")
DATA = Path(os.environ.get("MOVIE_DATA", "/app/data"))
CONFIG_PATH = Path(os.environ.get("MOVIE_CONFIG", str(DATA / "config.json")))
DATA.mkdir(parents=True, exist_ok=True)
SETUP_MODE = not CONFIG_PATH.is_file()
if SETUP_MODE:
    CONFIG = {
        "username": "admin",
        "session_secret": secrets.token_urlsafe(32),
        "password_hash": "",
        "quark_cookie": str(DATA / "quark_cookie.txt"),
        "openlist_url": "http://127.0.0.1:5244",
        "openlist_token": "",
        "nas_destination": "/NAS/影视/电影",
        "nas_tv_destination": "/NAS/影视/电视剧",
        "pansou_url": "",
        "pansou_username": "movieweb",
        "pansou_password": "",
        "qbittorrent_url": "",
        "qbittorrent_username": "admin",
        "qbittorrent_password": "",
        "torrent_cache": "/app/torrent-cache",
        "torrent_host_cache": "/path/to/torrent-cache",
        "torrent_openlist_root": "/local/movie-web/torrent-cache",
    }
else:
    CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
app = Flask(__name__)
app.config.update(SECRET_KEY=CONFIG["session_secret"], MAX_CONTENT_LENGTH=3 * 1024 * 1024,
    SESSION_COOKIE_NAME="arthur_movie", SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=timedelta(days=7))
quark = Quark(CONFIG["quark_cookie"])
baidu = Baidu(
    CONFIG.get("baidu_cookie", str(DATA / "baidu_cookie.txt")),
    CONFIG.get("baidu_refresh_token", str(DATA / "baidu_refresh_token.txt")),
)
baidu_qr = BaiduQRAuth(baidu)
p115 = P115(CONFIG.get("p115_cookie", str(DATA / "p115_cookie.txt")))
p115_qr = P115QRAuth(p115)
indexers = IndexerStore(DATA / "indexers.json")
notifier = Notifier(DATA / "notifications.json")
openlist = OpenList(CONFIG["openlist_url"], CONFIG["openlist_token"])
detail_cache = {}
library_names_cache = {"at": 0.0, "items": []}
quark_synced_mtime = 0.0
p115_synced_mtime = 0.0
searcher = Searcher(CONFIG, quark, baidu=baidu, p115=p115)
catalog = MediaCatalog(DATA)
qbit = QBittorrent(CONFIG)
lock = threading.RLock()
launch_lock = threading.Lock()
pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="movie-search")
extra_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="supplement")
searches = {}
candidates = {}
login_attempts = {}
qr_logins = {}
magnet_probes = {}
jobs_file = DATA / "jobs.json"
try:
    jobs = json.loads(jobs_file.read_text(encoding="utf-8"))
except FileNotFoundError:
    jobs = []
for job in jobs:
    if job.get('status') == 'removing':
        job.update(status='failed', error='上次删除未完成，可以重新删除任务')
    if job.get('engine') == 'baidu' and job.get('status') == 'downloading':
        job.update(status='download_wait', speed=0)
    if job.get("status") in {"preparing", "saving", "export_preparing"} and not job.get("task_id"):
        job.update(status="failed", error="服务重启后请重新选择版本下载")


def persist():
    temp = jobs_file.with_suffix(".tmp")
    temp.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, jobs_file)


def update_job(job, **values):
    prev_status = job.get("status")
    with lock:
        job.update(values)
        persist()
    new_status = job.get("status")
    if new_status != prev_status:
        if new_status == "complete":
            _notify_job_done(job)
        elif new_status == "failed":
            notifier.notify("fail", "映仓 · 任务未完成", f"《{job.get('title','')}》{job.get('error') or '处理失败，请检查任务页'}", dedup_key="fail:" + str(job.get("batch_id") or job.get("id")))


def _notify_job_done(job):
    bid = job.get("batch_id")
    if bid:
        with lock:
            group = [j for j in jobs if j.get("batch_id") == bid]
        if group and all(j.get("status") == "complete" for j in group):
            notifier.notify("complete", "映仓 · 整季入库完成", f"《{job.get('batch_title') or job.get('title','')}》共 {len(group)} 集已全部保存到 NAS", dedup_key="done:" + bid)
    else:
        notifier.notify("complete", "映仓 · 影片入库完成", f"《{job.get('title','')}》已核对保存到 NAS", dedup_key="done:" + str(job.get("id")))


torrents = TorrentWorkflow(CONFIG, qbit, openlist, update_job)
baidu_flow = BaiduWorkflow(CONFIG, baidu, openlist, update_job)
studio_store = StudioStore(DATA / 'watchlist.sqlite3')


def authenticated(function):
    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        if not session.get("signed_in"):
            return jsonify(error="请先登录下载台", login_required=True), 401
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if origin and urlparse(origin).netloc != request.host:
                return jsonify(error="请求来源不正确"), 403
            if request.headers.get("X-CSRF-Token") != session.get("csrf"):
                return jsonify(error="页面已过期，请刷新后再试"), 403
        return function(*args, **kwargs)
    return wrapped


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: https://*.doubanio.com; media-src 'self' http: https:; "
        "connect-src 'self'; frame-ancestors 'none'"
    )
    if request.path.startswith("/api") and request.path != '/api/poster':
        response.headers["Cache-Control"] = "no-store"
    elif request.path == '/api/poster' and response.status_code == 200:
        response.headers['Cache-Control'] = 'private, max-age=86400'
    return response


@app.errorhandler(ServiceError)
def service_error(error):
    return jsonify(error=str(error), code=error.code), 400


@app.errorhandler(Exception)
def unexpected(error):
    from werkzeug.exceptions import HTTPException
    if isinstance(error, HTTPException):
        return jsonify(error=error.description), error.code
    log.error("request failed: %s", type(error).__name__)
    return jsonify(error="操作暂时没有完成，请稍后重试"), 500


@app.get("/")
def index():
    if SETUP_MODE:
        return render_template("setup.html")
    return render_template("index.html")


@app.post("/api/setup/test-openlist")
def setup_test_openlist():
    if not SETUP_MODE:
        return jsonify(error="服务已完成初始化"), 403
    body = request.get_json(silent=True) or {}
    ol_url = str(body.get("openlist_url") or "").strip().rstrip("/")
    ol_token = str(body.get("openlist_token") or "").strip()
    nas_dest = str(body.get("nas_destination") or "").strip()
    p = urlparse(ol_url)
    if p.scheme not in {"http", "https"} or not p.hostname or not ol_token:
        raise ServiceError("请填写有效的 OpenList 地址与管理员 Token")
    client = OpenList(ol_url, ol_token)
    storages = client.request("/api/admin/storage/list")
    count = len((storages or {}).get("content") or [])
    if nas_dest:
        client.files(nas_dest)
        return jsonify(ok=True, message=f"OpenList 连接成功（{count} 个存储），目标 NAS 目录可读")
    return jsonify(ok=True, message=f"OpenList 连接成功（{count} 个存储）")


@app.post("/api/setup/complete")
def setup_complete():
    global SETUP_MODE, openlist, searcher, qbit, torrents, baidu_flow, quark
    if not SETUP_MODE:
        return jsonify(error="服务已完成初始化，如需修改请直接编辑 data/config.json"), 403
    body = request.get_json(silent=True) or {}
    username = str(body.get("username") or "admin").strip()
    password = str(body.get("password") or "")
    if not 1 <= len(username) <= 40 or any(ord(c) < 32 for c in username):
        raise ServiceError("用户名格式无效")
    if not 8 <= len(password) <= 128:
        raise ServiceError("登录密码长度需在 8~128 位之间")
    ol_url = str(body.get("openlist_url") or "").strip().rstrip("/")
    ol_token = str(body.get("openlist_token") or "").strip()
    p = urlparse(ol_url)
    if p.scheme not in {"http", "https"} or not p.hostname or not ol_token:
        raise ServiceError("请填写有效的 OpenList 地址与 Token")
    nas_movie = str(body.get("nas_destination") or "/NAS/影视/电影").strip().rstrip("/") or "/NAS/影视/电影"
    nas_tv = str(body.get("nas_tv_destination") or "/NAS/影视/电视剧").strip().rstrip("/") or "/NAS/影视/电视剧"
    new_cfg = {
        "username": username,
        "session_secret": secrets.token_urlsafe(32),
        "password_hash": generate_password_hash(password, method="pbkdf2:sha256:600000"),
        "quark_cookie": "/app/secrets/quark_cookie.txt" if Path("/app/secrets").exists() else str(DATA / "quark_cookie.txt"),
        "openlist_url": ol_url,
        "openlist_token": ol_token,
        "nas_destination": nas_movie,
        "nas_tv_destination": nas_tv,
        "pansou_url": str(body.get("pansou_url") or "").strip().rstrip("/"),
        "pansou_username": str(body.get("pansou_username") or "movieweb").strip(),
        "pansou_password": str(body.get("pansou_password") or ""),
        "xiaoya_shares": "/app/sources/quarkshare_list.txt",
        "xiaoya_index": "/app/sources/index.zip",
        "max_file_bytes": 161061273600,
        "qbittorrent_url": str(body.get("qbittorrent_url") or "").strip().rstrip("/"),
        "qbittorrent_username": str(body.get("qbittorrent_username") or "admin").strip(),
        "qbittorrent_password": str(body.get("qbittorrent_password") or ""),
        "torrent_cache": "/app/torrent-cache",
        "torrent_host_cache": "/path/to/torrent-cache",
        "torrent_openlist_root": "/local/movie-web/torrent-cache",
        "torrent_max_bytes": 96636764160,
        "metadata_timeout_seconds": 600,
        "download_stall_seconds": 900,
    }
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(new_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)
    with lock:
        CONFIG.clear()
        CONFIG.update(new_cfg)
        app.config["SECRET_KEY"] = CONFIG["session_secret"]
        quark = Quark(CONFIG["quark_cookie"])
        openlist = OpenList(CONFIG["openlist_url"], CONFIG["openlist_token"])
        searcher = Searcher(CONFIG, quark, baidu=baidu, p115=p115)
        qbit = QBittorrent(CONFIG)
        torrents = TorrentWorkflow(CONFIG, qbit, openlist, update_job)
        baidu_flow = BaiduWorkflow(CONFIG, baidu, openlist, update_job)
        SETUP_MODE = False
    return jsonify(ok=True)


@app.get("/health")
def health():
    return jsonify(status="ok")


@app.post("/api/login")
def login():
    origin = request.headers.get("Origin")
    if origin and urlparse(origin).netloc != request.host:
        return jsonify(error="请求来源不正确"), 403
    ip = request.remote_addr or "local"
    now = time.time()
    with lock:
        attempts = [t for t in login_attempts.get(ip, []) if now - t < 300]
        if len(attempts) >= 8:
            return jsonify(error="尝试次数过多，请五分钟后再试"), 429
    credentials = request.get_json(silent=True) or {}
    # Existing single-account API clients implicitly sign in as admin.
    username = credentials.get("username", CONFIG.get("username", "admin"))
    value = credentials.get("password", "")
    if (not isinstance(username, str) or username.strip() != CONFIG.get("username", "admin")
            or not isinstance(value, str) or len(value) > 256 or not check_password_hash(CONFIG["password_hash"], value)):
        with lock:
            login_attempts[ip] = attempts + [now]
        return jsonify(error="账号或密码不正确"), 401
    session.clear()
    session.update(signed_in=True, csrf=secrets.token_urlsafe(24))
    session.permanent = True
    with lock:
        login_attempts.pop(ip, None)
    return jsonify(csrf=session["csrf"])


@app.post("/api/logout")
@authenticated
def logout():
    session.clear()
    return jsonify(ok=True)


def public_job(job):
    keys = ("id", "title", "year", "filename", "size", "quality", "poster", "source",
        "status", "progress", "speed", "eta", "error", "created_at", "finished_at", "destination",
        "engine", "export_progress", "seeds", "peers", "waiting", "cache_retained",
        "metadata_at", "metadata_ready_at", "last_data_at", "downloaded_bytes", "timeout_stage",
        "media_type", "batch_id", "batch_title", "batch_index", "batch_total", "destination_folder")
    return {**{key: job.get(key) for key in keys}, **queue_details(job, jobs)}


def public_candidate(candidate):
    keys = ("id", "title", "year", "filename", "size", "size_estimated", "total_size", "quality", "source", "poster",
        "kind", "provider", "provider_name", "share_id", "parent_fid", "media_type", "group_label",
        "check_status", "check_message", "file_count", "seeders", "peers", "preloaded_files", "supplement")
    value = {key: candidate.get(key) for key in keys}
    value["tags"] = candidate.get("tags") or parse_release_tags(candidate.get("filename", ""))
    if candidate.get('kind') in {'share_link', 'external'}:
        value.update(url=candidate.get('url', ''), access_code=candidate.get('access_code', ''))
    existing = existing_job(candidate)
    value["existing_job"] = existing["id"] if existing else None
    return value


def existing_job(candidate):
    return next((job for job in jobs if job.get("status") not in {"failed", "cancelled"}
        and ((candidate.get('fid') and job.get("source_fid") == candidate.get("fid"))
            or (candidate.get('hash') and job.get('torrent_hash') == candidate.get('hash'))
            or job.get("candidate", {}).get("id") == candidate.get("id")
            or (candidate.get("size") and job.get("filename") == candidate.get("filename")
                and job.get("size") == candidate["size"]))), None)


@app.get("/api/bootstrap")
@authenticated
def bootstrap():
    with lock:
        data = [public_job(x) for x in jobs]
    return jsonify(csrf=session["csrf"], jobs=data, destination=CONFIG["nas_destination"],
        tv_destination=nas_root_for(CONFIG, "tv"),
        quark_connected=Path(CONFIG["quark_cookie"]).is_file(),
        baidu_connected=baidu.is_configured(),
        baidu_openlist_enabled=bool(baidu.refresh_token()),
        p115_connected=p115.is_configured(),
        indexers=indexers.public_list(),
        sources=["我的夸克", "我的 115", "百度网盘", "小雅目录", "PanSou 聚合", "Torznab / 磁力"], selection_mode="manual",
        providers=[{'id':k, 'name':v[0], 'automatic':k in {'quark','baidu','115','magnet'}} for k,v in PROVIDERS.items()],
        douban_uid=studio_store.douban().get('uid', ''),
        pansou=searcher.pansou_health(),
        notifications=notifier.public_config(),
        auto_rename=bool(studio_store.settings().get('auto_rename', False)),
        restore_disguised=bool(studio_store.settings().get('restore_disguised', True)),
        auto_write_nfo=bool(studio_store.settings().get('auto_write_nfo', True)),
        auto_clean_cloud=bool(studio_store.settings().get('auto_clean_cloud', False)),
        mcp_enabled=bool(studio_store.mcp_token()),
        magnet_enabled=bool(CONFIG.get('qbittorrent_url')))


@app.get('/api/poster')
@authenticated
def poster_image():
    path, mime = catalog.poster(request.args.get('url', ''))
    return send_file(path, mimetype=mime, max_age=86400, conditional=True)


@app.get('/api/discover')
@authenticated
def discover():
    return jsonify(catalog.discover(request.args.get('type', 'movie'), force=request.args.get('refresh') == '1'))


@app.get('/api/library')
@authenticated
def library():
    movie_root = nas_root_for(CONFIG, 'movie')
    tv_root = nas_root_for(CONFIG, 'tv')
    roots = [('movie', movie_root)]
    if tv_root != movie_root:
        roots.append(('tv', tv_root))
    with lock:
        records = list(jobs)
    items = []
    for media_type, root_path in roots:
        try:
            contents = openlist.files(root_path)
        except ServiceError:
            if media_type == 'movie':
                raise
            continue
        for item in contents[:200]:
            path = root_path + '/' + item['name']
            job = next((j for j in records if j.get('destination') == path and j.get('status') == 'complete'), {})
            if not job and any(j.get('destination') == path for j in records):
                # OpenList creates destination folders before a long copy finishes.
                # Keep known partial downloads in the queue, out of the movie library.
                continue
            items.append({'title':job.get('batch_title') or job.get('title') or item['name'], 'year':job.get('year', ''),
                'poster':job.get('poster', ''), 'path':path, 'size':job.get('size') or item.get('size', 0),
                'media_type':media_type, 'is_dir':item['is_dir'], 'verified':job.get('status') == 'complete'})
    return jsonify(items=items, destination=movie_root, tv_destination=tv_root)


@app.get('/api/library/files')
@authenticated
def library_files():
    path = request.args.get('path', '').strip()
    roots = [nas_root_for(CONFIG, 'movie'), nas_root_for(CONFIG, 'tv')]
    if not path or not any(path == r or path.startswith(r + '/') for r in roots) or '..' in path.split('/') or '\\' in path:
        raise ServiceError('片库目录路径无效')
    contents = openlist.files(path)
    videos = []
    subtitles = []
    for item in contents[:150]:
        name = item.get('name', '')
        ext = Path(name).suffix.lower()
        if item.get('is_dir'):
            continue
        full = path.rstrip('/') + '/' + name
        if ext in SUBTITLE_EXTENSIONS:
            subtitles.append({'name': name, 'path': full, 'ext': ext})
            continue
        if ext not in VIDEO_EXTENSIONS and ext != '.strm':
            continue
        videos.append({
            'name': name,
            'size': item.get('size', 0),
            'path': full,
            'is_strm': ext == '.strm',
            'tags': parse_release_tags(name),
            'stream_path': '/d' + '/'.join(quote(seg) for seg in full.split('/')),
        })
    return jsonify(path=path, files=videos, subtitles=subtitles)


@app.get('/api/library/subtitle')
@authenticated
def library_subtitle():
    path = request.args.get('path', '').strip()
    roots = [nas_root_for(CONFIG, 'movie'), nas_root_for(CONFIG, 'tv')]
    if (not path or not any(path.startswith(r + '/') for r in roots)
            or '..' in path.split('/') or '\\' in path
            or Path(path).suffix.lower() not in SUBTITLE_EXTENSIONS):
        raise ServiceError('字幕路径无效')
    encoded = '/'.join(quote(seg) for seg in path.split('/'))
    url = openlist.base + '/d' + encoded
    try:
        with openlist.http.session().get(url, headers={'Authorization': openlist.token}, timeout=(5, 15), stream=True) as resp:
            if resp.status_code != 200:
                raise ServiceError('无法读取 NAS 字幕文件')
            buf = bytearray()
            for chunk in resp.iter_content(16384):
                buf.extend(chunk)
                if len(buf) > 4 * 1024 * 1024:
                    raise ServiceError('字幕文件过大')
    except ServiceError:
        raise
    except Exception:
        raise ServiceError('读取 NAS 字幕失败') from None
    vtt = srt_to_vtt(bytes(buf))
    return Response(vtt, mimetype='text/vtt; charset=utf-8', headers={'Cache-Control': 'private, max-age=300'})


@app.get('/api/qr')
@authenticated
def generate_qr():
    text = str(request.args.get('text') or '').strip()
    if not text or len(text) > 1000 or not text.startswith(('http://', 'https://')):
        raise ServiceError('二维码地址仅支持 http / https 链接')
    image = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage)
    data = io.BytesIO()
    image.save(data)
    data.seek(0)
    return send_file(data, mimetype='image/svg+xml')


@app.get('/api/playback/progress')
@authenticated
def get_playback_progress():
    return jsonify(items=studio_store.list_progress(24))


@app.post('/api/playback/progress')
@authenticated
def save_playback_progress():
    body = request.get_json(silent=True) or {}
    item = studio_store.save_progress(
        path=body.get('path', ''),
        title=body.get('title', ''),
        position=body.get('position', 0),
        duration=body.get('duration', 0),
        parent_path=body.get('parent_path', ''),
        poster=body.get('poster', ''),
        media_type=body.get('media_type', 'movie'),
    )
    return jsonify(ok=True, item=item)


@app.post('/api/playback/progress/delete')
@authenticated
def delete_playback_progress():
    body = request.get_json(silent=True) or {}
    studio_store.delete_progress(body.get('path', ''))
    return jsonify(ok=True)


def add_candidates(sid, results):
    with lock:
        search = searches[sid]
        known = {x["id"]:x for x in search["candidates"]}
        for value in results:
            if value and value["id"] in known and value.get("kind") == 'magnet':
                prior = known[value["id"]]
                updates = {}
                if prior.get('seeders') is None and value.get('seeders') is not None:
                    updates['seeders'] = value['seeders']
                if (not prior.get('size') or prior.get('size_estimated')) and value.get('size') and not value.get('size_estimated'):
                    updates.update(size=value['size'], size_estimated=False)
                if value.get('supplement') and not prior.get('supplement'):
                    updates['supplement'] = value['supplement']
                prior.update(updates)
                if prior['id'] in candidates:
                    candidates[prior['id']].update(updates)
                continue
            if value and value["id"] not in known:
                if value.get('kind') == 'share_link':
                    value.setdefault('check_status', 'unchecked')
                if not value.get('tags'):
                    value['tags'] = parse_release_tags(value.get('filename', ''))
                candidates[value["id"]] = {**value, "added_at": time.time()}
                search["candidates"].append(value)
                known[value["id"]] = value
        search["candidates"].sort(key=lambda c: (
            -(int(c.get("total_size") or c.get("size") or 0)),
            c.get("kind") not in {"personal", "share", "magnet"},
            c.get("provider") != "quark",
            c.get("filename", ""),
        ))


def share_state(sid, link, state, message='', files=None):
    values = {'check_status':state, 'check_message':message, 'file_count':len(files or [])}
    if files is not None:
        total_size = sum(int(f.get('size') or 0) for f in files)
        values.update(resolved_ids=[c['id'] for c in files], resolved_at=time.time(), total_size=total_size)
        if total_size > 0:
            values.update(size=total_size, size_estimated=False)
    target_provider = link.get('provider', 'quark')
    with lock:
        for item in searches[sid]['candidates']:
            if (item.get('kind') == 'share_link'
                    and item.get('provider', 'quark') == target_provider
                    and item.get('share_id') == link['share_id']):
                item.update(values)
                if item['id'] in candidates:
                    candidates[item['id']].update(values)
        # An individually opened share belongs to the original search as well.
        if link.get('id') in candidates:
            candidates[link['id']].update(values)


def check_share(sid, link, meta):
    share_state(sid, link, 'checking', '正在读取并核验视频文件')
    provider = link.get('provider', 'quark')
    try:
        results = searcher.resolve_share(link, meta)
        if link.get('supplement'):
            for item in results:
                item['supplement'] = link['supplement']
        add_candidates(sid, results)
        share_state(sid, link, 'valid' if results else 'no_match',
            '' if results else '分享可访问，但未找到与片名和年份匹配的视频', files=results)
        return results, ''
    except Exception as exc:
        message = str(exc) if isinstance(exc, ServiceError) else '分享暂时无法读取，请稍后重试'
        quark_login = isinstance(exc, ServiceError) and exc.code in {'login_required', 31001}
        baidu_login = isinstance(exc, ServiceError) and exc.code in {'baidu_login_required', -6}
        p115_login = isinstance(exc, ServiceError) and exc.code in {'p115_login_required', 99, 990001}
        login_required = quark_login or baidu_login or p115_login
        share_state(sid, link, 'login_required' if login_required else 'unavailable', message)
        with lock:
            searches[sid]['unavailable'] += 1
            if quark_login:
                searches[sid]['quark_login_required'] = True
            if baidu_login:
                searches[sid]['baidu_login_required'] = True
            if p115_login:
                searches[sid]['p115_login_required'] = True
            if len(searches[sid]['notices']) < 6:
                searches[sid]['notices'].append(f"{link['source']}：{message}")
        return [], message


def detect_share_provider(share_url, provider=""):
    if provider in {"quark", "baidu", "115"}:
        return provider
    if re.search(r"https?://(?:pan|yun)\.baidu\.com/", share_url or ""):
        return "baidu"
    if re.search(r"https?://(?:115\.com|115cdn\.com|anxia\.com)/", share_url or ""):
        return "115"
    return "quark"


def find_versions(sid, meta):
    primary = {
        pool.submit(searcher.personal, meta): '个人网盘',
        pool.submit(searcher.pansou, meta): '网盘聚合',
        pool.submit(indexers.search_all, meta): 'Torznab',
        pool.submit(searcher.xiaoya, meta): '小雅目录',
    }
    extras = {}
    if CONFIG.get('pansou_url'):
        extras[extra_pool.submit(searcher.pansou, meta, channels=extra_sources.CHANNELS)] = '扩展频道'
    if CONFIG.get('public_indexes', bool(CONFIG.get('pansou_url'))):
        extras[extra_pool.submit(extra_sources.anime, meta)] = '蜜柑计划'
        if meta.get('media_type') == 'tv':
            extras[extra_pool.submit(extra_sources.series, meta)] = 'EZTV'
        else:
            extras[extra_pool.submit(extra_sources.movies, meta)] = 'APIBay'
            # A directly typed English show can lack a Douban series classification.
            if not meta.get('original_title') and re.search('[A-Za-z]', meta['title']):
                extras[extra_pool.submit(extra_sources.series, meta)] = 'EZTV'
    if CONFIG.get('extended_public_indexes', bool(CONFIG.get('pansou_url'))):
        extras[extra_pool.submit(extra_sources.knaben, meta)] = 'Knaben'
        extras[extra_pool.submit(extra_sources.nyaa, meta)] = 'Nyaa'
        extras[extra_pool.submit(extra_sources.dmhy, meta)] = '动漫花园'
        if meta.get('media_type') != 'tv':
            extras[extra_pool.submit(extra_sources.yts, meta)] = 'YTS'
    pending = {**primary, **extras}
    catalog_links, main, additional = [], [], []
    deadline = time.monotonic() + 55
    extra_deadline = time.monotonic() + 15
    with lock:
        searches[sid]['supplements'] = {name: None for name in extras.values()}
    while pending:
        limit = deadline if any(f in primary for f in pending) else extra_deadline
        done, _ = wait(pending, timeout=max(0, limit-time.monotonic()), return_when=FIRST_COMPLETED)
        if not done:
            for future, name in pending.items():
                future.cancel()
                with lock:
                    searches[sid]['notices'].append(name + '查询超时')
                    if future in extras:
                        searches[sid]['supplements'][name] = -1
            break
        for future in done:
            name = pending.pop(future)
            try:
                rows = future.result()
                if name == '小雅目录':
                    for link in rows:
                        item = resource({'url':'https://pan.quark.cn/s/' + link['share_id'],
                            'note':link.get('label') or meta['title'], 'password':link.get('password', ''),
                            'source':'小雅目录'}, 'quark', meta)
                        if item:
                            item.update(link)
                            catalog_links.append(item)
                    rows = catalog_links
                elif name == '网盘聚合':
                    main = rows
                elif future in extras:
                    for row in rows:
                        row['supplement'] = name
                    if name == '扩展频道':
                        additional = rows
                    with lock:
                        searches[sid]['supplements'][name] = len(rows)
                add_candidates(sid, rows)
            except Exception:
                with lock:
                    searches[sid]['notices'].append(name + '暂时不可用，其他来源可继续查看')
                    if future in extras:
                        searches[sid]['supplements'][name] = -1
    with lock:
        searches[sid]['stage'] = '检查小雅与网盘片源'
    main_ids = {c['id'] for c in main}
    network = main + [c for c in additional if c['id'] not in main_ids]
    return extra_sources.verification_order(network, catalog_links, p115.is_configured(), baidu.is_configured())


def search_work(sid, query, share_url="", password="", provider=""):
    try:
        meta = searcher.metadata(query)
        with lock:
            searches[sid].update(metadata=meta, stage="查找可用版本")
        if share_url:
            share_provider = detect_share_provider(share_url, provider)
            if share_provider == "baidu":
                surl, code, canonical = parse_baidu_share(share_url, password)
                link = resource(
                    {"url": canonical, "password": code, "note": query, "source": "添加的分享"},
                    "baidu",
                    meta,
                )
                if not link:
                    raise ServiceError("百度网盘分享链接格式不正确")
                add_candidates(sid, [link])
                links = [link]
            elif share_provider == "115":
                scode, code, canonical = parse_115_share(share_url, password)
                link = resource(
                    {"url": canonical, "password": code, "note": query, "source": "添加的分享"},
                    "115",
                    meta,
                )
                if not link:
                    raise ServiceError("115 网盘分享链接格式不正确")
                add_candidates(sid, [link])
                links = [link]
            else:
                share_id, code = parse_share(share_url, password)
                links = [{"share_id": share_id, "password": code, "root_fid": "0",
                    "source": "添加的分享", "label": query, "segments": [], "provider": "quark"}]
        else:
            links = find_versions(sid, meta)
        unique = {}
        for link in links:
            unique.setdefault((link.get("provider", "quark"), link["share_id"]), link)
        links = list(unique.values())[:39]
        # Sliding-window verification: scan in small batches and stop once >= 5 valid shares are found
        # or time budget (28s) is reached, so dead links never starve valid shares further down the list.
        check_deadline = time.monotonic() + 28
        valid_found = 0
        checked_total = 0
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="share-check") as checks:
            for offset in range(0, len(links), 6):
                if valid_found >= 5 or (offset > 0 and time.monotonic() > check_deadline):
                    break
                batch = links[offset:offset + 6]
                for link in batch:
                    share_state(sid, link, 'pending', '等待自动核验')
                futures = {checks.submit(check_share, sid, link, meta): link for link in batch}
                for future in as_completed(futures):
                    future.result()
                    checked_total += 1
                    link = futures[future]
                    with lock:
                        st = next((c.get('check_status') for c in searches[sid]['candidates'] if c.get('id') == link.get('id')), '')
                        if st == 'valid':
                            valid_found += 1
                        searches[sid]['stage'] = f'自动核验分享 {checked_total} / {len(links)}（已找到 {valid_found} 个有效分享）'
        with lock:
            searches[sid].update(status="complete", stage="搜索完成")
    except Exception as exc:
        with lock:
            searches[sid].update(status="failed", stage="搜索没有完成",
                error=str(exc) if isinstance(exc, ServiceError) else "搜索服务暂时不可用")


@app.post("/api/search")
@authenticated
def search():
    body = request.get_json(silent=True) or {}
    query = body.get("query", "")
    share = body.get("share_url", "")
    password = body.get("password", "")
    provider = body.get("provider", "")
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100:
        raise ServiceError("请输入一百字以内的片名")
    if not isinstance(share, str) or len(share) > 1500 or not isinstance(password, str) or not isinstance(provider, str):
        raise ServiceError("分享链接格式不正确")
    if provider not in {"", "quark", "baidu", "115"}:
        raise ServiceError("不支持的网盘来源类型")
    if share:
        share_provider = detect_share_provider(share, provider)
        if share_provider == "baidu":
            parse_baidu_share(share, password)
        elif share_provider == "115":
            parse_115_share(share, password)
        else:
            parse_share(share, password)
    return jsonify(id=create_search(query.strip(), share, password, provider))


def create_search(query, share='', password='', provider=''):
    sid = secrets.token_urlsafe(12)
    with lock:
        if sum(x["status"] == "searching" for x in searches.values()) >= 2:
            raise ServiceError("已有搜索正在进行，请稍等片刻",code='search_busy')
        # Search results are temporary; persistent download records are kept separately.
        expired = [key for key, value in searches.items() if time.time() - value["created"] > 3600]
        for key in expired:
            searches.pop(key, None)
        stale = [key for key, value in candidates.items() if time.time() - value["added_at"] > 7200]
        for key in stale:
            candidates.pop(key, None)
        searches[sid] = {"id": sid, "query": query.strip(), "status": "searching", "stage": "识别片名",
            "created": time.time(), "candidates": [], "notices": [], "unavailable": 0, "error": ""}
    threading.Thread(target=search_work, args=(sid, query.strip(), share, password, provider), daemon=True).start()
    return sid


@app.get("/api/search/<sid>")
@authenticated
def search_result(sid):
    result=search_snapshot(sid)
    if result is None:
        return jsonify(error="搜索结果已过期，请重新搜索"), 404
    return jsonify(result)


def search_snapshot(sid):
    with lock:
        value = searches.get(sid)
        if value is None or time.time()-value['created']>3600:
            return None
        result = {key: value.get(key) for key in ("id", "query", "status", "stage", "metadata", "notices", "unavailable", "error", "quark_login_required", "baidu_login_required", "p115_login_required")}
        result["supplements"] = dict(value.get("supplements", {}))
        result["candidates"] = [public_candidate(c) for c in value["candidates"]]
    return result


@app.post('/api/candidates/<cid>/inspect')
@authenticated
def inspect_candidate(cid):
    with lock:
        candidate = candidates.get(cid)
        if not candidate or candidate.get('kind') != 'share_link':
            raise ServiceError('分享结果已过期，请重新搜索')
        if sum(x['status'] == 'searching' for x in searches.values()) >= 3:
            raise ServiceError('正在检查其他分享，请稍等')
        sid = secrets.token_urlsafe(12)
        searches[sid] = {'id':sid, 'query':candidate['title'], 'metadata':candidate['metadata'],
            'created':time.time(), 'status':'searching', 'stage':'读取分享中的文件',
            'candidates':[], 'notices':[], 'unavailable':0, 'error':''}
        cached = [candidates[cid] for cid in candidate.get('resolved_ids', []) if cid in candidates]
        if (candidate.get('check_status') == 'valid' and cached
                and time.time() - candidate.get('resolved_at', 0) < 600):
            add_candidates(sid, cached)
            searches[sid].update(status='complete', stage='文件检查完成')
            return jsonify(id=sid)
    def inspect():
        results, error = check_share(sid, candidate, candidate['metadata'])
        with lock:
            searches[sid].update(status='failed' if error else 'complete', error=error, stage='文件检查完成')
            if not results and not error:
                searches[sid]['notices'] = ['分享中未找到匹配的视频，请选择其他已核验片源或添加磁力链接']
    threading.Thread(target=inspect, daemon=True).start()
    return jsonify(id=sid)


def browser_response(meta, link=None, provider=None):
    body = request.get_json(silent=True) or {}
    default_parent = '/' if (provider == 'baidu' or (link and link.get('provider') == 'baidu')) else '0'
    result = searcher.browse_files(meta, body.get('parent', default_parent), body.get('page', 1), link, provider=provider)
    with lock:
        for item in result['files']:
            candidates[item['id']] = {**item, 'added_at':time.time()}
        result['files'] = [public_candidate(item) for item in result['files']]
    return jsonify(result)


@app.post('/api/candidates/<cid>/files')
@authenticated
def share_files(cid):
    with lock:
        candidate = candidates.get(cid)
        if (not candidate or candidate.get('kind') != 'share_link'
                or time.time() - candidate.get('added_at', 0) > 7200):
            raise ServiceError('分享结果已过期，请重新搜索或添加分享链接')
    return browser_response(candidate['metadata'], candidate)


@app.post('/api/quark/files')
@authenticated
def personal_files():
    return browser_response({'title':'我的夸克', 'query':'我的夸克', 'aliases':[], 'year':'', 'poster':''}, provider='quark')


@app.post('/api/baidu/files')
@authenticated
def personal_baidu_files():
    return browser_response({'title':'我的百度网盘', 'query':'我的百度网盘', 'aliases':[], 'year':'', 'poster':''}, provider='baidu')


@app.post('/api/p115/files')
@authenticated
def personal_p115_files():
    return browser_response({'title':'我的 115', 'query':'我的 115', 'aliases':[], 'year':'', 'poster':''}, provider='115')


@app.post('/api/magnets/preview')
@authenticated
def preview_magnet():
    body = request.get_json(silent=True) or {}
    raw = body.get('magnet', '')
    title = body.get('title', '')
    boost = body.get('boost_trackers', True) is not False
    if not isinstance(title, str) or len(title) > 100:
        raise ServiceError('片名不能超过一百字')
    if isinstance(raw, str) and len(re.findall(r'magnet:\?', raw)) > 1:
        batch = parse_batch_magnets(raw)
        created = []
        for idx, info in enumerate(batch, 1):
            t = info['name'][:100] or (f"{title.strip()} #{idx}" if title.strip() else ('磁力任务 ' + info['hash'][:8]))
            meta = {'title': t, 'query': t, 'year': '', 'poster': '', 'aliases': [t]}
            mag = info['magnet'] if boost else magnet_info(info['magnet'])['magnet']
            cand = resource({'url': mag, 'note': t, 'source': '批量导入'}, 'magnet', meta)
            if cand:
                cand['tags'] = parse_release_tags(cand['filename'])
                with lock:
                    candidates[cand['id']] = {**cand, 'added_at': time.time()}
                created.append(public_candidate(cand))
        if not created:
            raise ServiceError('未找到有效的磁力链接')
        return jsonify(candidate=created[0], candidates=created)
    info = magnet_info(raw)
    final_mag = boost_magnet(info['magnet']) if boost else info['magnet']
    title = title.strip() or info['name'][:100] or ('磁力任务 ' + info['hash'][:8])
    meta = {'title':title, 'query':title, 'year':'', 'poster':'', 'aliases':[title]}
    candidate = resource({'url':final_mag, 'note':title, 'source':'手动添加'}, 'magnet', meta)
    candidate['tags'] = parse_release_tags(candidate['filename'])
    with lock:
        candidates[candidate['id']] = {**candidate, 'added_at':time.time()}
    return jsonify(candidate=public_candidate(candidate), candidates=[public_candidate(candidate)])


@app.post('/api/torrents/upload')
@authenticated
def upload_torrent():
    uploaded = request.files.get('file')
    if uploaded is None:
        raise ServiceError('请选择要上传的 .torrent 种子文件')
    data = uploaded.read(2 * 1024 * 1024 + 1)
    parsed = parse_torrent_bytes(data)
    title = (request.form.get('title') or '').strip()
    if len(title) > 100:
        raise ServiceError('片名不能超过一百字')
    label = title or parsed['name'][:100]
    meta = {'title': label, 'query': label, 'year': '', 'poster': '', 'aliases': [label]}
    candidate = resource({'url': parsed['magnet'], 'note': parsed['name'], 'source': '上传种子'}, 'magnet', meta)
    if not candidate:
        raise ServiceError('种子文件未能转换为有效任务')
    candidate.update(
        size=parsed['size'],
        file_count=parsed['file_count'],
        tags=parsed['tags'],
        preloaded_files=True,
    )
    probe_result = {
        'status': 'ready',
        'size': parsed['size'],
        'file_count': parsed['file_count'],
        'files': parsed['files'],
        'truncated': parsed['truncated'],
    }
    with lock:
        candidates[candidate['id']] = {**candidate, 'added_at': time.time()}
        magnet_probes[parsed['hash']] = {'started': time.time(), 'last_poll': time.time(), 'busy': False, 'result': probe_result}
    return jsonify(candidate=public_candidate(candidate), metadata=probe_result)


@app.get('/api/indexers')
@authenticated
def list_indexers():
    return jsonify(indexers=indexers.public_list())


@app.post('/api/indexers')
@authenticated
def add_indexer():
    body = request.get_json(silent=True) or {}
    items = indexers.add(body.get('name', ''), body.get('url', ''), body.get('apikey', ''), kind=body.get('kind', 'torznab'))
    return jsonify(indexers=items)


@app.post('/api/indexers/test')
@authenticated
def test_indexer():
    body = request.get_json(silent=True) or {}
    return jsonify(indexers.test_indexer(body.get('url', ''), body.get('apikey', ''), kind=body.get('kind', 'torznab')))


@app.post('/api/indexers/<iid>/delete')
@authenticated
def delete_indexer(iid):
    return jsonify(indexers=indexers.remove(iid))


def _nas_folder_label(job, candidate):
    custom = str(job.get("destination_folder") or "").strip()
    if custom:
        return safe_folder(custom)
    label = safe_folder(candidate["title"])
    if candidate.get("year") and candidate["year"] not in label:
        label += "（" + candidate["year"] + "）"
    return label


def _enqueue_candidate_locked(cid, watch_id=None, folder_name="", allow_magnet=True, media_type="", batch=None):
    candidate = candidates.get(cid)
    if not candidate or time.time() - candidate["added_at"] > 7200:
        raise ServiceError("这个版本的搜索结果已过期，请重新搜索")
    existing = existing_job(candidate)
    if existing:
        if watch_id:
            studio_store.link(watch_id, existing['id'])
        return existing, True
    if candidate.get('kind') in {'share_link', 'external'}:
        raise ServiceError('请先查看分享文件并选择具体版本')
    if candidate.get('kind') == 'magnet':
        if not allow_magnet:
            raise ServiceError('批量下载仅支持网盘视频文件')
        if not CONFIG.get('qbittorrent_url'):
            raise ServiceError('磁力下载器尚未连接')
    else:
        validate_filename(candidate["filename"])
    if (candidate.get("size") or 0) > CONFIG.get("max_file_bytes", 150 * 1024 ** 3):
        raise ServiceError("单个文件超过当前下载上限，请选择其他版本")
    if candidate.get('kind') == 'magnet':
        engine = 'qbittorrent'
    elif candidate.get('provider') == 'baidu':
        engine = 'baidu_openlist' if baidu.refresh_token() else 'baidu'
    elif candidate.get('provider') == '115':
        engine = '115'
    else:
        engine = 'quark'
    dest_folder = safe_folder(folder_name) if isinstance(folder_name, str) and folder_name.strip() else ""
    mtype = detect_media_type(candidate, folder_name=dest_folder, explicit=media_type, is_batch=bool(batch))
    job = {"id": secrets.token_urlsafe(12), "title": candidate["title"], "year": candidate["year"],
        "filename": candidate["filename"], "size": candidate["size"], "quality": candidate["quality"],
        "poster": candidate.get("poster", ""), "source": candidate["source"],
        "source_fid": candidate.get("fid"), "candidate": dict(candidate), "status": "queued",
        "torrent_hash": candidate.get('hash'), 'engine': engine,
        "media_type": mtype, "destination_folder": dest_folder,
        "baidu_remote_path": candidate.get("remote_path", "") if candidate.get("provider") == "baidu" else "",
        "progress": 0, "speed": 0, "eta": None, "error": "", "created_at": time.time()}
    if batch:
        job.update(batch)
    jobs.insert(0, job)
    return job, False


@app.post("/api/download")
@authenticated
def download():
    body = request.get_json(silent=True) or {}
    cid = body.get("candidate_id", "")
    watch_id = body.get('watch_id')
    folder_name = body.get('folder_name', '')
    media_type = body.get('media_type', '')
    if media_type not in {'', 'movie', 'tv'}:
        raise ServiceError('影片分类无效')
    watch_item = None
    if watch_id is not None:
        if not isinstance(watch_id, str):
            raise ServiceError('片单项目标识无效')
        watch_item = studio_store.get(watch_id)
    if not media_type and watch_item:
        media_type = watch_item.get('media_type', '')
    with lock:
        job, reused = _enqueue_candidate_locked(cid, watch_id=watch_id, folder_name=folder_name, allow_magnet=True, media_type=media_type)
        if not reused:
            persist()
            if watch_id:
                studio_store.link(watch_id, job['id'])
    return jsonify(job=public_job(job), reused=reused)


@app.post("/api/download/batch")
@authenticated
def download_batch():
    body = request.get_json(silent=True) or {}
    cids = body.get("candidate_ids")
    watch_id = body.get("watch_id")
    folder_name = body.get("folder_name", "")
    media_type = body.get("media_type", "")
    if media_type not in {'', 'movie', 'tv'}:
        raise ServiceError("影片分类无效")
    if not isinstance(cids, list) or not 1 <= len(cids) <= 150 or not all(isinstance(x, str) and x for x in cids):
        raise ServiceError("请选择 1 到 150 个视频文件进行批量下载")
    watch_item = None
    if watch_id is not None:
        if not isinstance(watch_id, str):
            raise ServiceError("片单项目标识无效")
        watch_item = studio_store.get(watch_id)
    dedup_cids = list(dict.fromkeys(cids))
    batch_id = secrets.token_urlsafe(9) if len(dedup_cids) >= 2 else ""
    dest_folder = safe_folder(folder_name) if isinstance(folder_name, str) and folder_name.strip() else ""
    if not media_type:
        media_type = (watch_item.get("media_type") if watch_item else "") or ("tv" if len(dedup_cids) >= 2 else "")
    created, reused_count = [], 0
    with lock:
        first_cand = candidates.get(dedup_cids[0]) or {}
        batch_title = dest_folder or first_cand.get("title") or "批量剧集"
        total = len(dedup_cids)
        for idx, cid in enumerate(dedup_cids, 1):
            batch_meta = {"batch_id": batch_id, "batch_title": batch_title, "batch_index": idx, "batch_total": total} if batch_id else None
            job, reused = _enqueue_candidate_locked(cid, watch_id=watch_id, folder_name=dest_folder, allow_magnet=False, media_type=media_type, batch=batch_meta)
            if reused:
                reused_count += 1
            else:
                created.append(job)
        if created:
            persist()
            if watch_id:
                studio_store.link(watch_id, created[0]['id'])
    return jsonify(jobs=[public_job(j) for j in created], batch_id=batch_id, created=len(created), reused=reused_count)


@app.post('/api/batches/<bid>/cancel')
@authenticated
def cancel_batch(bid):
    tids = []
    changed = 0
    with lock:
        matched = [j for j in jobs if j.get('batch_id') == bid]
        if not matched:
            return jsonify(error='批量任务不存在'), 404
        for job in matched:
            if job['status'] == 'queued':
                job['status'] = 'cancelled'
                changed += 1
            elif job.get('engine') == 'baidu' and job['status'] in {'download_wait', 'downloading', 'export_wait'}:
                baidu_flow.request_cancel(job['id'])
                job.update(status='cancelled', speed=0, cache_retained=True)
                changed += 1
            elif job.get('task_id') and job['status'] == 'downloading':
                tids.append((job, job['task_id']))
        if changed:
            persist()
    for job, tid in tids:
        try:
            openlist.request('/api/task/copy/cancel?tid=' + tid, {})
        except ServiceError:
            pass
        with lock:
            if job['status'] == 'downloading':
                job['status'] = 'cancelled'
                changed += 1
            persist()
    return jsonify(ok=True, cancelled=changed)


@app.post('/api/batches/<bid>/retry')
@authenticated
def retry_batch(bid):
    retried = 0
    with lock:
        matched = [j for j in jobs if j.get('batch_id') == bid]
        if not matched:
            return jsonify(error='批量任务不存在'), 404
        for job in matched:
            if job['status'] in {'failed', 'cancelled'}:
                next_status = 'download_wait' if (job.get('engine') == 'baidu' and job.get('baidu_remote_path')) else 'queued'
                job.update(status=next_status, error='', speed=0, eta=None,
                    progress=0 if next_status == 'queued' else job.get('progress', 0),
                    task_id=None, queue_note='', timeout_stage=None, auto_retries=0, force_refresh_mount=True, retry_after=0)
                retried += 1
        if retried:
            persist()
    return jsonify(ok=True, retried=retried)


@app.post('/api/batches/<bid>/delete')
@authenticated
def delete_batch(bid):
    with lock:
        matched = [j for j in jobs if j.get('batch_id') == bid]
        if not matched:
            return jsonify(error='批量任务不存在'), 404
        if any(j['status'] not in {'failed', 'cancelled', 'complete'} for j in matched):
            raise ServiceError('请先停止整季任务，再移除记录')
        for job in matched:
            if job.get('engine') == 'baidu' and job['status'] != 'complete':
                try:
                    baidu_flow.discard(job)
                except Exception:
                    pass
            jobs.remove(job)
        persist()
    return jsonify(ok=True, removed=len(matched), nas_untouched=True)


@app.post("/api/p115/offline")
@authenticated
def p115_offline():
    body = request.get_json(silent=True) or {}
    cid = body.get("candidate_id", "")
    magnet = body.get("magnet", "")
    if cid:
        with lock:
            candidate = candidates.get(cid)
            if not candidate or candidate.get("kind") != "magnet" or time.time() - candidate.get("added_at", 0) > 7200:
                raise ServiceError("磁力结果已过期，请重新搜索或添加链接")
            magnet = candidate["magnet"]
    if not isinstance(magnet, str) or not magnet.strip():
        raise ServiceError("请提供有效的磁力链接")
    result = p115.add_offline_magnet(magnet)
    return jsonify(result)


@app.post('/api/magnets/<cid>/metadata')
@authenticated
def magnet_metadata(cid):
    now = time.time()
    with lock:
        candidate = candidates.get(cid)
        if not candidate or candidate.get('kind') != 'magnet' or now - candidate.get('added_at', 0) > 7200:
            raise ServiceError('磁力结果已过期，请重新搜索或添加链接')
        key = magnet_info(candidate['magnet'])['hash']
        probe = magnet_probes.get(key)
        if probe and probe.get('result'):
            return jsonify(probe['result'])
        if probe and now - probe['started'] >= 600:
            return jsonify(status='timeout', message='暂未取得文件清单；没有开始下载影片。可关闭预检或稍后重新搜索。')
        if probe is None:
            running = sum(not p.get('result') and (p.get('busy') or now-p['started']<600) for p in magnet_probes.values())
            if running >= 2:
                raise ServiceError('已有两项文件预检在进行，请稍后再试')
            for old in [k for k,p in magnet_probes.items() if not p.get('busy') and now-p['started']>7200]:
                magnet_probes.pop(old, None)
            probe = magnet_probes[key] = {'started':now, 'last_poll':0, 'busy':False}
        if probe['busy'] or now - probe['last_poll'] < 3:
            return jsonify(status='pending')
        probe.update(busy=True, last_poll=now)
    try:
        result = qbit.metadata(candidate['magnet'])
        with lock:
            if result['status'] == 'ready':
                probe['result'] = result
        return jsonify(result)
    finally:
        with lock:
            probe['busy'] = False


@app.get("/api/jobs")
@authenticated
def list_jobs():
    with lock:
        return jsonify(jobs=[public_job(j) for j in jobs])


@app.post("/api/jobs/<jid>/cancel")
@authenticated
def cancel_job(jid):
    with lock:
        job = next((x for x in jobs if x["id"] == jid), None)
        if not job:
            return jsonify(error="任务不存在"), 404
        if job["status"] == "queued":
            job["status"] = "cancelled"
            persist()
            return jsonify(ok=True)
        if job.get('engine') == 'qbittorrent':
            if job['status'] not in {'metadata','download_wait','downloading','export_wait'}:
                raise ServiceError('正在转存或核对文件，请稍后再操作')
            if not torrents.operation_lock.acquire(blocking=False):
                raise ServiceError('任务正在更新状态，请稍等片刻再停止')
            try:
                qbit.stop(job)
                job.update(status='cancelled', speed=0, cache_retained=True)
                persist()
            finally:
                torrents.operation_lock.release()
            return jsonify(ok=True)
        if job.get('engine') == 'baidu':
            if job['status'] not in {'download_wait', 'downloading', 'export_wait'}:
                raise ServiceError('正在转存或核对文件，请稍后再操作')
            baidu_flow.request_cancel(job['id'])
            job.update(status='cancelled', speed=0, cache_retained=True)
            persist()
            return jsonify(ok=True)
        if not job.get("task_id") or job["status"] != "downloading":
            raise ServiceError("当前阶段暂不能停止，请稍等片刻")
        tid = job["task_id"]
    openlist.request("/api/task/copy/cancel?tid=" + tid, {})
    with lock:
        if job["status"] == "downloading":
            job["status"] = "cancelled"
        persist()
    return jsonify(ok=True)


@app.post('/api/jobs/<jid>/retry')
@authenticated
def retry_job(jid):
    with lock:
        job = next((x for x in jobs if x['id'] == jid), None)
        if not job or job['status'] not in {'failed','cancelled'}:
            raise ServiceError('只有未完成的任务可在此重试')
        next_status = 'download_wait' if (job.get('engine') == 'baidu' and job.get('baidu_remote_path')) else 'queued'
        job.update(status=next_status, error='', speed=0, eta=None, progress=0 if next_status == 'queued' else job.get('progress', 0),
            task_id=None, queue_note='', timeout_stage=None, auto_retries=0, force_refresh_mount=True, retry_after=0)
        persist()
    return jsonify(job=public_job(job))


@app.get('/api/jobs/<jid>/diagnostics')
@authenticated
def job_diagnostics(jid):
    with lock:
        job = next((dict(j) for j in jobs if j['id'] == jid), None)
    if not job or job.get('engine') != 'qbittorrent':
        raise ServiceError('没有找到磁力任务')
    result = qbit.diagnostics(job)
    result.update(queue_details(job, jobs), job_status=job['status'], last_data_at=job.get('last_data_at'),
        downloaded_bytes=job.get('downloaded_bytes'), metadata_at=job.get('metadata_at'))
    return jsonify(result)


@app.post('/api/jobs/<jid>/delete')
@authenticated
def delete_job(jid):
    body = request.get_json(silent=True) or {}
    if not torrents.operation_lock.acquire(blocking=False):
        raise ServiceError('任务正在更新，请稍等片刻再删除')
    job = None
    original_status = None
    original_index = None
    try:
        with lock:
            job = next((j for j in jobs if j['id'] == jid), None)
            if not job:
                return jsonify(error='任务不存在'), 404
            if job['status'] not in {'failed','cancelled','complete'}:
                raise ServiceError('请先停止下载，再删除任务')
            if job['status'] == 'complete' and job.get('cache_retained'):
                raise ServiceError('已完成任务的缓存仍待清理，请稍后再删除记录')
            cleanup = job.get('engine') in {'qbittorrent', 'baidu'} and job['status'] != 'complete'
            if cleanup and body.get('remove_cache') is not True:
                raise ServiceError('删除未完成任务时，请明确确认清理亚瑟缓存')
            original_status = job['status']
            original_index = jobs.index(job)
            job['status'] = 'removing'
            persist()
        if cleanup:
            if job.get('engine') == 'baidu':
                baidu_flow.discard(job)
            else:
                torrents.discard(job)
        with lock:
            jobs.remove(job)
            persist()
        return jsonify(ok=True, cache_removed=cleanup, nas_untouched=True)
    except Exception:
        if job is not None and original_status:
            with lock:
                job['status'] = original_status
                if job not in jobs:
                    jobs.insert(original_index, job)
                persist()
        raise
    finally:
        torrents.operation_lock.release()


def start_job(job):
    try:
        candidate = job["candidate"]
        if candidate['kind'] == 'magnet':
            with torrents.operation_lock:
                torrents.prepare(job)
            return
        if candidate.get("provider") == "baidu":
            with lock:
                job["status"] = "saving" if candidate["kind"] == "share" else "preparing"
                persist()
            if candidate["kind"] == "share":
                fid, parent, filename, remote_path = baidu.save_selected(candidate)
            else:
                fid = candidate["fid"]
                parent = candidate.get("parent_fid", "/")
                filename = candidate["filename"]
                remote_path = candidate.get("remote_path") or (parent.rstrip("/") + "/" + filename)
            if job.get("engine") == "baidu_openlist":
                token = baidu.refresh_token()
                if not token:
                    raise ServiceError("百度网盘 OpenList 刷新令牌未配置")
                source = openlist.ensure_baidu(parent, token)
                found = next((x for x in openlist.files(source) if x["name"] == filename), None)
                if not found or found["is_dir"] or found["size"] != candidate["size"]:
                    raise ServiceError("片源文件已变更，请重新搜索")
                label = _nas_folder_label(job, candidate)
                destination = openlist.ensure_folder(nas_root_for(CONFIG, job.get("media_type", "movie")), label)
                existing = next((x for x in openlist.files(destination) if x["name"] == filename), None)
                if existing:
                    if not existing["is_dir"] and existing["size"] == candidate["size"]:
                        with lock:
                            job.update(status="complete", progress=100, destination=destination,
                                finished_at=time.time(), filename=filename, source_fid=fid, baidu_remote_path=remote_path)
                            persist()
                        return
                    raise ServiceError("NAS 中已有同名文件，已保留，请先检查该文件")
                tid = openlist.copy(source, destination, filename)
                with lock:
                    job.update(task_id=tid, status="downloading", destination=destination,
                        filename=filename, started_at=time.time(), source_fid=fid, baidu_remote_path=remote_path)
                    persist()
            else:
                with lock:
                    job.update(status="download_wait", filename=filename, source_fid=fid,
                        baidu_remote_path=remote_path, cache_retained=True)
                    persist()
            return
        if candidate.get("provider") == "115":
            with lock:
                job["status"] = "saving" if candidate["kind"] == "share" else "preparing"
                persist()
            if candidate["kind"] == "share":
                fid, parent, filename = p115.save_selected(candidate)
            else:
                fid, parent, filename = candidate["fid"], str(candidate.get("parent_fid", "0") or "0"), candidate["filename"]
            global p115_synced_mtime
            cookie_mtime = 0.0
            try:
                cookie_mtime = p115.cookie_path.stat().st_mtime
            except OSError:
                pass
            force_sync = bool(job.get("force_refresh_mount")) or (p115_synced_mtime > 0 and cookie_mtime > p115_synced_mtime)
            source = openlist.ensure_115(parent, p115.cookie(), force_cookie=force_sync)
            if force_sync or p115_synced_mtime == 0:
                p115_synced_mtime = cookie_mtime
            try:
                found = openlist.find_file(source, filename, candidate["size"], attempts=4, delay=1.5)
            except ServiceError:
                source = openlist.ensure_115(parent, p115.cookie(), force_cookie=True)
                p115_synced_mtime = cookie_mtime
                found = openlist.find_file(source, filename, candidate["size"], attempts=3, delay=1.5)
            if not found or found["is_dir"] or found["size"] != candidate["size"]:
                raise ServiceError("片源文件已变更或暂未同步，请点击重试或重新搜索")
            try:
                openlist.verify_readable(source, filename)
            except ServiceError:
                source = openlist.ensure_115(parent, p115.cookie(), force_cookie=True)
                p115_synced_mtime = cookie_mtime
                openlist.verify_readable(source, filename)
            nas_root = nas_root_for(CONFIG, job.get("media_type", "movie"))
            openlist.ensure_nas_ready(nas_root)
            label = _nas_folder_label(job, candidate)
            destination = openlist.ensure_folder(nas_root, label)
            existing = next((x for x in openlist.files(destination) if x["name"] == filename), None)
            if existing:
                if not existing["is_dir"] and existing["size"] == candidate["size"]:
                    with lock:
                        job.update(status="complete", progress=100, destination=destination,
                            finished_at=time.time(), filename=filename, source_fid=fid, force_refresh_mount=False)
                        persist()
                    return
                raise ServiceError("NAS 中已有同名文件，已保留，请先检查该文件")
            tid = openlist.copy(source, destination, filename)
            with lock:
                job.update(task_id=tid, status="downloading", destination=destination,
                    filename=filename, started_at=time.time(), source_fid=fid, force_refresh_mount=False)
                persist()
            return
        with lock:
            job["status"] = "saving" if candidate["kind"] == "share" else "preparing"
            persist()
        if candidate["kind"] == "share":
            fid, parent, filename = quark.save_selected(candidate)
        else:
            fid, parent, filename = candidate["fid"], candidate["parent_fid"], candidate["filename"]
        global quark_synced_mtime
        cookie_mtime = 0.0
        try:
            cookie_mtime = quark.cookie_path.stat().st_mtime
        except OSError:
            pass
        force_sync = bool(job.get("force_refresh_mount")) or (quark_synced_mtime > 0 and cookie_mtime > quark_synced_mtime)
        source = openlist.ensure_quark(parent, quark.cookie(), force_cookie=force_sync)
        if force_sync or quark_synced_mtime == 0:
            quark_synced_mtime = cookie_mtime
        try:
            found = openlist.find_file(source, filename, candidate["size"], attempts=4, delay=1.5)
        except ServiceError:
            source = openlist.ensure_quark(parent, quark.cookie(), force_cookie=True)
            quark_synced_mtime = cookie_mtime
            found = openlist.find_file(source, filename, candidate["size"], attempts=3, delay=1.5)
        if not found or found["is_dir"] or found["size"] != candidate["size"]:
            raise ServiceError("片源文件已变更或暂未同步，请点击重试或重新搜索")
        try:
            openlist.verify_readable(source, filename)
        except ServiceError:
            source = openlist.ensure_quark(parent, quark.cookie(), force_cookie=True)
            quark_synced_mtime = cookie_mtime
            openlist.verify_readable(source, filename)
        nas_root = nas_root_for(CONFIG, job.get("media_type", "movie"))
        openlist.ensure_nas_ready(nas_root)
        label = _nas_folder_label(job, candidate)
        destination = openlist.ensure_folder(nas_root, label)
        existing = next((x for x in openlist.files(destination) if x["name"] == filename), None)
        if existing:
            if not existing["is_dir"] and existing["size"] == candidate["size"]:
                with lock:
                    job.update(status="complete", progress=100, destination=destination,
                        finished_at=time.time(), filename=filename, force_refresh_mount=False)
                    persist()
                return
            raise ServiceError("NAS 中已有同名文件，已保留，请先检查该文件")
        tid = openlist.copy(source, destination, filename)
        with lock:
            job.update(task_id=tid, status="downloading", destination=destination,
                filename=filename, started_at=time.time(), source_fid=fid, force_refresh_mount=False)
            persist()
    except Exception as exc:
        with lock:
            job.update(status="failed", error=str(exc) if isinstance(exc, ServiceError) else "下载准备没有完成，请稍后重试")
            persist()
        log.warning("download preparation failed: %s", type(exc).__name__)
    finally:
        launch_lock.release()


def watch_jobs():
    previous = {}
    last_nas_keepalive = 0
    while True:
        with lock:
            active = [x for x in jobs if x.get("task_id") and x["status"] == "downloading" and x.get('engine') not in {'qbittorrent', 'baidu'}]
            bt_active = [x for x in jobs if x.get('engine') == 'qbittorrent' and x['status'] in BT_ACTIVE]
            bt_cleanup = [x for x in jobs if x.get('engine') == 'qbittorrent' and x.get('nas_verified') and x.get('cache_retained') and x['status'] == 'complete']
            baidu_active = [x for x in jobs if x.get('engine') == 'baidu' and x['status'] in BAIDU_ACTIVE]
            baidu_cleanup = [x for x in jobs if x.get('engine') == 'baidu' and x.get('nas_verified') and x.get('cache_retained') and x['status'] == 'complete']
        for job in bt_cleanup:
            with torrents.operation_lock:
                torrents.cleanup(job)
        for job in baidu_cleanup:
            with baidu_flow.operation_lock:
                baidu_flow.cleanup(job)
        if (active or any(x['status'] == 'exporting' for x in bt_active) or any(x['status'] == 'exporting' for x in baidu_active)) and time.monotonic() - last_nas_keepalive > 45:
            try:
                # OpenList 4.2.7's SMB checkConn unmounts after five minutes
                # without a metadata operation, even during a long Put stream.
                # A refreshed directory read keeps that live share valid.
                openlist.files(CONFIG["nas_destination"])
                last_nas_keepalive = time.monotonic()
            except ServiceError:
                log.info("NAS keepalive deferred")
        for job in active:
            try:
                task = openlist.task(job["task_id"])
                now = time.time()
                progress = min(100.0, max(0.0, task.get("progress", 0)))
                old_time, old_percent = previous.get(job["id"], (now, progress))
                speed = max(0, progress - old_percent) * job["size"] / 100 / max(1, now - old_time)
                previous[job["id"]] = (now, progress)
                outcome = {}
                if task["state"] == 2 and not task.get("error"):
                    target = next((x for x in openlist.files(job["destination"]) if x["name"] == job["filename"]), None)
                    if not target or target["is_dir"] or target["size"] != job["size"]:
                        outcome = dict(status="failed", error="任务已结束，但文件大小尚未核对成功，请检查 NAS")
                    else:
                        final_name = job["filename"]
                        st_cfg = studio_store.settings()
                        if st_cfg.get("auto_rename"):
                            try:
                                std_name, _ = standardize_media_filename(
                                    job.get("title", ""), job.get("year", ""), final_name,
                                    media_type=job.get("media_type", "movie"),
                                    restore_disguised=bool(st_cfg.get("restore_disguised", True)),
                                )
                                if std_name and std_name != final_name:
                                    openlist.request("/api/fs/rename", {
                                        "path": job["destination"].rstrip("/") + "/" + final_name,
                                        "name": std_name,
                                    })
                                    final_name = std_name
                            except Exception:
                                pass
                        if st_cfg.get("auto_write_nfo", True):
                            try:
                                write_nfo_and_poster(
                                    openlist, job["destination"],
                                    job.get("batch_title") or job.get("title", ""),
                                    year=job.get("year", ""),
                                    media_type=job.get("media_type", "movie"),
                                    poster_url=job.get("poster", ""),
                                )
                            except Exception:
                                pass
                        if (st_cfg.get("auto_clean_cloud", False)
                                and (job.get("candidate") or {}).get("kind") == "share"
                                and job.get("source_fid")):
                            try:
                                eng = job.get("engine")
                                if eng == "quark":
                                    quark.delete_file(job["source_fid"])
                                elif eng == "115":
                                    p115.delete_file(job["source_fid"])
                            except Exception:
                                log.info("cloud relay cleanup deferred for job %s", job.get("id"))
                        outcome = dict(status="complete", filename=final_name, progress=100, speed=0, eta=0, finished_at=now)
                elif task.get("error") or task["state"] not in {0, 1}:
                    done = openlist.done()
                    if any(x["id"] == job["task_id"] for x in done):
                        raw_err = str(task.get("error") or "")
                        transient = any(k in raw_err.lower() for k in ("context canceled", "eof", "broken pipe", "connection reset", "timeout", "no route to host"))
                        if transient and progress < 5.0 and job.get("auto_retries", 0) < 2:
                            outcome = dict(status="queued", task_id=None, speed=0, eta=None, progress=0,
                                auto_retries=job.get("auto_retries", 0) + 1, force_refresh_mount=True,
                                retry_after=time.time() + 15, error="")
                        else:
                            if "context canceled" in raw_err.lower():
                                error = "网盘直传中断（context canceled）：可能是 NAS 休眠断连或夸克临时限流，可点击重试，或改选 115 / 磁力版本"
                            else:
                                error = re.sub(r"https?://\S+", "[下载地址]", raw_err or "任务被停止或失败，请检查 OpenList")
                            outcome = dict(status="failed", error=error[:240])
                with lock:
                    if job["status"] != "downloading":
                        continue
                    prev_st = job["status"]
                    job.update(progress=progress, speed=speed,
                        eta=(100 - progress) * job["size"] / 100 / speed if speed else None)
                    job.update(outcome)
                    persist()
                    new_st = job["status"]
                if new_st != prev_st:
                    if new_st == "complete":
                        _notify_job_done(job)
                    elif new_st == "failed":
                        notifier.notify("fail", "映仓 · 下载失败", f"《{job.get('title','')}》{job.get('error') or '下载失败'}", dedup_key="fail:" + str(job.get("batch_id") or job.get("id")))
            except Exception as exc:
                log.info("task update deferred: %s", type(exc).__name__)
        for job in bt_active:
            with torrents.operation_lock:
                if job['status'] not in BT_ACTIVE:
                    continue
                try:
                    with lock:
                        allow_download = next_download(jobs) is job
                        allow_export = next_export(jobs) is job
                    torrents.poll(job, allow_download=allow_download, allow_export=allow_export)
                except ServiceError as exc:
                    # Short network outages are retried without abandoning a
                    # live transfer. Concrete failures retain the owned cache.
                    if str(exc).startswith(('暂时无法连接', '连接片源服务超时')):
                        continue
                    try:
                        qbit.stop(job)
                        for tid in job.get('export_tasks', []):
                            if openlist.task(tid).get('state') in {0,1}:
                                openlist.request('/api/task/copy/cancel?tid=' + tid, {})
                    except ServiceError:
                        pass
                    update_job(job, status='failed', error=str(exc), speed=0, cache_retained=True)
                except Exception as exc:
                    log.info('torrent update deferred: %s', type(exc).__name__)
        for job in baidu_active:
            try:
                if job['status'] == 'download_wait':
                    with lock:
                        allow_download = next_download(jobs) is job
                    if allow_download and not baidu_flow.is_running(job['id']):
                        baidu_flow.start_download(job)
                elif job['status'] == 'export_wait':
                    with lock:
                        allow_export = next_export(jobs) is job
                    if allow_export:
                        baidu_flow.start_export(job)
                elif job['status'] == 'exporting':
                    baidu_flow.poll_export(job)
            except ServiceError as exc:
                if str(exc).startswith(('暂时无法连接', '连接片源服务超时')):
                    continue
                update_job(job, status='failed', error=str(exc), speed=0, cache_retained=True)
            except Exception as exc:
                log.info('baidu update deferred: %s', type(exc).__name__)
        with lock:
            queued = next_start(jobs)
            if queued and launch_lock.acquire(blocking=False):
                queued["status"] = "preparing"
                persist()
                threading.Thread(target=start_job, args=(queued,), daemon=True).start()
        time.sleep(5)


@app.post("/api/quark/connect")
@authenticated
def quark_connect():
    http = HTTP()
    result = http.json("GET", "https://uop.quark.cn/cas/ajax/getTokenForQrcodeLogin",
        params={"client_id": 532, "v": "1.2", "request_id": str(uuid.uuid4())})
    token = result.get("data", {}).get("members", {}).get("token")
    if not token:
        raise ServiceError("二维码暂时未能生成，请稍后重试")
    qid = secrets.token_urlsafe(16)
    with lock:
        for old in [key for key, value in qr_logins.items() if time.time() - value["created"] > 240]:
            qr_logins.pop(old, None)
        qr_logins[qid] = {"token": token, "created": time.time(), "status": "waiting"}
    return jsonify(id=qid)


@app.get("/api/quark/connect/<qid>/image")
@authenticated
def quark_qr(qid):
    with lock:
        value = qr_logins.get(qid)
        if not value or time.time() - value["created"] > 240:
            return jsonify(error="二维码已过期"), 404
    url = "https://su.quark.cn/4_eMHBJ?token=" + quote(value["token"]) + "&client_id=532&ssb=weblogin&uc_param_str="
    image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
    data = io.BytesIO()
    image.save(data)
    data.seek(0)
    return send_file(data, mimetype="image/svg+xml")


@app.get("/api/quark/connect/<qid>/status")
@authenticated
def quark_qr_status(qid):
    with lock:
        value = qr_logins.get(qid)
    if not value or time.time() - value["created"] > 240:
        return jsonify(status="expired")
    if value["status"] == "connected":
        return jsonify(status="connected")
    http = HTTP()
    result = http.json("GET", "https://uop.quark.cn/cas/ajax/getServiceTicketByQrcodeToken",
        params={"client_id": 532, "v": "1.2", "token": value["token"], "request_id": str(uuid.uuid4())})
    if result.get("status") == 50004002:
        return jsonify(status="expired")
    if result.get("status") != 2000000:
        return jsonify(status="waiting")
    ticket = result.get("data", {}).get("members", {}).get("service_ticket")
    if not ticket:
        return jsonify(status="waiting")
    browser = http.session()
    browser.get("https://pan.quark.cn/account/info", params={"st": ticket, "lw": "scan"}, timeout=15)
    browser.get(QUARK_CONFIG_URL, params={"pr": "ucpro", "fr": "pc", "uc_param_str": ""},
        headers={"User-Agent": QUARK_USER_AGENT, "Referer": "https://pan.quark.cn/"}, timeout=15)
    cookie = "; ".join(c.name + "=" + c.value for c in browser.cookies if "quark.cn" in c.domain)
    if "__puus=" not in cookie:
        raise ServiceError("授权还未完成，请重新扫码")
    verified = http.json("GET", QUARK_CONFIG_URL, params={"pr": "ucpro", "fr": "pc", "uc_param_str": ""},
        headers={"Cookie": cookie, "User-Agent": QUARK_USER_AGENT, "Referer": "https://pan.quark.cn/"})
    if verified.get("code", 0) != 0 or verified.get("status", 200) not in {0, 200}:
        raise ServiceError("新的登录尚未验证成功，请重新扫码")
    with quark.lock:
        quark.cookie_path.write_text(cookie, encoding="utf-8")
        os.chmod(quark.cookie_path, 0o600)
        quark.share_cache.clear()
    with lock:
        value["status"] = "connected"
    return jsonify(status="connected")


@app.post("/api/baidu/connect")
@authenticated
def baidu_connect():
    return jsonify(id=baidu_qr.start())


@app.get("/api/baidu/connect/<qid>/image")
@authenticated
def baidu_qr_image(qid):
    image, mime = baidu_qr.image(qid)
    if not image:
        return jsonify(error="二维码已过期"), 404
    return send_file(io.BytesIO(image), mimetype=mime)


@app.get("/api/baidu/connect/<qid>/status")
@authenticated
def baidu_qr_status(qid):
    return jsonify(baidu_qr.status(qid))


@app.post("/api/baidu/cookie")
@authenticated
def baidu_save_cookie():
    body = request.get_json(silent=True) or {}
    raw = body.get("cookie", "")
    # Validate credentials live against Baidu before persisting to disk.
    from baidu import Baidu as _Baidu, parse_cookie_input
    normalized = parse_cookie_input(raw)
    tmp_path = DATA / f".baidu-verify-{secrets.token_hex(8)}.tmp"
    try:
        tmp_path.write_text(normalized, encoding="utf-8")
        os.chmod(tmp_path, 0o600)
        probe = _Baidu(tmp_path)
        info = probe.connected()
    finally:
        tmp_path.unlink(missing_ok=True)
    baidu.save_cookie(normalized)
    return jsonify(ok=True, username=info.get("username", ""))


@app.post("/api/baidu/openlist-token")
@authenticated
def baidu_save_openlist_token():
    body = request.get_json(silent=True) or {}
    token = body.get("refresh_token", "")
    baidu.save_refresh_token(token)
    return jsonify(ok=True, enabled=bool(baidu.refresh_token()))


@app.post("/api/p115/connect")
@authenticated
def p115_connect():
    return jsonify(id=p115_qr.start())


@app.get("/api/p115/connect/<qid>/image")
@authenticated
def p115_qr_image(qid):
    image = p115_qr.image(qid)
    if not image:
        return jsonify(error="二维码已过期"), 404
    return send_file(io.BytesIO(image), mimetype="image/svg+xml")


@app.get("/api/p115/connect/<qid>/status")
@authenticated
def p115_qr_status(qid):
    return jsonify(p115_qr.status(qid))


@app.post("/api/p115/cookie")
@authenticated
def p115_save_cookie():
    body = request.get_json(silent=True) or {}
    normalized = parse_115_cookie_input(body.get("cookie", ""))
    tmp_path = DATA / f".p115-verify-{secrets.token_hex(8)}.tmp"
    try:
        tmp_path.write_text(normalized, encoding="utf-8")
        os.chmod(tmp_path, 0o600)
        P115(tmp_path).connected()
    finally:
        tmp_path.unlink(missing_ok=True)
    p115.save_cookie(normalized)
    return jsonify(ok=True)


def _cached_library_entries():
    now = time.time()
    if now - library_names_cache["at"] < 60 and library_names_cache["items"]:
        return library_names_cache["items"]
    entries = []
    movie_root = nas_root_for(CONFIG, "movie")
    tv_root = nas_root_for(CONFIG, "tv")
    roots = [("movie", movie_root)]
    if tv_root != movie_root:
        roots.append(("tv", tv_root))
    for mtype, rpath in roots:
        try:
            for item in openlist.files(rpath)[:200]:
                entries.append({
                    "name": item.get("name", ""),
                    "norm": normalize(item.get("name", "")),
                    "path": rpath + "/" + item.get("name", ""),
                    "media_type": mtype,
                })
        except Exception:
            continue
    library_names_cache["at"] = now
    library_names_cache["items"] = entries
    return entries


@app.get("/api/media/detail")
@authenticated
def media_detail():
    title = str(request.args.get("title") or "").strip()[:100]
    subject_id = str(request.args.get("id") or "").strip()
    kind = request.args.get("kind", "movie")
    if kind not in {"movie", "tv"}:
        kind = "movie"
    if not title:
        raise ServiceError("缺少影片标题")
    norm_t = normalize(title)
    lib_match = next((x for x in _cached_library_entries() if norm_t and (norm_t in x["norm"] or x["norm"] in norm_t)), None)
    info = {
        "id": subject_id,
        "title": title,
        "kind": kind,
        "year": "",
        "rating": "",
        "genres": [],
        "casts": [],
        "summary": "",
        "episodes_count": None,
        "poster": "",
        "in_library": bool(lib_match),
        "library_path": lib_match["path"] if lib_match else "",
    }
    cache_key = f"{kind}:{subject_id or norm_t}"
    cached = detail_cache.get(cache_key)
    if cached and time.time() - cached["at"] < 86400:
        return jsonify({**cached["data"], "in_library": info["in_library"], "library_path": info["library_path"]})
    if re.fullmatch(r"\d{5,12}", subject_id):
        try:
            http = HTTP()
            resp = http.json(
                "GET",
                f"https://m.douban.com/rexxar/api/v2/{kind}/{subject_id}",
                headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)", "Referer": "https://m.douban.com/"},
            )
            if isinstance(resp, dict) and resp.get("title"):
                info["year"] = str(resp.get("year") or "")
                rating = resp.get("rating") or {}
                if rating.get("value"):
                    info["rating"] = f"{float(rating['value']):.1f}"
                info["genres"] = [str(g) for g in (resp.get("genres") or [])[:5]]
                info["casts"] = [str(a.get("name", "")) for a in (resp.get("actors") or [])[:6] if isinstance(a, dict) and a.get("name")]
                info["summary"] = str(resp.get("intro") or "").strip()[:500]
                if resp.get("episodes_count"):
                    info["episodes_count"] = int(resp["episodes_count"])
                pic = resp.get("pic") or {}
                info["poster"] = str(pic.get("normal") or pic.get("large") or "")
        except Exception:
            pass
    if len(detail_cache) > 200:
        detail_cache.clear()
    detail_cache[cache_key] = {"at": time.time(), "data": dict(info)}
    return jsonify(info)


@app.get("/api/notifications")
@authenticated
def get_notifications():
    return jsonify(notifications=notifier.public_config())


@app.post("/api/notifications")
@authenticated
def save_notifications():
    return jsonify(notifications=notifier.update(request.get_json(silent=True) or {}))


@app.post("/api/notifications/test")
@authenticated
def test_notifications():
    return jsonify(notifier.send_test())


@app.post("/api/strm/create")
@authenticated
def create_strm():
    body = request.get_json(silent=True) or {}
    cids = body.get("candidate_ids")
    folder_name = str(body.get("folder_name") or "").strip()
    media_type = str(body.get("media_type") or "").strip()
    public_ol = str(body.get("openlist_base") or "").strip().rstrip("/") or CONFIG["openlist_url"].rstrip("/")
    if media_type not in {"", "movie", "tv"}:
        raise ServiceError("影片分类无效")
    if not isinstance(cids, list) or not 1 <= len(cids) <= 150 or not all(isinstance(x, str) and x for x in cids):
        raise ServiceError("请选择 1 到 150 个已核验网盘视频生成 STRM")
    selected = []
    with lock:
        for cid in dict.fromkeys(cids):
            c = candidates.get(cid)
            if not c or time.time() - c.get("added_at", 0) > 7200:
                raise ServiceError("部分搜索结果已过期，请重新搜索")
            if c.get("kind") not in {"share", "personal"}:
                raise ServiceError("STRM 秒播仅支持已核验的夸克 / 115 / 百度网盘视频")
            selected.append(dict(c))
    is_batch = len(selected) >= 2
    mtype = detect_media_type(selected[0], folder_name=folder_name, explicit=media_type, is_batch=is_batch)
    nas_root = nas_root_for(CONFIG, mtype)
    openlist.ensure_nas_ready(nas_root)
    base_label = safe_folder(folder_name) if folder_name else _nas_folder_label({}, selected[0])
    dest_dir = openlist.ensure_folder(nas_root, base_label)
    st_cfg = studio_store.settings()
    use_rename = bool(st_cfg.get("auto_rename"))
    restore_ext = bool(st_cfg.get("restore_disguised", True))

    created = []
    for cand in selected:
        provider = cand.get("provider", "quark")
        if provider == "115":
            if cand.get("kind") == "share":
                _, parent, filename = p115.save_selected(cand)
            else:
                parent, filename = cand["parent_fid"], cand["filename"]
            mount = openlist.ensure_115(parent, p115.cookie())
            remote_path = mount.rstrip("/") + "/" + filename
        elif provider == "baidu":
            rt = baidu.refresh_token()
            if not rt:
                raise ServiceError("百度网盘生成 STRM 需先在连接设置中配置 OpenList 官方刷新令牌")
            if cand.get("kind") == "share":
                _, parent, filename = baidu.save_selected(cand)
            else:
                parent, filename = cand["parent_fid"], cand["filename"]
            mount = openlist.ensure_baidu(parent, rt)
            remote_path = mount.rstrip("/") + "/" + filename
        else:
            if cand.get("kind") == "share":
                _, parent, filename = quark.save_selected(cand)
            else:
                parent, filename = cand["parent_fid"], cand["filename"]
            mount = openlist.ensure_quark(parent, quark.cookie())
            remote_path = mount.rstrip("/") + "/" + filename

        target_dir = dest_dir
        out_video_name = filename
        if use_rename:
            out_video_name, sub = standardize_media_filename(
                cand.get("title", ""), cand.get("year", ""), filename,
                media_type=mtype, folder_hint=cand.get("group_label", ""), restore_disguised=restore_ext,
            )
            if sub:
                target_dir = openlist.ensure_folder(dest_dir, sub)
        strm_name = strm_filename_for(out_video_name)
        strm_url = build_strm_url(public_ol, remote_path)
        saved_path = upload_text_to_openlist(openlist, target_dir, strm_name, (strm_url + "\n").encode("utf-8"))
        created.append({"filename": strm_name, "path": saved_path})
    if st_cfg.get("auto_write_nfo", True) and selected:
        try:
            write_nfo_and_poster(
                openlist, dest_dir,
                selected[0].get("title", "") or base_label,
                year=selected[0].get("year", ""),
                media_type=mtype,
                poster_url=selected[0].get("poster", ""),
            )
        except Exception:
            pass
    return jsonify(ok=True, created=len(created), destination=dest_dir, files=created)


@app.get("/api/stream/302")
@authenticated
def stream_302():
    path = str(request.args.get("path") or "").strip()
    roots = [nas_root_for(CONFIG, "movie"), nas_root_for(CONFIG, "tv"), "/影视下载源"]
    if not path or not any(path == r or path.startswith(r + "/") for r in roots) or ".." in path.split("/") or "\\" in path:
        raise ServiceError("直链路径无效")
    info = openlist.request("/api/fs/get", {"path": path, "password": ""})
    raw_url = str((info or {}).get("raw_url") or "").strip()
    parsed = urlparse(raw_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ServiceError("暂无法获取有效播放直链")
    return redirect(raw_url, code=302)


@app.post("/api/subtitles/search")
@authenticated
def api_subtitles_search():
    body = request.get_json(silent=True) or {}
    filename = str(body.get("filename") or "").strip()
    title = str(body.get("title") or "").strip()
    year = str(body.get("year") or "").strip()
    items = search_subtitles(filename=filename, title=title, year=year)
    return jsonify(items=items)


@app.post("/api/subtitles/save")
@authenticated
def api_subtitles_save():
    body = request.get_json(silent=True) or {}
    video_path = str(body.get("video_path") or "").strip()
    sub_url = str(body.get("url") or "").strip()
    ext = "." + str(body.get("ext") or "srt").lstrip(".").lower()
    if ext not in {".srt", ".ass", ".ssa", ".vtt"}:
        raise ServiceError("不支持的字幕格式")
    roots = [nas_root_for(CONFIG, "movie"), nas_root_for(CONFIG, "tv")]
    if not video_path or not any(video_path.startswith(r + "/") for r in roots) or ".." in video_path.split("/") or "\\" in video_path:
        raise ServiceError("目标视频路径无效")
    parent_dir = video_path.rsplit("/", 1)[0]
    video_name = video_path.rsplit("/", 1)[1]
    sub_filename = validate_filename(Path(video_name).stem + ".zh" + ext)
    data = clean_subtitle_bytes(fetch_subtitle_bytes(sub_url))
    saved_path = upload_text_to_openlist(openlist, parent_dir, sub_filename, data)
    return jsonify(ok=True, filename=sub_filename, path=saved_path)


@app.post("/api/mcp/token")
@authenticated
def manage_mcp_token():
    body = request.get_json(silent=True) or {}
    clear = bool(body.get("clear", False))
    token = studio_store.rotate_mcp_token(clear=clear)
    return jsonify(ok=True, enabled=bool(token), token=token)


@app.post("/api/mcp")
def mcp_endpoint():
    expected = studio_store.mcp_token()
    if not expected:
        return jsonify(error="MCP 接口尚未启用，请在映仓「连接与设置」中生成访问令牌"), 403
    auth = request.headers.get("Authorization", "")
    provided = auth[7:].strip() if auth.startswith("Bearer ") else ""
    if not provided or not secrets.compare_digest(provided, expected):
        return jsonify(error="MCP 鉴权失败"), 401
    payload = request.get_json(silent=True) or {}
    def _check_lib(q):
        nq = normalize(q)
        return [
            {"name": x["name"], "path": x["path"], "media_type": x["media_type"]}
            for x in _cached_library_entries()
            if nq and (nq in x["norm"] or x["norm"] in nq)
        ]
    hooks = {
        "check_library": _check_lib,
        "create_search": lambda q: create_search(q),
        "search_snapshot": search_snapshot,
        "list_jobs": studio_jobs,
        "list_watchlist": studio_store.items,
        "add_watchlist": studio_store.add,
    }
    return jsonify(handle_mcp_request(payload, hooks))


@app.post("/api/studio/items/<item_id>/follow")
@authenticated
def studio_bind_follow(item_id):
    body = request.get_json(silent=True) or {}
    share_url = str(body.get("share_url") or "").strip()
    share_code = str(body.get("share_code") or "").strip()
    auto_follow = bool(body.get("auto_follow", False))
    provider = ""
    if share_url:
        provider = detect_share_provider(share_url, str(body.get("provider") or ""))
        if provider == "baidu":
            _, code, canonical = parse_baidu_share(share_url, share_code)
            share_url, share_code = canonical, code
        elif provider == "115":
            _, code, canonical = parse_115_share(share_url, share_code)
            share_url, share_code = canonical, code
        else:
            sid, code = parse_share(share_url, share_code)
            share_url, share_code = f"https://pan.quark.cn/s/{sid}", code
    item = studio_store.bind_follow(item_id, share_url=share_url, share_provider=provider, share_code=share_code, auto_follow=auto_follow)
    return jsonify(item=item, ok=True)


@app.post("/api/studio/items/<item_id>/follow-check")
@authenticated
def studio_follow_check(item_id):
    item = studio_store.get(item_id)
    if not item.get("share_url"):
        raise ServiceError("该剧集尚未绑定连载追更分享链接")
    provider = item.get("share_provider") or detect_share_provider(item["share_url"])
    meta = {"title": item["title"], "query": item["title"], "year": item.get("year", ""), "poster": item.get("poster", ""), "aliases": [item["title"]], "media_type": item.get("media_type", "tv")}
    if provider == "baidu":
        surl, code, canonical = parse_baidu_share(item["share_url"], item.get("share_code", ""))
        link = {"share_id": surl, "password": code, "root_fid": "/", "source": "连载追更", "label": item["title"], "segments": [], "provider": "baidu"}
    elif provider == "115":
        scode, code, canonical = parse_115_share(item["share_url"], item.get("share_code", ""))
        link = {"share_id": scode, "password": code, "root_fid": "0", "source": "连载追更", "label": item["title"], "segments": [], "provider": "115"}
    else:
        sid, code = parse_share(item["share_url"], item.get("share_code", ""))
        link = {"share_id": sid, "password": code, "root_fid": "0", "source": "连载追更", "label": item["title"], "segments": [], "provider": "quark"}
    files = [f for f in searcher.resolve_share(link, meta) if (f.get("size") or 0) >= 50 * 1024 * 1024]
    known = set(item.get("synced_fids") or [])
    new_files = [f for f in files if f.get("fid") and f["fid"] not in known]
    with lock:
        for f in new_files:
            candidates[f["id"]] = {**f, "added_at": time.time()}
    enqueued = 0
    if new_files and item.get("auto_follow"):
        folder = safe_folder(item["title"] + (f"（{item['year']}）" if item.get("year") else ""))
        batch_id = secrets.token_urlsafe(9) if len(new_files) >= 2 else ""
        with lock:
            for idx, f in enumerate(new_files, 1):
                bmeta = {"batch_id": batch_id, "batch_title": folder, "batch_index": idx, "batch_total": len(new_files)} if batch_id else None
                _, reused = _enqueue_candidate_locked(f["id"], watch_id=item_id, folder_name=folder, allow_magnet=False, media_type="tv", batch=bmeta)
                if not reused:
                    enqueued += 1
            if enqueued:
                persist()
        known.update(f["fid"] for f in new_files if f.get("fid"))
        studio_store.update(item_id, synced_fids=list(known), last_checked=time.time())
        studio_store.event(item_id, item["title"], "follow", f"连载追更发现 {len(new_files)} 集新更新，已自动入队 {enqueued} 集")
        notifier.notify("complete", "映仓 · 连载剧发现新集", f"《{item['title']}》发现 {len(new_files)} 集更新，已自动加入队列", dedup_key="follow:" + item_id)
    else:
        studio_store.update(item_id, last_checked=time.time())
        if new_files:
            studio_store.event(item_id, item["title"], "follow", f"连载追更发现 {len(new_files)} 集未同步更新，等待确认下载")
            notifier.notify("complete", "映仓 · 连载剧发现新集", f"《{item['title']}》共有 {len(new_files)} 集新更新等你挑选", dedup_key="follow:" + item_id)
        else:
            studio_store.event(item_id, item["title"], "follow", f"连载追更检查完成，当前共 {len(files)} 集，暂无新增")
    return jsonify(ok=True, total=len(files), new_count=len(new_files), enqueued=enqueued, new_files=[public_candidate(f) for f in new_files[:40]])


QUARK_CONFIG_URL = "https://drive-pc.quark.cn/1/clouddrive/config"
QUARK_USER_AGENT = __import__("services").QUARK_UA
def studio_jobs():
    with lock:
        return [public_job(j) for j in jobs]


studio_engine=StudioEngine(studio_store,create_search,search_snapshot,studio_jobs)
register_studio(app,authenticated,studio_store,studio_engine,studio_jobs,lambda query:searcher.metadata(query))
if os.environ.get("MOVIE_DISABLE_WORKERS") != "1":
    threading.Thread(target=watch_jobs, name="movie-download-watch", daemon=True).start()
    threading.Thread(target=studio_engine.run, name='studio-search-watch',daemon=True).start()

if __name__ == "__main__":
    app.run(host=os.environ.get("MOVIE_BIND", "127.0.0.1"), port=int(os.environ.get("MOVIE_PORT", "8091")), threaded=True)
