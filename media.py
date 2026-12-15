"""Small, bounded media catalog and resource normalization helpers."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests
from baidu import parse_baidu_share
from p115 import parse_115_share
from services import HTTP, ServiceError, quality, parse_share

PROVIDERS = {
    'quark': ('夸克', {'pan.quark.cn'}),
    'baidu': ('百度网盘', {'pan.baidu.com', 'yun.baidu.com'}),
    'aliyun': ('阿里云盘', {'www.aliyundrive.com', 'aliyundrive.com', 'www.alipan.com', 'alipan.com'}),
    'uc': ('UC 网盘', {'drive.uc.cn'}),
    '115': ('115 网盘', {'115.com', '115cdn.com', 'anxia.com'}),
    '123': ('123 云盘', {'www.123pan.com', '123pan.com', 'www.123865.com', 'www.123684.com', 'www.123912.com'}),
    'tianyi': ('天翼云盘', {'cloud.189.cn'}),
    'mobile': ('移动云盘', {'yun.139.com', 'caiyun.139.com'}),
    'pikpak': ('PikPak', {'mypikpak.com', 'www.mypikpak.com'}),
    'xunlei': ('迅雷云盘', {'pan.xunlei.com'}),
    'magnet': ('磁力 / BT', set()),
}
SOURCE_NAMES = {
    'labi': '蜡笔', 'zhizhen': '至臻', 'shandian': '闪电', 'duoduo': '多多',
    'muou': '木偶', 'hunhepan': '混合盘', 'pansearch': 'PanSearch', 'pan666': '云盘资源',
    'quark4k': '夸克 4K', 'quarkres': '夸克资源', 'quarktv': '夸克剧集', 'quarksoo': '夸克搜',
    'wanou': '玩偶', 'ouge': '欧歌', 'nyaa': 'Nyaa', 'thepiratebay': '海盗湾',
    'clxiong': '磁力熊', 'rrbt': '人人 BT', 'btbtlb': 'BT之家', 'cldi': '磁力帝',
    'clmao': '磁力猫', 'yunso': '云搜', 'yingso': '影搜', 'yunsou': '云搜 Pro',
    'meitizy': '美剧资源', 'diduan': '低端影视', 'huban': '虎斑', 'libvio': 'LIBVIO',
    'hdmoli': 'HDmoli', 'susu': '素素', 'zxzj': '在线之家', 'dyyjpro': '电影云集',
    'dyyj': '电影云集', 'kkv': 'KKV', 'jutoushe': '剧透社', 'aipan': '爱盘',
    'pan365': '盘365', 'buerchen': '布尔', 'woniu': '蜗牛', 'sopanya': '搜盘鸭',
    'dygang': '电影港', 'xiaoyu': '小宇', 'haitunsou': '海豚搜', 'miosou': '米欧搜',
    'lou1': '一楼', 'ikantv': '爱看TV', 'leso': '乐搜', 'erxiaopan': '二小盘',
    'hjzhencai': '海角珍藏', 'melost': '迷失', 'xiaozhang': '校长', '5266ys': '5266影视',
    'cyg': '次元狗',
    'Quark_Movies': 'TG·夸克影视', 'QuarkFree': 'TG·夸克免费', 'QukanMovie': 'TG·趣看影视',
    'Netdisk_Movies': 'TG·网盘影视', 'Aliyun_4K_Movies': 'TG·4K影视', 'AliyunDriveShare': 'TG·云盘分享',
    'yunpanuc': 'TG·UC云盘', 'NewQuarkyun': 'TG·新夸克', 'tgsearchers7': 'TG·网盘搜',
    'yunpanquark': 'TG·夸克资源', 'quark_res': 'TG·夸克合集', 'dianying4k': 'TG·4K电影',
    'SharePanFilms': 'TG·分享影视', 'ucquark': 'TG·UC夸克', 'gokuapan': 'TG·够夸盘',
    'PanjClub': 'TG·盘友社', 'Q66Share': 'TG·Q66分享', 'shareAliyun': 'TG·云盘库',
    'gotopan': 'TG·GoTo盘', 'douerpan': 'TG·豆儿盘', 'guangyapan_episode': 'TG·光雅剧集',
    'pan_guangya': 'TG·光雅盘', 'guangya_hdhive': 'TG·光雅影巢', 'movielover8888_film3': 'TG·影迷库',
    'Lsp115': 'TG·115精选', 'Channel_Shares_115': 'TG·115分享', 'vip115hot': 'TG·115热门',
    'regeng115': 'TG·115热更', 'gimy115iso': 'TG·115原盘',
    'Baidu_netdisk': 'TG·百度网盘', 'bdwpzhpd': 'TG·百度综合', 'baidyunpan': 'TG·百度云盘',
    'cilidianying': 'TG·磁力电影', 'ciliziyuanku': 'TG·磁力资源库', 'seedhub_pro': 'TG·SeedHub',
}

_SIZE_RE = re.compile(
    r'(?:^|[\s\[\(（【|·,/：:])(\d+(?:\.\d+)?)\s*(TB|TiB|GB|GiB|MB|MiB|T|G|M)(?=$|[\s\]\)）】|·,/，。;；+])',
    re.I,
)


def parse_size_bytes(text):
    """Best-effort extraction of media file/pack size in bytes from a release title or note."""
    if isinstance(text, (int, float)) and text > 0:
        return int(text)
    if not isinstance(text, str) or not text:
        return None
    best = 0
    for match in _SIZE_RE.finditer(text):
        raw_num, unit = match.group(1), match.group(2).upper()
        try:
            val = float(raw_num)
        except ValueError:
            continue
        if val <= 0:
            continue
        if unit in {'T', 'TB', 'TIB'}:
            if not 0.05 <= val <= 50:
                continue
            mult = 1024 ** 4 if unit == 'TIB' else 1000 ** 4
        elif unit in {'G', 'GB', 'GIB'}:
            # Avoid false positives like "4G" / "5G" network labels unless explicit GB/GiB or decimal.
            if unit == 'G' and '.' not in raw_num and val in {2, 3, 4, 5}:
                continue
            if not 0.05 <= val <= 5000:
                continue
            mult = 1024 ** 3 if unit == 'GIB' else 1000 ** 3
        else:
            if not 10 <= val <= 999999:
                continue
            mult = 1024 ** 2 if unit == 'MIB' else 1000 ** 2
        size = int(val * mult)
        if size > best:
            best = size
    return best or None


def magnet_info(value):
    if not isinstance(value, str) or len(value) > 12000 or any(ord(c) < 32 for c in value):
        raise ServiceError('磁力链接格式不正确')
    p = urlparse(value.strip())
    if p.scheme.lower() != 'magnet' or p.netloc or p.path:
        raise ServiceError('请输入 magnet:?xt=urn:btih: 开头的磁力链接')
    params = parse_qs(p.query)
    hashes = []
    for xt in params.get('xt', []):
        match = re.fullmatch(r'urn:btih:([a-fA-F0-9]{40}|[A-Za-z2-7]{32})', xt, re.I)
        if match:
            h = match[1]
            hashes.append(h.lower() if len(h) == 40 else base64.b32decode(h.upper()).hex())
    if len(set(hashes)) != 1:
        raise ServiceError('磁力链接需要一个有效的 BT infohash，暂只支持 BT v1 或混合种子')
    # Only permit ordinary public tracker schemes; discard arbitrary auxiliary URLs.
    clean = [('xt', 'urn:btih:' + hashes[0])]
    name = params.get('dn', [''])[0][:250]
    if name:
        clean.append(('dn', name))
    for tracker in params.get('tr', [])[:20]:
        t = urlparse(tracker)
        host = t.hostname or ''
        private = host in {'localhost','localhost.localdomain'} or host.endswith(('.local','.localhost'))
        try:
            private = private or not ipaddress.ip_address(host).is_global
        except ValueError:
            pass
        if t.scheme in {'udp', 'https', 'http', 'wss'} and host and not private and not t.username and not t.password:
            clean.append(('tr', tracker))
    # x.pe is intentionally not copied from untrusted search results.
    return {'hash': hashes[0], 'name': name, 'magnet': 'magnet:?' + urlencode(clean)}


def resource(link, provider, meta):
    # Some aggregators misclassify Quark or Baidu links under another provider.
    # Supported cloud shares keep the in-portal file picker instead of an external link.
    raw_host = urlparse(str(link.get('url', '')).strip()).hostname
    if raw_host == 'pan.quark.cn':
        provider = 'quark'
    elif raw_host in {'pan.baidu.com', 'yun.baidu.com'}:
        provider = 'baidu'
    elif raw_host in {'115.com', '115cdn.com', 'anxia.com'}:
        provider = '115'
    if provider not in PROVIDERS:
        return None
    url = str(link.get('url', '')).strip()
    kind = 'external'
    info = {}
    if provider == 'magnet':
        try:
            info = magnet_info(url)
            url = info['magnet']
        except ServiceError:
            return None
        kind = 'magnet'
    else:
        p = urlparse(url)
        if p.scheme not in {'http', 'https'} or p.hostname not in PROVIDERS[provider][1] or p.username or p.password:
            return None
        if provider == 'quark':
            try:
                sid, password = parse_share(url, str(link.get('password') or ''))
            except ServiceError:
                return None
            info.update(share_id=sid, password=password, root_fid='0', segments=[])
            kind = 'share_link'
        elif provider == 'baidu':
            try:
                surl, password, canonical = parse_baidu_share(url, str(link.get('password') or ''))
            except ServiceError:
                return None
            url = canonical
            info.update(share_id=surl, password=password, root_fid='/', segments=[])
            kind = 'share_link'
        elif provider == '115':
            try:
                scode, password, canonical = parse_115_share(url, str(link.get('password') or ''))
            except ServiceError:
                return None
            url = canonical
            info.update(share_id=scode, password=password, root_fid='0', segments=[])
            kind = 'share_link'
    raw_source = str(link.get('source') or '聚合搜索')[:100]
    source = SOURCE_NAMES.get(raw_source.removeprefix('plugin:'), raw_source.removeprefix('tg:'))
    label = re.sub(r'\s+', ' ', str(link.get('note') or info.get('name') or meta['title'])).strip()[:400]
    found_year = re.search(r'(?<!\d)((?:19|20)\d{2})(?!\d)', label)
    if meta.get('year') and found_year and found_year[1] != meta['year']:
        return None
    key = info.get('hash') or (provider + ':' + url.split('?')[0])
    code = (str(link.get('password') or '') or info.get('password', '')
        or parse_qs(urlparse(url).query).get('pwd', [''])[0]
        or parse_qs(urlparse(url).query).get('password', [''])[0])[:12]
    raw_size = link.get('size')
    exact_size = int(raw_size) if isinstance(raw_size, (int, float)) and raw_size > 0 else None
    parsed_size = exact_size or parse_size_bytes(str(raw_size or '') + ' ' + label)
    return {'id': hashlib.sha256(key.encode()).hexdigest()[:24], 'title': meta['title'],
        'year': meta.get('year', ''), 'poster': meta.get('poster', ''), 'filename': label,
        'size': parsed_size, 'size_estimated': bool(parsed_size and not exact_size),
        'quality': quality(label), 'kind': kind, 'provider': provider,
        'provider_name': PROVIDERS[provider][0], 'source': source, 'url': url,
        'access_code': code if (kind == 'external' or provider in {'baidu', '115'}) else '',
        'label': label, 'metadata': meta, **info}


def poster_url(value):
    p = urlparse(value)
    if (p.scheme != 'https' or not re.fullmatch(r'img\d*\.doubanio\.com', p.hostname or '')
            or p.port not in {None, 443} or p.username or p.password
            or not re.fullmatch(r'/view/photo/[A-Za-z0-9_/-]+\.(?:jpg|jpeg|png|webp)', p.path)
            or p.query or p.fragment):
        raise ServiceError('海报地址不受支持')
    return value


class MediaCatalog:
    def __init__(self, data):
        self.root = Path(data) / 'posters'
        self.root.mkdir(parents=True, exist_ok=True)
        self.http = HTTP()
        self.lock = threading.Lock()
        self.catalog = {}
        self.catalog_lock = threading.Lock()

    def poster(self, url):
        url = poster_url(url)
        key = hashlib.sha256(url.encode()).hexdigest()
        target = self.root / key
        # Limit concurrent image work and keep a hard upper bound on disk use.
        with self.lock:
            if target.exists() and time.time() - target.stat().st_mtime < 7 * 86400:
                return target, self.mime(target.read_bytes()[:16])
            try:
                with self.http.session().get(url, headers={'User-Agent':'Mozilla/5.0',
                        'Referer':'https://movie.douban.com/'}, stream=True, timeout=(5, 12), allow_redirects=False) as r:
                    if r.status_code != 200 or not r.headers.get('Content-Type', '').startswith('image/'):
                        raise ServiceError('海报暂时不可用')
                    body = bytearray()
                    for chunk in r.iter_content(32768):
                        body.extend(chunk)
                        if len(body) > 3 * 1024 ** 2:
                            raise ServiceError('海报图片过大')
                mime = self.mime(body)
                existing = sorted((p for p in self.root.iterdir() if p.is_file()), key=lambda p:p.stat().st_mtime)
                total = sum(p.stat().st_size for p in existing)
                while existing and total + len(body) > 64 * 1024 ** 2:
                    old = existing.pop(0)
                    total -= old.stat().st_size
                    old.unlink()
                temp = target.with_suffix('.tmp')
                temp.write_bytes(body)
                os.replace(temp, target)
                return target, mime
            except requests.RequestException:
                if target.exists():
                    return target, self.mime(target.read_bytes()[:16])
                raise ServiceError('海报暂时不可用') from None

    @staticmethod
    def mime(body):
        if body[:3] == b'\xff\xd8\xff':
            return 'image/jpeg'
        if body[:8] == b'\x89PNG\r\n\x1a\n':
            return 'image/png'
        if body[:4] == b'RIFF' and body[8:12] == b'WEBP':
            return 'image/webp'
        raise ServiceError('海报没有返回有效图片')

    def discover(self, kind='movie', force=False):
        if kind not in {'movie', 'tv'}:
            raise ServiceError('影片分类无效')
        with self.catalog_lock:
            return self._discover(kind, force)

    def _discover(self, kind, force):
        cached = self.catalog.get(kind)
        # Manual refresh bypasses the hourly cache, with a short upstream limit.
        if cached and time.time() - cached['at'] < (60 if force else 3600):
            return cached['data']
        try:
            data = self.http.json('GET', 'https://movie.douban.com/j/search_subjects',
                params={'type':kind, 'tag':'热门', 'sort':'recommend', 'page_limit':24, 'page_start':0},
                headers={'User-Agent':'Mozilla/5.0', 'Referer':'https://movie.douban.com/'})
            items = []
            for s in data.get('subjects', [])[:24]:
                try:
                    cover = poster_url(s.get('cover', ''))
                except ServiceError:
                    cover = ''
                items.append({'id':str(s.get('id', '')), 'title':str(s.get('title', ''))[:100],
                    'poster':cover, 'rating':str(s.get('rate', '')), 'kind':kind})
            if not items:
                raise ServiceError('影片目录暂时没有更新')
            result = {'items':items, 'source':'豆瓣热门', 'updated_at':time.time(), 'stale':False}
            self.catalog[kind] = {'at':time.time(), 'data':result}
            return result
        except ServiceError:
            if cached:
                return {**cached['data'], 'stale':True}
            raise
