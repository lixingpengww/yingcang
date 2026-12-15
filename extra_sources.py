"""Small, read-only public indexes. Only return candidates, never enqueue a job."""
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from itertools import zip_longest
from urllib.parse import urlencode

import requests

from indexers import boost_magnet
from media import resource
from services import normalize, ServiceError

CHANNELS = ('leoziyuan', 'yydf_hzl', 'taoxgzy', 'KaiPanshare', 'baicaoZY',
            'xiangnikanj', 'Panzi88com', 'kuakedongman', 'guoman4K')
ENDPOINTS = {
    'tvmaze': 'https://api.tvmaze.com/search/shows',
    'eztv': 'https://eztvx.to/api/get-torrents',
    'movie': 'https://apibay.org/q.php',
    'anime': 'https://mikanani.me/RSS/Search',
    'yts': 'https://yts.mx/api/v2/list_movies.json',
    'nyaa': 'https://nyaa.si/',
    'dmhy': 'https://share.dmhy.org/topics/rss/rss.xml',
    'knaben': 'https://api.knaben.org/v1',
}
NYAA_NS = 'https://nyaa.si/xmlns/nyaa'
_cache = OrderedDict()
_cooldown = {}
_lock = threading.Lock()
_SEASON = re.compile(r'\s*(?:第[一二三四五六七八九十百\d]+季|Season\s*\d+|S\d{1,2}(?:E\d+)?)$', re.I)


def _read(key, params):
    """Fixed HTTPS hosts, no cookies/redirects. Limit both cached bytes and response size."""
    cache_key = key, tuple(sorted(params.items()))
    now = time.monotonic()
    with _lock:
        saved = _cache.get(cache_key)
        if saved and now - saved[0] < 300:
            return saved[1]
        if _cooldown.get(key, 0) > now:
            raise ServiceError('上游暂时不可用')
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(ENDPOINTS[key], params=params, timeout=(3, 5),
                             allow_redirects=False, stream=True) as r:
                if r.status_code != 200:
                    raise ServiceError('上游响应异常')
                buf = bytearray()
                for chunk in r.iter_content(16384):
                    if len(buf) + len(chunk) > 512 * 1024 or time.monotonic() - now > 9:
                        raise ServiceError('响应超过限制')
                    buf.extend(chunk)
                raw = bytes(buf)
    except (requests.RequestException, ServiceError):
        with _lock:
            _cooldown[key] = time.monotonic() + 120
        raise
    with _lock:
        _cache[cache_key] = (now, raw)
        while len(_cache) > 16 or sum(len(e[1]) for e in _cache.values()) > 2 * 1024 * 1024:
            _cache.popitem(last=False)
    return raw


def _title(value):
    return _SEASON.sub('', re.sub(r'\s+(?:19|20)\d{2}$', '', value.strip())).strip()


def _number(v):
    s = str(v)
    return int(s) if re.fullmatch('[0-9]{1,15}', s) else None


def _candidate(meta, source, name, infohash, size, seeds=None, tv=False):
    if not isinstance(name, str) or not name.strip() or re.search(r'[\x00-\x1f]', name):
        return None
    if not isinstance(infohash, str) or not re.fullmatch('[0-9a-fA-F]{40}', infohash) or not int(infohash, 16):
        return None
    size = _number(size)
    if not size or not 1024**2 <= size <= 90 * 1024**3:
        return None
    url = boost_magnet('magnet:?' + urlencode({'xt': 'urn:btih:' + infohash, 'dn': name[:240]}))
    c = resource(dict(url=url, note=name, size=size, source=source), 'magnet', meta)
    if c:
        c.update(seeders=_number(seeds), media_type='tv' if tv else 'movie')
    return c


def _unique(rows, count):
    seen = {}
    for row in rows:
        if row:
            seen.setdefault(row['id'], row)
    return sorted(seen.values(), key=lambda r: -(r.get('seeders') or 0))[:count]


def movies(meta):
    title = _title(meta.get('original_title') or meta['title'])
    if len(normalize(title)) < 2:
        return []
    rows = json.loads(_read('movie', {'q': title, 'cat': '201,207,211'}))
    out = []
    for row in rows[:100]:
        if not isinstance(row, dict) or str(row.get('category')) not in ('201', '207', '211'):
            continue
        name = row.get('name')
        if not isinstance(name, str) or normalize(title) not in normalize(name):
            continue
        if re.fullmatch(r'[\w .-]+', title, re.ASCII):
            pattern = r'[\W_]+'.join(map(re.escape, re.findall('[A-Za-z0-9]+', title)))
            if not re.search(r'(?<![a-z0-9])' + pattern + r'(?![a-z0-9])', name, re.I):
                continue
        out.append(_candidate(meta, 'APIBay', name, row.get('info_hash'), row.get('size'), row.get('seeders')))
    return _unique(out, 18)


def series(meta):
    title = _title(meta.get('original_title') or meta['title'])
    if len(normalize(title)) < 2:
        return []
    matches = json.loads(_read('tvmaze', {'q': title}))
    exact = []
    for hit in matches[:10]:
        show = hit.get('show') or {}
        if normalize(show.get('name') or '') != normalize(title):
            continue
        if meta.get('year') and not (show.get('premiered') or '').startswith(str(meta['year'])):
            continue
        imdb = (show.get('externals') or {}).get('imdb') or ''
        if re.fullmatch(r'tt[0-9]{6,10}', imdb):
            exact.append(imdb[2:])
    if len(set(exact)) != 1:
        return []
    data = json.loads(_read('eztv', {'imdb_id': exact[0], 'limit': 100}))
    season = re.search(r'(?:第\s*([一二三四五六七八九十]|\d+)\s*季|(?:Season\s*|\bS)(\d{1,2}))',
                       meta.get('query', ''), re.I)
    wanted = None
    if season:
        s = season[1] or season[2]
        wanted = int(s) if s.isdigit() else '一二三四五六七八九十'.index(s) + 1
    out = []
    for row in (data.get('torrents') or [])[:100]:
        if not isinstance(row, dict) or _number(row.get('imdb_id')) != int(exact[0]):
            continue
        if wanted and _number(row.get('season')) != wanted:
            continue
        out.append(_candidate(meta, 'EZTV', row.get('title'), row.get('hash'),
                              row.get('size_bytes'), row.get('seeds'), tv=True))
    return _unique(out, 24)


def anime(meta):
    title = _title(meta['title'])
    if len(normalize(title)) < 2:
        return []
    raw = _read('anime', {'searchstr': title})
    if b'<!DOCTYPE' in raw or b'<!ENTITY' in raw or b'\0' in raw:
        raise ValueError('unexpected RSS declaration')
    root = ET.fromstring(raw)
    if root.tag != 'rss':
        raise ValueError('invalid feed')
    out = []
    for item in root.findall('./channel/item')[:100]:
        name = item.findtext('title') or ''
        link = item.findtext('link') or ''
        match = re.fullmatch(r'https://mikanani\.me/Home/Episode/([a-f0-9]{40})', link, re.I)
        enc = item.find('enclosure')
        if not match or enc is None or normalize(title) not in normalize(name):
            continue
        if not enc.get('url', '').lower().endswith('/' + match[1].lower() + '.torrent'):
            continue
        out.append(_candidate(meta, '蜜柑计划', name, match[1], enc.get('length'),
                              tv=not re.search(r'剧场版|劇場版|电影|Movie', name, re.I)))
    return _unique(out, 20)


def _post_json(key, payload):
    """Fixed HTTPS JSON POST endpoint with caching, cooldown, and 512 KiB size cap."""
    cache_key = key, json.dumps(payload, sort_keys=True, ensure_ascii=False)
    now = time.monotonic()
    with _lock:
        saved = _cache.get(cache_key)
        if saved and now - saved[0] < 300:
            return saved[1]
        if _cooldown.get(key, 0) > now:
            raise ServiceError('上游暂时不可用')
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.post(ENDPOINTS[key], json=payload, timeout=(3, 6),
                              allow_redirects=False, stream=True) as r:
                if r.status_code != 200:
                    raise ServiceError('上游响应异常')
                buf = bytearray()
                for chunk in r.iter_content(16384):
                    if len(buf) + len(chunk) > 512 * 1024 or time.monotonic() - now > 9:
                        raise ServiceError('响应超过限制')
                    buf.extend(chunk)
                raw = bytes(buf)
    except (requests.RequestException, ServiceError):
        with _lock:
            _cooldown[key] = time.monotonic() + 120
        raise
    with _lock:
        _cache[cache_key] = (now, raw)
        while len(_cache) > 16 or sum(len(e[1]) for e in _cache.values()) > 2 * 1024 * 1024:
            _cache.popitem(last=False)
    return raw


def _parse_human_size(text):
    m = re.search(r'(\d+(?:\.\d+)?)\s*(TiB|GiB|MiB|KiB|TB|GB|MB|KB|B)\b', str(text or ''), re.I)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    scale = {
        'b': 1, 'kb': 1000, 'kib': 1024, 'mb': 1000**2, 'mib': 1024**2,
        'gb': 1000**3, 'gib': 1024**3, 'tb': 1000**4, 'tib': 1024**4,
    }.get(unit, 1)
    return int(val * scale)


def yts(meta):
    """YTS.MX official JSON API: high-quality BluRay/WEB-DL movies with exact hashes and seeds."""
    title = _title(meta.get('original_title') or meta['title'])
    if len(normalize(title)) < 2:
        return []
    data = json.loads(_read('yts', {'query_term': title, 'limit': 10, 'sort_by': 'seeds'}))
    movies_list = ((data.get('data') or {}).get('movies')) if isinstance(data, dict) else []
    if not isinstance(movies_list, list):
        return []
    out = []
    wanted_year = str(meta.get('year') or '').strip()
    for mv in movies_list[:10]:
        if not isinstance(mv, dict):
            continue
        mv_title = str(mv.get('title_english') or mv.get('title') or '').strip()
        mv_year = str(mv.get('year') or '').strip()
        if normalize(title) not in normalize(mv_title) and normalize(mv_title) not in normalize(title):
            continue
        if wanted_year and mv_year and abs(int(mv_year) - int(wanted_year)) > 1:
            continue
        for tor in (mv.get('torrents') or [])[:6]:
            if not isinstance(tor, dict):
                continue
            q = str(tor.get('quality') or '').strip()
            t_type = str(tor.get('type') or '').strip().upper()
            codec = str(tor.get('video_codec') or '').strip()
            label = ' '.join(x for x in (mv_title, mv_year, q, t_type, codec) if x)
            out.append(_candidate(
                meta, 'YTS', label, tor.get('hash'),
                tor.get('size_bytes'), tor.get('seeds'), tv=False,
            ))
    return _unique(out, 18)


def nyaa(meta):
    """Nyaa.si public RSS: anime, J-drama, K-drama, and Chinese/English subbed releases."""
    title = _title(meta.get('original_title') or meta['title'])
    if len(normalize(title)) < 2:
        return []
    raw = _read('nyaa', {'page': 'rss', 'q': title, 'c': '0_0', 'f': '0'})
    if b'<!DOCTYPE' in raw or b'<!ENTITY' in raw or b'\0' in raw:
        raise ValueError('unexpected RSS declaration')
    root = ET.fromstring(raw)
    if root.tag != 'rss':
        raise ValueError('invalid feed')
    out = []
    norm_t = normalize(title)
    norm_cn = normalize(_title(meta.get('title') or ''))
    for item in root.findall('./channel/item')[:80]:
        name = (item.findtext('title') or '').strip()
        if not name:
            continue
        norm_name = normalize(name)
        if norm_t not in norm_name and (not norm_cn or norm_cn not in norm_name):
            continue
        infohash = (item.findtext(f'{{{NYAA_NS}}}infoHash') or '').strip()
        seeds = item.findtext(f'{{{NYAA_NS}}}seeders')
        size_bytes = _parse_human_size(item.findtext(f'{{{NYAA_NS}}}size') or '')
        if not infohash or not size_bytes:
            continue
        is_tv = bool(re.search(r'S\d{1,2}E\d{1,3}|EP?\d{1,3}|第\d+集|\[\d{2,3}\]|全\d+集', name, re.I)) or meta.get('media_type') == 'tv'
        out.append(_candidate(meta, 'Nyaa', name, infohash, size_bytes, seeds, tv=is_tv))
    return _unique(out, 20)


def dmhy(meta):
    """DMHY (动漫花园) public Chinese RSS: subbed anime and Asian dramas."""
    title = _title(meta.get('title') or '')
    if len(normalize(title)) < 2:
        return []
    raw = _read('dmhy', {'keyword': title})
    if b'<!DOCTYPE' in raw or b'<!ENTITY' in raw or b'\0' in raw:
        raise ValueError('unexpected RSS declaration')
    root = ET.fromstring(raw)
    if root.tag != 'rss':
        raise ValueError('invalid feed')
    out = []
    norm_t = normalize(title)
    for item in root.findall('./channel/item')[:60]:
        name = (item.findtext('title') or '').strip()
        if not name or norm_t not in normalize(name):
            continue
        enc = item.find('enclosure')
        if enc is None:
            continue
        enc_url = enc.get('url', '')
        m = re.search(r'xt=urn:btih:([0-9a-fA-F]{40})', enc_url)
        if not m:
            continue
        size = _number(enc.get('length')) or _parse_human_size(name)
        if not size:
            # Some DMHY feeds set length="0"; default fallback to 500 MiB estimated so it stays selectable
            size = 500 * 1024 * 1024
        is_tv = not re.search(r'剧场版|劇場版|电影|Movie', name, re.I)
        cand = _candidate(meta, '动漫花园', name, m.group(1), size, None, tv=is_tv)
        if cand and not _number(enc.get('length')):
            cand['size_estimated'] = True
        out.append(cand)
    return _unique(out, 18)


def knaben(meta):
    """Knaben public read-only JSON meta-search (aggregates 1337x, RARBG, RuTracker, TPB, Nyaa)."""
    title = _title(meta.get('original_title') or meta['title'])
    if len(normalize(title)) < 2:
        return []
    query = f"{title} {meta['year']}".strip() if meta.get('year') and meta.get('media_type') != 'tv' else title
    payload = {
        'query': query,
        'size': 40,
        'order_by': 'seeders',
        'order_direction': 'desc',
        'hide_unsafe': True,
        'hide_xxx': True,
    }
    data = json.loads(_post_json('knaben', payload))
    hits = data.get('hits') if isinstance(data, dict) else []
    if not isinstance(hits, list):
        return []
    out = []
    norm_t = normalize(title)
    for hit in hits[:40]:
        if not isinstance(hit, dict):
            continue
        name = str(hit.get('title') or '').strip()
        if not name or norm_t not in normalize(name):
            continue
        infohash = str(hit.get('hash') or '').strip()
        if not infohash:
            mag = str(hit.get('magnetUrl') or '')
            m = re.search(r'xt=urn:btih:([0-9a-fA-F]{40})', mag)
            infohash = m.group(1) if m else ''
        is_tv = bool(re.search(r'S\d{1,2}E\d{1,3}|S\d{1,2}\b|Season\s*\d+', name, re.I)) or meta.get('media_type') == 'tv'
        out.append(_candidate(
            meta, 'Knaben', name, infohash,
            hit.get('bytes'), hit.get('seeders'), tv=is_tv,
        ))
    return _unique(out, 20)


def verification_order(network, catalog, has_115, has_baidu):
    groups = []
    for provider, quota in [('quark', 25), ('115', 8 if has_115 else 0), ('baidu', 4 if has_baidu else 0)]:
        if not quota:
            continue
        rows = [c for c in network if c.get('kind') == 'share_link' and c.get('provider') == provider]
        # Main and additional channels both get a turn before the success cutoff.
        groups.append([v for pair in zip_longest([c for c in rows if not c.get('supplement')],
                                                  [c for c in rows if c.get('supplement')]) for v in pair if v][:quota])
    ordered = [v for batch in zip_longest(*groups) for v in batch if v]
    return ordered + catalog[:2]
