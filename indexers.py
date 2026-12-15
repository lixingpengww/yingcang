"""Prowlarr/Jackett Torznab client, bencode .torrent parser, and MoviePilot-style release tags."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

import requests
from media import magnet_info, resource
from services import ServiceError
from torrents import relative_file

MAX_TORRENT_BYTES = 2 * 1024 * 1024
MAX_TORRENT_FILES = 3000
MAX_TORRENT_TOTAL_BYTES = 90 * 1024 ** 3
TORZNAB_NS = "http://torznab.com/schemas/2015/feed"

# Well-known public trackers used only to supplement tracker-sparse magnets.
PUBLIC_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.moeking.me:6969/announce",
    "https://tracker.tamersunion.org:443/announce",
)


def parse_release_tags(name):
    """Extract MoviePilot-style media tags from a filename or release title."""
    if not isinstance(name, str) or not name:
        return []
    tags = []
    if re.search(r"2160p|\b4k\b|\buhd\b", name, re.I):
        tags.append("4K")
    elif re.search(r"1080[pi]", name, re.I):
        tags.append("1080P")
    elif re.search(r"720p", name, re.I):
        tags.append("720P")
    if re.search(r"\bremux\b", name, re.I):
        tags.append("REMUX")
    elif re.search(r"blu-?ray|bdrip|bdmv", name, re.I):
        tags.append("BluRay")
    elif re.search(r"web-?dl|webrip", name, re.I):
        tags.append("WEB-DL")
    if re.search(r"(?:^|[^a-z0-9])(dv|dovi|dolby[\s._-]*vision)(?:[^a-z0-9]|$)|杜比视界", name, re.I):
        tags.append("DV")
    elif re.search(r"hdr10\+|hdr10plus", name, re.I):
        tags.append("HDR10+")
    elif re.search(r"\bhdr\b", name, re.I):
        tags.append("HDR")
    if re.search(r"x265|h\.?265|hevc", name, re.I):
        tags.append("HEVC")
    elif re.search(r"\bav1\b", name, re.I):
        tags.append("AV1")
    if re.search(r"\batmos\b|全景声", name, re.I):
        tags.append("Atmos")
    elif re.search(r"truehd", name, re.I):
        tags.append("TrueHD")
    elif re.search(r"dts-?hd", name, re.I):
        tags.append("DTS-HD")
    if re.search(r"中英|中字|简中|繁中|双语字幕|\bchs\b|\bcht\b", name, re.I):
        tags.append("中字")
    if re.search(r"国语|国英|国粤|双语|2audio|多音轨", name, re.I):
        tags.append("国/双语")
    ep = re.search(r"\b(S\d{1,2}E\d{1,3}|S\d{1,2})\b", name, re.I)
    if ep:
        tags.append(ep.group(1).upper())
    elif "全集" in name:
        tags.append("全集")
    return tags[:6]


def quality_score(candidate):
    """Higher score = better candidate for user review ordering."""
    tags = candidate.get("tags") or parse_release_tags(candidate.get("filename", ""))
    score = 0
    if "4K" in tags:
        score += 40
    elif "1080P" in tags:
        score += 25
    elif "720P" in tags:
        score += 10
    if "REMUX" in tags:
        score += 12
    elif "BluRay" in tags:
        score += 8
    elif "WEB-DL" in tags:
        score += 6
    if "中字" in tags:
        score += 10
    if "国/双语" in tags:
        score += 6
    if "DV" in tags or "HDR10+" in tags or "HDR" in tags:
        score += 4
    seeders = candidate.get("seeders")
    if isinstance(seeders, int):
        if seeders > 0:
            score += 30 + min(seeders, 100)
        else:
            score -= 20
    return score


def _bdecode_next(buf: bytes, idx: int, depth: int):
    if depth > 64 or idx >= len(buf):
        raise ServiceError("种子文件格式损坏或嵌套过深")
    ch = buf[idx : idx + 1]
    if ch == b"i":
        end = buf.index(b"e", idx + 1)
        return int(buf[idx + 1 : end]), end + 1, None
    if ch == b"l":
        idx += 1
        out = []
        while buf[idx : idx + 1] != b"e":
            val, idx, _ = _bdecode_next(buf, idx, depth + 1)
            out.append(val)
        return out, idx + 1, None
    if ch == b"d":
        idx += 1
        out = {}
        info_span = None
        while buf[idx : idx + 1] != b"e":
            key, idx, _ = _bdecode_next(buf, idx, depth + 1)
            if not isinstance(key, bytes):
                raise ServiceError("种子文件字典键无效")
            val_start = idx
            val, idx, sub_span = _bdecode_next(buf, idx, depth + 1)
            if depth == 0 and key == b"info":
                info_span = (val_start, idx)
            elif sub_span is not None and info_span is None:
                info_span = sub_span
            out[key] = val
        return out, idx + 1, info_span
    if b"0" <= ch <= b"9":
        colon = buf.index(b":", idx)
        length = int(buf[idx:colon])
        if length < 0 or colon + 1 + length > len(buf):
            raise ServiceError("种子文件长度字段无效")
        start = colon + 1
        return buf[start : start + length], start + length, None
    raise ServiceError("种子文件编码格式不受支持")


def parse_torrent_bytes(data: bytes):
    """Decode a .torrent file locally to extract infohash, trackers, and exact files."""
    if not isinstance(data, (bytes, bytearray)) or not 32 <= len(data) <= MAX_TORRENT_BYTES:
        raise ServiceError("种子文件大小无效（上限 2 MiB）")
    raw = bytes(data)
    try:
        parsed, end, info_span = _bdecode_next(raw, 0, 0)
    except (ValueError, IndexError):
        raise ServiceError("种子文件解析失败，请确认是有效的 .torrent 文件") from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get(b"info"), dict) or not info_span:
        raise ServiceError("种子文件缺少有效的 info 信息")
    if end > len(raw):
        raise ServiceError("种子文件格式异常")
    info_bytes = raw[info_span[0] : info_span[1]]
    info_hash = hashlib.sha1(info_bytes).hexdigest()
    info = parsed[b"info"]
    raw_name = info.get(b"name.utf-8") or info.get(b"name") or b""
    name = raw_name.decode("utf-8", errors="replace").strip()[:250]
    if not name:
        name = "种子任务 " + info_hash[:8]
    files = []
    if b"files" in info and isinstance(info[b"files"], list):
        raw_files = info[b"files"]
        if not 0 < len(raw_files) <= MAX_TORRENT_FILES:
            raise ServiceError("种子文件清单为空或超过 3000 项")
        for entry in raw_files:
            if not isinstance(entry, dict):
                raise ServiceError("种子文件条目格式无效")
            length = entry.get(b"length")
            parts = entry.get(b"path.utf-8") or entry.get(b"path")
            if type(length) is not int or length < 0 or not isinstance(parts, list) or not parts:
                raise ServiceError("种子文件大小或路径无效")
            rel = "/".join(p.decode("utf-8", errors="replace") for p in parts if isinstance(p, bytes))
            files.append({"name": relative_file(rel), "size": length})
    else:
        length = info.get(b"length")
        if type(length) is not int or length <= 0:
            raise ServiceError("种子缺少有效的文件大小信息（暂不支持纯 v2 种子）")
        files.append({"name": relative_file(name), "size": length})
    total_size = sum(x["size"] for x in files)
    if total_size <= 0 or total_size > MAX_TORRENT_TOTAL_BYTES:
        raise ServiceError("种子超过当前缓存上限（90 GiB）或大小无效")

    trackers = []
    if isinstance(parsed.get(b"announce"), bytes):
        trackers.append(parsed[b"announce"].decode("utf-8", errors="ignore").strip())
    if isinstance(parsed.get(b"announce-list"), list):
        for tier in parsed[b"announce-list"]:
            if isinstance(tier, list):
                for item in tier:
                    if isinstance(item, bytes):
                        trackers.append(item.decode("utf-8", errors="ignore").strip())
    query = [("xt", "urn:btih:" + info_hash), ("dn", name)]
    for tr in dict.fromkeys(t for t in trackers if t):
        query.append(("tr", tr))
    sanitized = magnet_info("magnet:?" + urlencode(query))
    return {
        "hash": info_hash,
        "name": name,
        "size": total_size,
        "file_count": len(files),
        "files": files[:100],
        "truncated": len(files) > 100,
        "magnet": boost_magnet(sanitized["magnet"]),
        "tags": parse_release_tags(name),
    }


def boost_magnet(magnet: str, extra_trackers=PUBLIC_TRACKERS):
    """Sanitize a magnet and supplement public trackers if fewer than 4 exist."""
    info = magnet_info(magnet)
    parsed = urlparse(info["magnet"])
    params = parse_qs(parsed.query)
    existing = params.get("tr", [])
    if len(existing) >= 4:
        return info["magnet"]
    merged = list(existing)
    for tr in extra_trackers:
        if tr not in merged and len(merged) < 20:
            merged.append(tr)
    clean = [("xt", "urn:btih:" + info["hash"])]
    if info["name"]:
        clean.append(("dn", info["name"]))
    for tr in merged[:20]:
        clean.append(("tr", tr))
    return "magnet:?" + urlencode(clean)


def parse_batch_magnets(text: str):
    """Extract up to 20 deduplicated sanitized magnets from multi-line text."""
    if not isinstance(text, str) or len(text) > 120000:
        raise ServiceError("批量链接内容过长")
    found = re.findall(r"magnet:\?[^\s<>\"']+", text)
    if not found:
        raise ServiceError("未找到有效的 magnet:?xt=urn:btih: 磁力链接")
    results = []
    seen = set()
    for raw in found:
        try:
            info = magnet_info(raw)
        except ServiceError:
            continue
        if info["hash"] in seen:
            continue
        seen.add(info["hash"])
        info["magnet"] = boost_magnet(info["magnet"])
        results.append(info)
        if len(results) >= 20:
            break
    if not results:
        raise ServiceError("磁力链接格式无效，暂只支持 BT v1 或混合种子")
    return results


def _validate_indexer_url(raw_url: str):
    if not isinstance(raw_url, str) or not 10 <= len(raw_url.strip()) <= 400:
        raise ServiceError("索引器地址无效")
    url = raw_url.strip()
    if any(ord(c) < 32 for c in url):
        raise ServiceError("索引器地址包含无效字符")
    p = urlparse(url)
    if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password:
        raise ServiceError("索引器地址必须为 http 或 https，且不能包含内嵌账号")
    return url.rstrip("/")


class IndexerStore:
    """Manages optional Prowlarr/Jackett Torznab indexers with per-indexer health cooldown."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.health = {}
        self._items = self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[:12]
        except (OSError, ValueError):
            pass
        return []

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self._items, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, self.path)

    def public_list(self):
        with self.lock:
            out = []
            for item in self._items:
                st = self.health.get(item["id"], {})
                out.append({
                    "id": item["id"],
                    "name": item["name"],
                    "url": item["url"],
                    "kind": item.get("kind", "torznab"),
                    "enabled": bool(item.get("enabled", True)),
                    "has_key": bool(item.get("apikey")),
                    "last_ok": st.get("last_ok"),
                    "last_error": st.get("last_error", ""),
                    "failures": st.get("failures", 0),
                })
            return out

    def add(self, name, url, apikey="", kind="torznab"):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
            raise ServiceError("请填写 1~40 字的索引器名称")
        clean_kind = str(kind or "torznab").strip().lower()
        if clean_kind not in {"torznab", "rss"}:
            raise ServiceError("索引器类型仅支持 torznab 或 rss")
        clean_url = _validate_indexer_url(url)
        if not isinstance(apikey, str) or len(apikey) > 200 or any(ord(c) < 32 for c in apikey):
            raise ServiceError("API Key 格式无效")
        entry = {
            "id": secrets.token_urlsafe(8),
            "name": name.strip(),
            "url": clean_url,
            "kind": clean_kind,
            "apikey": apikey.strip(),
            "enabled": True,
        }
        with self.lock:
            if len(self._items) >= 12:
                raise ServiceError("最多配置 12 个索引器 / 自定义 RSS 源")
            self._items.append(entry)
            self._save()
        return self.public_list()

    def remove(self, item_id):
        with self.lock:
            before = len(self._items)
            self._items = [x for x in self._items if x["id"] != item_id]
            if len(self._items) == before:
                raise ServiceError("索引器不存在")
            self.health.pop(item_id, None)
            self._save()
        return self.public_list()

    def _record_ok(self, item_id):
        with self.lock:
            self.health[item_id] = {"last_ok": time.time(), "last_error": "", "failures": 0, "cooldown_until": 0}

    def _record_fail(self, item_id, message):
        with self.lock:
            cur = self.health.get(item_id, {"failures": 0})
            fails = cur.get("failures", 0) + 1
            cooldown = time.time() + 300 if fails >= 3 else 0
            self.health[item_id] = {
                "last_ok": cur.get("last_ok"),
                "last_error": str(message)[:160],
                "failures": fails,
                "cooldown_until": cooldown,
            }

    def test_indexer(self, url, apikey="", kind="torznab"):
        clean_kind = str(kind or "torznab").strip().lower()
        clean_url = _validate_indexer_url(url)
        session = requests.Session()
        session.trust_env = False
        try:
            if clean_kind == "rss":
                target = clean_url.replace("{query}", quote("test"))
                resp = session.get(target, timeout=(4, 10))
            else:
                params = {"t": "caps"}
                if apikey.strip():
                    params["apikey"] = apikey.strip()
                resp = session.get(clean_url, params=params, timeout=(4, 10))
            if resp.status_code != 200:
                raise ServiceError(f"索引器返回 HTTP {resp.status_code}")
            raw = resp.content[:512 * 1024]
            if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
                raise ServiceError("XML 响应包含不允许的实体声明")
            root = ET.fromstring(raw)
            if root.tag.lower().endswith("error"):
                desc = root.attrib.get("description") or "索引器鉴权或参数失败"
                raise ServiceError(desc[:160])
            return {"ok": True}
        except ServiceError:
            raise
        except ET.ParseError:
            raise ServiceError("索引器未返回有效的 XML / RSS（请检查接口地址）") from None
        except requests.RequestException:
            raise ServiceError("无法连接该索引器，请检查地址与网络连通性") from None

    def _query_rss(self, item, meta):
        query_text = (meta.get("query") or meta.get("title") or "").strip()
        target = item["url"]
        if "{query}" in target:
            target = target.replace("{query}", quote(query_text))
        session = requests.Session()
        session.trust_env = False
        try:
            resp = session.get(target, timeout=(4, 10))
            if resp.status_code != 200:
                raise ServiceError(f"HTTP {resp.status_code}")
            raw = resp.content[:512 * 1024]
            if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
                raise ServiceError("RSS XML 格式受限")
            root = ET.fromstring(raw)
            results = []
            for elem in root.findall(".//item")[:50]:
                title = (elem.findtext("title") or "").strip()
                enclosure = elem.find("enclosure")
                enc_url = enclosure.attrib.get("url", "") if enclosure is not None else ""
                link_url = (elem.findtext("link") or "").strip()
                guid_url = (elem.findtext("guid") or "").strip()
                desc = (elem.findtext("description") or "")
                mag = ""
                for candidate_url in (enc_url, link_url, guid_url):
                    if candidate_url.startswith("magnet:"):
                        mag = candidate_url
                        break
                if not mag:
                    m = re.search(r"magnet:\?[^\s<>\"']+", desc)
                    if m:
                        mag = m.group(0)
                if not mag:
                    continue
                try:
                    boosted = boost_magnet(mag)
                except ServiceError:
                    continue
                size_raw = enclosure.attrib.get("length", "") if enclosure is not None else ""
                try:
                    size_val = int(size_raw) if size_raw else None
                except ValueError:
                    size_val = None
                cand = resource(
                    {"url": boosted, "note": title or meta["title"], "source": item["name"]},
                    "magnet",
                    meta,
                )
                if cand:
                    if size_val and size_val > 0:
                        cand["size"] = size_val
                    cand["tags"] = parse_release_tags(cand["filename"])
                    cand["supplement"] = "自定义 RSS"
                    results.append(cand)
            self._record_ok(item["id"])
            return results
        except Exception as exc:
            self._record_fail(item["id"], str(exc) if isinstance(exc, ServiceError) else type(exc).__name__)
            return []

    def _query_one(self, item, meta):
        if item.get("kind") == "rss":
            return self._query_rss(item, meta)
        query_text = meta.get("query") or meta.get("title") or ""
        params = {"t": "search", "q": query_text, "limit": "40"}
        if item.get("apikey"):
            params["apikey"] = item["apikey"]
        session = requests.Session()
        session.trust_env = False
        try:
            resp = session.get(item["url"], params=params, timeout=(4, 10))
            if resp.status_code != 200:
                raise ServiceError(f"HTTP {resp.status_code}")
            root = ET.fromstring(resp.text)
            if root.tag.lower().endswith("error"):
                raise ServiceError(root.attrib.get("description") or "Torznab 错误")
            results = []
            for elem in root.findall(".//item")[:40]:
                title = (elem.findtext("title") or "").strip()
                attrs = {}
                for attr in elem.findall(f"{{{TORZNAB_NS}}}attr"):
                    k = (attr.attrib.get("name") or "").lower()
                    if k:
                        attrs[k] = attr.attrib.get("value", "")
                enclosure = elem.find("enclosure")
                enc_url = enclosure.attrib.get("url", "") if enclosure is not None else ""
                link_url = (elem.findtext("link") or "").strip()
                mag = attrs.get("magneturl") or ""
                if not mag and enc_url.startswith("magnet:"):
                    mag = enc_url
                if not mag and link_url.startswith("magnet:"):
                    mag = link_url
                if not mag and attrs.get("infohash"):
                    ih = attrs["infohash"].strip()
                    if re.fullmatch(r"[A-Fa-f0-9]{40}", ih):
                        mag = "magnet:?" + urlencode([("xt", "urn:btih:" + ih.lower()), ("dn", title[:250])])
                if not mag:
                    continue
                try:
                    boosted = boost_magnet(mag)
                except ServiceError:
                    continue
                size_raw = attrs.get("size") or elem.findtext("size") or (enclosure.attrib.get("length", "") if enclosure is not None else "")
                try:
                    size_val = int(size_raw) if size_raw else None
                except ValueError:
                    size_val = None
                try:
                    seeders = int(attrs["seeders"]) if "seeders" in attrs else None
                except ValueError:
                    seeders = None
                try:
                    peers = int(attrs["peers"]) if "peers" in attrs else None
                except ValueError:
                    peers = None
                cand = resource(
                    {"url": boosted, "note": title or meta["title"], "source": item["name"]},
                    "magnet",
                    meta,
                )
                if cand:
                    if size_val and size_val > 0:
                        cand["size"] = size_val
                    if seeders is not None:
                        cand["seeders"] = max(0, seeders)
                    if peers is not None:
                        cand["peers"] = max(0, peers)
                    cand["tags"] = parse_release_tags(cand["filename"])
                    results.append(cand)
            self._record_ok(item["id"])
            return results
        except Exception as exc:
            self._record_fail(item["id"], str(exc) if isinstance(exc, ServiceError) else type(exc).__name__)
            return []

    def search_all(self, meta):
        now = time.time()
        with self.lock:
            active = [
                dict(x)
                for x in self._items
                if x.get("enabled", True) and self.health.get(x["id"], {}).get("cooldown_until", 0) <= now
            ]
        if not active:
            return []
        out = []
        seen = set()
        with ThreadPoolExecutor(max_workers=min(3, len(active)), thread_name_prefix="torznab") as ex:
            futures = [ex.submit(self._query_one, item, meta) for item in active]
            for f in as_completed(futures):
                for c in f.result():
                    if c["id"] not in seen:
                        seen.add(c["id"])
                        out.append(c)
        return out
