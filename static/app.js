'use strict';
const $ = id => document.getElementById(id);
let csrf = '', signedIn = false, searchId = '', searchTimer, jobTimer, qrTimer, baiduQrTimer, p115QrTimer, inspectTimer, discoverTimer, discoverCheckedAt = 0;
let currentResults = [], currentJobs = [], sourceFilter = 'direct', sortMode = 'size_desc', jobFilter = 'all', discoverType = 'movie', addKind = 'magnet', pendingMagnet;
let fileBrowser = null, fileRequest = 0;
let magnetProbeTimer, magnetProbeTicket = 0;
let studioState = {items:[], events:[], settings:{enabled:true, interval_hours:6}, engine:{}}, watchFilter = 'all', pendingWatchPoster = '', activeWatchId = null;
let lastOffline115Dir = null, selectedBatchIds = new Set(), currentBatchFiles = [], libraryFilter = 'all', libraryItems = [], expandedBatches = new Set();
let expandedPacks = new Set(), packSelections = new Map(), packViewMode = new Map(), hasActiveSearch = false, nasDestination = '/NAS/影视/电影', nasTvDestination = '/NAS/影视/电视剧';
let detailMovie = null, followItem = null, librarySearch = '', currentViewName = 'discover', notifyConfig = {};
let playSession = null, continueItems = [], currentQrUrl = '';
function formatClock(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h > 0 ? h + ':' : '') + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
}
function applyTheme(mode) {
  const light = mode === 'light';
  document.documentElement.dataset.theme = light ? 'light' : 'dark';
  if ($('theme-toggle')) $('theme-toggle').textContent = light ? '夜间' : '日间';
  try { localStorage.setItem('yingcang_theme', light ? 'light' : 'dark'); } catch {}
}
applyTheme((() => { try { return localStorage.getItem('yingcang_theme') || 'dark'; } catch { return 'dark'; } })());
function openQrDialog(title, desc, url) {
  currentQrUrl = url;
  $('qr-dialog-title').textContent = title;
  $('qr-dialog-desc').textContent = desc;
  $('qr-dialog-url').textContent = url;
  $('qr-dialog-img').src = '/api/qr?text=' + encodeURIComponent(url);
  $('qr-dialog').showModal();
}
function formatNasPath(p) { return String(p || '').replace(/^\/+/, '').replaceAll('/', ' / '); }
const watchStateNames = {watching:'持续关注', checking:'正在巡检', ready:'待选版本', paused:'已暂停', saved:'已入库', watched:'已看', needs_attention:'需要检查', downloading:'下载入库中'};
const activeStates = ['queued', 'preparing', 'saving', 'metadata', 'download_wait', 'downloading', 'export_wait', 'export_preparing', 'exporting'];
const providerNames = {quark:'夸克', baidu:'百度', aliyun:'阿里', uc:'UC', '115':'115', '123':'123 云盘', tianyi:'天翼', mobile:'移动云盘', pikpak:'PikPak', xunlei:'迅雷', magnet:'磁力 / BT'};
const icons = {
  search:'M21 21l-4.4-4.4M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0',
  compass:'M16.5 7.5l-3 6-6 3 3-6 6-3ZM22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0',
  bookmark:'M6 3h12v18l-6-4-6 4V3',
  download:'M12 3v12m-4-4 4 4 4-4M4 16v5h16v-5',
  library:'M4 3v18M9 3v18M14 5l5-2 4 17-5 1-4-16Z',
  settings:'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8Zm-3-5h6l.6 3 2.4 1.4 2.9-.9 2.1 5-2.4 1.8v2.4L22 18l-3 4-2.7-1.5-2.5 1-1.8 2-4-2 .2-3-2-2-3-.5v-5l3-.6 1.5-2.4L7 4l2-1Z',
  film:'M3 3h18v18H3V3Zm4 0v18M17 3v18M3 8h4M3 16h4M17 8h4M17 16h4',
  plus:'M12 4v16M4 12h16', close:'m6 6 12 12M6 18 18 6',
  refresh:'M20 7V2l-4 4M4 17v5l4-4M20 7a9 9 0 0 0-15-3M4 17a9 9 0 0 0 15 3',
  layers:'m12 3 10 5-10 5L2 8l10-5Zm-10 9 10 5 10-5M2 16l10 5 10-5'
};
function el(tag, className = '', text) {
  const n = document.createElement(tag); if (className) n.className = className;
  if (text !== undefined) n.textContent = text; return n;
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  for (const [k,v] of Object.entries({viewBox:'0 0 24 24', fill:'none', stroke:'currentColor', 'stroke-width':'1.6', 'stroke-linecap':'round', 'stroke-linejoin':'round', 'aria-hidden':'true'})) svg.setAttribute(k,v);
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path'); p.setAttribute('d', icons[name] || icons.film); svg.append(p); return svg;
}
document.querySelectorAll('[data-icon]').forEach(n => n.append(icon(n.dataset.icon)));
function bytes(n) {
  if (n === null || n === undefined || !Number.isFinite(Number(n)) || Number(n) <= 0) return '大小待解析';
  n = Number(n); if (n >= 1e9) return (n / 1e9).toFixed(1) + ' GB';
  if (n >= 1e6) return (n / 1e6).toFixed(1) + ' MB'; return (n / 1e3).toFixed(0) + ' KB';
}
function eta(n) {
  if (!n || n < 0) return '计算中'; if (n >= 3600) return Math.floor(n / 3600) + ' 小时 ' + Math.ceil(n % 3600 / 60) + ' 分';
  return Math.max(1, Math.ceil(n / 60)) + ' 分钟';
}
function naturalCompare(a, b) {
  return String(a || '').localeCompare(String(b || ''), 'zh-CN', {numeric: true, sensitivity: 'base'});
}
function toast(text, actionLabel = '', actionFn = null) {
  const box = $('toast');
  if (actionLabel && typeof actionFn === 'function') {
    const inner = el('span', 'toast-inner');
    inner.append(el('span', '', text));
    const btn = el('button', 'toast-action', actionLabel);
    btn.type = 'button';
    btn.addEventListener('click', () => { box.hidden = true; actionFn(); });
    inner.append(btn);
    box.replaceChildren(inner);
  } else {
    box.textContent = text;
  }
  box.hidden = false; clearTimeout(toast.timer);
  toast.timer = setTimeout(() => box.hidden = true, actionLabel ? 6500 : 5000);
}
function showLogin() {
  signedIn = false; clearInterval(jobTimer); clearInterval(discoverTimer); clearTimeout(searchTimer); clearInterval(qrTimer); clearInterval(baiduQrTimer); clearInterval(p115QrTimer);
  if ($('mini-hud')) $('mini-hud').hidden = true;
  $('app-view').hidden = true; $('login-view').hidden = false;
}
async function api(path, data) {
  const options = {credentials:'same-origin', headers:{Accept:'application/json'}};
  if (data !== undefined) Object.assign(options, {method:'POST', body:JSON.stringify(data), headers:{...options.headers, 'Content-Type':'application/json', 'X-CSRF-Token':csrf}});
  const r = await fetch(path, options); let result;
  try { result = await r.json(); } catch { throw new Error('服务暂时没有响应，请稍后重试'); }
  if (r.status === 401) showLogin();
  if (!r.ok || result.error) {const error=new Error(result.error || '操作暂时没有完成');error.code=result.code;throw error;} return result;
}
function poster(url, title, lazy = true) {
  const fallback = () => { const n = el('div','poster poster-fallback'); n.setAttribute('aria-hidden','true'); n.append(icon('film')); return n; };
  if (!url || !/^https:\/\/img\d*\.doubanio\.com\//.test(url)) return fallback();
  const img = el('img','poster'); img.alt = title + '海报'; img.loading = lazy ? 'lazy' : 'eager';
  img.src = '/api/poster?url=' + encodeURIComponent(url); img.decoding = 'async';
  img.addEventListener('error', () => img.replaceWith(fallback()), {once:true}); return img;
}
function view(name, updateHash = true) {
  if (!['discover','watchlist','search','downloads','library'].includes(name)) name = 'discover';
  currentViewName = name;
  document.querySelectorAll('.view').forEach(n => n.hidden = n.id !== 'view-' + name);
  if ($('nav-search-btn')) $('nav-search-btn').hidden = !hasActiveSearch;
  const navName = (name === 'search' && !hasActiveSearch) ? 'discover' : name;
  document.querySelectorAll('[data-view]').forEach(n => { n.classList.toggle('active',n.dataset.view === navName); n.setAttribute('aria-current', n.dataset.view === navName ? 'page' : 'false'); });
  $('page-name').textContent = {discover:'发现影片',watchlist:'想看与追更',search:'搜片结果',downloads:'下载任务',library:'我的片库'}[name];
  $('page-kicker').textContent = {discover:'EXPLORE YOUR NEXT FILM',watchlist:'STORIES YOU WANT TO KEEP',search:'RESOURCE WORKSPACE · STAY & PICK MULTIPLE',downloads:'YOUR DOWNLOAD QUEUE',library:'YOUR HOME CINEMA'}[name];
  if (updateHash) history.replaceState(null,'','#' + name);
  if (name === 'library') loadLibrary();
  if (name === 'watchlist') refreshStudio().catch(() => {});
  if (name === 'search' && !hasActiveSearch && window.innerWidth > 700) $('movie-query').focus();
  updateMiniHud();
  window.scrollTo({top:0,behavior:'instant'});
}
function openlistBase() { return 'http://' + location.hostname + ':5244'; }
async function openDetailDialog(movie) {
  detailMovie = {...movie};
  $('detail-title').textContent = movie.title + (movie.year ? '（' + movie.year + '）' : '');
  $('detail-poster-wrap').replaceChildren(poster(movie.poster, movie.title, false));
  const badges = [];
  if (movie.rating) badges.push(el('span', 'badge amber', '豆瓣 ' + movie.rating));
  badges.push(el('span', 'badge neutral', movie.kind === 'tv' ? '电视剧' : '电影'));
  $('detail-badges').replaceChildren(...badges);
  $('detail-meta').textContent = '正在核对 NAS 片库与豆瓣详情…';
  $('detail-summary').textContent = '加载中…';
  $('detail-play-btn').hidden = true;
  $('detail-dialog').showModal();
  try {
    const q = new URLSearchParams({title: movie.title || '', id: movie.id || '', kind: movie.kind || 'movie'});
    const r = await api('/api/media/detail?' + q.toString());
    if (!$('detail-dialog').open || !detailMovie || detailMovie.title !== movie.title) return;
    detailMovie = {...detailMovie, year: r.year || movie.year || '', poster: movie.poster || r.poster || '', library_path: r.library_path || ''};
    if (detailMovie.year) $('detail-title').textContent = movie.title + '（' + detailMovie.year + '）';
    const nextBadges = [];
    if (r.in_library) nextBadges.push(el('span', 'badge', 'NAS 已入库 ✓'));
    if (r.rating || movie.rating) nextBadges.push(el('span', 'badge amber', '豆瓣 ' + (r.rating || movie.rating)));
    if (r.year) nextBadges.push(el('span', 'badge neutral', r.year));
    if (r.episodes_count) nextBadges.push(el('span', 'badge neutral', '共 ' + r.episodes_count + ' 集'));
    (r.genres || []).slice(0, 4).forEach(g => nextBadges.push(el('span', 'badge neutral', g)));
    $('detail-badges').replaceChildren(...nextBadges);
    $('detail-meta').textContent = (r.casts && r.casts.length) ? ('主演：' + r.casts.join(' / ')) : (r.in_library ? '该影片已保存在你的家庭 NAS 片库中' : '点下方即可跨多源搜索或加入想看片单');
    $('detail-summary').textContent = r.summary || '暂无剧情简介，可直接点击下方搜索网盘与磁力片源。';
    $('detail-play-btn').hidden = !(r.in_library && r.library_path);
  } catch {
    if ($('detail-dialog').open && detailMovie && detailMovie.title === movie.title) {
      $('detail-meta').textContent = '可直接搜索片源或加入想看片单';
      $('detail-summary').textContent = '暂未能拉取豆瓣剧情简介，不影响搜索与下载。';
    }
  }
}
function movieCard(movie, libraryItem = false) {
  const card = el('button','movie-card'); card.type = 'button';
  card.addEventListener('click', () => libraryItem ? openLibraryPlayer(movie) : openDetailDialog(movie));
  const wrap = el('div','poster-wrap'); wrap.append(poster(movie.poster,movie.title));
  if (movie.rating) wrap.append(el('span','rating',movie.rating));
  const overlay = el('div','poster-hover'), text = el('span','',libraryItem ? '播放 / 选文件' : '查看详情'); overlay.append(text); wrap.append(overlay);
  card.append(wrap,el('strong','movie-title',movie.title),el('span','movie-meta',libraryItem ? [movie.media_type === 'tv' ? '电视剧' : '电影', movie.year, movie.verified ? '已入库' : 'NAS 目录'].filter(Boolean).join(' · ') : (movie.kind === 'tv' ? '热门剧集' : '热门电影')));
  card.setAttribute('aria-label', movie.title + (libraryItem ? '，播放 NAS 文件' : '，查看详情与片源'));
  if (libraryItem) return card;
  const box = el('div','movie-card-box');
  const add = el('button','card-watch-btn'); add.type = 'button'; add.title = '加入想看片单'; add.setAttribute('aria-label', '将 ' + movie.title + ' 加入想看片单');
  add.append(icon('plus')); add.addEventListener('click', e => { e.stopPropagation(); openWatchDialog(movie); });
  box.append(card, add); return box;
}
async function searchSubtitlesForFile(fileItem, movie) {
  const box = $('play-subtitles-box');
  box.hidden = false;
  $('play-sub-title').textContent = '中文字幕候选 · ' + fileItem.name;
  $('play-sub-status').textContent = '正在公开字幕索引中匹配中文字幕…';
  $('play-sub-list').replaceChildren();
  box.scrollIntoView({behavior:'smooth', block:'nearest'});
  try {
    const r = await api('/api/subtitles/search', {filename: fileItem.name, title: movie.title || '', year: movie.year || ''});
    const items = r.items || [];
    if (!items.length) {
      $('play-sub-status').textContent = '暂未匹配到外挂字幕，可尝试其他片源或播放器内嵌字幕。';
      return;
    }
    $('play-sub-status').textContent = '找到 ' + items.length + ' 条字幕候选，点击即可保存为同名 .zh 字幕到 NAS 视频同目录';
    $('play-sub-list').replaceChildren(...items.map(sub => {
      const card = el('article', 'resource-card'), body = el('div', 'resource-body');
      card.append(el('span', 'service-icon quark', (sub.ext || 'srt').replace(/^\./, '').toUpperCase().slice(0, 3)));
      const nm = el('h3', 'resource-title', sub.name); nm.title = sub.name; body.append(nm);
      const meta = el('div', 'resource-meta');
      if (sub.lang) meta.append(el('span', 'badge', sub.lang));
      meta.append(el('span', 'badge neutral', (sub.ext || '.srt').toUpperCase()));
      if (sub.source) meta.append(el('span', '', '来源 · ' + sub.source));
      body.append(meta); card.append(body);
      const actions = el('div', 'resource-actions');
      const saveBtn = el('button', 'button primary small-button', '存到 NAS');
      saveBtn.addEventListener('click', async () => {
        saveBtn.disabled = true; saveBtn.textContent = '保存中…';
        try {
          const res = await api('/api/subtitles/save', {video_path: fileItem.path, url: sub.url, ext: sub.ext || 'srt'});
          saveBtn.className = 'button secondary small-button';
          saveBtn.textContent = '已保存 ✓';
          toast('字幕已保存到 NAS：' + res.filename);
        } catch (err) {
          toast(err.message);
          saveBtn.disabled = false; saveBtn.textContent = '存到 NAS';
        }
      });
      actions.append(saveBtn); card.append(actions);
      return card;
    }));
  } catch (err) {
    $('play-sub-status').textContent = err.message;
  }
}
function attachSubtitleTrack(videoEl, subPath) {
  videoEl.querySelectorAll('track').forEach(t => t.remove());
  if (!subPath) return;
  const track = document.createElement('track');
  track.kind = 'subtitles';
  track.srclang = 'zh';
  track.label = '中文字幕';
  track.default = true;
  track.src = '/api/library/subtitle?path=' + encodeURIComponent(subPath);
  videoEl.append(track);
  setTimeout(() => { if (videoEl.textTracks && videoEl.textTracks[0]) videoEl.textTracks[0].mode = 'showing'; }, 120);
}
function saveCurrentPlayProgress(force = false) {
  if (!playSession || playSession.currentIdx < 0) return;
  const v = $('play-video');
  if (v.hidden || !v.src || !Number.isFinite(v.currentTime) || v.currentTime < 3) return;
  const now = Date.now();
  if (!force && now - (playSession.lastSavedAt || 0) < 8000) return;
  playSession.lastSavedAt = now;
  const f = playSession.files[playSession.currentIdx];
  if (!f) return;
  api('/api/playback/progress', {
    path: f.path,
    title: playSession.movie.title + (playSession.files.length > 1 ? (' · ' + f.name) : ''),
    parent_path: playSession.movie.path,
    poster: playSession.movie.poster || '',
    media_type: playSession.movie.media_type || 'movie',
    position: Math.floor(v.currentTime),
    duration: Number.isFinite(v.duration) ? Math.floor(v.duration) : 0,
  }).catch(() => {});
}
function playFileAt(idx, resumeSec = 0) {
  if (!playSession || idx < 0 || idx >= playSession.files.length) return;
  const f = playSession.files[idx];
  if (f.is_strm) { toast('STRM 文件请复制地址交给 Infuse / Kodi 播放'); return; }
  playSession.currentIdx = idx;
  playSession.lastSavedAt = 0;
  const streamUrl = openlistBase() + f.stream_path;
  const v = $('play-video');
  v.src = streamUrl;
  v.hidden = false;
  v.playbackRate = Number($('play-speed').value || 1);
  // Auto-match subtitle in same NAS folder by filename stem
  const stem = f.name.replace(/\.[^.]+$/, '').toLowerCase();
  const matchedSub = playSession.subtitles.find(s => s.name.toLowerCase().startsWith(stem)) || playSession.subtitles[0] || null;
  $('play-sub-select').value = matchedSub ? matchedSub.path : '';
  attachSubtitleTrack(v, matchedSub ? matchedSub.path : '');
  const saved = resumeSec || (continueItems.find(x => x.path === f.path)?.position || 0);
  if (saved > 5) {
    v.addEventListener('loadedmetadata', () => {
      if (v.duration && saved < v.duration - 15) {
        v.currentTime = saved;
        toast('已为你续播至 ' + formatClock(saved));
      }
    }, {once: true});
  }
  $('play-controls').hidden = false;
  $('play-now-label').textContent = '正在播放：' + f.name;
  $('play-prev-btn').disabled = idx <= 0;
  $('play-next-btn').disabled = idx >= playSession.files.length - 1;
  $('play-qr-btn').hidden = false;
  v.play().catch(() => {});
}
async function openLibraryPlayer(movie, autoPlayPath = null, resumePos = 0) {
  $('play-title').textContent = movie.title + (movie.year ? '（' + movie.year + '）' : '');
  $('play-video').pause(); $('play-video').removeAttribute('src'); $('play-video').hidden = true;
  $('play-video').querySelectorAll('track').forEach(t => t.remove());
  $('play-controls').hidden = true; $('play-qr-btn').hidden = true;
  $('play-subtitles-box').hidden = true; $('play-sub-list').replaceChildren();
  $('play-list').replaceChildren(); $('play-status').textContent = '正在读取 NAS 目录中的视频文件…';
  $('play-openlist').href = openlistBase() + movie.path.split('/').map(encodeURIComponent).join('/');
  playSession = null;
  $('play-dialog').showModal();
  try {
    const r = await api('/api/library/files?path=' + encodeURIComponent(movie.path));
    const files = (r.files || []).sort((a, b) => naturalCompare(a.name, b.name));
    const subs = (r.subtitles || []).filter(s => ['.srt', '.vtt'].includes(s.ext));
    if (!files.length) { $('play-status').textContent = '该目录暂未发现常见视频文件，可点下方 OpenList 浏览。'; return; }
    playSession = {movie, files, subtitles: subs, currentIdx: -1, lastSavedAt: 0};
    $('play-sub-select').replaceChildren(
      el('option', '', '无外挂字幕'),
      ...subs.map(s => { const o = el('option', '', s.name); o.value = s.path; return o; }),
    );
    $('play-sub-select').options[0].value = '';
    $('play-status').textContent = '共 ' + files.length + ' 个文件' + (subs.length ? (' · 已发现 ' + subs.length + ' 个外挂字幕（网页播放自动加载）') : '') + ' · 支持续播与倍速';
    $('play-list').replaceChildren(...files.map((f, idx) => {
      const card = el('article','resource-card'), body = el('div','resource-body');
      card.append(el('span','service-icon ' + (f.is_strm ? 'quark' : 'magnet'), f.is_strm ? 'S' : '播'));
      body.append(el('h3','resource-title',f.name));
      const meta = el('div','resource-meta');
      if (f.is_strm) meta.append(el('span','badge','STRM 秒播'));
      else meta.append(el('span','',bytes(f.size)));
      const prog = continueItems.find(x => x.path === f.path);
      if (prog && prog.position > 5) meta.append(el('span','badge amber','看到 ' + formatClock(prog.position)));
      (f.tags || []).forEach(t => meta.append(el('span','badge',t)));
      body.append(meta); card.append(body);
      const streamUrl = openlistBase() + f.stream_path;
      const actions = el('div','resource-actions');
      if (!f.is_strm) {
        const webPlay = el('button','button primary', prog && prog.position > 5 ? '继续播放' : '网页播放');
        webPlay.addEventListener('click', () => playFileAt(idx, prog ? prog.position : 0));
        const pot = el('a','button secondary','PotPlayer'); pot.href = 'potplayer://' + streamUrl;
        const vlc = el('a','text-button','VLC'); vlc.href = 'vlc://' + streamUrl;
        const infuse = el('a','text-button','Infuse'); infuse.href = 'infuse://x-callback-url/play?url=' + encodeURIComponent(streamUrl);
        const subBtn = el('button','text-button','找中文字幕');
        subBtn.addEventListener('click', () => searchSubtitlesForFile(f, movie));
        const qrBtn = el('button','text-button','扫码播');
        qrBtn.addEventListener('click', () => openQrDialog('扫码播放 · ' + f.name, '使用手机 / 电视播放器扫码直接播放原画直链', streamUrl));
        const copy = el('button','text-button','复制直链');
        copy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(streamUrl); toast('播放直链已复制'); } catch { toast(streamUrl); } });
        actions.append(webPlay, pot, vlc, infuse, subBtn, qrBtn, copy);
      } else {
        const copy = el('button','button secondary','复制 STRM 地址');
        copy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(streamUrl); toast('STRM 地址已复制，可直接交给 Infuse / Kodi 扫描'); } catch { toast(streamUrl); } });
        actions.append(copy);
      }
      card.append(actions); return card;
    }));
    if (autoPlayPath) {
      const targetIdx = files.findIndex(x => x.path === autoPlayPath);
      if (targetIdx >= 0) playFileAt(targetIdx, resumePos);
    }
  } catch (error) { $('play-status').textContent = error.message; }
}
async function loadDiscover(force=false) {
  const type = discoverType; $('discover-empty').hidden = true;
  $('refresh-discover').disabled = true;
  if (!$('discover-grid').childElementCount) for (let i=0;i<12;i++) $('discover-grid').append(el('div','poster-skeleton'));
  try {
    const result = await api('/api/discover?type=' + type + (force ? '&refresh=1' : '')); if (type !== discoverType) return;
    discoverCheckedAt = Date.now();
    $('discover-grid').replaceChildren(...result.items.map(m => movieCard(m)));
    $('hero-posters').replaceChildren(...result.items.slice(0,3).map(m => poster(m.poster,m.title,false)));
    const updated = new Date(result.updated_at * 1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
    $('discover-description').textContent = result.source + ' · 更新于 ' + updated + (result.stale ? ' · 上游暂不可用，显示缓存' : '') + ' · 热门推荐，下载版本需另行核验';
  } catch (error) { $('discover-grid').replaceChildren(); $('discover-empty').hidden = false; $('discover-description').textContent = error.message; }
  finally { $('refresh-discover').disabled = false; }
}
function providerIcon(c) {
  const p = c.provider || 'quark'; return el('span','service-icon ' + (p === '115' ? 'p115' : p),{quark:'夸',baidu:'百',aliyun:'阿',uc:'UC',magnet:'BT','115':'115','123':'123'}[p] || (c.provider_name || '盘').slice(0,1));
}
function sizeLabel(n, estimated = false) {
  if (n === null || n === undefined || !Number.isFinite(Number(n)) || Number(n) <= 0) return '';
  return (estimated ? '约 ' : '') + bytes(n);
}
async function queue(c, button) {
  button.disabled = true;
  try {
    const r = await api('/api/download',{candidate_id:c.id, ...(activeWatchId ? {watch_id:activeWatchId} : {})}); c.existing_job = r.job.id;
    const matchInResults = currentResults.find(x => x.id === c.id);
    if (matchInResults) matchInResults.existing_job = r.job.id;
    if ($('confirm-dialog').open) $('confirm-dialog').close();
    button.className = 'button secondary';
    button.textContent = '已入队 ✓';
    button.disabled = false;
    await refreshJobs(); refreshStudio().catch(() => {});
    if (!$('view-search').hidden) renderResults();
    updateBatchBar();
    toast(r.reused ? '这个版本已在下载记录中，可继续挑选其他片源' : '已加入下载队列，可继续挑选其他片源', '查看任务 →', () => { if ($('files-dialog').open) $('files-dialog').close(); view('downloads'); });
  } catch (error) { toast(error.message); button.disabled = false; }
}
function confirmMagnet(c, preloaded = null) {
  pendingMagnet = c; lastOffline115Dir = null;
  $('confirm-info').replaceChildren(el('strong','',c.filename),el('p','muted small',c.provider_name + ' · ' + c.source + (c.size ? ' · ' + bytes(c.size) : '')));
  clearTimeout(magnetProbeTimer);magnetProbeTicket++;$('magnet-files').replaceChildren();
  if (preloaded && preloaded.status === 'ready') {
    $('magnet-file-status').textContent = '已从种子解析 ' + preloaded.file_count + ' 个文件，共 ' + bytes(preloaded.size) + '。确认后才开始下载。';
    $('magnet-files').replaceChildren(...preloaded.files.map(f => el('li','',f.name + ' · ' + bytes(f.size))));
    if (preloaded.truncated) $('magnet-files').append(el('li','muted','这里只展示前 100 项；下载仍包含整个种子。'));
    $('check-magnet-files').disabled = true;
  } else {
    $('magnet-file-status').textContent = (typeof c.seeders === 'number' ? '索引记录 ' + c.seeders + ' 人做种，实际连接情况可能变化。' : '暂未获取做种数。') + '可先读取文件清单，再选择本地下载或 115 离线。';
    $('check-magnet-files').disabled = false;
  }
  $('confirm-error').textContent = ''; $('confirm-download').disabled = false; $('confirm-115-offline').disabled = false; $('open-115-offline-dir').hidden = true; $('confirm-dialog').showModal();
}
async function checkMagnetFiles(){
  if(!pendingMagnet)return;
  const candidate=pendingMagnet,ticket=++magnetProbeTicket;clearTimeout(magnetProbeTimer);$('check-magnet-files').disabled=true;
  const started=Date.now();
  async function poll(){
    if(ticket!==magnetProbeTicket || !$('confirm-dialog').open)return;
    $('magnet-file-status').textContent='正在联系节点读取文件清单，尚未下载影片…';
    try{
      const r=await api('/api/magnets/'+candidate.id+'/metadata',{});
      if(ticket!==magnetProbeTicket || !$('confirm-dialog').open)return;
      if(r.status==='ready'){
        $('magnet-file-status').textContent='已取得 '+r.file_count+' 个文件，共 '+bytes(r.size)+'。只有确认加入队列后才下载。';
        $('magnet-files').replaceChildren(...r.files.map(f=>el('li','',f.name+' · '+bytes(f.size))));
        if(r.truncated)$('magnet-files').append(el('li','muted','这里只展示前 100 项；下载仍包含整个种子。'));
        $('check-magnet-files').disabled=false;return;
      }
      if(r.status==='timeout' || Date.now()-started>120000){$('magnet-file-status').textContent=r.message || '两分钟内尚未取得文件清单。可稍后再检查，或确认加入后台队列继续等待。';$('check-magnet-files').disabled=false;return;}
      magnetProbeTimer=setTimeout(poll,3000);
    }catch(error){if(ticket!==magnetProbeTicket)return;$('magnet-file-status').textContent=error.message;$('check-magnet-files').disabled=false;}
  }
  await poll();
}
function updateBatchBar() {
  const selectable = currentBatchFiles.filter(c => ['share','personal'].includes(c.kind) && !c.existing_job);
  $('batch-bar').hidden = selectable.length < 2;
  const count = selectedBatchIds.size;
  $('batch-select-all').checked = selectable.length > 0 && count === selectable.length;
  $('batch-select-all').indeterminate = count > 0 && count < selectable.length;
  $('batch-download-btn').disabled = count === 0;
  $('batch-download-btn').textContent = '批量下载已选 (' + count + ' 集)';
  if ($('batch-download-all-btn')) {
    $('batch-download-all-btn').disabled = selectable.length === 0;
    $('batch-download-all-btn').textContent = '一键全下 (' + selectable.length + ' 集)';
  }
}
function setupBatchFiles(files, suggestedFolder = '') {
  currentBatchFiles = files || [];
  selectedBatchIds = new Set();
  if (suggestedFolder && !['分享根目录','我的夸克','我的 115','我的百度网盘','亚瑟离线下载'].includes(suggestedFolder)) {
    $('batch-folder-name').value = suggestedFolder;
  } else if (currentBatchFiles[0]?.title) {
    $('batch-folder-name').value = currentBatchFiles[0].title + (currentBatchFiles[0].year ? '（' + currentBatchFiles[0].year + '）' : '');
  } else {
    $('batch-folder-name').value = '';
  }
  updateBatchBar();
}
function resourceCard(c, selectable = false) {
  const card = el('article','resource-card'), body = el('div','resource-body');
  if (selectable && ['share','personal'].includes(c.kind) && !c.existing_job) {
    const ck = el('input','batch-check'); ck.type = 'checkbox'; ck.checked = selectedBatchIds.has(c.id); ck.setAttribute('aria-label', '选择 ' + c.filename);
    ck.addEventListener('change', () => { if (ck.checked) selectedBatchIds.add(c.id); else selectedBatchIds.delete(c.id); updateBatchBar(); });
    card.append(ck);
  }
  card.append(providerIcon(c));
  const title = el('h3','resource-title',c.filename); title.title = c.filename; body.append(title);
  const meta = el('div','resource-meta'); meta.append(el('span','',c.provider_name || '夸克'), el('span','', '来源 · ' + c.source));
  const effSize = c.total_size || c.size;
  if (effSize) meta.append(el('span','badge size-pill',sizeLabel(effSize, !!c.size_estimated && !c.total_size)));
  if (c.quality && c.quality !== '未标注') meta.append(el('span','badge',c.quality));
  (c.tags || []).filter(t => t !== c.quality).slice(0,4).forEach(t => meta.append(el('span','badge',t)));
  if (c.supplement && c.supplement !== c.source) meta.append(el('span','badge neutral',c.supplement));
  if (typeof c.seeders === 'number') meta.append(el('span','badge ' + (c.seeders > 0 ? 'amber' : 'neutral'),'做种 ' + c.seeders));
  else if (c.kind === 'magnet') meta.append(el('span','badge neutral','做种未知'));
  if (c.kind === 'personal' || c.kind === 'share') meta.append(el('span','badge','已核验文件'));
  else if (c.kind === 'share_link') meta.append(el('span','badge neutral',({pending:'等待自动核验',checking:'自动核验中',valid:'已找到 '+c.file_count+' 个文件',no_match:'未找到匹配视频',unavailable:'分享不可用',login_required:c.provider==='baidu'?'需连接百度网盘':c.provider==='115'?'需连接 115 网盘':'需重新连接夸克'})[c.check_status] || '尚未核验'));
  else if (c.kind === 'external') meta.append(el('span','badge neutral','仅分享入口 · 暂不支持本页下载'));
  else if (c.kind === 'magnet' && !effSize) meta.append(el('span','badge neutral','大小待获取'));
  if (c.access_code) meta.append(el('span','badge amber','提取码 ' + c.access_code));
  body.append(meta); if (c.check_message && !['pending','checking'].includes(c.check_status)) body.append(el('p','resource-hint',c.check_message)); card.append(body);
  const actions = el('div','resource-actions'), existing = c.existing_job;
  if (existing) {
    const b = el('button','button secondary','已入队 · 查看任务'); b.addEventListener('click', () => { $('files-dialog').close(); view('downloads'); }); actions.append(b);
  } else if (c.kind === 'share_link') {
    const b = el('button','button secondary',c.check_status==='valid'?'选择文件':c.check_status==='login_required'?(c.provider==='baidu'?'连接百度':c.provider==='115'?'连接 115':'连接夸克'):['pending','checking'].includes(c.check_status)?'正在自动核验':c.check_status==='unchecked'?'在本页核验':'重新核验');
    b.disabled=['pending','checking'].includes(c.check_status); b.addEventListener('click', () => c.check_status==='login_required' ? (c.provider==='baidu' ? $('connect-baidu').click() : c.provider==='115' ? $('connect-115').click() : $('connect-quark').click()) : inspectShare(c)); actions.append(b);
  } else if (c.kind === 'external') {
    actions.append(el('span','resource-hint','手动到相应网盘处理'));
    const a = el('a','button secondary','打开分享'); a.href = c.url; a.target = '_blank'; a.rel = 'noopener noreferrer'; actions.append(a);
    if (c.access_code) { const b = el('button','text-button','复制提取码'); b.addEventListener('click',async () => {try {await navigator.clipboard.writeText(c.access_code);toast('提取码已复制');}catch{toast('提取码：' + c.access_code);}}); actions.append(b); }
  } else {
    const b = el('button','button primary',c.kind === 'magnet' ? '磁力下载到 NAS' : '下载到 NAS');
    b.addEventListener('click', () => c.kind === 'magnet' ? confirmMagnet(c) : queue(c,b)); actions.append(b);
    if (c.kind === 'share' || c.kind === 'personal') {
      const sb = el('button','text-button','生成 STRM');
      sb.title = '零占用生成 .strm 秒播文件到 NAS，供 Infuse / Kodi / Jellyfin 播放';
      sb.addEventListener('click', () => createStrm([c], '', '', sb));
      actions.append(sb);
    }
  }
  card.append(actions); return card;
}
async function createStrm(files, folderName, mediaType, button) {
  if (!files || !files.length) return;
  const origText = button.textContent;
  button.disabled = true;
  button.textContent = '生成中…';
  try {
    const r = await api('/api/strm/create', {
      candidate_ids: files.map(f => f.id),
      folder_name: folderName || '',
      media_type: mediaType || '',
      openlist_base: openlistBase(),
    });
    button.textContent = 'STRM 已生成 ✓';
    toast('已生成 ' + r.created + ' 个 .strm 秒播文件到 NAS（不占硬盘空间）', '去片库 →', () => { if ($('files-dialog').open) $('files-dialog').close(); view('library'); });
  } catch (err) {
    toast(err.message);
    button.textContent = origText;
  } finally {
    button.disabled = false;
  }
}
function extractEpInfo(filename, idx) {
  const s = String(filename || '');
  let m = s.match(/S\d{1,2}E(\d{1,3})/i) || s.match(/(?:^|[^\dA-Za-z])E[Pp]?(\d{1,3})(?:[^\d]|$)/i) || s.match(/第\s*(\d{1,3})\s*[集话期]/);
  if (!m) {
    const stem = s.replace(/\.[a-z0-9]{2,5}$/i, '');
    m = stem.match(/(?:^|[\s._\-\[\(])(\d{1,3})$/);
  }
  const num = m ? parseInt(m[1], 10) : (idx + 1);
  return {num, label: String(num).padStart(2, '0')};
}
function parseEpRange(raw, maxCount) {
  const result = new Set();
  const text = String(raw || '').replace(/[到至~～]/g, '-').replace(/[，、\s]+/g, ',');
  for (const part of text.split(',')) {
    const seg = part.replace(/[^\d\-]/g, '').trim();
    if (!seg) continue;
    if (seg.includes('-')) {
      const [aStr, bStr] = seg.split('-');
      const a = parseInt(aStr, 10), b = parseInt(bStr, 10);
      if (Number.isFinite(a) && Number.isFinite(b) && a > 0 && b > 0) {
        const lo = Math.min(a, b), hi = Math.min(Math.max(a, b), Math.max(maxCount, 999));
        for (let k = lo; k <= hi; k++) result.add(k);
      }
    } else {
      const n = parseInt(seg, 10);
      if (Number.isFinite(n) && n > 0) result.add(n);
    }
  }
  return result;
}
async function queuePackFiles(files, folderName, mediaType, button) {
  const pending = files.filter(f => !f.existing_job);
  if (!pending.length) { view('downloads'); return; }
  button.disabled = true;
  try {
    const r = await api('/api/download/batch', {
      candidate_ids: pending.map(f => f.id),
      folder_name: folderName,
      media_type: mediaType || 'tv',
      ...(activeWatchId ? {watch_id: activeWatchId} : {}),
    });
    const createdByCid = new Map();
    (r.jobs || []).forEach(j => { if (j.filename) createdByCid.set(j.filename, j.id); });
    pending.forEach((f, i) => {
      const jid = (r.jobs && r.jobs[i] && r.jobs[i].id) || createdByCid.get(f.filename) || 'queued';
      f.existing_job = jid;
      const inCur = currentResults.find(x => x.id === f.id);
      if (inCur) inCur.existing_job = jid;
    });
    await refreshJobs(); refreshStudio().catch(() => {});
    renderResults();
    toast('已将 ' + (r.created || pending.length) + ' 集合并入队，可继续挑选其他片源', '查看任务 →', () => view('downloads'));
  } catch (error) {
    toast(error.message);
    button.disabled = false;
  }
}
function packCard(pack) {
  const head = pack.files[0];
  const card = el('article', 'resource-card pack-card');
  const top = el('div', 'pack-head');
  top.append(providerIcon(head));
  const body = el('div', 'resource-body');
  const titleText = (pack.label || head.title) + '（共 ' + pack.files.length + ' 集）';
  const title = el('h3', 'resource-title', titleText); title.title = titleText; body.append(title);
  const meta = el('div', 'resource-meta');
  meta.append(el('span', '', head.provider_name || '夸克'), el('span', '', '来源 · ' + head.source));
  if (pack.size > 0) meta.append(el('span', 'badge size-pill', '共 ' + bytes(pack.size)));
  meta.append(el('span', 'badge', pack.files.length + ' 集合集'));
  if (pack.quality && pack.quality !== '未标注') meta.append(el('span', 'badge', pack.quality));
  (head.tags || []).filter(t => t !== pack.quality).slice(0, 3).forEach(t => meta.append(el('span', 'badge', t)));
  const pending = pack.files.filter(f => !f.existing_job);
  const queuedCount = pack.files.length - pending.length;
  meta.append(el('span', 'badge', queuedCount === pack.files.length ? '全部已入队' : queuedCount > 0 ? ('已入队 ' + queuedCount + '/' + pack.files.length) : '已核验整季'));
  body.append(meta);
  top.append(body);
  const actions = el('div', 'resource-actions');
  const defaultFolder = (head.title || pack.label || '') + (head.year && !(head.title || '').includes(head.year) ? '（' + head.year + '）' : '');
  const primary = el('button', 'button ' + (pending.length ? 'primary' : 'secondary'),
    pending.length === 0 ? '全部已入队 · 查看任务' : queuedCount > 0 ? ('下载剩余 ' + pending.length + ' 集') : ('一键下载全部 ' + pack.files.length + ' 集'));
  primary.addEventListener('click', () => queuePackFiles(pack.files, defaultFolder, 'tv', primary));
  const strmAllBtn = el('button', 'text-button', '生成整季 STRM');
  strmAllBtn.title = '零占用生成整季 .strm 秒播文件到 NAS';
  strmAllBtn.addEventListener('click', () => createStrm(pack.files, defaultFolder, 'tv', strmAllBtn));
  const expanded = expandedPacks.has(pack.key);
  const toggle = el('button', 'text-button', expanded ? '收起各集' : ('展开选集 (' + pack.files.length + ')'));
  toggle.addEventListener('click', () => {
    if (expandedPacks.has(pack.key)) expandedPacks.delete(pack.key);
    else expandedPacks.add(pack.key);
    renderResults();
  });
  actions.append(primary, strmAllBtn, toggle);
  top.append(actions);
  card.append(top);
  if (expanded) {
    if (!packSelections.has(pack.key)) packSelections.set(pack.key, new Set(pending.map(f => f.id)));
    const sel = packSelections.get(pack.key);
    const mode = packViewMode.get(pack.key) || 'grid';
    const epInfos = pack.files.map((ep, idx) => ({ep, ...extractEpInfo(ep.filename, idx), idx: idx + 1}));
    const drawer = el('div', 'pack-drawer');
    const bar = el('div', 'pack-drawer-bar');
    const selAllLabel = el('label', 'batch-select-label');
    const selAll = el('input'); selAll.type = 'checkbox';
    selAll.checked = pending.length > 0 && pending.every(f => sel.has(f.id));
    selAllLabel.append(selAll, el('span', '', '全选'));
    const invertBtn = el('button', 'text-button', '反选'); invertBtn.type = 'button';
    const rangeInput = el('input', 'ep-range-input');
    rangeInput.placeholder = '区间如 1-10'; rangeInput.maxLength = 30; rangeInput.setAttribute('aria-label', '按集数区间勾选');
    const rangeBtn = el('button', 'text-button', '选区间'); rangeBtn.type = 'button';
    const modeBtn = el('button', 'text-button', mode === 'grid' ? '文件名列表' : '方格选集'); modeBtn.type = 'button';
    modeBtn.addEventListener('click', () => { packViewMode.set(pack.key, mode === 'grid' ? 'list' : 'grid'); renderResults(); });
    const folderInput = el('input', 'batch-folder-input');
    folderInput.maxLength = 80; folderInput.value = defaultFolder; folderInput.placeholder = 'NAS 剧集目录名';
    const typeSel = el('select', 'batch-type-select');
    typeSel.append(el('option', '', '存入电视剧'), el('option', '', '存入电影'));
    typeSel.options[0].value = 'tv'; typeSel.options[1].value = 'movie'; typeSel.value = 'tv';
    const batchBtn = el('button', 'button primary small-button', '下载已选 (' + pending.filter(f => sel.has(f.id)).length + ' 集)');
    batchBtn.disabled = pending.filter(f => sel.has(f.id)).length === 0;
    const epContainer = el('div', mode === 'grid' ? 'ep-grid' : 'pack-ep-list');
    const syncUi = () => {
      const picked = pending.filter(f => sel.has(f.id));
      selAll.checked = pending.length > 0 && picked.length === pending.length;
      selAll.indeterminate = picked.length > 0 && picked.length < pending.length;
      batchBtn.disabled = picked.length === 0;
      batchBtn.textContent = '下载已选 (' + picked.length + ' 集)';
      if (mode === 'grid') {
        epContainer.querySelectorAll('.ep-tile').forEach(btn => {
          if (!btn.disabled) btn.classList.toggle('selected', sel.has(btn.dataset.cid));
        });
      } else {
        epContainer.querySelectorAll('input[type=checkbox]').forEach(ck => {
          if (!ck.disabled) ck.checked = sel.has(ck.dataset.cid);
        });
      }
    };
    selAll.addEventListener('change', () => {
      sel.clear();
      if (selAll.checked) pending.forEach(f => sel.add(f.id));
      syncUi();
    });
    invertBtn.addEventListener('click', () => {
      pending.forEach(f => { if (sel.has(f.id)) sel.delete(f.id); else sel.add(f.id); });
      syncUi();
    });
    const applyRange = () => {
      const nums = parseEpRange(rangeInput.value, pack.files.length);
      if (!nums.size) { toast('请输入有效区间，例如 1-10 或 11-40'); return; }
      sel.clear();
      let matched = 0;
      epInfos.forEach(info => {
        if (!info.ep.existing_job && (nums.has(info.num) || nums.has(info.idx))) {
          sel.add(info.ep.id); matched++;
        }
      });
      syncUi();
      toast('已按区间勾选 ' + matched + ' 集');
    };
    rangeBtn.addEventListener('click', applyRange);
    rangeInput.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); applyRange(); } });
    batchBtn.addEventListener('click', () => {
      const chosen = pack.files.filter(f => !f.existing_job && sel.has(f.id));
      if (chosen.length) queuePackFiles(chosen, folderInput.value.trim() || defaultFolder, typeSel.value, batchBtn);
    });
    bar.append(selAllLabel, invertBtn, rangeInput, rangeBtn, modeBtn, typeSel, folderInput, batchBtn);
    drawer.append(bar);
    if (mode === 'grid') {
      for (const info of epInfos) {
        const ep = info.ep;
        const tile = el('button', 'ep-tile' + (ep.existing_job ? ' queued' : sel.has(ep.id) ? ' selected' : ''), info.label);
        tile.type = 'button';
        tile.dataset.cid = ep.id;
        tile.disabled = !!ep.existing_job;
        tile.title = ep.filename + ' · ' + (ep.existing_job ? '已入队' : bytes(ep.size));
        tile.addEventListener('click', () => {
          if (sel.has(ep.id)) sel.delete(ep.id); else sel.add(ep.id);
          syncUi();
        });
        epContainer.append(tile);
      }
    } else {
      for (const info of epInfos) {
        const ep = info.ep;
        const row = el('div', 'pack-ep-row' + (ep.existing_job ? ' queued' : ''));
        const ck = el('input', 'batch-check'); ck.type = 'checkbox'; ck.dataset.cid = ep.id;
        ck.disabled = !!ep.existing_job;
        ck.checked = !ep.existing_job && sel.has(ep.id);
        ck.addEventListener('change', () => { if (ck.checked) sel.add(ep.id); else sel.delete(ep.id); syncUi(); });
        const nm = el('span', 'pack-ep-name', ep.filename); nm.title = ep.filename;
        const sz = el('span', 'pack-ep-size', ep.existing_job ? '已入队 ✓' : bytes(ep.size));
        row.append(ck, nm, sz);
        epContainer.append(row);
      }
    }
    drawer.append(epContainer);
    card.append(drawer);
  }
  return card;
}
function filters() {
  const counts = {}, providers = new Set();
  for (const c of currentResults) {const p=c.provider || 'quark'; providers.add(p); counts[p]=(counts[p] || 0)+1;}
  const options = [['direct','已核验文件',currentResults.filter(c=>['personal','share'].includes(c.kind)).length], ['magnet','磁力候选',counts.magnet || 0], ['all','全部来源与分享',currentResults.length], ...Object.keys(providerNames).filter(p=>p!=='magnet' && providers.has(p)).map(p=>[p,providerNames[p],counts[p]])];
  const seeded = currentResults.filter(c => c.kind === 'magnet' && c.seeders > 0).length;
  if (seeded) options.splice(2,0,['seeded','有做种记录',seeded]);
  for (const name of ['扩展频道','APIBay','YTS','Knaben','EZTV','蜜柑计划','Nyaa','动漫花园','自定义 RSS']) {
    const count = currentResults.filter(c => c.supplement === name).length;
    if (count) options.push(['extra-'+name,name,count]);
  }
  $('provider-filters').replaceChildren(...options.map(([id,name,count])=>{const b=el('button','filter' + (sourceFilter===id?' active':''),name);b.dataset.source=id;b.append(el('small','',count));return b;}));
  if ($('nav-search-count')) { $('nav-search-count').textContent = currentResults.length; $('nav-search-count').hidden = !currentResults.length; }
}
function buildResultEntries(filtered) {
  const verifiedGroups = new Map(), singles = [], coveredShares = new Set();
  for (const c of filtered) {
    if (c.kind === 'share' || c.kind === 'personal') {
      const gk = (c.provider || 'quark') + ':' + (c.share_id || 'own') + ':' + (c.parent_fid || '0');
      if (!verifiedGroups.has(gk)) verifiedGroups.set(gk, []);
      verifiedGroups.get(gk).push(c);
      if (c.share_id) coveredShares.add((c.provider || 'quark') + ':' + c.share_id);
    } else {
      singles.push(c);
    }
  }
  const entries = [];
  for (const [gk, files] of verifiedGroups.entries()) {
    files.sort((a, b) => naturalCompare(a.filename, b.filename));
    if (files.length >= 2) {
      const totalSize = files.reduce((acc, f) => acc + (Number(f.size) || 0), 0);
      const q = files.find(f => f.quality && f.quality !== '未标注')?.quality || '未标注';
      const label = (files[0].group_label || files[0].title || '').trim();
      entries.push({type: 'pack', key: gk, files, size: totalSize, quality: q, label, rank: 0, name: label || files[0].filename});
    } else {
      const f = files[0];
      entries.push({type: 'single', item: f, size: Number(f.size) || 0, rank: 0, name: f.filename});
    }
  }
  for (const c of singles) {
    if (c.kind === 'share_link' && c.check_status === 'valid' && c.share_id && coveredShares.has((c.provider || 'quark') + ':' + c.share_id)) {
      continue;
    }
    const r = c.kind === 'magnet' ? 1 : c.check_status === 'valid' ? 2 : ['checking','pending'].includes(c.check_status) ? 3 : c.check_status === 'unchecked' ? 4 : c.check_status === 'login_required' ? 5 : 6;
    entries.push({type: 'single', item: c, size: Number(c.total_size || c.size) || 0, rank: r, name: c.filename});
  }
  entries.sort((a, b) => {
    if (sortMode === 'seeders') {
      const diff = (b.item?.seeders ?? -1) - (a.item?.seeders ?? -1);
      if (diff) return diff;
    }
    if (sortMode === 'size_asc') {
      const as = a.size > 0 ? a.size : Number.MAX_SAFE_INTEGER;
      const bs = b.size > 0 ? b.size : Number.MAX_SAFE_INTEGER;
      if (as !== bs) return as - bs;
      return a.rank - b.rank || naturalCompare(a.name, b.name);
    }
    if (sortMode === 'source') {
      if (a.rank !== b.rank) return a.rank - b.rank;
      if (b.size !== a.size) return b.size - a.size;
      return naturalCompare(a.name, b.name);
    }
    // Default: sort strictly by size descending (largest first, unsized at the bottom).
    if (b.size !== a.size) return b.size - a.size;
    return a.rank - b.rank || naturalCompare(a.name, b.name);
  });
  return entries;
}
function renderResults() {
  const quality = $('quality-filter').value;
  const filtered = currentResults.filter(c => {
    if (quality !== 'all' && c.quality !== quality) return false;
    if (sourceFilter === 'direct') return ['personal','share'].includes(c.kind);
    if (sourceFilter === 'seeded') return c.kind === 'magnet' && c.seeders > 0;
    if (sourceFilter.startsWith('extra-')) return c.supplement === sourceFilter.slice(6);
    return sourceFilter === 'all' || (c.provider || 'quark') === sourceFilter;
  });
  const entries = buildResultEntries(filtered);
  $('result-list').replaceChildren(...entries.map(e => e.type === 'pack' ? packCard(e) : resourceCard(e.item, false)));
  const packCount = entries.filter(e => e.type === 'pack').length;
  const sortHint = $('sort-filter').selectedOptions[0].textContent;
  $('result-count').textContent = entries.length + ' 组片源' + (packCount ? '（含 ' + packCount + ' 个整季合集）' : '') + ' · ' + sortHint + ' · 点下载留在当前页';
  $('search-empty').hidden = entries.length > 0 || $('search-stage').classList.contains('loading');
  $('search-empty').querySelector('h3').textContent = sourceFilter==='direct' ? '暂未找到已核验的视频文件' : '还没有找到符合条件的片源';
  $('search-empty').querySelector('p').textContent = sourceFilter==='direct' && currentResults.length ? '可以切换“磁力候选”或“全部来源与分享”。磁力还需要连接节点，分享可在映仓内浏览目录后选文件。' : '试试补充年份、更换筛选，或添加已有的分享、磁力链接。';
  $('show-all-results').hidden = sourceFilter!=='direct' || !currentResults.length;
}
function subject(meta) {
  const body=el('div','subject-body'); body.append(el('span','eyebrow','SEARCH YOUR HOME CINEMA'),el('h1','',meta.title || meta.query));
  body.append(el('p','',meta.year ? meta.year + ' · 影片与剧集资源' : '同名作品可在下方补充年份，缩小搜索范围'));
  const chips=el('div','subject-chips');chips.append(el('span','badge neutral','多来源聚合'),el('span','badge neutral','按大小排序 · 连续选片不跳页'));
  body.append(chips); $('search-subject').replaceChildren(poster(meta.poster,meta.title || meta.query,false),body);
  $('search-subject').dataset.key = JSON.stringify([meta.title,meta.poster,meta.year]);
  $('extra-summary').hidden = true;
}
async function beginSearch(query, shareURL='', password='', provider='', watchId=null) {
  query=query.trim(); if (!query) return; clearTimeout(searchTimer); searchId=''; activeWatchId=watchId; hasActiveSearch=true;
  expandedPacks.clear(); packSelections.clear();
  $('movie-query').value=query; $('movie-query').blur(); view('search'); $('search-intro').hidden=true; $('search-content').hidden=false;
  $('source-notices').hidden=true; $('subject-list').replaceChildren(); $('quality-filter').value='all';
  $('search-connect').hidden=true;$('search-connect-baidu').hidden=true;$('search-connect-115').hidden=true;sourceFilter=provider==='baidu'?'baidu':provider==='115'?'115':'direct';currentResults=[]; filters(); subject({query,title:query});
  $('search-stage').classList.add('loading');$('search-stage').textContent='正在识别片名';renderResults();$('search-button').disabled=true;
  try {const r=await api('/api/search',{query,share_url:shareURL,password,provider});searchId=r.id;pollSearch(r.id);}
  catch(error){$('search-stage').classList.remove('loading');$('search-stage').textContent=error.message;$('search-button').disabled=false;renderResults();}
}
async function pollSearch(id) {
  if (searchId!==id || !signedIn) return;
  try {
    const r=await api('/api/search/'+id); if(searchId!==id)return;
    currentResults=r.candidates || [];filters();
    if(r.metadata){const key=JSON.stringify([r.metadata.title,r.metadata.poster,r.metadata.year]);if($('search-subject').dataset.key!==key){subject(r.metadata);$('search-subject').dataset.key=key;}}
    const extra = Object.entries(r.supplements || {});
    $('extra-summary').hidden = !extra.length;
    $('extra-summary').textContent = '补充查询 · ' + extra.map(([k,v]) => k + ' ' + (v === null ? '搜索中' : v < 0 ? '暂不可用' : v+' 条')).join(' · ') + '（合并前）';
    $('search-stage').textContent=r.status==='failed'?r.error:r.stage;$('search-stage').classList.toggle('loading',r.status==='searching');
    $('subject-list').replaceChildren(...(r.metadata?.subjects || []).slice(0,5).map(s=>{const b=el('button','',s.title+' '+s.year);b.addEventListener('click',()=>beginSearch(s.title+' '+s.year));return b;}));
    const notices=[...new Set(r.notices || [])];$('source-notices').hidden=!notices.length;$('notice-summary').textContent='片源检查说明'+(r.unavailable?' · '+r.unavailable+' 个分享暂不可用':'');$('notice-list').replaceChildren(...notices.map(n=>el('li','',n)));
    $('search-connect').hidden=!r.quark_login_required;$('search-connect-baidu').hidden=!r.baidu_login_required;$('search-connect-115').hidden=!r.p115_login_required;
    renderResults();if(r.status==='searching')searchTimer=setTimeout(()=>pollSearch(id),2200);else $('search-button').disabled=false;
  }catch(error){$('search-stage').classList.remove('loading');$('search-stage').textContent=error.message;$('search-button').disabled=false;}
}
async function inspectShare(c) {
  clearTimeout(inspectTimer);const ticket=++fileRequest;const provider=c.provider || 'quark';const rootId=provider==='baidu'?'/':'0';
  fileBrowser={mode:'share',provider,candidate:c,trail:[{id:rootId,name:'分享根目录'}],page:1};
  setupBatchFiles([]);
  $('files-title').textContent=c.title+' · 在映仓选文件';$('files-status').textContent='正在读取并核验视频文件…';$('files-list').replaceChildren();$('files-connect').hidden=true;$('files-connect-baidu').hidden=true;$('files-connect-115').hidden=true;$('files-extra').hidden=false;$('files-extra').open=false;$('files-open').href=c.url;$('cloud-browser').hidden=true;$('browse-share').hidden=false;$('browse-own-from-share').hidden=provider!=='quark';$('browse-own-115-from-share').hidden=provider!=='115';$('browse-own-baidu-from-share').hidden=provider!=='baidu';if(!$('files-dialog').open)$('files-dialog').showModal();
  try {
    const start=await api('/api/candidates/'+c.id+'/inspect',{});
    async function poll(){if(!$('files-dialog').open || ticket!==fileRequest)return;try{const r=await api('/api/search/'+start.id);if(ticket!==fileRequest)return;const list=r.candidates || [];setupBatchFiles(list, c.title);$('files-list').replaceChildren(...list.map(item=>resourceCard(item,true)));$('files-connect').hidden=!r.quark_login_required;$('files-connect-baidu').hidden=!r.baidu_login_required;$('files-connect-115').hidden=!r.p115_login_required;$('files-status').textContent=r.status==='failed'?r.error:r.status==='complete'?(list.length+' 个匹配的视频文件。单集可点“下载到 NAS”，电视剧可全选批量入队。'+(r.notices?.length?' · '+r.notices.join('；'):'')):r.stage;if(r.status==='searching')inspectTimer=setTimeout(poll,1800);else if(r.status==='complete' && !list.length)loadCloudFolder();}catch(error){if(ticket===fileRequest)$('files-status').textContent=error.message;}}
    poll();
  }catch(error){$('files-status').textContent=error.message;}
}
function openPersonalFiles(provider='quark', startFolder=null){
  clearTimeout(inspectTimer);$('add-dialog').close();$('confirm-dialog').close();const isBaidu=provider==='baidu',is115=provider==='115';
  const label=isBaidu?'我的百度网盘':is115?'我的 115':'我的夸克';
  const trail=[{id:isBaidu?'/':'0',name:label}];
  if(startFolder && startFolder.id)trail.push({id:String(startFolder.id),name:startFolder.name || '离线目录'});
  fileBrowser={mode:'personal',provider,trail,page:1};
  setupBatchFiles([]);
  $('files-title').textContent=label+' · 下载到 NAS';$('files-extra').hidden=true;$('browse-share').hidden=true;$('browse-own-from-share').hidden=true;$('browse-own-115-from-share').hidden=true;$('browse-own-baidu-from-share').hidden=true;$('files-connect').hidden=true;$('files-connect-baidu').hidden=true;$('files-connect-115').hidden=true;
  if(!$('files-dialog').open)$('files-dialog').showModal();loadCloudFolder();
}
async function loadCloudFolder(){
  if(!fileBrowser)return;clearTimeout(inspectTimer);const context=fileBrowser,ticket=++fileRequest,isBaidu=context.provider==='baidu',is115=context.provider==='115';
  setupBatchFiles([]);
  $('cloud-browser').hidden=false;$('browse-share').hidden=true;$('files-status').textContent='正在读取目录…';$('files-list').replaceChildren();$('cloud-prev').disabled=true;$('cloud-next').disabled=true;
  $('cloud-breadcrumbs').replaceChildren(...context.trail.map((folder,index)=>{const b=el('button','text-button',folder.name);b.addEventListener('click',()=>{context.trail=context.trail.slice(0,index+1);context.page=1;loadCloudFolder();});return b;}));
  try{
    const endpoint=context.mode==='share'?'/api/candidates/'+context.candidate.id+'/files':(isBaidu?'/api/baidu/files':is115?'/api/p115/files':'/api/quark/files');
    const r=await api(endpoint,{parent:context.trail.at(-1).id,page:context.page});if(ticket!==fileRequest || !$('files-dialog').open)return;
    const folders=(r.folders || []).map(folder=>{const card=el('article','resource-card');card.append(el('span','service-icon '+(isBaidu?'baidu':is115?'p115':'quark'),'目录'));const body=el('div','resource-body');body.append(el('h3','resource-title',folder.name));card.append(body);const actions=el('div','resource-actions'),b=el('button','button secondary','打开目录');b.addEventListener('click',()=>{context.trail.push(folder);context.page=1;loadCloudFolder();});actions.append(b);card.append(actions);return card;});
    const files=r.files || [];
    setupBatchFiles(files, context.trail.at(-1).name);
    $('files-list').replaceChildren(...folders,...files.map(item=>resourceCard(item,true)));$('files-connect').hidden=true;$('files-connect-baidu').hidden=true;$('files-connect-115').hidden=true;
    $('files-status').textContent=folders.length+' 个目录，'+files.length+' 个视频 · 第 '+context.page+' 页。电视剧可点上方“全选本页视频”一键批量入队。';
    $('cloud-prev').disabled=context.page<=1;$('cloud-next').disabled=!r.has_more;
  }catch(error){if(ticket!==fileRequest)return;$('files-status').textContent=error.message;$('files-connect').hidden=![31001,'login_required'].includes(error.code);$('files-connect-baidu').hidden=!['baidu_login_required',-6].includes(error.code);$('files-connect-115').hidden=!['p115_login_required',99,990001].includes(error.code);}
}
async function diagnoseJob(job){
  $('diagnostics-title').textContent=job.title+' · 磁力连接诊断';$('diagnostics-content').replaceChildren(el('p','muted','正在读取下载器状态…'));$('diagnostics-dialog').showModal();
  try{const r=await api('/api/jobs/'+job.id+'/diagnostics');
    const lines=['DHT：'+(r.dht_enabled?'已启用':'未启用')+'，'+r.dht_nodes+' 个节点','连接状态：'+({connected:'已连接',firewalled:'入站连接受限',disconnected:'未连接',unknown:'未知'})[r.connection_status],'已连接的种子 / 其他节点：'+(r.seeds || 0)+' / '+(r.peers || 0),'种子信息：'+(r.metadata_ready?'已获取':'尚未获取'),'普通 Tracker：'+r.trackers.length+' 个，'+r.trackers.filter(t=>t.status===2).length+' 个报告正常'];
    if(r.queue_reason)lines.unshift('排队原因：'+r.queue_reason);
    if(r.last_data_at)lines.push('最后收到下载数据：'+new Date(r.last_data_at*1000).toLocaleString('zh-CN'));
    const list=el('ul','diagnostics-list');lines.forEach(line=>list.append(el('li','',line)));const notes=el('div','help');r.notes.forEach(note=>notes.append(el('p','',note)));$('diagnostics-content').replaceChildren(list,notes);
  }catch(error){$('diagnostics-content').replaceChildren(el('p','error',error.message));}
}
const states={queued:'排队中',preparing:'准备下载',saving:'转存到夸克',metadata:'获取种子信息',download_wait:'等待下载名额',downloading:'下载中',export_wait:'等待转存 NAS',export_preparing:'准备转存 NAS',exporting:'转存到 NAS',complete:'已保存到 NAS',failed:'未完成',cancelled:'已停止',removing:'正在删除'};
function jobCard(j) {
  const card=el('article','job-card');card.id='job-'+j.id;card.append(poster(j.poster,j.title));
  const body=el('div','job-body'),top=el('div','job-top');
  const stateLabel=j.status==='saving' && ['baidu','baidu_openlist'].includes(j.engine)?'转存到百度网盘':j.status==='saving' && j.engine==='115'?'转存到 115 网盘':(states[j.status] || '处理中');
  top.append(el('h3','job-title',j.title+(j.year?'（'+j.year+'）':'')),el('span','job-state '+(['failed','cancelled'].includes(j.status)?'failed':['queued','download_wait','export_wait'].includes(j.status)?'queued':''),stateLabel));body.append(top);
  const file=el('p','job-file',j.filename);file.title=j.filename;body.append(file);
  let p=Number(j.status==='exporting'?j.export_progress:j.progress || 0);p=Math.min(100,Math.max(0,p || 0));
  const line=el('div','progress-line'),track=el('div','progress-track'),fill=el('div','progress-fill');fill.style.width=p.toFixed(2)+'%';
  track.setAttribute('role','progressbar');track.setAttribute('aria-label',j.title+' '+(j.status==='exporting'?'转存':'下载')+'进度');track.setAttribute('aria-valuemin','0');track.setAttribute('aria-valuemax','100');track.setAttribute('aria-valuenow',p.toFixed(1));track.append(fill);line.append(track,el('span','progress-number',p.toFixed(1)+'%'));body.append(line);
  const stats=el('div','job-stats');stats.append(el('span','',bytes(j.size)),el('span','',j.engine==='qbittorrent'?'磁力 / BT':['baidu','baidu_openlist'].includes(j.engine)?'百度网盘':j.engine==='115'?'115 网盘':(j.source || '夸克')));
  if(j.status==='downloading'){stats.append(el('span','',j.speed?bytes(j.speed)+'/s':j.waiting?'暂未收到数据':'读取进度中'));if(j.eta)stats.append(el('span','','剩余约 '+eta(j.eta)));if(j.engine==='qbittorrent')stats.append(el('span','',String(j.seeds || 0)+' 个连接的种子'));}
  if(j.status==='exporting')stats.append(el('span','',j.engine==='baidu'?'百度下载完成，正在保存到 NAS':'磁力下载完成，正在保存到 NAS'));
  if(j.status==='metadata')stats.append(el('span','','正在获取种子信息；其他任务可独立探测'));
  if(j.engine==='qbittorrent' && j.status==='downloading')stats.append(el('span','','已连接 '+String(j.peers || 0)+' 个其他节点'));
  if(j.last_data_at && j.status==='downloading')stats.append(el('span','','最近收到数据：'+new Date(j.last_data_at*1000).toLocaleTimeString('zh-CN')));
  body.append(stats);if(j.error)body.append(el('p','job-error',j.error));
  if(j.queue_reason)body.append(el('p','job-destination',j.queue_reason));
  const bottom=el('div','job-bottom');bottom.append(el('div','job-destination',j.destination?formatNasPath(j.destination):('目标：'+formatNasPath(j.media_type==='tv'?nasTvDestination:nasDestination))));
  const actions=el('div','job-actions');
  if(['queued','downloading','metadata','download_wait','export_wait'].includes(j.status)) {const b=el('button','text-button','停止下载');b.addEventListener('click',async()=>{if(!confirm('停止这项下载？本地断点缓存将保留，已完成的影片不会受影响。'))return;b.disabled=true;try{await api('/api/jobs/'+j.id+'/cancel',{});await refreshJobs();}catch(error){toast(error.message);b.disabled=false;}});actions.append(b);}
  if(['failed','cancelled'].includes(j.status)){const b=el('button','text-button','重试任务');b.addEventListener('click',async()=>{b.disabled=true;try{await api('/api/jobs/'+j.id+'/retry',{});await refreshJobs();toast('已重新加入队列');}catch(error){toast(error.message);b.disabled=false;}});actions.append(b);}
  if(j.engine==='qbittorrent' && j.status!=='removing'){const b=el('button','text-button','连接诊断');b.addEventListener('click',()=>diagnoseJob(j));actions.append(b);}
  if(['failed','cancelled','complete'].includes(j.status)){const cleanup=['qbittorrent','baidu'].includes(j.engine) && j.status!=='complete',b=el('button','text-button',cleanup?'删除任务':'删除记录');b.addEventListener('click',async()=>{const message=cleanup?'删除此任务及其亚瑟下载缓存？NAS 中已有的文件不会删除。':'删除这条任务记录？NAS 文件和网盘文件会保留。';if(!confirm(message))return;b.disabled=true;try{await api('/api/jobs/'+j.id+'/delete',{remove_cache:cleanup});await refreshJobs();toast(cleanup?'任务和亚瑟缓存已删除，NAS 文件保留':'记录已删除，文件保留');}catch(error){toast(error.message);b.disabled=false;}});actions.append(b);}
  bottom.append(actions);body.append(bottom);if(j.cache_retained && ['failed','cancelled'].includes(j.status))body.append(el('p','job-destination','亚瑟已保留断点缓存，重试会继续下载或重新转存。'));
  card.append(body);return card;
}
function batchCard(groupJobs, virtualKey = '') {
  const ordered = [...groupJobs].sort((a,b) => (a.batch_index || 0) - (b.batch_index || 0) || naturalCompare(a.filename, b.filename));
  const head = ordered[0], bid = head.batch_id || virtualKey || ('v-' + head.id);
  const serverBatchId = head.batch_id || '';
  const total = ordered.length;
  const doneCount = ordered.filter(j => j.status === 'complete').length;
  const activeList = ordered.filter(j => activeStates.includes(j.status));
  const failList = ordered.filter(j => ['failed','cancelled'].includes(j.status));
  const running = ordered.find(j => ['downloading','saving','exporting','preparing','export_preparing'].includes(j.status)) || activeList[0] || null;
  const card = el('article','job-card'); card.id = 'batch-' + bid; card.append(poster(head.poster, head.batch_title || head.title));
  const body = el('div','job-body'), top = el('div','job-top');
  const titleText = (head.batch_title || head.destination_folder || head.title) + '（共 ' + total + ' 集）';
  const badgeText = doneCount === total ? '全部已入库' : activeList.length ? ('已完成 ' + doneCount + ' / ' + total + ' 集') : ('已完成 ' + doneCount + ' / ' + total + ' · ' + failList.length + ' 集待处理');
  const badgeCls = 'job-state ' + (!activeList.length && failList.length ? 'failed' : activeList.length && !running ? 'queued' : '');
  top.append(el('h3','job-title',titleText), el('span',badgeCls,badgeText));
  body.append(top);
  const subText = running ? ('当前处理：' + running.filename + ' · ' + (states[running.status] || running.status) + (running.progress ? ' (' + Number(running.progress).toFixed(1) + '%)' : '')) : doneCount === total ? '全部剧集已核对保存到 NAS' : (failList[0]?.error || '部分集数未完成，可一键重试');
  const sub = el('p','job-file',subText); sub.title = subText; body.append(sub);
  const sumProg = ordered.reduce((acc, j) => acc + (j.status === 'complete' ? 100 : Math.min(100, Math.max(0, Number(j.status === 'exporting' ? j.export_progress : j.progress) || 0))), 0);
  const p = Math.min(100, Math.max(0, sumProg / total));
  const line = el('div','progress-line'), track = el('div','progress-track'), fill = el('div','progress-fill'); fill.style.width = p.toFixed(2) + '%';
  track.setAttribute('role','progressbar'); track.setAttribute('aria-valuenow', p.toFixed(1)); track.append(fill);
  line.append(track, el('span','progress-number', p.toFixed(1) + '%')); body.append(line);
  const totalSize = ordered.reduce((a,j) => a + (Number(j.size) || 0), 0);
  const speed = activeList.reduce((a,j) => a + (Number(j.speed) || 0), 0);
  const engineLabel = head.engine === '115' ? '115 网盘' : ['baidu','baidu_openlist'].includes(head.engine) ? '百度网盘' : (head.source || '夸克');
  const stats = el('div','job-stats');
  stats.append(el('span','',head.media_type === 'tv' ? '电视剧' : '电影'), el('span','',bytes(totalSize)), el('span','',engineLabel));
  if (speed) stats.append(el('span','',bytes(speed) + '/s'));
  if (activeList.length) stats.append(el('span','',activeList.length + ' 集排队/下载中'));
  body.append(stats);
  const sampleDest = ordered.find(j => j.destination)?.destination;
  const destLabel = sampleDest ? formatNasPath(sampleDest) : ('目标：' + formatNasPath(head.media_type === 'tv' ? nasTvDestination : nasDestination) + ' / ' + (head.destination_folder || head.batch_title || head.title));
  const bottom = el('div','job-bottom'); bottom.append(el('div','job-destination',destLabel));
  const actions = el('div','job-actions');
  const expanded = expandedBatches.has(bid);
  const toggleBtn = el('button','text-button',expanded ? '收起各集明细' : ('展开 ' + total + ' 集明细'));
  toggleBtn.addEventListener('click', () => { if (expandedBatches.has(bid)) expandedBatches.delete(bid); else expandedBatches.add(bid); renderJobs(); });
  actions.append(toggleBtn);
  if (activeList.length) {
    const b = el('button','text-button','停止整季');
    b.addEventListener('click', async () => {
      if (!confirm('停止《' + (head.batch_title || head.title) + '》剩余未完成的集数？已入库集数保留。')) return;
      b.disabled = true;
      try {
        if (serverBatchId) await api('/api/batches/' + serverBatchId + '/cancel', {});
        else for (const j of activeList) await api('/api/jobs/' + j.id + '/cancel', {}).catch(() => {});
        await refreshJobs(); toast('已停止整季剩余任务');
      } catch (e) { toast(e.message); b.disabled = false; }
    });
    actions.append(b);
  }
  if (failList.length) {
    const b = el('button','text-button','重试未完成 (' + failList.length + ')');
    b.addEventListener('click', async () => {
      b.disabled = true;
      try {
        let retried = 0;
        if (serverBatchId) { const r = await api('/api/batches/' + serverBatchId + '/retry', {}); retried = r.retried; }
        else { for (const j of failList) { await api('/api/jobs/' + j.id + '/retry', {}); retried++; } }
        await refreshJobs(); toast('已重新排队 ' + retried + ' 集');
      } catch (e) { toast(e.message); b.disabled = false; }
    });
    actions.append(b);
  }
  if (!activeList.length) {
    const b = el('button','text-button','删除整季记录');
    b.addEventListener('click', async () => {
      if (!confirm('移除这组 ' + total + ' 集的任务记录？NAS 和网盘里的影片文件不会删除。')) return;
      b.disabled = true;
      try {
        if (serverBatchId) await api('/api/batches/' + serverBatchId + '/delete', {});
        else for (const j of ordered) await api('/api/jobs/' + j.id + '/delete', {remove_cache: false});
        expandedBatches.delete(bid); await refreshJobs(); toast('整季任务记录已移除');
      } catch (e) { toast(e.message); b.disabled = false; }
    });
    actions.append(b);
  }
  bottom.append(actions); body.append(bottom);
  if (expanded) {
    const list = el('div','batch-episodes');
    for (const ep of ordered) {
      const row = el('div','batch-ep-row');
      const name = el('span','batch-ep-name',ep.filename); name.title = ep.filename;
      const stText = ep.status === 'complete' ? '已入库' : ep.status === 'downloading' ? (Number(ep.progress || 0).toFixed(0) + '%') : (states[ep.status] || ep.status);
      const st = el('span','batch-ep-state' + (ep.status === 'complete' ? ' done' : ['failed','cancelled'].includes(ep.status) ? ' fail' : ''), stText);
      row.append(name, st);
      if (['failed','cancelled'].includes(ep.status)) {
        const rb = el('button','text-button','重试');
        rb.addEventListener('click', async () => { rb.disabled = true; try { await api('/api/jobs/' + ep.id + '/retry', {}); await refreshJobs(); } catch (e) { toast(e.message); rb.disabled = false; } });
        row.append(rb);
      }
      list.append(row);
    }
    body.append(list);
  }
  card.append(body); return card;
}
function updateMiniHud() {
  const hud = $('mini-hud');
  if (!hud) return;
  const active = currentJobs.filter(j => activeStates.includes(j.status));
  if (!signedIn || !active.length || currentViewName === 'downloads') {
    hud.hidden = true;
    return;
  }
  const running = active.find(j => ['downloading','exporting','saving'].includes(j.status)) || active[0];
  const speed = active.reduce((a, j) => a + (Number(j.speed) || 0), 0);
  const p = Math.min(100, Math.max(0, Number(running.status === 'exporting' ? running.export_progress : running.progress) || 0));
  const label = running.batch_title || running.title || running.filename;
  $('mini-hud-title').textContent = label + (active.length > 1 ? '（' + active.length + ' 项进行中）' : '');
  $('mini-hud-meta').textContent = p.toFixed(1) + '% · ' + (speed ? bytes(speed) + '/s' : (states[running.status] || '处理中'));
  hud.hidden = false;
}
function renderJobs() {
  const active=currentJobs.filter(j=>activeStates.includes(j.status));
  const groups=[], byKey=new Map();
  for (const j of currentJobs) {
    const key = j.batch_id ? ('b:' + j.batch_id) : (j.media_type === 'tv' ? ('tv:' + (j.destination_folder || ((j.title || '') + ':' + (j.year || '')))) : '');
    if (key) {
      if (!byKey.has(key)) { const arr=[]; byKey.set(key, arr); groups.push({batch:true, key, items:arr}); }
      byKey.get(key).push(j);
    } else {
      groups.push({batch:false, key:'', items:[j]});
    }
  }
  const activeCards = groups.filter(g => g.items.some(j => activeStates.includes(j.status))).length;
  const doneCards = groups.filter(g => g.items.every(j => j.status === 'complete')).length;
  $('stat-active').textContent=activeCards;$('stat-complete').textContent=doneCards;
  const speed=active.reduce((a,j)=>a+(j.speed || 0),0);$('stat-speed').textContent=speed?bytes(speed)+'/s':'—';$('nav-active').textContent=activeCards;$('nav-active').hidden=!activeCards;
  if ($('search-jobs-badge')) $('search-jobs-badge').textContent = activeCards || groups.length;
  const visible=groups.filter(g=>jobFilter==='all' || (jobFilter==='active'?g.items.some(j=>activeStates.includes(j.status)):g.items.every(j=>j.status==='complete')));
  $('jobs-list').replaceChildren(...visible.map(g=>g.batch && g.items.length >= 2 ? batchCard(g.items, g.key) : jobCard(g.items[0])));
  $('jobs-empty').hidden=!!visible.length;
  updateMiniHud();
}
async function refreshJobs(){const r=await api('/api/jobs');currentJobs=r.jobs || [];renderJobs();$('refresh-label').textContent='更新于 '+new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'});}
function renderContinueWatching(){
  const box=$('continue-watching-box'), row=$('continue-watching-row');
  if(!box || !row)return;
  const active=continueItems.filter(x=>x.position>5 && (!x.duration || x.position < x.duration - 30));
  box.hidden=!active.length;
  if(!active.length)return;
  row.replaceChildren(...active.slice(0,10).map(item=>{
    const card=el('button','continue-card');card.type='button';
    const pct=item.duration>0?Math.min(100,Math.round(item.position*100/item.duration)):15;
    const bar=el('div','continue-bar'), fill=el('i');fill.style.width=pct+'%';bar.append(fill);
    const t=el('strong','',item.title);t.title=item.title;
    card.append(t,el('small','','上次看到 '+formatClock(item.position)+(item.duration?' / '+formatClock(item.duration):'')),bar);
    card.addEventListener('click',()=>openLibraryPlayer({title:item.title.split(' · ')[0],path:item.parent_path,poster:item.poster,media_type:item.media_type}, item.path, item.position));
    return card;
  }));
}
function renderLibrary(){
  renderContinueWatching();
  const visible=libraryItems.filter(m=>{
    if(libraryFilter!=='all' && (m.media_type || 'movie')!==libraryFilter)return false;
    if(librarySearch){
      const hay=((m.title || '')+' '+(m.path || '')+' '+(m.year || '')).toLowerCase();
      if(!hay.includes(librarySearch))return false;
    }
    return true;
  });
  $('library-grid').replaceChildren(...visible.map(m=>movieCard(m,true)));$('library-empty').hidden=!!visible.length;
}
async function loadLibrary(){
  try{
    const [r, prog] = await Promise.all([api('/api/library'), api('/api/playback/progress').catch(()=>({items:[]}))]);
    libraryItems=r.items || [];
    continueItems=prog.items || [];
    renderLibrary();
  }catch(error){toast(error.message);}
}
function setAddKind(kind){
  addKind=kind;document.querySelectorAll('#add-tabs [data-kind]').forEach(b=>b.classList.toggle('active',b.dataset.kind===kind));
  $('add-code-group').hidden=kind==='magnet';$('add-torrent-group').hidden=kind!=='magnet';
  $('add-url-label').textContent=kind==='magnet'?'磁力链接':kind==='baidu'?'百度网盘分享链接':kind==='115'?'115 网盘分享链接':'夸克分享链接';
  $('add-url').placeholder=kind==='magnet'?'magnet:?xt=urn:btih:…（支持多行批量粘贴）':kind==='baidu'?'https://pan.baidu.com/s/1… 或直接粘贴含提取码的分享文字':kind==='115'?'https://115cdn.com/s/… 或粘贴含访问码的分享文字':'https://pan.quark.cn/s/…';
  $('add-url').required=kind!=='magnet';
  $('add-help').textContent=kind==='magnet'?'支持粘贴单条/多条磁力链接，或直接上传 .torrent 种子文件秒解文件清单。自动补充常用公共 Tracker。':kind==='baidu'?'支持 pan.baidu.com / yun.baidu.com 分享。读取并挑选具体视频后，才转存并下载到 NAS；普通账号受百度官方限速，支持断点续传。':kind==='115'?'支持 115.com / 115cdn.com / anxia.com 分享。读取并挑选具体视频后，转存至 115 并由 OpenList 直接下载到 NAS。':'读取分享中的视频文件，选择具体版本后才会转存并下载。';
  $('add-submit').textContent=kind==='magnet'?'预览磁力 / 种子':kind==='baidu'?'查看百度分享':kind==='115'?'查看 115 分享':'查看分享文件';$('add-title').required=kind!=='magnet';$('add-error').textContent='';
}
function openAdd(){ $('add-title').value=$('movie-query').value;$('add-torrent-file').value='';setAddKind(addKind);$('add-dialog').showModal();}
function renderIndexers(items){
  const list=$('indexer-list');
  if(!items || !items.length){list.replaceChildren(el('p','muted small','尚未配置外部 Torznab / 自定义 RSS 源（当前默认使用 PanSou、内置多源与本机源）。'));return;}
  list.replaceChildren(...items.map(item=>{
    const row=el('div','connection-row'),info=el('div');
    const tag=item.kind==='rss'?' [RSS]':' [Torznab]';
    info.append(el('strong','',item.name+tag),el('p','',item.url+(item.last_error?' · 最近异常：'+item.last_error:item.last_ok?' · 正常':'')));
    const del=el('button','text-button','移除');
    del.addEventListener('click',async()=>{if(!confirm('移除来源“'+item.name+'”？'))return;try{const r=await api('/api/indexers/'+item.id+'/delete',{});renderIndexers(r.indexers);toast('已移除来源');}catch(e){toast(e.message);}});
    row.append(info,del);return row;
  }));
}
function shortDate(n){return n?new Date(n*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):'尚未检查';}
function watchMatches(i){if(watchFilter==='all')return true;if(watchFilter==='watching')return ['watching','checking','needs_attention','downloading'].includes(i.state);return i.state===watchFilter;}
function openWatchDialog(movie=null){
  pendingWatchPoster=movie?.poster || '';
  $('watch-title').value=movie?.title || '';$('watch-year').value=movie?.year || '';
  $('watch-type').value=movie?.kind==='tv'?'tv':'movie';$('watch-quality').value='any';$('watch-date').value='';
  $('identified-titles').replaceChildren();$('watch-error').textContent='';$('watch-dialog').showModal();
}
async function openWatchVersions(item){
  activeWatchId=item.id;clearTimeout(searchTimer);searchId='';hasActiveSearch=true;expandedPacks.clear();packSelections.clear();
  const q=item.title+(item.year?' '+item.year:'');
  $('movie-query').value=q;view('search');$('search-intro').hidden=true;$('search-content').hidden=false;
  $('source-notices').hidden=true;$('subject-list').replaceChildren();$('quality-filter').value='all';
  $('search-connect').hidden=true;$('search-connect-baidu').hidden=true;$('search-connect-115').hidden=true;
  sourceFilter='direct';currentResults=[];filters();subject({query:q,title:item.title,year:item.year,poster:item.poster});
  $('search-stage').classList.add('loading');$('search-stage').textContent='正在读取片单候选版本…';renderResults();$('search-button').disabled=true;
  try{const r=await api('/api/studio/items/'+encodeURIComponent(item.id)+'/search',{});searchId=r.id;pollSearch(r.id);}
  catch(error){$('search-stage').classList.remove('loading');$('search-stage').textContent=error.message;$('search-button').disabled=false;}
}
async function watchAction(item, action){
  await api('/api/studio/items/'+encodeURIComponent(item.id)+'/'+action,{});
  await refreshStudio();
  toast({check:'已安排单次巡检，找到候选后等你选版本',pause:'已暂停后续巡检，正在下载的任务不受影响',resume:'已恢复关注',watched:'已标记看过，NAS 影片保留',remove:'已移出想看片单，NAS 文件和任务保留'}[action] || '已更新');
}
function setConnRow(prefix, ok, desc, btnId = null, okLabel = '重新连接', offLabel = '去连接') {
  const pill = $(prefix + '-pill');
  if (pill) { pill.textContent = ok ? (prefix === 'douban' ? '已绑定' : '已连接') : (prefix === 'douban' ? '未绑定' : '未连接'); pill.classList.toggle('ok', !!ok); }
  if ($(prefix + '-state')) $(prefix + '-state').textContent = desc;
  if (btnId && $(btnId)) $(btnId).textContent = ok ? okLabel : offLabel;
}
function renderDoubanState() {
  const d = studioState.douban || {};
  const uid = d.uid || '';
  if ($('watch-douban-uid') && document.activeElement !== $('watch-douban-uid')) $('watch-douban-uid').value = uid;
  if ($('settings-douban-uid') && document.activeElement !== $('settings-douban-uid')) $('settings-douban-uid').value = uid;
  if ($('settings-douban-auto')) $('settings-douban-auto').checked = d.auto_sync !== false;
  setConnRow('douban', !!uid, uid ? 'UID ' + uid + (d.last_sync ? ' · 最近同步 ' + shortDate(d.last_sync) : ' · 已启用想看同步') : '绑定 UID 后自动导入“想看”并搜索片源', 'focus-douban-uid', '同步设置', '去绑定');
  if ($('watch-douban-status')) $('watch-douban-status').textContent = d.last_error ? '上次同步提示：' + d.last_error : uid ? '已绑定 UID ' + uid + (d.last_sync ? ' · 上次同步 ' + shortDate(d.last_sync) + '（' + (d.last_count || 0) + ' 部）' : ' · 点击右侧立即拉取豆瓣“想看”并搜片') : '输入豆瓣 UID 或个人主页链接，一键拉取豆瓣“想看”并搜片源';
}
async function syncDouban(uid, autoSync, statusEl, button) {
  if (button) button.disabled = true;
  if (statusEl) statusEl.textContent = uid ? '正在读取豆瓣“想看”并导入片单…' : '正在更新豆瓣绑定…';
  try {
    const r = await api('/api/studio/douban', {uid, ...(autoSync !== undefined ? {auto_sync: autoSync} : {}), sync: !!uid, trigger_check: true});
    await refreshStudio();
    const msg = !uid ? '已解除豆瓣 UID 绑定' : ('已同步豆瓣想看 ' + r.fetched + ' 部（新增 ' + r.added + ' 部，已自动安排搜片）');
    if (statusEl) statusEl.textContent = msg;
    toast(msg);
  } catch (err) {
    if (statusEl) statusEl.textContent = err.message;
    toast(err.message);
  } finally {
    if (button) button.disabled = false;
  }
}
function openFollowDialog(item) {
  followItem = item;
  $('follow-title').textContent = '连载追更 · ' + item.title;
  $('follow-url').value = item.share_url || '';
  $('follow-code').value = item.share_code || '';
  $('follow-auto').checked = !!item.auto_follow;
  $('follow-error').textContent = '';
  $('follow-dialog').showModal();
}
function renderNotifications(cfg) {
  notifyConfig = cfg || {};
  if (!$('notify-enabled')) return;
  $('notify-enabled').checked = !!notifyConfig.enabled;
  $('notify-complete').checked = notifyConfig.on_complete !== false;
  $('notify-fail').checked = notifyConfig.on_fail !== false;
  $('notify-cookie').checked = notifyConfig.on_cookie_expired !== false;
  $('notify-ha-url').value = notifyConfig.ha_url || '';
  $('notify-ha-svc').value = notifyConfig.ha_service || 'notify/notify';
  $('notify-tg-chat').value = notifyConfig.tg_chat_id || '';
  $('notify-bark').value = '';
  $('notify-ha-token').value = '';
  $('notify-tg-token').value = '';
  $('notify-webhook').value = '';
  $('notify-bark-flag').textContent = notifyConfig.bark_configured ? '（已配置）' : '';
  $('notify-ha-flag').textContent = notifyConfig.ha_configured ? '（已配置）' : '';
  $('notify-tg-flag').textContent = notifyConfig.tg_configured ? '（已配置）' : '';
  $('notify-wh-flag').textContent = notifyConfig.webhook_configured ? '（已配置）' : '';
  $('notify-bark').placeholder = notifyConfig.bark_configured ? '已配置，留空保持不变，输入 CLEAR 可清除' : 'https://api.day.app/你的Key';
  $('notify-ha-token').placeholder = notifyConfig.ha_configured ? '令牌已配置，留空保持不变，输入 CLEAR 可清除' : 'Home Assistant 长期访问令牌（选填）';
  $('notify-tg-token').placeholder = notifyConfig.tg_configured ? 'Token 已配置，留空保持不变，输入 CLEAR 可清除' : 'Bot Token';
  $('notify-webhook').placeholder = notifyConfig.webhook_configured ? '已配置，留空保持不变，输入 CLEAR 可清除' : 'https://...';
}
function renderWatchlist(){
  renderDoubanState();
  const items=studioState.items || [],watching=items.filter(i=>i.monitoring && !['saved','watched'].includes(i.state)),ready=items.filter(i=>i.state==='ready'),saved=items.filter(i=>i.state==='saved');
  $('watch-stat-watching').textContent=watching.length;$('watch-stat-ready').textContent=ready.length;$('watch-stat-saved').textContent=saved.length;
  $('watch-radar-label').textContent=!studioState.engine?.healthy?'资源巡检暂缓':studioState.settings?.enabled?'每 '+(studioState.settings.interval_hours || 6)+' 小时自动巡检一次':'定时巡检已暂停';
  const badgeCount=ready.length || items.length;
  $('nav-watch').textContent=badgeCount;$('nav-watch').hidden=!badgeCount;
  $('radar-enabled').checked=!!studioState.settings?.enabled;$('radar-interval').value=String(studioState.settings?.interval_hours || 6);
  if ($('auto-rename-toggle')) $('auto-rename-toggle').checked = !!studioState.settings?.auto_rename;
  if ($('restore-disguised-toggle')) $('restore-disguised-toggle').checked = studioState.settings?.restore_disguised !== false;
  if ($('auto-nfo-toggle')) $('auto-nfo-toggle').checked = studioState.settings?.auto_write_nfo !== false;
  if ($('auto-clean-cloud-toggle')) $('auto-clean-cloud-toggle').checked = !!studioState.settings?.auto_clean_cloud;
  const visible=items.filter(watchMatches);
  $('watch-grid').replaceChildren(...visible.map(i=>{
    const card=el('article','watch-card');card.append(poster(i.poster,i.title));
    const body=el('div','watch-body'),top=el('div','job-top');
    let label=watchStateNames[i.state] || '关注中';
    if(i.state==='watching' && i.not_before>Date.now()/1000)label='等待开始';
    if(i.manual_requested)label='已安排巡检';
    top.append(el('h3','job-title',i.title+(i.year?'（'+i.year+'）':'')),el('span','job-state'+(i.state==='needs_attention'?' failed':i.state==='paused'?' queued':''),label));
    body.append(top);
    const s=i.summary || {},meta=el('div','watch-meta');
    meta.append(el('span','',i.media_type==='tv'?'剧集':'电影'),el('span','',i.quality==='any'?'画质不限':i.quality==='2160p'?'4K 偏好':'1080P 偏好'));
    if(i.share_url)meta.append(el('span','badge','已绑追更'+(i.auto_follow?'·自动入队':'')+(i.synced_fids?.length?' ('+i.synced_fids.length+'集)':'')));
    if(i.last_checked)meta.append(el('span','',(s.matching || 0)+' 个候选 · '+(s.verified || 0)+' 个已核验'));
    else meta.append(el('span','',i.not_before>Date.now()/1000?'开始查找：'+shortDate(i.not_before):'等待首次巡检'));
    body.append(meta);
    const note=i.state==='needs_attention'?(s.error || '本次巡检未完成，可重试'):i.state==='saved'?'已核对保存到 NAS':i.state==='watched'?'已标记看过，NAS 影片保留':i.monitoring?'下次巡检：'+shortDate(Math.max(i.next_check || 0,i.not_before || 0)):'已暂停后续巡检';
    body.append(el('p','watch-note',note));
    const actions=el('div','job-actions');actions.style.marginTop='12px';
    const pick=el('button','button secondary small-button','查看版本');pick.addEventListener('click',()=>openWatchVersions(i));actions.append(pick);
    const mkBtn=(text,fn)=>{const b=el('button','text-button',text);b.addEventListener('click',async()=>{b.disabled=true;try{await fn();}catch(e){toast(e.message);}finally{b.disabled=false;}});return b;};
    if(i.media_type==='tv'){
      if(i.share_url){
        actions.append(mkBtn('检查新集',async()=>{
          const r=await api('/api/studio/items/'+encodeURIComponent(i.id)+'/follow-check',{});
          await refreshStudio();await refreshJobs();
          if(r.enqueued){toast('发现 '+r.new_count+' 集更新，已自动入队 '+r.enqueued+' 集','查看任务 →',()=>view('downloads'));}
          else if(r.new_count){toast('发现 '+r.new_count+' 集新更新，可点「查看版本」或开启自动入队');}
          else{toast('追更检查完成，当前共 '+r.total+' 集，暂无新增');}
        }));
      }
      actions.append(mkBtn(i.share_url?'追更设置':'绑定追更',()=>openFollowDialog(i)));
    }
    actions.append(mkBtn('检查一次',()=>watchAction(i,'check')));
    if(!['saved','watched'].includes(i.state))actions.append(mkBtn(i.monitoring?'暂停':'继续关注',()=>watchAction(i,i.monitoring?'pause':'resume')));
    if(i.state==='saved')actions.append(mkBtn('标记已看',()=>watchAction(i,'watched')));
    actions.append(mkBtn('移出',async()=>{if(confirm('将《'+i.title+'》移出想看片单？已有下载任务和 NAS 文件保留。'))await watchAction(i,'remove');}));
    body.append(actions);card.append(body);return card;
  }));
  $('watch-empty').hidden=!!visible.length;
  const events=(studioState.events || []).slice(0,6);
  $('watch-events').replaceChildren(...(events.length?events.map(e=>{const row=el('div','watch-event');row.append(el('span','',e.title+' · '+e.message),el('small','',shortDate(e.created_at)));return row;}):[el('p','muted small','片单的每次巡检、选版本与入库动态都会记在这里。')]));
}
async function refreshStudio(){studioState=await api('/api/studio/state');renderWatchlist();}
async function boot(){
  try{const r=await api('/api/bootstrap');csrf=r.csrf;currentJobs=r.jobs || [];signedIn=true;$('login-view').hidden=true;$('app-view').hidden=false;
    nasDestination=r.destination || '/NAS/影视/电影';nasTvDestination=r.tv_destination || nasDestination;
    $('settings-destination').textContent='电影：'+formatNasPath(nasDestination)+(nasTvDestination && nasTvDestination!==nasDestination?' · 电视剧：'+formatNasPath(nasTvDestination):'');
    if ($('library-destination')) $('library-destination').textContent=formatNasPath(nasDestination)+(nasTvDestination && nasTvDestination!==nasDestination?' & '+formatNasPath(nasTvDestination).split(' / ').at(-1):'')+' · 在电视或手机的 SMB 播放器中打开';
    if ($('sidebar-nas-link')) { const baseDir = nasDestination.replace(/\/[^/]+$/, '') || nasDestination; $('sidebar-nas-link').href = openlistBase() + baseDir.split('/').map(encodeURIComponent).join('/'); }
    setConnRow('quark', r.quark_connected, r.quark_connected ? '分享自动核验与 OpenList 直传 NAS' : '尚未连接，请用夸克 App 扫码', 'connect-quark');
    setConnRow('p115', r.p115_connected, r.p115_connected ? '分享直传 NAS 与磁力云端离线' : '尚未连接，请用 115 App 扫码', 'connect-115');
    setConnRow('baidu', r.baidu_connected, r.baidu_connected ? (r.baidu_openlist_enabled ? 'OpenList 官方直传模式' : '亚瑟断点续传模式（遵循官方限速）') : '尚未连接，支持扫码或 Cookie 接入', 'connect-baidu');
    setConnRow('douban', !!r.douban_uid, r.douban_uid ? 'UID ' + r.douban_uid + ' · 已启用想看同步' : '绑定 UID 后自动导入“想看”并搜索片源', 'focus-douban-uid', '同步设置', '去绑定');
    setConnRow('magnet', r.magnet_enabled, r.magnet_enabled ? '磁力下载与 IPv6 加速，完成后转存 NAS' : '尚未连接磁力下载器');
    const ps = r.pansou || {};
    setConnRow('pansou', !!ps.ok, ps.ok ? ('已加载 ' + (ps.plugin_count || 0) + ' 个搜索插件' + (ps.tg_reachable ? (' · ' + (ps.channels_count || 0) + ' 个 TG 频道在线') : ' · 国内直连模式（TG 需代理恢复）')) : '聚合搜索服务未响应');
    renderIndexers(r.indexers || []);
    renderNotifications(r.notifications || {});
    if ($('auto-rename-toggle')) $('auto-rename-toggle').checked = !!r.auto_rename;
    if ($('restore-disguised-toggle')) $('restore-disguised-toggle').checked = r.restore_disguised !== false;
    if ($('auto-nfo-toggle')) $('auto-nfo-toggle').checked = r.auto_write_nfo !== false;
    if ($('auto-clean-cloud-toggle')) $('auto-clean-cloud-toggle').checked = !!r.auto_clean_cloud;
    if ($('mcp-status-text')) $('mcp-status-text').textContent = r.mcp_enabled ? '已启用 MCP 访问令牌（端点：' + location.origin + '/api/mcp，Bearer 鉴权）。如需重新查看请点下方轮换令牌。' : '未启用。生成访问令牌后，你的 AI 助手可直接通过 POST /api/mcp 查 NAS 片库、跨多源搜片与管理想看片单（绝不擅自下载）。';
    renderJobs();refreshStudio().catch(()=>{});const startView=location.hash.slice(1) || (location.pathname==='/studio'?'watchlist':'discover');view(startView,false);loadDiscover();clearInterval(jobTimer);jobTimer=setInterval(()=>{if(signedIn){refreshJobs().catch(()=>$('refresh-label').textContent='正在重新连接');if(!$('view-watchlist').hidden)refreshStudio().catch(()=>{});}},5000);
    clearInterval(discoverTimer);discoverTimer=setInterval(()=>{if(signedIn && !document.hidden && !$('view-discover').hidden && Date.now()-discoverCheckedAt>=3600000)loadDiscover();},60000);
  }catch{showLogin();}
}
$('login-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;$('login-error').textContent='';try{const r=await api('/api/login',{username:$('login-username').value.trim(),password:$('login-password').value});csrf=r.csrf;$('login-password').value='';await boot();}catch(error){$('login-error').textContent=error.message;}finally{b.disabled=false;}});
$('search-form').addEventListener('submit',e=>{e.preventDefault();$('movie-query').blur();beginSearch($('movie-query').value);});
$('main-nav').addEventListener('click',e=>{const b=e.target.closest('[data-view]');if(b)view(b.dataset.view);});
window.addEventListener('hashchange',()=>view(location.hash.slice(1),false));
$('hero-search').addEventListener('click',()=>{$('movie-query').scrollIntoView({behavior:'smooth',block:'center'});$('movie-query').focus();});
$('search-back-discover').addEventListener('click',()=>view('discover'));
$('search-goto-jobs').addEventListener('click',()=>view('downloads'));
document.querySelectorAll('[data-query]').forEach(b=>b.addEventListener('click',()=>beginSearch(b.dataset.query)));
$('provider-filters').addEventListener('click',e=>{const b=e.target.closest('[data-source]');if(!b)return;sourceFilter=b.dataset.source;filters();renderResults();});
$('sort-filter').addEventListener('change',()=>{sortMode=$('sort-filter').value;renderResults();});
$('quality-filter').addEventListener('change',renderResults);
$('discover-tabs').addEventListener('click',e=>{const b=e.target.closest('[data-type]');if(!b)return;discoverType=b.dataset.type;document.querySelectorAll('[data-type]').forEach(n=>n.classList.toggle('active',n===b));$('discover-grid').replaceChildren();loadDiscover();});
['refresh-discover','retry-discover'].forEach(id=>$(id).addEventListener('click',()=>loadDiscover(true)));
$('show-all-results').addEventListener('click',()=>{sourceFilter='all';filters();renderResults();});
['search-connect','files-connect'].forEach(id=>$(id).addEventListener('click',()=>{$('files-dialog').close();$('connect-quark').click();}));
['search-connect-baidu','files-connect-baidu'].forEach(id=>$(id).addEventListener('click',()=>{$('files-dialog').close();$('connect-baidu').click();}));
['search-connect-115','files-connect-115'].forEach(id=>$(id).addEventListener('click',()=>{$('files-dialog').close();$('connect-115').click();}));
['show-add','empty-add'].forEach(id=>$(id).addEventListener('click',openAdd));
['browse-own-quark','browse-own-from-share'].forEach(id=>$(id).addEventListener('click',()=>openPersonalFiles('quark')));
['browse-own-115','browse-own-115-from-share'].forEach(id=>$(id).addEventListener('click',()=>openPersonalFiles('115')));
['browse-own-baidu','browse-own-baidu-from-share'].forEach(id=>$(id).addEventListener('click',()=>openPersonalFiles('baidu')));
$('browse-share').addEventListener('click',()=>loadCloudFolder());
$('cloud-prev').addEventListener('click',()=>{if(fileBrowser && fileBrowser.page>1){fileBrowser.page--;loadCloudFolder();}});
$('cloud-next').addEventListener('click',()=>{if(fileBrowser){fileBrowser.page++;loadCloudFolder();}});
$('add-tabs').addEventListener('click',e=>{const b=e.target.closest('[data-kind]');if(b)setAddKind(b.dataset.kind);});
$('add-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;$('add-error').textContent='';try{if(addKind==='share' || addKind==='baidu' || addKind==='115'){$('add-dialog').close();await beginSearch($('add-title').value.trim(),$('add-url').value.trim(),$('add-code').value.trim(),addKind==='share'?'quark':addKind);}else{const file=$('add-torrent-file').files[0];if(file){const fd=new FormData();fd.append('file',file);fd.append('title',$('add-title').value.trim());const resp=await fetch('/api/torrents/upload',{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':csrf,Accept:'application/json'},body:fd});const r=await resp.json();if(!resp.ok||r.error)throw new Error(r.error||'种子解析失败');$('add-dialog').close();confirmMagnet(r.candidate,r.metadata);}else{const raw=$('add-url').value.trim();if(!raw)throw new Error('请粘贴磁力链接或选择 .torrent 文件');const r=await api('/api/magnets/preview',{title:$('add-title').value.trim(),magnet:raw});$('add-dialog').close();if((r.candidates || []).length > 1){hasActiveSearch=true;view('search');$('search-intro').hidden=true;$('search-content').hidden=false;currentResults=r.candidates;sourceFilter='magnet';filters();subject({query:'批量磁力导入',title:'批量磁力导入（'+r.candidates.length+' 条）'});$('search-stage').textContent='已解析 '+r.candidates.length+' 条磁力，请逐条选择下载';renderResults();}else{confirmMagnet(r.candidate);}}}}catch(error){$('add-error').textContent=error.message;if(!$('add-dialog').open)$('add-dialog').showModal();}finally{b.disabled=false;}});
$('play-dialog').addEventListener('close',()=>{saveCurrentPlayProgress(true);$('play-video').pause();$('play-video').removeAttribute('src');$('play-video').querySelectorAll('track').forEach(t=>t.remove());$('play-controls').hidden=true;$('play-subtitles-box').hidden=true;if(!$('view-library').hidden)loadLibrary();});
$('play-video').addEventListener('timeupdate',()=>saveCurrentPlayProgress(false));
$('play-video').addEventListener('pause',()=>saveCurrentPlayProgress(true));
$('play-video').addEventListener('ended',()=>{saveCurrentPlayProgress(true);if(playSession && playSession.currentIdx + 1 < playSession.files.length){toast('本集播放完毕，正在切换下一集');playFileAt(playSession.currentIdx + 1, 0);}});
$('play-prev-btn').addEventListener('click',()=>{if(playSession && playSession.currentIdx > 0){saveCurrentPlayProgress(true);playFileAt(playSession.currentIdx - 1, 0);}});
$('play-next-btn').addEventListener('click',()=>{if(playSession && playSession.currentIdx + 1 < playSession.files.length){saveCurrentPlayProgress(true);playFileAt(playSession.currentIdx + 1, 0);}});
$('play-speed').addEventListener('change',()=>{$('play-video').playbackRate = Number($('play-speed').value || 1);});
$('play-sub-select').addEventListener('change',()=>{attachSubtitleTrack($('play-video'), $('play-sub-select').value);});
$('play-qr-btn').addEventListener('click',()=>{if(!playSession || playSession.currentIdx < 0)return;const f=playSession.files[playSession.currentIdx];openQrDialog('扫码播放 · ' + f.name, '用手机 / 电视播放器扫码播放当前原画直链', openlistBase() + f.stream_path);});
if($('library-qr-btn'))$('library-qr-btn').addEventListener('click',()=>{const baseDir=nasDestination.replace(/\/[^/]+$/,'')||nasDestination;openQrDialog('扫码挂载家庭片库（WebDAV）','在 MarcoMovie / Infuse / VidHub / Kodi 中扫码即可快速添加 OpenList WebDAV 地址',openlistBase()+'/dav'+baseDir);});
if($('qr-dialog-copy'))$('qr-dialog-copy').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(currentQrUrl);toast('地址已复制');}catch{toast(currentQrUrl);}});
if($('theme-toggle'))$('theme-toggle').addEventListener('click',()=>{const cur=document.documentElement.dataset.theme==='light'?'dark':'light';applyTheme(cur);});
$('play-sub-close').addEventListener('click',()=>{$('play-subtitles-box').hidden=true;});
$('test-indexer').addEventListener('click',async()=>{const b=$('test-indexer');b.disabled=true;const kind=$('indexer-kind').value;$('indexer-status').textContent='正在测试连通性…';try{await api('/api/indexers/test',{url:$('indexer-url').value.trim(),apikey:$('indexer-key').value.trim(),kind});$('indexer-status').textContent='连接成功，返回有效 XML / RSS 数据';}catch(err){$('indexer-status').textContent=err.message;}finally{b.disabled=false;}});
$('indexer-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;const kind=$('indexer-kind').value;$('indexer-status').textContent='正在保存来源…';try{const r=await api('/api/indexers',{name:$('indexer-name').value.trim(),url:$('indexer-url').value.trim(),apikey:$('indexer-key').value.trim(),kind});$('indexer-name').value='';$('indexer-url').value='';$('indexer-key').value='';renderIndexers(r.indexers);$('indexer-status').textContent='来源已保存，搜索时自动聚合';toast('自定义片源已添加');}catch(err){$('indexer-status').textContent=err.message;}finally{b.disabled=false;}});
$('confirm-download').addEventListener('click',()=>{if(pendingMagnet)queue(pendingMagnet,$('confirm-download'));});
$('confirm-115-offline').addEventListener('click',async()=>{
  if(!pendingMagnet)return;
  const b=$('confirm-115-offline');b.disabled=true;$('confirm-error').textContent='';$('open-115-offline-dir').hidden=true;
  try{
    const r=await api('/api/p115/offline',{candidate_id:pendingMagnet.id});
    lastOffline115Dir={id:r.folder_cid,name:r.folder_name || '亚瑟离线下载'};
    $('magnet-file-status').textContent=(r.reused?'该磁力已在 115 离线任务中':'已提交 115 云端离线（目录：'+lastOffline115Dir.name+'）')+'。热门磁力通常几秒完成，点下方按钮直接浏览并整季/单集直传 NAS。';
    $('open-115-offline-dir').hidden=false;toast('已提交 115 云端离线');
  }catch(error){
    if(error.code==='p115_login_required'){$('confirm-dialog').close();$('connect-115').click();toast('请先扫码连接 115 网盘');}
    else{$('confirm-error').textContent=error.message;}
  }finally{b.disabled=false;}
});
$('open-115-offline-dir').addEventListener('click',()=>{if(lastOffline115Dir)openPersonalFiles('115',lastOffline115Dir);});
$('batch-select-all').addEventListener('change',e=>{
  const selectable=currentBatchFiles.filter(c=>['share','personal'].includes(c.kind) && !c.existing_job);
  selectedBatchIds=e.target.checked?new Set(selectable.map(c=>c.id)):new Set();
  $('files-list').querySelectorAll('.batch-check').forEach(ck=>ck.checked=e.target.checked);
  updateBatchBar();
});
async function submitBatchIds(ids, button){
  if(!ids.length)return;
  button.disabled=true;
  try{
    const mtype=$('batch-media-type').value;
    const r=await api('/api/download/batch',{candidate_ids:ids,folder_name:$('batch-folder-name').value.trim(),media_type:mtype,...(activeWatchId?{watch_id:activeWatchId}:{})});
    const idSet=new Set(ids);
    currentBatchFiles.forEach(f=>{if(idSet.has(f.id))f.existing_job='queued';});
    currentResults.forEach(f=>{if(idSet.has(f.id))f.existing_job='queued';});
    selectedBatchIds=new Set();
    await refreshJobs();refreshStudio().catch(()=>{});
    if(!$('view-search').hidden)renderResults();
    $('files-list').querySelectorAll('.batch-check').forEach(ck=>{if(ck.checked){ck.checked=false;ck.disabled=true;}});
    updateBatchBar();
    toast('已将 '+r.created+' 集合并为 1 组'+(mtype==='tv'?'电视剧':'电影')+'任务'+(r.reused?'（'+r.reused+' 集已在记录中）':'')+'，可继续挑片', '查看任务 →', () => { $('files-dialog').close(); view('downloads'); });
  }catch(error){toast(error.message);updateBatchBar();}
}
$('batch-download-btn').addEventListener('click',()=>{
  const ids=currentBatchFiles.filter(c=>selectedBatchIds.has(c.id) && !c.existing_job).map(c=>c.id);
  submitBatchIds(ids, $('batch-download-btn'));
});
$('batch-download-all-btn').addEventListener('click',()=>{
  const ids=currentBatchFiles.filter(c=>['share','personal'].includes(c.kind) && !c.existing_job).map(c=>c.id);
  submitBatchIds(ids, $('batch-download-all-btn'));
});
['top-add-watch','hero-watch','watch-add-btn','watch-empty-add'].forEach(id=>$(id).addEventListener('click',()=>openWatchDialog()));
$('watch-check-all').addEventListener('click',async()=>{const b=$('watch-check-all');b.disabled=true;try{const r=await api('/api/studio/check-all',{});await refreshStudio();toast(r.queued?'已安排 '+r.queued+' 项巡检，搜索不会自动下载':'暂无需要巡检的关注项目');}catch(e){toast(e.message);}finally{b.disabled=false;}});
$('watch-filters').addEventListener('click',e=>{const b=e.target.closest('[data-wfilter]');if(!b)return;watchFilter=b.dataset.wfilter;$('watch-filters').querySelectorAll('button').forEach(n=>n.classList.toggle('active',n===b));renderWatchlist();});
$('identify-title').addEventListener('click',async()=>{const b=$('identify-title');b.disabled=true;try{const r=await api('/api/studio/identify',{query:$('watch-title').value.trim()});const matches=r.metadata?.subjects || [];$('identified-titles').replaceChildren(...matches.map(m=>{const x=el('button','',m.title+(m.year?' '+m.year:''));x.type='button';x.addEventListener('click',()=>{$('watch-title').value=m.title;$('watch-year').value=m.year || '';pendingWatchPoster=m.poster || '';});return x;}));if(!matches.length)toast('暂未匹配到豆瓣词条，可直接按填写片名加入');}catch(e){toast(e.message);}finally{b.disabled=false;}});
$('watch-title').addEventListener('input',()=>{pendingWatchPoster='';});
$('watch-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;$('watch-error').textContent='';try{const before=$('watch-date').value?new Date($('watch-date').value+'T00:00:00').getTime()/1000:0;const r=await api('/api/studio/items',{title:$('watch-title').value.trim(),year:$('watch-year').value.trim(),media_type:$('watch-type').value,quality:$('watch-quality').value,not_before:before,poster:pendingWatchPoster});$('watch-dialog').close();await refreshStudio();view('watchlist');toast(r.reused?'这部影片已在想看片单里':'已记入想看片单，定时巡检后等你选版本');}catch(err){$('watch-error').textContent=err.message;}finally{b.disabled=false;}});
$('radar-settings-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{await api('/api/studio/settings',{enabled:$('radar-enabled').checked,interval_hours:Number($('radar-interval').value),auto_rename:$('auto-rename-toggle').checked,restore_disguised:$('restore-disguised-toggle').checked,auto_write_nfo:$('auto-nfo-toggle').checked,auto_clean_cloud:$('auto-clean-cloud-toggle').checked});await refreshStudio();toast('巡检与整理设置已保存');}catch(err){toast(err.message);}finally{b.disabled=false;}});
if($('mcp-generate-btn'))$('mcp-generate-btn').addEventListener('click',async()=>{
  const b=$('mcp-generate-btn');b.disabled=true;
  try{
    const r=await api('/api/mcp/token',{clear:false});
    $('mcp-status-text').textContent='已生成新令牌（仅展示这一次，请立即复制保存）：';
    const snippet=JSON.stringify({mcpServers:{yingcang:{url:location.origin+'/api/mcp',headers:{Authorization:'Bearer '+r.token}}}},null,2);
    $('mcp-token-box').textContent=snippet;$('mcp-token-box').hidden=false;
    toast('MCP 令牌已生成');
  }catch(err){toast(err.message);}finally{b.disabled=false;}
});
if($('mcp-clear-btn'))$('mcp-clear-btn').addEventListener('click',async()=>{
  if(!confirm('关闭 MCP 接口并吊销当前令牌？'))return;
  const b=$('mcp-clear-btn');b.disabled=true;
  try{
    await api('/api/mcp/token',{clear:true});
    $('mcp-token-box').hidden=true;$('mcp-token-box').textContent='';
    $('mcp-status-text').textContent='未启用。生成访问令牌后，你的 AI 助手可直接通过 POST /api/mcp 查 NAS 片库、跨多源搜片与管理想看片单（绝不擅自下载）。';
    toast('MCP 接口已关闭');
  }catch(err){toast(err.message);}finally{b.disabled=false;}
});
$('notify-settings-form').addEventListener('submit',async e=>{
  e.preventDefault();const b=e.submitter;b.disabled=true;$('notify-status').textContent='正在保存通知设置…';
  const pickSecret=(id, configured)=>{const v=$(id).value.trim();if(v.toUpperCase()==='CLEAR')return '';if(!v && configured)return '__KEEP__';return v;};
  try{
    const r=await api('/api/notifications',{
      enabled:$('notify-enabled').checked,
      on_complete:$('notify-complete').checked,
      on_fail:$('notify-fail').checked,
      on_cookie_expired:$('notify-cookie').checked,
      bark_url:pickSecret('notify-bark', notifyConfig.bark_configured),
      ha_url:$('notify-ha-url').value.trim(),
      ha_service:$('notify-ha-svc').value.trim() || 'notify/notify',
      ha_token:pickSecret('notify-ha-token', notifyConfig.ha_configured),
      tg_bot_token:pickSecret('notify-tg-token', notifyConfig.tg_configured),
      tg_chat_id:$('notify-tg-chat').value.trim(),
      webhook_url:pickSecret('notify-webhook', notifyConfig.webhook_configured),
    });
    renderNotifications(r.notifications);
    $('notify-status').textContent='通知设置已保存';
    toast('消息推送设置已保存');
  }catch(err){$('notify-status').textContent=err.message;toast(err.message);}
  finally{b.disabled=false;}
});
$('notify-test-btn').addEventListener('click',async()=>{
  const b=$('notify-test-btn');b.disabled=true;$('notify-status').textContent='正在发送测试推送…';
  try{
    const r=await api('/api/notifications/test',{});
    const sent=(r.sent || []).join('、');
    const errs=(r.errors || []).join('；');
    $('notify-status').textContent=sent?('测试推送已发送至：'+sent+(errs?'（部分异常：'+errs+'）':'')):(errs || '请先配置至少一个推送渠道并保存');
    toast(sent?'测试通知已发出':'测试推送未发出：'+(errs || '未配置推送渠道'));
  }catch(err){$('notify-status').textContent=err.message;toast(err.message);}
  finally{b.disabled=false;}
});
$('follow-form').addEventListener('submit',async e=>{
  e.preventDefault();if(!followItem)return;
  const b=e.submitter;b.disabled=true;$('follow-error').textContent='';
  try{
    await api('/api/studio/items/'+encodeURIComponent(followItem.id)+'/follow',{
      share_url:$('follow-url').value.trim(),
      share_code:$('follow-code').value.trim(),
      auto_follow:$('follow-auto').checked,
    });
    $('follow-dialog').close();await refreshStudio();
    toast($('follow-url').value.trim()?'已保存连载追更绑定':'已解除连载追更绑定');
  }catch(err){$('follow-error').textContent=err.message;}
  finally{b.disabled=false;}
});
$('detail-search-btn').addEventListener('click',()=>{if(!detailMovie)return;const m=detailMovie;$('detail-dialog').close();beginSearch(m.title+(m.year?' '+m.year:''));});
$('detail-watch-btn').addEventListener('click',()=>{if(!detailMovie)return;const m=detailMovie;$('detail-dialog').close();openWatchDialog(m);});
$('detail-play-btn').addEventListener('click',()=>{if(!detailMovie || !detailMovie.library_path)return;const m=detailMovie;$('detail-dialog').close();openLibraryPlayer({title:m.title,year:m.year,path:m.library_path,media_type:m.kind || 'movie'});});
$('mini-hud-go').addEventListener('click',()=>view('downloads'));
if($('library-search'))$('library-search').addEventListener('input',()=>{librarySearch=$('library-search').value.trim().toLowerCase();renderLibrary();});
$('check-magnet-files').addEventListener('click',checkMagnetFiles);
$('confirm-dialog').addEventListener('close',()=>{clearTimeout(magnetProbeTimer);magnetProbeTicket++;});
$('job-filters').addEventListener('click',e=>{const b=e.target.closest('[data-state]');if(!b)return;jobFilter=b.dataset.state;document.querySelectorAll('[data-state]').forEach(n=>n.classList.toggle('active',n===b));renderJobs();});
$('jobs-discover').addEventListener('click',()=>view('discover'));$('refresh-library').addEventListener('click',loadLibrary);
$('library-tabs').addEventListener('click',e=>{const b=e.target.closest('[data-ltype]');if(!b)return;libraryFilter=b.dataset.ltype;$('library-tabs').querySelectorAll('button').forEach(n=>n.classList.toggle('active',n===b));renderLibrary();});
['show-settings','mobile-settings','show-source-info'].forEach(id=>$(id).addEventListener('click',()=>$('settings-dialog').showModal()));
document.querySelectorAll('[data-close]').forEach(b=>b.addEventListener('click',()=>$(b.dataset.close).close()));
$('files-dialog').addEventListener('close',()=>{clearTimeout(inspectTimer);fileRequest++;fileBrowser=null;});$('quark-dialog').addEventListener('close',()=>clearInterval(qrTimer));$('baidu-dialog').addEventListener('close',()=>clearInterval(baiduQrTimer));$('p115-dialog').addEventListener('close',()=>clearInterval(p115QrTimer));
$('logout-button').addEventListener('click',async()=>{await api('/api/logout',{});$('settings-dialog').close();showLogin();});
$('connect-quark').addEventListener('click',async()=>{
  $('settings-dialog').close();$('quark-dialog').showModal();$('quark-qr').removeAttribute('src');$('quark-qr-status').textContent='正在生成二维码…';clearInterval(qrTimer);
  try{const r=await api('/api/quark/connect',{});$('quark-qr').src='/api/quark/connect/'+r.id+'/image';$('quark-qr-status').textContent='等待 App 扫码确认';qrTimer=setInterval(async()=>{try{const s=await api('/api/quark/connect/'+r.id+'/status');if(s.status==='connected'){clearInterval(qrTimer);$('quark-qr-status').textContent='连接成功，可以开始查找影片';setConnRow('quark',true,'分享自动核验与 OpenList 直传 NAS','connect-quark');toast('夸克网盘已连接');}else if(s.status==='expired'){clearInterval(qrTimer);$('quark-qr-status').textContent='二维码已过期，请关闭后重新连接';}}catch(error){clearInterval(qrTimer);$('quark-qr-status').textContent=error.message;}},2300);}catch(error){$('quark-qr-status').textContent=error.message;}
});
$('connect-baidu').addEventListener('click',async()=>{
  $('settings-dialog').close();$('baidu-dialog').showModal();$('baidu-qr').removeAttribute('src');$('baidu-qr-status').textContent='正在生成百度扫码二维码…';$('baidu-cookie-status').textContent='';$('baidu-openlist-status').textContent='';clearInterval(baiduQrTimer);
  try{const r=await api('/api/baidu/connect',{});$('baidu-qr').src='/api/baidu/connect/'+r.id+'/image';$('baidu-qr-status').textContent='请使用百度网盘 App 扫码并确认登录';baiduQrTimer=setInterval(async()=>{try{const s=await api('/api/baidu/connect/'+r.id+'/status');if(s.status==='scanned'){$('baidu-qr-status').textContent='已扫码，请在百度网盘 App 点击确认登录';}else if(s.status==='connected'){clearInterval(baiduQrTimer);$('baidu-qr-status').textContent='连接成功，现在可以查看并下载百度分享';setConnRow('baidu',true,'亚瑟断点续传模式（遵循官方限速）','connect-baidu');toast('百度网盘已连接');}else if(s.status==='failed'){clearInterval(baiduQrTimer);$('baidu-qr-status').textContent=s.error || '登录未能完成，可尝试下方 Cookie 连接';}else if(s.status==='expired'){clearInterval(baiduQrTimer);$('baidu-qr-status').textContent='二维码已过期，请关闭后重新点击连接';}}catch(error){clearInterval(baiduQrTimer);$('baidu-qr-status').textContent=error.message;}},2300);}catch(error){$('baidu-qr-status').textContent=error.message;}
});
$('baidu-cookie-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;$('baidu-cookie-status').textContent='正在验证百度账号…';try{const r=await api('/api/baidu/cookie',{cookie:$('baidu-cookie-input').value.trim()});$('baidu-cookie-input').value='';$('baidu-cookie-status').textContent='验证并保存成功'+(r.username?'（'+r.username+'）':'');setConnRow('baidu',true,'亚瑟断点续传模式（遵循官方限速）','connect-baidu');toast('百度网盘已连接');}catch(error){$('baidu-cookie-status').textContent=error.message;}finally{b.disabled=false;}});
$('baidu-openlist-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;$('baidu-openlist-status').textContent='正在保存…';try{const r=await api('/api/baidu/openlist-token',{refresh_token:$('baidu-openlist-token').value.trim()});$('baidu-openlist-token').value='';$('baidu-openlist-status').textContent=r.enabled?'已保存 OpenList 官方刷新令牌':'已清除 OpenList 令牌，改回亚瑟断点续传模式';setConnRow('baidu',true,r.enabled?'OpenList 官方直传模式':'亚瑟断点续传模式（遵循官方限速）','connect-baidu');toast(r.enabled?'已启用 OpenList 百度官方直传':'已切换为亚瑟断点续传模式');}catch(error){$('baidu-openlist-status').textContent=error.message;}finally{b.disabled=false;}});
$('connect-115').addEventListener('click',async()=>{
  $('settings-dialog').close();$('p115-dialog').showModal();$('p115-qr').removeAttribute('src');$('p115-qr-status').textContent='正在生成 115 二维码…';$('p115-cookie-status').textContent='';clearInterval(p115QrTimer);
  try{const r=await api('/api/p115/connect',{});$('p115-qr').src='/api/p115/connect/'+r.id+'/image';$('p115-qr-status').textContent='请使用 115 App 扫码并确认授权';p115QrTimer=setInterval(async()=>{try{const s=await api('/api/p115/connect/'+r.id+'/status');if(s.status==='scanned'){$('p115-qr-status').textContent='已扫码，请在 115 App 点击确认登录';}else if(s.status==='connected'){clearInterval(p115QrTimer);$('p115-qr-status').textContent='连接成功，现在可以查看并下载 115 分享';setConnRow('p115',true,'分享直传 NAS 与磁力云端离线','connect-115');toast('115 网盘已连接');}else if(s.status==='failed'){clearInterval(p115QrTimer);$('p115-qr-status').textContent=s.error || '登录未能完成，可尝试下方 Cookie 连接';}else if(s.status==='expired'){clearInterval(p115QrTimer);$('p115-qr-status').textContent='二维码已过期，请关闭后重新连接';}}catch(error){clearInterval(p115QrTimer);$('p115-qr-status').textContent=error.message;}},2300);}catch(error){$('p115-qr-status').textContent=error.message;}
});
$('p115-cookie-form').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;$('p115-cookie-status').textContent='正在验证 115 账号…';try{await api('/api/p115/cookie',{cookie:$('p115-cookie-input').value.trim()});$('p115-cookie-input').value='';$('p115-cookie-status').textContent='验证并保存成功';setConnRow('p115',true,'分享直传 NAS 与磁力云端离线','connect-115');toast('115 网盘已连接');}catch(error){$('p115-cookie-status').textContent=error.message;}finally{b.disabled=false;}});
$('focus-douban-uid').addEventListener('click',()=>{$('settings-douban-uid').scrollIntoView({behavior:'smooth',block:'center'});if(window.innerWidth>700)$('settings-douban-uid').focus();});
$('watch-douban-form').addEventListener('submit',e=>{e.preventDefault();$('watch-douban-uid').blur();syncDouban($('watch-douban-uid').value.trim(),undefined,$('watch-douban-status'),$('watch-douban-btn'));});
$('settings-douban-form').addEventListener('submit',e=>{e.preventDefault();$('settings-douban-uid').blur();syncDouban($('settings-douban-uid').value.trim(),$('settings-douban-auto').checked,$('settings-douban-status'),e.submitter);});
boot();
