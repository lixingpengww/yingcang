"""Small stage-aware queue policy; no downloader or filesystem side effects."""
import time

BT_ACTIVE = {'metadata', 'download_wait', 'downloading', 'export_wait', 'exporting'}
BAIDU_ACTIVE = {'download_wait', 'downloading', 'export_wait', 'exporting'}
WAITING = {'queued', 'download_wait', 'export_wait'}
METADATA_PARALLEL = 2


def is_bt(job):
    return job.get('engine') == 'qbittorrent'


def is_baidu_cache(job):
    return job.get('engine') == 'baidu'


def is_staged(job):
    return is_bt(job) or is_baidu_cache(job)


def fifo(jobs):
    # Records are persisted newest first. Reversing also handles older records
    # without timestamps, without changing their established order.
    return reversed(jobs)


def nas_busy(jobs):
    return any(j.get('status') in {'export_preparing', 'exporting'} if is_staged(j)
        else j.get('status') in {'preparing', 'saving', 'downloading'} for j in jobs)


def next_export(jobs):
    if nas_busy(jobs):
        return None
    return next((j for j in fifo(jobs) if (is_staged(j) and j.get('status') == 'export_wait')
        or (not is_staged(j) and j.get('status') == 'queued')), None)


def next_download(jobs):
    # One payload writer keeps disk reservations simple on this 1 GB router.
    # Metadata discovery and an existing NAS copy do not consume this slot.
    if any(is_staged(j) and j.get('status') == 'downloading' for j in jobs):
        return None
    return next((j for j in fifo(jobs) if is_staged(j) and j.get('status') == 'download_wait'), None)


def next_start(jobs):
    now = time.time()
    probes = sum(is_bt(j) and j.get('status') in {'preparing', 'metadata'} for j in jobs)
    baidu_preparing = any(is_baidu_cache(j) and j.get('status') in {'preparing', 'saving'} for j in jobs)
    nas = next_export(jobs)
    return next((j for j in fifo(jobs) if j.get('status') == 'queued' and (j.get('retry_after') or 0) <= now and
        ((is_bt(j) and probes < METADATA_PARALLEL)
         or (is_baidu_cache(j) and not baidu_preparing)
         or (not is_staged(j) and j is nas))), None)


def queue_details(job, jobs):
    status = job.get('status')
    if status == 'queued':
        if is_bt(job):
            count = sum(is_bt(j) and j.get('status') in {'preparing', 'metadata'} for j in jobs)
            reason = '等待种子信息探测名额（同时最多 2 项）' if count >= METADATA_PARALLEL else '等待开始种子信息探测'
        elif is_baidu_cache(job):
            busy = any(is_baidu_cache(j) and j.get('status') in {'preparing', 'saving'} for j in jobs)
            reason = '等待前一项百度转存完成' if busy else '等待准备百度网盘下载'
        else:
            reason = '等待 NAS 转存名额（同时 1 项）' if nas_busy(jobs) else '等待开始网盘下载'
    elif status == 'download_wait':
        chosen = next_download(jobs)
        if is_baidu_cache(job):
            reason = job.get('queue_note') or ('百度转存已就绪，等待前一项缓存下载完成' if not chosen or chosen['id'] != job['id']
                else '百度转存已就绪，正在检查亚瑟缓存空间')
        else:
            reason = job.get('queue_note') or ('种子信息已取得，等待前一项磁力下载' if not chosen or chosen['id'] != job['id']
                else '种子信息已取得，正在检查缓存空间')
    elif status == 'export_wait':
        chosen = next_export(jobs)
        if is_baidu_cache(job):
            reason = '百度下载已完成，等待 NAS 转存名额' if not chosen or chosen['id'] != job['id'] else '百度下载已完成，等待开始转存 NAS'
        else:
            reason = '磁力下载已完成，等待 NAS 转存名额' if not chosen or chosen['id'] != job['id'] else '下载已完成，等待开始转存 NAS'
    else:
        reason = ''
    return {'queue_reason': reason}
