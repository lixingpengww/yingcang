"""qBittorrent 5 API and restart-safe, owned torrent -> NAS workflow."""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import requests
from media import magnet_info
from services import ServiceError, nas_root_for, safe_folder, validate_filename


def relative_file(value):
    if (not isinstance(value, str) or not value or '\\' in value or '\x00' in value
            or value.startswith('/') or any(x in {'', '.', '..'} for x in value.split('/'))):
        raise ServiceError('种子包含不安全的文件路径，已停止')
    for part in value.split('/'):
        validate_filename(part)
    return PurePosixPath(value).as_posix()


class QBittorrent:
    def __init__(self, config):
        self.base = config.get('qbittorrent_url', '').rstrip('/')
        self.username = config.get('qbittorrent_username', '')
        self.password = config.get('qbittorrent_password', '')
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers['Referer'] = self.base + '/'
        self.lock = threading.RLock()
        self.logged = False

    def request(self, path, data=None):
        if not self.base:
            raise ServiceError('磁力下载器尚未连接')
        with self.lock:
            try:
                for attempt in range(2):
                    if not self.logged:
                        auth = self.session.post(self.base + '/api/v2/auth/login',
                            data={'username':self.username, 'password':self.password}, timeout=(3, 8))
                        if not ((auth.status_code == 200 and auth.text.strip() == 'Ok.')
                                or (auth.status_code == 204 and bool(self.session.cookies))):
                            raise ServiceError('磁力下载器登录未成功，请检查后台连接')
                        self.logged = True
                    response = self.session.request('POST' if data is not None else 'GET',
                        self.base + '/api/v2/' + path, data=data, timeout=(3, 12))
                    if response.status_code in {401, 403} and attempt == 0:
                        self.logged = False
                        continue
                    if response.status_code >= 400:
                        raise ServiceError('磁力下载器没有完成请求（%s）' % response.status_code)
                    if response.headers.get('Content-Type', '').startswith('application/json'):
                        return response.json()
                    return response.text
            except (requests.RequestException, ValueError):
                raise ServiceError('暂时无法连接磁力下载器，请稍后重试') from None

    def info(self, infohash):
        data = self.request('torrents/info?hashes=' + infohash)
        return data[0] if data else None

    def files(self, infohash):
        return self.request('torrents/files?hash=' + infohash)

    def metadata(self, magnet):
        # qBittorrent 5.2+ can fetch metadata without adding a payload task.
        # Only accept magnets here, never arbitrary HTTP URLs to this API.
        parsed = magnet_info(magnet)
        raw = self.request('torrents/fetchMetadata', {'source':parsed['magnet']})
        info = raw.get('info') if isinstance(raw, dict) else None
        if not isinstance(info, dict):
            return {'status':'pending'}
        files = info.get('files')
        if not isinstance(files, list) or not 0 < len(files) <= 3000:
            raise ServiceError('种子文件清单为空或超过 3000 项')
        result = []
        for entry in files:
            if not isinstance(entry, dict):
                raise ServiceError('种子文件清单格式无效')
            name = relative_file(entry.get('path'))
            size = entry.get('length')
            if type(size) is not int or size < 0:
                raise ServiceError('种子文件大小无效')
            result.append({'name':name, 'size':size})
        total = sum(x['size'] for x in result)
        if total <= 0 or total > 90 * 1024 ** 3:
            raise ServiceError('种子超过当前缓存上限（90 GiB）或大小无效')
        # Do not return tracker URLs, webseeds, comments or credentials.
        return {'status':'ready', 'size':total, 'file_count':len(result),
            'files':result[:100], 'truncated':len(result)>100}

    def owned(self, job, info=None):
        info = info or self.info(job['torrent_hash'])
        if info is None or ('arthur-' + job['id']) not in [t.strip() for t in info.get('tags', '').split(',')]:
            raise ServiceError('下载器中没有找到本网页创建的任务，未操作其他任务')
        return info

    def stop(self, job):
        self.owned(job)
        self.request('torrents/stop', {'hashes':job['torrent_hash']})

    def start(self, job):
        self.owned(job)
        self.request('torrents/start', {'hashes':job['torrent_hash']})

    def add(self, job, savepath):
        info = magnet_info(job['candidate']['magnet'])
        existing = self.info(info['hash'])
        if existing:
            self.owned(job, existing)
            # A cancelled magnet may have been stopped before receiving metadata.
            # Resuming it here is safe only while no payload size is known.
            if not existing.get('size'):
                self.start(job)
            return
        result = self.request('torrents/add', {'urls':info['magnet'], 'savepath':savepath,
            'autoTMM':'false', 'useDownloadPath':'false', 'stopped':'false',
            'stopCondition':'MetadataReceived', 'contentLayout':'Original',
            'tags':'arthur-' + job['id'], 'upLimit':512 * 1024,
            'ratioLimit':0, 'seedingTimeLimit':0})
        accepted = (isinstance(result, dict) and result.get('success_count', 0) > 0
            and info['hash'] in result.get('added_torrent_ids', [])) or (isinstance(result, str) and result.strip() == 'Ok.')
        if not accepted:
            raise ServiceError('磁力链接未能加入下载器')

    def forget(self, job):
        self.owned(job)
        # File removal is separately constrained to our validated cache directory.
        self.request('torrents/delete', {'hashes':job['torrent_hash'], 'deleteFiles':'false'})

    def diagnostics(self, job):
        prefs = self.request('app/preferences')
        transfer = self.request('transfer/info')
        result = {'dht_enabled':bool(prefs.get('dht')), 'pex_enabled':bool(prefs.get('pex')),
            'dht_nodes':transfer.get('dht_nodes', 0), 'connection_status':transfer.get('connection_status', 'unknown'),
            'listen_port':prefs.get('listen_port'), 'torrent_present':False, 'trackers':[], 'notes':[]}
        info = self.info(job['torrent_hash']) if job.get('torrent_hash') else None
        if info is None:
            result['notes'].append('任务尚未加入下载器，或已经从下载器移除。')
            return result
        self.owned(job, info)
        result.update(torrent_present=True, state=info.get('state'), seeds=info.get('num_seeds', 0),
            peers=info.get('num_leechs', 0), size=info.get('size', 0), metadata_ready=bool(info.get('size')))
        for tracker in self.request('torrents/trackers?hash=' + job['torrent_hash']):
            url = tracker.get('url', '')
            host = urlparse(url).hostname
            if host:
                result['trackers'].append({'host':host, 'status':tracker.get('status'),
                    'peers':tracker.get('num_peers', 0), 'seeds':tracker.get('num_seeds', 0)})
        if job.get('status') in {'cancelled','failed','download_wait','export_wait'} or str(info.get('state','')).startswith(('stopped','paused')):
            result['notes'].append('任务已停止；读取诊断不会重启下载，Tracker 信息可能是停止前的状态。')
        if not result['dht_enabled']:
            result['notes'].append('DHT 未启用，缺少有效 Tracker 的磁力可能无法发现节点。')
        elif not result['dht_nodes']:
            result['notes'].append('DHT 当前尚未连入节点，需要核查下载器网络，不能直接判定没有做种者。')
        if result['connection_status'] == 'firewalled':
            result['notes'].append('下载器显示入站连接受限；仍可能通过主动连接下载，不等于资源失效。')
        if not result['trackers']:
            result['notes'].append('没有普通 Tracker，资源发现主要依赖 DHT 和节点交换。')
        elif not any(t['status'] == 2 for t in result['trackers']):
            result['notes'].append('当前没有报告正常工作的 Tracker，请结合 DHT 与任务是否停止判断。')
        if not result.get('seeds') and not result.get('peers'):
            result['notes'].append('尚未建立可传输连接；迅雷可能使用不同的资源发现或云端服务，不能据此推断公网种子必定有在线节点。')
        return result


class TorrentWorkflow:
    def __init__(self, config, downloader, openlist, update):
        self.config, self.qbit, self.openlist, self.update = config, downloader, openlist, update
        self.root = Path(config.get('torrent_cache', '/app/torrent-cache'))
        self.operation_lock = threading.RLock()

    def cache(self, job):
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,40}', job['id']):
            raise ServiceError('缓存任务编号无效')
        path = self.root / job['id']
        if path.is_symlink() or path.resolve().parent != self.root.resolve():
            raise ServiceError('缓存目录无效')
        return path

    def prepare(self, job):
        path = self.cache(job)
        path.mkdir(parents=True, exist_ok=True)
        info = magnet_info(job['candidate']['magnet'])
        self.update(job, torrent_hash=info['hash'], status='metadata', speed=0, error='',
            metadata_at=time.time(), progress=job.get('progress', 0), queue_note='',
            observed_downloaded=None, last_data_at=None, timeout_stage=None)
        hostpath = self.config['torrent_host_cache'].rstrip('/') + '/' + job['id']
        self.qbit.add(job, hostpath)

    def inventory(self, job, files):
        entries = []
        root = self.cache(job).resolve()
        for f in files:
            # A cached completed file remains part of the export manifest on
            # retry. is_seed describes completion, not a request to skip it.
            if f.get('priority', 1) == 0:
                continue
            name = relative_file(f['name'])
            if not (root / name).resolve().is_relative_to(root):
                raise ServiceError('种子路径越过缓存目录，已停止')
            size = int(f['size'])
            if size < 0:
                raise ServiceError('种子文件大小无效')
            entries.append({'name':name, 'size':size})
        if not entries or len(entries) > 3000:
            raise ServiceError('种子为空或文件数量超过 3000，请换一个版本')
        return entries

    def check_space(self, total, path, already=0):
        if total <= 0 or total > self.config.get('torrent_max_bytes', 90 * 1024 ** 3):
            raise ServiceError('种子超过当前缓存上限（90 GiB）或大小无效，已停止')
        available = shutil.disk_usage(path).free
        if total - already + 2 * 1024 ** 3 > available:
            raise ServiceError('亚瑟剩余缓存空间不足，等待前序转存完成或释放缓存', code='cache_space')

    def poll(self, job, *, allow_download=True, allow_export=True):
        if job['status'] == 'exporting':
            return self.poll_export(job)
        if job['status'] == 'export_wait':
            if allow_export:
                return self.begin_export(job)
            return
        info = self.qbit.info(job['torrent_hash'])
        # AddTorrentManager commits accepted magnets asynchronously.
        if info is None and job['status'] == 'metadata' and time.time() - job.get('metadata_at', 0) < 30:
            return
        info = self.qbit.owned(job, info)
        self.update(job, seeds=max(0, info.get('num_seeds', 0)), peers=max(0, info.get('num_leechs', 0)),
            waiting=info.get('state') in {'metaDL','stalledDL','queuedDL','forcedMetaDL'})
        if info.get('state') in {'error', 'missingFiles', 'unknown'}:
            self.qbit.stop(job)
            raise ServiceError('磁力下载器报告文件或磁盘错误，缓存已保留')
        if job['status'] == 'metadata':
            files = self.qbit.files(job['torrent_hash'])
            if not files:
                timeout = self.config.get('metadata_timeout_seconds', 600)
                if time.time() - job.get('metadata_at', time.time()) > timeout:
                    self.qbit.stop(job)
                    self.update(job, timeout_stage='metadata')
                    raise ServiceError('等待种子信息已超过 %g 分钟，任务已停止并保留记录；其他任务会继续。暂不能据此判断资源失效。' % (timeout / 60))
                return
            manifest = self.inventory(job, files)
            total = sum(x['size'] for x in manifest)
            if total <= 0 or total > self.config.get('torrent_max_bytes', 90 * 1024 ** 3):
                self.qbit.stop(job)
                raise ServiceError('种子超过当前缓存上限（90 GiB）或大小无效，已停止')
            # MetadataReceived normally stops the torrent. Repeat the owned stop
            # so old/retried jobs also wait for a payload slot after validation.
            self.qbit.stop(job)
            self.update(job, manifest=manifest, size=total, filename=info.get('name') or job['filename'],
                status='download_wait', metadata_ready_at=time.time(), speed=0, waiting=True, queue_note='')
            return
        if job['status'] == 'download_wait':
            if not allow_download:
                return
            try:
                self.check_space(job['size'], self.cache(job), int(info.get('downloaded', 0)))
            except ServiceError as exc:
                if exc.code == 'cache_space':
                    self.update(job, queue_note=str(exc))
                    return
                raise
            self.qbit.start(job)
            now = time.time()
            self.update(job, status='downloading', started_at=job.get('started_at') or now,
                last_data_at=now, observed_downloaded=int(info.get('downloaded', 0)),
                speed=0, waiting=False, queue_note='')
            return
        progress = float(info.get('progress', 0))
        now = time.time()
        received = max(0, int(info.get('downloaded', 0)))
        last_data = job.get('last_data_at')
        # last_activity can change due to tracker/metadata traffic. Observe actual
        # payload counters instead, and initialize old persisted jobs gently.
        if not last_data or received > (job.get('observed_downloaded') or 0):
            last_data = now
        self.update(job, progress=round(min(100, max(0, progress * 100)), 2),
            speed=max(0, info.get('dlspeed', 0)), eta=info.get('eta') if info.get('eta', 8640000) < 8640000 else None,
            seeds=info.get('num_seeds', 0), peers=info.get('num_leechs', 0),
            waiting=info.get('state') in {'stalledDL', 'queuedDL'}, last_data_at=last_data,
            observed_downloaded=received, downloaded_bytes=received)
        if progress >= 1 and not str(info.get('state', '')).startswith('checking'):
            self.qbit.stop(job)
            self.update(job, status='export_wait', progress=100, speed=0, waiting=True)
        elif (not str(info.get('state', '')).startswith('checking')
                and now - last_data > self.config.get('download_stall_seconds', 900)):
            self.qbit.stop(job)
            self.update(job, timeout_stage='download')
            raise ServiceError('持续 %g 分钟没有收到新的下载数据，任务已停止；缓存保留，其他任务会继续。' %
                (self.config.get('download_stall_seconds', 900) / 60))

    def begin_export(self, job):
        root = self.cache(job)
        for entry in job['manifest']:
            p = root / entry['name']
            if not p.is_file() or p.is_symlink() or p.stat().st_size != entry['size']:
                raise ServiceError('磁力缓存文件未核对成功，已保留缓存')
        label = safe_folder(job['title'])
        if job.get('year'):
            label += '（' + job['year'] + '）'
        label += ' [BT-' + job['torrent_hash'][:8] + '-' + job['id'][:4] + ']'
        attempt = int(job.get('export_attempt', 0)) + 1
        if attempt > 1:
            label += ' 重试' + str(attempt)
        destination = self.openlist.ensure_folder(nas_root_for(self.config, job.get("media_type", "movie")), label)
        if self.openlist.files(destination):
            raise ServiceError('NAS 保存目录已有内容，已保留原文件和缓存，请检查后重试')
        source = self.config['torrent_openlist_root'].rstrip('/') + '/' + job['id']
        names = sorted(set(x['name'].split('/')[0] for x in job['manifest']))
        # Persist intent before submission. A restart in this small window marks
        # the job failed rather than silently issuing another copy/overwrite.
        self.update(job, status='export_preparing', export_attempt=attempt, destination=destination,
            speed=0, progress=100, export_progress=0)
        tids = self.openlist.copy_many(source, destination, names)
        self.update(job, export_tasks=tids, status='exporting')

    def poll_export(self, job):
        tasks = [self.openlist.task(tid) for tid in job['export_tasks']]
        if any(t.get('state') in {4, 7} for t in tasks):
            raise ServiceError('转存 NAS 未完成，磁力缓存已保留，可重试转存')
        self.update(job, export_progress=sum(float(t.get('progress', 0)) for t in tasks) / len(tasks))
        if not all(t.get('state') == 2 for t in tasks):
            return
        directories = {}
        for entry in job['manifest']:
            path = PurePosixPath(entry['name'])
            parent = job['destination'] + ('' if str(path.parent) == '.' else '/' + str(path.parent))
            if parent not in directories:
                directories[parent] = {x['name']:x for x in self.openlist.files(parent)}
            found = directories[parent].get(path.name)
            if not found or found['is_dir'] or found['size'] != entry['size']:
                raise ServiceError('NAS 文件大小核对未通过，缓存已保留，请检查 NAS')
        self.update(job, status='complete', progress=100, export_progress=100, speed=0, eta=0,
            finished_at=time.time(), cache_retained=True, nas_verified=True)
        self.cleanup(job)

    def cleanup(self, job):
        if job.get('status') != 'complete' or not job.get('nas_verified') or not job.get('cache_retained'):
            return
        try:
            if self.qbit.info(job['torrent_hash']) is not None:
                self.qbit.forget(job)
            root = self.cache(job)
            # resolve/ownership checks are repeated immediately before deletion.
            if root.exists():
                shutil.rmtree(root)
            self.update(job, cache_retained=False)
        except (ServiceError, OSError):
            # NAS is verified; a cache cleanup problem must not hide that success.
            pass

    def discard(self, job):
        if job.get('status') not in {'failed','cancelled','removing'}:
            raise ServiceError('请先停止下载，再删除任务')
        root = self.cache(job)
        for tid in job.get('export_tasks', []):
            if self.openlist.task(tid).get('state') in {0, 1}:
                raise ServiceError('NAS 仍在转存，暂不清理亚瑟缓存，请等待转存结束')
        if job.get('torrent_hash'):
            info = self.qbit.info(job['torrent_hash'])
            if info is not None:
                self.qbit.owned(job, info)
                self.qbit.stop(job)
                self.qbit.forget(job)
        # The NAS destination is deliberately not part of this operation.
        if root.exists():
            if not root.is_dir():
                raise ServiceError('缓存路径不是任务目录，未删除')
            shutil.rmtree(root)
