"""Media naming organizer, disguised extension restoration, STRM writer, and lightweight subtitle lookup."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import quote, urlparse
from xml.sax.saxutils import escape as xml_escape

import requests

from services import DISGUISED_EXTENSIONS, VIDEO_EXTENSIONS, ServiceError, safe_folder, validate_filename

_SE_RE = re.compile(r"(?:^|[\s._\-\[\(])S(\d{1,2})\s*E(\d{1,3})(?:$|[\s._\-\]\)])", re.I)
_EP_ONLY_RE = re.compile(
    r"(?:(?:^|[\s._\-\[\(])(?:EP?|第)\s*0*(\d{1,3})\s*(?:集|话|期)?(?:$|[\s._\-\]\)])|第\s*0*(\d{1,3})\s*[集话期])",
    re.I,
)
_SEASON_ONLY_RE = re.compile(r"(?:Season\s*0*(\d{1,2})|\bS0*(\d{1,2})\b|第\s*0*(\d{1,2})\s*季)", re.I)
_TRAILING_NUM_RE = re.compile(r"(?:^|[\s._\-\[\(])(\d{2,3})(?=\.[A-Za-z0-9]{2,5}$)")

SUBTITLE_ALLOWED_HOSTS = {
    "api-shoulei-ssl.xunlei.com",
    "subtitle.v.geilijiasu.com",
    "sub.xmp.sandai.net",
    "file.xmp.sandai.net",
}
SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt"}


def parse_episode_info(filename: str, folder_hint: str = ""):
    """Extract (season, episode) integers from a media filename/folder, or (None, None)."""
    name = str(filename or "")
    hint = str(folder_hint or "")
    m = _SE_RE.search(name)
    if m:
        return int(m.group(1)), int(m.group(2))
    season = None
    sm = _SEASON_ONLY_RE.search(name) or _SEASON_ONLY_RE.search(hint)
    if sm:
        season = int(next(g for g in sm.groups() if g is not None))
    em = _EP_ONLY_RE.search(name)
    if em:
        ep = int(next(g for g in em.groups() if g is not None))
        return season or 1, ep
    tm = _TRAILING_NUM_RE.search(name)
    if tm:
        num = int(tm.group(1))
        if 1 <= num <= 300 and num not in {216, 480, 720, 108, 264, 265}:
            return season or 1, num
    return season, None


def restored_extension(filename: str, restore_disguised: bool = True) -> str:
    """Return a clean video extension, optionally restoring disguised extensions like .zip/.mkv1."""
    suffix = Path(str(filename or "")).suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return suffix
    if restore_disguised and suffix in DISGUISED_EXTENSIONS:
        if suffix == ".mp41":
            return ".mp4"
        if suffix == ".ts1":
            return ".ts"
        return ".mkv"
    return suffix or ".mkv"


def season_subfolder(season: int | None) -> str:
    if not season or season < 1 or season > 99:
        return "Season 01"
    return f"Season {season:02d}"


def standardize_media_filename(
    title: str,
    year: str,
    filename: str,
    media_type: str = "movie",
    folder_hint: str = "",
    restore_disguised: bool = True,
) -> tuple[str, str]:
    """Return (standardized_filename, optional_subfolder) friendly to Infuse/Kodi/Jellyfin."""
    clean_orig = validate_filename(filename)
    ext = restored_extension(clean_orig, restore_disguised=restore_disguised)
    base_title = safe_folder(title or Path(clean_orig).stem)
    clean_year = str(year or "").strip()
    if clean_year and not re.fullmatch(r"(19|20)\d{2}", clean_year):
        clean_year = ""

    if media_type == "tv":
        season, ep = parse_episode_info(clean_orig, folder_hint=folder_hint)
        if ep is not None:
            s_num = season or 1
            ep_tag = f"S{s_num:02d}E{ep:02d}" if ep < 100 else f"S{s_num:02d}E{ep:03d}"
            return validate_filename(f"{base_title} {ep_tag}{ext}"), season_subfolder(s_num)
        # Fallback: keep stem with restored extension
        stem = safe_folder(Path(clean_orig).stem)
        return validate_filename(f"{stem}{ext}"), season_subfolder(season)

    label = f"{base_title} ({clean_year})" if clean_year and clean_year not in base_title else base_title
    return validate_filename(f"{label}{ext}"), ""


def build_strm_url(openlist_base: str, remote_path: str) -> str:
    """Build a clean direct OpenList stream URL for .strm playback."""
    base = str(openlist_base or "").strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ServiceError("OpenList 地址无效，无法生成 STRM")
    clean_path = "/" + str(remote_path or "").lstrip("/")
    encoded = "/".join(quote(seg) for seg in clean_path.split("/"))
    return f"{base}/d{encoded}"


def strm_filename_for(video_filename: str) -> str:
    clean = validate_filename(video_filename)
    stem = Path(clean).stem or clean
    return validate_filename(stem[:180] + ".strm")


def upload_text_to_openlist(openlist_client, nas_dir: str, filename: str, content: bytes):
    """Upload a small text file (.strm / .srt / .ass) directly to NAS via OpenList /api/fs/put."""
    validate_filename(filename)
    target_path = nas_dir.rstrip("/") + "/" + filename
    encoded_path = quote(target_path, safe="/")
    url = openlist_client.base + "/api/fs/put"
    headers = {
        "Authorization": openlist_client.token,
        "File-Path": encoded_path,
        "Content-Type": "application/octet-stream",
        "As-Task": "false",
    }
    try:
        resp = openlist_client.http.session().put(url, data=content, headers=headers, timeout=(6, 20))
        data = resp.json()
    except Exception:
        raise ServiceError("向 NAS 写入文件失败，请确认 OpenList 存储在线且可写") from None
    if data.get("code") != 200:
        msg = re.sub(r"https?://\S+", "", str(data.get("message") or "写入 NAS 失败"))[:200]
        raise ServiceError(msg)
    return target_path


def _clean_sub_query(name: str) -> str:
    stem = Path(str(name or "")).stem
    cleaned = re.sub(r"[\._]+", " ", stem)
    cleaned = re.sub(r"\b(2160p|1080p|720p|4k|uhd|hdr10\+?|hdr|dv|dovi|hevc|x265|x264|h265|h264|remux|bluray|web-dl|webrip|atmos|truehd|dts-hd|aac|ddp5\.1|10bit|60fps)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:100] or stem[:100]


def search_subtitles(filename: str, title: str = "", year: str = "", limit: int = 12):
    """Lightweight Chinese subtitle lookup using Xunlei public subtitle index (read-only)."""
    query = _clean_sub_query(filename or title)
    if not query:
        raise ServiceError("缺少影片名称，无法搜索字幕")
    queries = [query]
    if title and title.strip() and title.strip() not in queries:
        queries.append((title.strip() + (" " + year.strip() if year else "")).strip())

    session = requests.Session()
    session.trust_env = False
    results = []
    seen = set()
    for q in queries:
        try:
            resp = session.get(
                "https://api-shoulei-ssl.xunlei.com/oracle/subtitle",
                params={"name": q},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=(4, 8),
            )
            if resp.status_code != 200:
                continue
            payload = resp.json()
        except Exception:
            continue
        rows = payload.get("data") if isinstance(payload, dict) else []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_url = str(row.get("url") or "").strip()
            ext = "." + str(row.get("ext") or "srt").lstrip(".").lower()
            if ext not in SUBTITLE_EXTENSIONS:
                continue
            parsed = urlparse(raw_url)
            if parsed.scheme not in {"http", "https"} or parsed.hostname not in SUBTITLE_ALLOWED_HOSTS:
                continue
            sub_id = hashlib.sha256(raw_url.encode()).hexdigest()[:16]
            if sub_id in seen:
                continue
            seen.add(sub_id)
            lang_list = row.get("languages") or []
            lang = "/".join(str(x) for x in lang_list[:3]) if isinstance(lang_list, list) else str(lang_list or "中文字幕")
            results.append({
                "id": sub_id,
                "name": str(row.get("name") or (q + ext))[:180],
                "ext": ext,
                "language": lang or "中文",
                "score": float(row.get("score") or 0),
                "url": raw_url,
                "source": "迅雷字幕库",
            })
            if len(results) >= limit:
                break
        if len(results) >= limit:
            break

    results.sort(key=lambda x: (-x["score"], x["ext"] != ".ass", x["name"]))
    return results[:limit]


def fetch_subtitle_bytes(url: str) -> bytes:
    """Download subtitle content strictly from allowlisted hosts (max 4 MiB)."""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in SUBTITLE_ALLOWED_HOSTS:
        raise ServiceError("字幕来源地址不受支持")
    session = requests.Session()
    session.trust_env = False
    try:
        with session.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=(5, 12), stream=True, allow_redirects=False) as resp:
            if resp.status_code != 200:
                raise ServiceError(f"字幕下载失败（HTTP {resp.status_code}）")
            buf = bytearray()
            for chunk in resp.iter_content(16384):
                buf.extend(chunk)
                if len(buf) > 4 * 1024 * 1024:
                    raise ServiceError("字幕文件超过 4 MiB 上限")
    except ServiceError:
        raise
    except requests.RequestException:
        raise ServiceError("字幕服务器连接超时，请稍后重试") from None
    if len(buf) < 16:
        raise ServiceError("下载的字幕文件内容为空")
    return bytes(buf)


_SUB_AD_PATTERNS = (
    re.compile(r"(?:本字幕由|字幕组招新|公众号|微信搜索|关注微博|请勿用于商业|严禁倒卖|赌博|澳门首家|荷官)", re.I),
)


def decode_subtitle_text(raw: bytes) -> str:
    """Decode subtitle bytes trying UTF-8/UTF-16/GB18030/Big5 to avoid garbled Chinese."""
    if not raw:
        return ""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gb18030", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def clean_subtitle_bytes(raw: bytes) -> bytes:
    """Normalize subtitle encoding to UTF-8 and strip common spam/ad lines."""
    text = decode_subtitle_text(raw).replace("\r\n", "\n").replace("\r", "\n")
    cleaned_lines = []
    for line in text.split("\n"):
        if any(rx.search(line) for rx in _SUB_AD_PATTERNS):
            continue
        cleaned_lines.append(line)
    return ("\n".join(cleaned_lines).strip() + "\n").encode("utf-8")


def srt_to_vtt(raw: bytes) -> bytes:
    """Convert SRT (or existing VTT) bytes to clean UTF-8 WebVTT for HTML5 <video><track>."""
    text = decode_subtitle_text(raw).replace("\r\n", "\n").replace("\r", "\n").strip()
    if text.startswith("WEBVTT"):
        return (text + "\n").encode("utf-8")
    out = ["WEBVTT", ""]
    ts_re = re.compile(r"^(\d{1,2}:\d{2}:\d{2}),(\d{3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}),(\d{3})(.*)$")
    for line in text.split("\n"):
        if any(rx.search(line) for rx in _SUB_AD_PATTERNS):
            continue
        m = ts_re.match(line.strip())
        if m:
            out.append(f"{m.group(1)}.{m.group(2)} --> {m.group(3)}.{m.group(4)}{m.group(5)}")
        else:
            out.append(line)
    return ("\n".join(out) + "\n").encode("utf-8")


def build_media_nfo(title: str, year: str = "", media_type: str = "movie", summary: str = "", rating: str = "", genres=None, casts=None) -> bytes:
    """Generate Kodi/Infuse/Jellyfin/Emby compatible UTF-8 XML .nfo metadata."""
    root_tag = "tvshow" if media_type == "tv" else "movie"
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>', f"<{root_tag}>"]
    lines.append(f"  <title>{xml_escape(str(title or '').strip())}</title>")
    if year and re.fullmatch(r"(19|20)\d{2}", str(year).strip()):
        lines.append(f"  <year>{xml_escape(str(year).strip())}</year>")
    if rating:
        lines.append(f"  <rating>{xml_escape(str(rating).strip())}</rating>")
    if summary:
        lines.append(f"  <plot>{xml_escape(str(summary).strip()[:1000])}</plot>")
    for g in (genres or [])[:6]:
        if g:
            lines.append(f"  <genre>{xml_escape(str(g).strip())}</genre>")
    for actor in (casts or [])[:8]:
        if actor:
            lines.append(f"  <actor><name>{xml_escape(str(actor).strip())}</name></actor>")
    lines.append(f"</{root_tag}>")
    return ("\n".join(lines) + "\n").encode("utf-8")


def fetch_poster_bytes(poster_url: str) -> bytes | None:
    """Fetch a Douban poster image (strictly allowlisted host, <= 3 MiB)."""
    url = str(poster_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or not re.fullmatch(r"img\d*\.doubanio\.com", parsed.hostname):
        return None
    session = requests.Session()
    session.trust_env = False
    try:
        with session.get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://movie.douban.com/"}, timeout=(4, 10), stream=True, allow_redirects=False) as resp:
            if resp.status_code != 200:
                return None
            buf = bytearray()
            for chunk in resp.iter_content(16384):
                buf.extend(chunk)
                if len(buf) > 3 * 1024 * 1024:
                    return None
            return bytes(buf) if len(buf) > 256 else None
    except requests.RequestException:
        return None


def write_nfo_and_poster(openlist_client, nas_dir: str, title: str, year: str = "", media_type: str = "movie", poster_url: str = "", summary: str = "", rating: str = ""):
    """Best-effort write of movie.nfo / tvshow.nfo and poster.jpg into NAS dir if missing."""
    try:
        existing_names = {x.get("name", "").lower() for x in openlist_client.files(nas_dir)}
    except Exception:
        existing_names = set()
    written = []
    nfo_name = "tvshow.nfo" if media_type == "tv" else "movie.nfo"
    if nfo_name not in existing_names and title:
        try:
            nfo_bytes = build_media_nfo(title, year=year, media_type=media_type, summary=summary, rating=rating)
            upload_text_to_openlist(openlist_client, nas_dir, nfo_name, nfo_bytes)
            written.append(nfo_name)
        except Exception:
            pass
    if "poster.jpg" not in existing_names and poster_url:
        try:
            img_bytes = fetch_poster_bytes(poster_url)
            if img_bytes:
                upload_text_to_openlist(openlist_client, nas_dir, "poster.jpg", img_bytes)
                written.append("poster.jpg")
        except Exception:
            pass
    return written
