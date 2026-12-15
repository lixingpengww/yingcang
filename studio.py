"""Persistent watchlist and a search-only curator; downloads remain explicit."""
from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import requests
from flask import Blueprint, jsonify, render_template, request

from services import ServiceError, normalize
from media import poster_url

SETTINGS = {
    'enabled': True, 'interval_hours': 6,
    'auto_rename': False, 'restore_disguised': True,
    'auto_write_nfo': True, 'auto_clean_cloud': False,
}
DOUBAN_DEFAULTS = {'uid': '', 'auto_sync': True, 'last_sync': 0, 'last_count': 0, 'last_error': ''}
DOUBAN_UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148'
EDIT_FIELDS = {'state','monitoring','manual_requested','next_check','last_checked','last_attempt',
    'search_id','summary','job_id','last_job_state','updated_at','quality','not_before','poster','check_return_state',
    'share_url','share_provider','share_code','auto_follow','synced_fids'}


def parse_douban_uid(raw):
    if not isinstance(raw, str):
        raise ServiceError('豆瓣 UID 格式无效')
    text = raw.strip()
    if not text:
        return ''
    if 'douban.com' in text:
        match = re.search(r'https?://[^\s<>]+', text)
        if not match:
            raise ServiceError('豆瓣主页链接格式无效')
        parsed = urlparse(match.group(0))
        if not parsed.hostname or not parsed.hostname.endswith('douban.com'):
            raise ServiceError('只支持豆瓣个人主页链接')
        m = re.search(r'/people/([A-Za-z0-9._-]{1,50})', parsed.path)
        if not m:
            raise ServiceError('无法从链接中提取豆瓣 UID，请检查主页地址')
        text = m.group(1)
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,50}', text):
        raise ServiceError('豆瓣 UID 只能包含字母、数字、点、下划线或短横线')
    return text


def fetch_douban_wish(uid, limit=40):
    uid = parse_douban_uid(uid)
    if not uid:
        raise ServiceError('请先填写豆瓣 UID')
    session = requests.Session()
    session.trust_env = False
    headers = {'User-Agent': DOUBAN_UA, 'Referer': 'https://m.douban.com/'}
    items = []
    try:
        resp = session.get(
            f'https://m.douban.com/rexxar/api/v2/user/{uid}/interests',
            params={'type': 'movie', 'status': 'mark', 'count': min(max(int(limit), 1), 50), 'start': 0},
            headers=headers,
            timeout=(6, 15),
        )
        if resp.status_code == 404:
            raise ServiceError('未找到该豆瓣用户，请确认 UID 是否正确')
        if resp.status_code == 200:
            data = resp.json()
            for entry in data.get('interests') or []:
                subj = entry.get('subject') or {}
                title = str(subj.get('title') or '').strip()
                if not title:
                    continue
                year = str(subj.get('year') or '').strip()
                if not re.fullmatch(r'(19|20)\d{2}', year):
                    year = ''
                mtype = 'tv' if (subj.get('type') == 'tv' or subj.get('subtype') == 'tv') else 'movie'
                pic = subj.get('pic') or {}
                poster = str(pic.get('normal') or pic.get('large') or '').strip()
                items.append({'title': title[:100], 'year': year, 'media_type': mtype, 'poster': poster})
            return items
    except ServiceError:
        raise
    except Exception:
        pass
    # Fallback to Douban public interests RSS feed
    try:
        rss = session.get(
            f'https://www.douban.com/feed/people/{uid}/interests',
            headers={'User-Agent': DOUBAN_UA},
            timeout=(6, 15),
        )
        if rss.status_code == 404:
            raise ServiceError('未找到该豆瓣用户，请确认 UID 是否正确')
        if rss.status_code == 200 and '<rss' in rss.text:
            root = ET.fromstring(rss.text)
            for node in root.findall('./channel/item'):
                raw_title = (node.findtext('title') or '').strip()
                if not raw_title.startswith('想看'):
                    continue
                title = raw_title[2:].strip()
                if not title:
                    continue
                items.append({'title': title[:100], 'year': '', 'media_type': 'movie', 'poster': ''})
                if len(items) >= limit:
                    break
            return items
    except ServiceError:
        raise
    except Exception:
        pass
    raise ServiceError('暂时无法读取豆瓣想看列表，请确认该账号的“想看”已设为公开可见')


class StudioStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS watch_items (
                    id TEXT PRIMARY KEY, identity TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL, year TEXT NOT NULL, media_type TEXT NOT NULL,
                    poster TEXT NOT NULL, quality TEXT NOT NULL, not_before REAL NOT NULL,
                    monitoring INTEGER NOT NULL DEFAULT 1, manual_requested INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL DEFAULT 'watching', created_at REAL NOT NULL,
                    updated_at REAL NOT NULL, next_check REAL NOT NULL, last_checked REAL,
                    last_attempt REAL, search_id TEXT, summary TEXT NOT NULL DEFAULT '{}',
                    job_id TEXT, last_job_state TEXT, check_return_state TEXT);
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT, title TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL, created_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS playback_progress (
                    path TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    parent_path TEXT NOT NULL DEFAULT '',
                    poster TEXT NOT NULL DEFAULT '',
                    media_type TEXT NOT NULL DEFAULT 'movie',
                    position REAL NOT NULL DEFAULT 0,
                    duration REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
            ''')
            try:
                db.execute('PRAGMA journal_mode=WAL')
            except sqlite3.OperationalError:
                pass
            cols = {r[1] for r in db.execute('PRAGMA table_info(watch_items)')}
            if 'check_return_state' not in cols:
                db.execute('ALTER TABLE watch_items ADD COLUMN check_return_state TEXT')
            if 'share_url' not in cols:
                db.execute("ALTER TABLE watch_items ADD COLUMN share_url TEXT NOT NULL DEFAULT ''")
            if 'share_provider' not in cols:
                db.execute("ALTER TABLE watch_items ADD COLUMN share_provider TEXT NOT NULL DEFAULT ''")
            if 'share_code' not in cols:
                db.execute("ALTER TABLE watch_items ADD COLUMN share_code TEXT NOT NULL DEFAULT ''")
            if 'auto_follow' not in cols:
                db.execute('ALTER TABLE watch_items ADD COLUMN auto_follow INTEGER NOT NULL DEFAULT 0')
            if 'synced_fids' not in cols:
                db.execute("ALTER TABLE watch_items ADD COLUMN synced_fids TEXT NOT NULL DEFAULT '[]'")
            db.execute('INSERT OR IGNORE INTO settings VALUES (1,?)', (json.dumps(SETTINGS),))
        os.chmod(self.path, 0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=5000')
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def decode(row):
        if row is None:
            return None
        value = dict(row)
        value['summary'] = json.loads(value['summary'])
        value['monitoring'] = bool(value['monitoring'])
        value['manual_requested'] = bool(value['manual_requested'])
        value['auto_follow'] = bool(value.get('auto_follow', 0))
        try:
            value['synced_fids'] = json.loads(value.get('synced_fids') or '[]')
        except ValueError:
            value['synced_fids'] = []
        value.pop('identity', None)
        return value

    def get(self, item_id):
        with self.connect() as db:
            item = self.decode(db.execute('SELECT * FROM watch_items WHERE id=?', (item_id,)).fetchone())
        if not item:
            raise ServiceError('片单项目不存在')
        return item

    def items(self):
        with self.connect() as db:
            return [self.decode(r) for r in db.execute('SELECT * FROM watch_items ORDER BY created_at DESC')]

    def add(self, values):
        title = values.get('title', '')
        year = values.get('year', '')
        media_type = values.get('media_type', 'movie')
        quality = values.get('quality', 'any')
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100:
            raise ServiceError('请输入一百字以内的片名')
        if not isinstance(year, str) or (year and not re.fullmatch(r'(19|20)\d{2}', year)):
            raise ServiceError('年份应为四位数字，也可以留空')
        if not isinstance(media_type,str) or not isinstance(quality,str) or media_type not in {'movie','tv'} or quality not in {'any','1080p','2160p'}:
            raise ServiceError('影片类型或画质偏好无效')
        not_before = values.get('not_before', 0)
        if type(not_before) not in {int,float} or not 0 <= not_before <= time.time()+366*86400:
            raise ServiceError('开始查找日期应在未来一年以内')
        poster = values.get('poster', '')
        if poster:
            try: poster = poster_url(poster)
            except (ServiceError, TypeError, ValueError): poster = ''
        identity = normalize(title) + ':' + year + ':' + media_type
        now = time.time()
        jid = secrets.token_urlsafe(12)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM watch_items WHERE identity=?', (identity,)).fetchone()
            if existing:
                return self.decode(existing), True
            if db.execute('SELECT count(*) FROM watch_items').fetchone()[0] >= 300:
                raise ServiceError('片单已达 300 项，请先整理已有项目')
            db.execute('''INSERT INTO watch_items
                (id,identity,title,year,media_type,poster,quality,not_before,created_at,updated_at,next_check)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                (jid,identity,title.strip(),year,media_type,poster or '',quality,not_before,now,now,max(now,not_before)))
        self.event(jid, title.strip(), 'added', '已加入片单，定时巡检只查找候选，下载由你确认')
        return self.get(jid), False

    def update(self, item_id, **values):
        if not values or set(values)-EDIT_FIELDS:
            raise ValueError('Unexpected watchlist fields')
        values['updated_at'] = time.time()
        if isinstance(values.get('summary'), dict):
            values['summary'] = json.dumps(values['summary'], ensure_ascii=False)
        if isinstance(values.get('synced_fids'), (list, tuple, set)):
            values['synced_fids'] = json.dumps(list(values['synced_fids'])[-300:], ensure_ascii=False)
        if 'auto_follow' in values:
            values['auto_follow'] = 1 if values['auto_follow'] else 0
        with self.connect() as db:
            db.execute('UPDATE watch_items SET '+','.join(k+'=?' for k in values)+' WHERE id=?',
                (*values.values(), item_id))

    def event(self, item_id, title, kind, message):
        with self.connect() as db:
            db.execute('INSERT INTO events(item_id,title,kind,message,created_at) VALUES(?,?,?,?,?)',
                (item_id, title, kind, message[:400], time.time()))
            db.execute('DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 1000)')

    def events(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 60')]

    def settings(self):
        with self.connect() as db:
            return {**SETTINGS, **json.loads(db.execute('SELECT value FROM settings WHERE id=1').fetchone()[0])}

    def configure(self, values):
        current = self.settings()
        enabled = values.get('enabled', current['enabled'])
        interval = values.get('interval_hours', current['interval_hours'])
        auto_rename = values.get('auto_rename', current['auto_rename'])
        restore_disguised = values.get('restore_disguised', current['restore_disguised'])
        auto_write_nfo = values.get('auto_write_nfo', current['auto_write_nfo'])
        auto_clean_cloud = values.get('auto_clean_cloud', current['auto_clean_cloud'])
        if (type(enabled) is not bool or type(interval) is not int or interval not in {1,6,12,24}
                or type(auto_rename) is not bool or type(restore_disguised) is not bool
                or type(auto_write_nfo) is not bool or type(auto_clean_cloud) is not bool):
            raise ServiceError('请选择有效的巡检与整理设置')
        result = {
            'enabled': enabled, 'interval_hours': interval,
            'auto_rename': auto_rename, 'restore_disguised': restore_disguised,
            'auto_write_nfo': auto_write_nfo, 'auto_clean_cloud': auto_clean_cloud,
        }
        with self.connect() as db:
            db.execute('UPDATE settings SET value=? WHERE id=1', (json.dumps(result),))
        return result

    def save_progress(self, path, title, position, duration=0, parent_path='', poster='', media_type='movie'):
        clean_path = str(path or '').strip()
        if not clean_path or len(clean_path) > 500 or '..' in clean_path.split('/') or '\\' in clean_path:
            raise ServiceError('播放路径无效')
        try:
            pos = max(0.0, float(position or 0))
            dur = max(0.0, float(duration or 0))
        except (TypeError, ValueError):
            raise ServiceError('播放进度数值无效') from None
        clean_title = str(title or Path(clean_path).name).strip()[:160]
        clean_parent = str(parent_path or (clean_path.rsplit('/', 1)[0] if '/' in clean_path else '')).strip()[:500]
        clean_poster = poster_url(poster) if poster else ''
        mtype = 'tv' if media_type == 'tv' else 'movie'
        now = time.time()
        with self.connect() as db:
            db.execute(
                '''INSERT OR REPLACE INTO playback_progress
                   (path, title, parent_path, poster, media_type, position, duration, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                (clean_path, clean_title, clean_parent, clean_poster, mtype, pos, dur, now),
            )
            db.execute(
                '''DELETE FROM playback_progress WHERE path NOT IN
                   (SELECT path FROM playback_progress ORDER BY updated_at DESC LIMIT 60)'''
            )
        return {'path': clean_path, 'title': clean_title, 'parent_path': clean_parent, 'poster': clean_poster,
                'media_type': mtype, 'position': pos, 'duration': dur, 'updated_at': now}

    def list_progress(self, limit=24):
        with self.connect() as db:
            rows = db.execute(
                'SELECT * FROM playback_progress ORDER BY updated_at DESC LIMIT ?',
                (min(max(int(limit), 1), 60),),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_progress(self, path):
        with self.connect() as db:
            db.execute('DELETE FROM playback_progress WHERE path=?', (str(path or ''),))

    def mcp_token(self):
        with self.connect() as db:
            row = db.execute('SELECT value FROM settings WHERE id=3').fetchone()
        if not row:
            return ''
        try:
            return str(json.loads(row[0]).get('token') or '')
        except ValueError:
            return ''

    def rotate_mcp_token(self, clear=False):
        token = '' if clear else ('yc_mcp_' + secrets.token_urlsafe(24))
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO settings(id, value) VALUES (3, ?)', (json.dumps({'token': token}),))
        return token

    def bind_follow(self, item_id, share_url='', share_provider='', share_code='', auto_follow=False):
        item = self.get(item_id)
        url = str(share_url or '').strip()
        if not url:
            self.update(item_id, share_url='', share_provider='', share_code='', auto_follow=False, synced_fids=[])
            self.event(item_id, item['title'], 'follow', '已解除连载分享目录绑定')
            return self.get(item_id)
        if len(url) > 1500 or any(ord(c) < 32 for c in url):
            raise ServiceError('分享链接格式无效')
        if share_provider not in {'quark', '115', 'baidu'}:
            raise ServiceError('连载追更仅支持夸克、115 或百度网盘分享')
        self.update(item_id, share_url=url, share_provider=share_provider,
            share_code=str(share_code or '').strip()[:12], auto_follow=bool(auto_follow))
        self.event(item_id, item['title'], 'follow', '已绑定连载追更分享目录' + ('（新集自动入队）' if auto_follow else '（发现新集后提醒）'))
        return self.get(item_id)

    def douban(self):
        with self.connect() as db:
            row = db.execute('SELECT value FROM settings WHERE id=2').fetchone()
        saved = json.loads(row[0]) if row else {}
        return {**DOUBAN_DEFAULTS, **saved}

    def save_douban(self, uid=None, auto_sync=None, **meta):
        current = self.douban()
        if uid is not None:
            current['uid'] = parse_douban_uid(uid)
            if not current['uid']:
                current['last_error'] = ''
        if auto_sync is not None:
            if type(auto_sync) is not bool:
                raise ServiceError('豆瓣自动同步开关无效')
            current['auto_sync'] = auto_sync
        for k in ('last_sync', 'last_count', 'last_error'):
            if k in meta:
                current[k] = meta[k]
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO settings(id, value) VALUES (2, ?)', (json.dumps(current, ensure_ascii=False),))
        return current

    def sync_douban(self, uid=None, auto_sync=None, trigger_check=True, limit=40):
        cfg = self.save_douban(uid=uid, auto_sync=auto_sync)
        target_uid = cfg['uid']
        if not target_uid:
            return {'douban': cfg, 'fetched': 0, 'added': 0, 'reused': 0}
        try:
            wishes = fetch_douban_wish(target_uid, limit=limit)
        except ServiceError as exc:
            cfg = self.save_douban(last_error=str(exc))
            raise
        added_items, reused = [], 0
        for entry in wishes:
            try:
                item, existed = self.add(entry)
                if existed:
                    reused += 1
                else:
                    added_items.append(item)
            except ServiceError:
                continue
        if trigger_check:
            for item in added_items[:10]:
                try:
                    self.action(item['id'], 'check')
                except ServiceError:
                    pass
        cfg = self.save_douban(last_sync=time.time(), last_count=len(wishes), last_error='')
        self.event(None, '豆瓣想看同步', 'douban', f'从豆瓣 UID {target_uid} 读取 {len(wishes)} 部想看，新增 {len(added_items)} 部')
        return {'douban': cfg, 'fetched': len(wishes), 'added': len(added_items), 'reused': reused}

    def action(self, item_id, action):
        item = self.get(item_id)
        if action == 'check':
            if item['state'] != 'checking':
                self.update(item_id, manual_requested=True, next_check=time.time())
        elif action == 'pause':
            self.update(item_id, monitoring=False, manual_requested=False, state='paused', search_id=None)
        elif action == 'resume':
            self.update(item_id, monitoring=True, manual_requested=False, state='watching', next_check=max(time.time(),item['not_before']))
        elif action == 'watched':
            self.update(item_id, monitoring=False, manual_requested=False, state='watched', search_id=None)
        elif action == 'remove':
            with self.connect() as db:
                db.execute('DELETE FROM watch_items WHERE id=?', (item_id,))
            self.event(item_id, item['title'], 'removed', '已移出片单；下载任务、网盘和 NAS 文件保留')
            return None
        else:
            raise ServiceError('片单操作无效')
        message={'check':'已安排单次资源巡检','pause':'已暂停后续巡检，已有下载继续',
            'resume':'已恢复资源巡检','watched':'已标记看过并停止巡检，影片文件保留'}[action]
        self.event(item_id, item['title'], action, message)
        return self.get(item_id)

    def link(self, item_id, job_id):
        item = self.get(item_id)
        self.update(item_id, job_id=job_id, last_job_state=None,state='downloading',manual_requested=False)
        self.event(item_id, item['title'], 'selected', '你已选择具体版本，已关联到下载任务')


def matches_quality(candidate, quality):
    if quality == 'any':
        return True
    label = (str(candidate.get('quality',''))+' '+str(candidate.get('filename',''))).lower()
    return bool(re.search(r'4k|2160', label) if quality=='2160p' else re.search(r'1080', label))


class StudioEngine:
    def __init__(self, store, begin_search, read_search, read_jobs):
        self.store, self.begin_search, self.read_search, self.read_jobs = store, begin_search, read_search, read_jobs
        self.guard = threading.Lock()
        self.last_tick = None
        self.error = ''

    def tick(self):
        if not self.guard.acquire(blocking=False):
            return
        try:
            self.last_tick = time.time()
            settings = self.store.settings()
            now = time.time()
            douban_cfg = self.store.douban()
            if douban_cfg.get('uid') and douban_cfg.get('auto_sync') and now - (douban_cfg.get('last_sync') or 0) >= 6 * 3600:
                try:
                    self.store.sync_douban(trigger_check=True)
                except Exception:
                    pass
            jobs = {j['id']:j for j in self.read_jobs()}
            items = self.store.items()
            for item in items:
                job = jobs.get(item.get('job_id'))
                if job and job['status'] != item.get('last_job_state'):
                    changes = {'last_job_state':job['status']}
                    if job['status']=='complete':
                        changes.update(state='watched' if item['state']=='watched' or item.get('check_return_state')=='watched'
                            else 'saved',monitoring=False,manual_requested=False,check_return_state=None)
                    elif job['status'] in {'failed','cancelled'} and item['state']=='downloading':
                        changes['state']='ready' if item['summary'].get('matching') else 'watching'
                    self.store.update(item['id'], **changes)
                    item.update(changes)
                    if job['status'] in {'complete','failed','cancelled'}:
                        self.store.event(item['id'],item['title'],'download',
                            {'complete':'已由下载后台核对并保存到 NAS','failed':'下载未完成，缓存与记录保留，请查看任务',
                             'cancelled':'下载已停止，可在任务中查看保留的缓存'}[job['status']])
                if item['state'] != 'checking':
                    continue
                result = self.read_search(item.get('search_id'))
                if result is None:
                    self.store.update(item['id'], state=item.get('check_return_state') or ('watching' if item['monitoring'] else 'paused'),
                        search_id=None,next_check=now+30,check_return_state=None)
                    continue
                if result['status']=='searching':
                    if now-(item.get('last_attempt') or now)>600:
                        self.finish_error(item,'本次搜索超过等待时间，可手动重新检查',settings)
                    continue
                if result['status']=='failed':
                    self.finish_error(item,result.get('error') or '资源搜索暂未完成',settings)
                    continue
                resources = result.get('candidates',[])
                filtered = [c for c in resources if matches_quality(c,item['quality'])]
                summary = {'total':len(resources),'matching':len(filtered),
                    'verified':sum(c.get('kind') in {'personal','share'} for c in filtered),
                    'magnets':sum(c.get('kind')=='magnet' for c in filtered),
                    'shares':sum(c.get('kind')=='share_link' for c in filtered),
                    'notices':[re.sub(r'https?://\S+','[链接]',str(n))[:200] for n in result.get('notices',[])[:3]]}
                identities=[str(c['id']) for c in filtered if c.get('id')][:200]
                summary.update(known_ids=identities,new_count=len(set(identities)-set(item['summary'].get('known_ids',[]))))
                state = item.get('check_return_state') or (('ready' if filtered else 'watching') if item['monitoring'] else 'paused')
                changes={'state':state,'summary':summary,'last_checked':now,'next_check':now+settings['interval_hours']*3600,
                    'check_return_state':None}
                meta=result.get('metadata') or {}
                if not item['poster'] and normalize(meta.get('title',''))==normalize(item['title']) and meta.get('poster'):
                    try:changes['poster']=poster_url(meta['poster'])
                    except (ServiceError,TypeError,ValueError):pass
                self.store.update(item['id'],**changes)
                self.store.event(item['id'],item['title'],'checked',
                    '找到 %s 个符合偏好的候选，其中 %s 个已核验文件；等待你选择版本' %
                    (summary['matching'],summary['verified']) if filtered else '本次没有符合偏好的候选，下次继续检查')
            # Only one background scan at a time; manual portal searches retain
            # the shared two-search limit. There is no download call here.
            items=self.store.items()
            if not any(x['state']=='checking' for x in items):
                due=next((x for x in reversed(items) if x['manual_requested'] or
                    (settings['enabled'] and x['monitoring'] and x['state'] not in {'saved','watched','paused','downloading'}
                     and x['next_check']<=now and x['not_before']<=now)),None)
                if due:
                    try:
                        sid=self.begin_search(due['title']+(' '+due['year'] if due['year'] else ''))
                    except ServiceError as exc:
                        if exc.code!='search_busy':self.finish_error(due,str(exc),settings)
                    else:
                        self.store.update(due['id'],state='checking',search_id=sid,manual_requested=False,last_attempt=now,
                            check_return_state=due['state'] if due['state'] in {'saved','watched'} else None)
                        self.store.event(due['id'],due['title'],'checking','正在搜索并核验资源，只生成候选，不自动下载')
            self.error=''
        finally:
            self.guard.release()

    def finish_error(self,item,message,settings):
        summary={**item['summary'],'error':message[:240]}
        self.store.update(item['id'],state=item.get('check_return_state') or ('needs_attention' if item['monitoring'] else 'paused'),summary=summary,
            manual_requested=False,search_id=None,last_checked=time.time(),next_check=time.time()+settings['interval_hours']*3600,
            check_return_state=None)
        self.store.event(item['id'],item['title'],'error',message)

    def select_search(self, item_id):
        if not self.guard.acquire(blocking=False):
            raise ServiceError('巡检状态正在更新，请稍后再试')
        try:
            item=self.store.get(item_id)
            previous=self.read_search(item.get('search_id'))
            if previous and previous['status'] in {'searching','complete'}:
                return item['search_id']
            sid=self.begin_search(item['title']+(' '+item['year'] if item['year'] else ''))
            self.store.update(item_id,state='checking',search_id=sid,manual_requested=False,last_attempt=time.time(),
                check_return_state=item['state'] if item['state'] in {'saved','watched'} else None)
            self.store.event(item_id,item['title'],'checking','按你的操作查找版本，下载仍需确认')
            return sid
        finally:
            self.guard.release()

    def run(self):
        while True:
            try:self.tick()
            except Exception as exc:self.error=type(exc).__name__
            time.sleep(5)


def register_studio(app, authenticated, store, engine, read_jobs, identify):
    bp=Blueprint('studio',__name__)

    @bp.get('/studio')
    def page():
        return render_template('index.html')

    @bp.get('/api/studio/state')
    @authenticated
    def state():
        return jsonify(items=store.items(),events=store.events(),settings=store.settings(),
            douban=store.douban(),jobs=read_jobs(),engine={'last_tick':engine.last_tick,'healthy':not bool(engine.error)},
            storage_mode='nas',selection_mode='manual')

    @bp.post('/api/studio/douban')
    @authenticated
    def douban_sync():
        body = request.get_json(silent=True) or {}
        uid = body.get('uid')
        auto_sync = body.get('auto_sync')
        do_sync = body.get('sync', True)
        trigger_check = bool(body.get('trigger_check', True))
        if do_sync:
            return jsonify(store.sync_douban(uid=uid, auto_sync=auto_sync, trigger_check=trigger_check))
        cfg = store.save_douban(uid=uid, auto_sync=auto_sync)
        return jsonify(douban=cfg, fetched=0, added=0, reused=0)

    @bp.post('/api/studio/items')
    @authenticated
    def add():
        item,reused=store.add(request.get_json(silent=True) or {})
        return jsonify(item=item,reused=reused)

    @bp.post('/api/studio/identify')
    @authenticated
    def identify_title():
        query=(request.get_json(silent=True) or {}).get('query','')
        if not isinstance(query,str) or not 1<=len(query.strip())<=100:
            raise ServiceError('请输入一百字以内的片名')
        return jsonify(metadata=identify(query.strip()))

    @bp.post('/api/studio/items/<item_id>/<action>')
    @authenticated
    def act(item_id,action):
        return jsonify(item=store.action(item_id,action),ok=True)

    @bp.post('/api/studio/check-all')
    @authenticated
    def check_all():
        selected=[i for i in store.items() if i['monitoring'] and i['state'] not in {'saved','watched','checking'}]
        for item in selected:store.action(item['id'],'check')
        return jsonify(queued=len(selected))

    @bp.post('/api/studio/items/<item_id>/search')
    @authenticated
    def versions(item_id):
        return jsonify(id=engine.select_search(item_id))

    @bp.post('/api/studio/settings')
    @authenticated
    def configure():
        return jsonify(settings=store.configure(request.get_json(silent=True) or {}))

    @bp.get('/api/studio/export')
    @authenticated
    def export():
        values=[{k:i.get(k) for k in ['title','year','media_type','poster','quality','not_before','monitoring','state']}
            for i in store.items()]
        response=jsonify(version=1,exported_at=time.time(),items=values,settings=store.settings())
        response.headers['Content-Disposition']='attachment; filename="watchlist.json"'
        return response

    app.register_blueprint(bp)
