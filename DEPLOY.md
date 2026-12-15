# 映仓（YingCang）完整部署指南

> 本文档面向想从零搭建整套「家庭影视搜索 + 追更 + 多网盘/磁力下载 + 自动入库 NAS」环境的朋友。所有示例 IP、路径、账号和密钥均为占位符，请按自己的实际环境替换。

---

## 一、整体架构与组件分工

整套方案采用**轻量化微服务组合**，非常适合 **1GB~2GB 内存的 ARM 软路由、树莓派、小主机或各类 NAS（飞牛 fnOS / 群晖 / 极空间 / Unraid / 通用 Linux）**：

| 组件 | 默认端口 | 作用 | 是否必装 |
|---|---|---|---|
| **映仓（`movie-web`）** | `8091` | 统一 Web 前端与任务调度中心（找片、核验、选集、想看巡检、片库直出） | **必装** |
| **OpenList** | `5244` | 挂载你的 NAS 存储与网盘，负责把网盘文件直传写入 NAS | **必装** |
| **PanSou** | `8888` | 多站点 + Telegram 频道网盘/磁力并发聚合搜索 | 强烈推荐（已内置在 `compose.yaml`） |
| **qBittorrent** | `8080` | 磁力 / `.torrent` 种子下载，完成后由映仓校验并转存 NAS | 可选（只用网盘可不装） |

**资源占用参考**：
- 映仓 `movie-web`：约 `50~90 MB` 内存（限额 `128 MB`）
- `PanSou`：约 `40~100 MB` 内存（限额 `192 MB`，`GOMEMLIMIT=128MiB`）
- **硬盘需求**：NAS 空间存放最终影片；如果使用 BT 磁力下载，宿主机建议预留 `20~100 GB` 临时缓存空间（转存核对通过后会自动清理缓存）。

---

## 二、前置准备

### 1. 安装 Docker 与 Docker Compose
确保你的 Linux / NAS / 软路由已安装 Docker 与 `docker compose` 插件：

```bash
docker --version
docker compose version
```

### 2. 部署并配置 OpenList（必装）
如果你还没有 OpenList，可先启动一个 OpenList 容器（参考 [OpenList 官方文档](https://github.com/OpenListTeam/OpenList)），然后完成两步配置：

1. **挂载目标 NAS 影视目录**：
   - 在 OpenList 后台「存储 → 添加」中，挂载你的本地硬盘或局域网 SMB / WebDAV NAS（例如挂载路径设为 `/NAS`）；
   - 在该目录下提前建好两个子目录：
     - 电影目录：`/NAS/影视/电影`
     - 电视剧目录：`/NAS/影视/电视剧`
2. **获取 OpenList 管理员令牌（Token）**：
   - 登录 OpenList 后台 → **设置 → 其他 → 令牌（Token）**，复制备用（后面写入 `config.json`）。
3. **（仅使用 BT / 百度本地中转时需要）挂载本地缓存目录**：
   - 在 OpenList 中添加一条「本机存储」，将宿主机的 `./torrent-cache` 目录挂载为 OpenList 路径（例如 `/local/movie-web/torrent-cache`），以便下载完成后由 OpenList 拷贝到 NAS。

### 3. （可选）部署 qBittorrent
如果需要下载磁力链接：
1. 启动 qBittorrent 并启用 WebUI（默认端口 `8080`），记下 WebUI 账号和密码；
2. 将 qBittorrent 的下载目录映射至与映仓相同的缓存路径（例如宿主机 `/path/to/torrent-cache`）；
3. 建议在路由器中开启 IPv6 或放行 qBittorrent 监听端口，可明显提升热门种子的连接速度。

> **提示**：如果你有 115 网盘账号，映仓也支持把冷门或海外磁力一键提交到 **115 云端离线**，再经 OpenList 直传 NAS，不依赖本地 BT 速度。

---

## 三、部署映仓与 PanSou

> **最快方式（推荐新手）**：如果不想手写 `data/config.json` 和密码哈希，只需克隆仓库、`cp pansou.env.example pansou.env` 后直接运行 `docker compose pull && docker compose up -d`，浏览器打开 `http://<你的设备IP>:8091` 即可进入**网页初始化向导（Web Setup Wizard）**可视化填写并实时测试 OpenList 连通性。
>
> 如果你更偏好通过配置文件预先写好全部参数（如自动化部署或接管 qBittorrent），请按下方 5 步操作：

### 第 1 步：获取代码并准备目录

```bash
git clone https://github.com/lixingpengww/yingcang.git yingcang
cd yingcang

mkdir -p data secrets search-cache torrent-cache
cp config.example.json data/config.json
cp pansou.env.example pansou.env
chmod 600 data/config.json pansou.env
```

### 第 2 步：生成随机密钥与登录密码哈希

不要直接填明文密码，用下面命令一次性生成所需的 3 组安全随机值（将 `YOUR_LOGIN_PASSWORD` 换成你自己的强密码）：

```bash
python3 -c '
import secrets
from werkzeug.security import generate_password_hash

print("session_secret :", secrets.token_urlsafe(32))
print("password_hash  :", generate_password_hash("YOUR_LOGIN_PASSWORD", method="pbkdf2:sha256:600000"))
print("pansou_password:", secrets.token_urlsafe(16))
print("pansou_jwt     :", secrets.token_urlsafe(32))
'
```

> 如果宿主机没有安装 `werkzeug`，也可以用临时容器生成：
> `docker run --rm python:3.13-alpine sh -c 'pip install -q werkzeug && python -c "from werkzeug.security import generate_password_hash; print(generate_password_hash(\"YOUR_LOGIN_PASSWORD\", method=\"pbkdf2:sha256:600000\"))"'`

### 第 3 步：填写 `pansou.env`

打开 `pansou.env`，修改认证凭据为第 2 步生成的值：

```dotenv
PORT=8888
AUTH_ENABLED=true
AUTH_USERS=movieweb:替换为你生成的pansou_password
AUTH_JWT_SECRET=替换为你生成的pansou_jwt
AUTH_TOKEN_EXPIRY=24

# Telegram 频道列表（宿主机具备海外网络访问能力时自动生效；无代理时会自动降级只走国内插件）
CHANNELS=Quark_Movies,QuarkFree,QukanMovie,Netdisk_Movies,Aliyun_4K_Movies,AliyunDriveShare,yunpanuc,NewQuarkyun,...

# 启用的网盘与磁力搜索插件（默认模板已精选高产插件，可按需增减）
ENABLED_PLUGINS=yunso,yingso,meitizy,diduan,clxiong,huban,libvio,hdmoli,muou,duoduo,labi,zhizhen,...

CONCURRENCY=12
CACHE_ENABLED=true
CACHE_PATH=/app/cache
CACHE_MAX_SIZE=24
CACHE_TTL=60
ASYNC_MAX_BACKGROUND_WORKERS=6
ASYNC_MAX_BACKGROUND_TASKS=24
ASYNC_RESPONSE_TIMEOUT=6
ASYNC_PLUGIN_ENABLED=true
PLUGIN_TIMEOUT=15
GOMEMLIMIT=128MiB
GOMAXPROCS=2
```

> **低内存提示**：如果设备总内存小于 1GB，可以把 `CONCURRENCY` 降为 `6`、`ASYNC_MAX_BACKGROUND_WORKERS` 降为 `3`、`GOMEMLIMIT` 设为 `96MiB`。

### 第 4 步：填写 `data/config.json`

打开 `data/config.json`，逐项替换为你的实际值：

```json
{
  "username": "admin",
  "session_secret": "替换为你生成的session_secret",
  "password_hash": "替换为你生成的password_hash",
  "quark_cookie": "/app/secrets/quark_cookie.txt",
  "openlist_url": "http://127.0.0.1:5244",
  "openlist_token": "替换为你的OpenList管理员Token",
  "nas_destination": "/NAS/影视/电影",
  "nas_tv_destination": "/NAS/影视/电视剧",
  "pansou_url": "http://127.0.0.1:8888",
  "pansou_username": "movieweb",
  "pansou_password": "与pansou.env中AUTH_USERS一致的密码",
  "xiaoya_shares": "/app/sources/quarkshare_list.txt",
  "xiaoya_index": "/app/sources/index.zip",
  "max_file_bytes": 161061273600,
  "qbittorrent_url": "http://127.0.0.1:8080",
  "qbittorrent_username": "admin",
  "qbittorrent_password": "替换为你的qBittorrent密码",
  "torrent_cache": "/app/torrent-cache",
  "torrent_host_cache": "/绝对路径/yingcang/torrent-cache",
  "torrent_openlist_root": "/local/movie-web/torrent-cache",
  "torrent_max_bytes": 96636764160,
  "metadata_timeout_seconds": 600,
  "download_stall_seconds": 900
}
```

**关键字段说明**：
- `nas_destination` / `nas_tv_destination`：必须是 **OpenList 里看到的挂载路径**（不是宿主机文件系统路径）。
- `pansou_url`：如果不部署 PanSou，留空 `""` 即可。
- `qbittorrent_url`：如果不使用本地 BT 磁力下载，留空 `""` 即可。
- `xiaoya_shares` / `xiaoya_index`：可选项，没装小雅无需挂载，系统会自动跳过不报错。
- `openlist_url` / `pansou_url` / `qbittorrent_url`：默认 `compose.yaml` 使用 `network_mode: host`，同机直接填 `http://127.0.0.1:<端口>`；如果服务在局域网其他机器上，填对应的局域网 IP（如 `http://192.168.1.10:5244`）。

### 第 5 步：拉取镜像并启动（支持 GHCR 预构建或本地构建）

```bash
# 方式 A：直接拉取 GitHub 自动构建的多架构镜像 (linux/amd64 & linux/arm64)
docker compose pull
docker compose up -d

# 方式 B：如果你修改了源码或希望本地构建
# docker compose up -d --build
```

> 容器默认通过 `su-exec` 降权为非 root 用户（默认 `PUID=1000 / PGID=1000`）运行，并会自动修正 `./data`、`./secrets`、`./torrent-cache` 的权限，兼容既有 Linux / OpenWrt 宿主机挂载目录。

检查服务是否启动成功：

```bash
docker compose ps
curl -s http://127.0.0.1:8091/health
# 正常应返回：{"status":"ok"}

curl -s http://127.0.0.1:8888/api/health
# 正常应返回 status: "ok" 以及已加载的插件和频道数量
```

---

## 四、首次登录与使用配置

1. 浏览器访问 `http://<你的服务器IP>:8091`，输入你在 `config.json` 中配置的用户名与密码登录。
2. 点击左下角 **「连接与设置」**：
   - **夸克网盘**：点「去连接」，用夸克 App 扫码授权（用于分享自动核验及经 OpenList 直传 NAS）；
   - **115 网盘**：点「去连接」，用 115 App 扫码授权（不挤下手机 App，支持 115 分享直传及磁力云端离线）；
   - **百度网盘**：点「去连接」，支持扫码或粘贴 Cookie（普通账号支持断点续传，也可填 OpenList 百度 RefreshToken 直传）；
   - **豆瓣 UID（可选）**：填写公开可见的豆瓣数字 ID 或个人主页链接，每 6 小时自动同步你的「想看」列表并巡检片源；
   - **Torznab 索引器（可选）**：如果你局域网有 Prowlarr 或 Jackett，可在此填入 Torznab API 地址与 Key 扩展搜索。
3. **日常使用流程**：
   - 在 **「发现」** 逛热门电影/剧集，或直接在顶部搜索框输入片名；
   - 搜索结果默认**按文件大小从大到小**排序，电视剧同目录多集自动折叠为「整季合集卡」，支持**一键下载全部**或**展开选集**；
   - 点击下载会**留在当前搜索页**方便连续挑选多部，任务在后台按顺序自动处理；
   - 入库完成后可在 **「片库」** 网页直出播放，或在电视/手机上使用 **Infuse / VidHub / Kodi / PotPlayer** 通过 SMB / WebDAV 观看原画。

---

## 五、外网访问与安全建议

- **强烈建议不要把 `8091` / `5244` / `8080` 直接通过端口映射暴露到公网**；
- 推荐使用 **Tailscale** 或 **WireGuard** 组建私人内网：
  - 在宿主机与手机/笔记本安装 Tailscale 并登录同一账号；
  - 在外随时通过 `http://<宿主机Tailscale-IP>:8091` 安全访问映仓，像在家里 Wi-Fi 下一样管理下载和看片库。
- 定期妥善保管以下私有文件，切勿分享给他人或上传到公开网盘/Git 仓库：
  - `data/config.json`、`pansou.env`、`secrets/` 下所有 Cookie 文件。

---

## 六、日常升级、备份与常见问题

### 1. 安全升级代码
升级前先确认页面「任务」中没有正在“转存中/准备中”的任务，然后执行：

```bash
# 备份数据与配置
cp -a data data.bak.$(date +%Y%m%d)

# 拉取新代码并重建镜像
git pull
docker compose up -d --build movie-web
```

### 2. 需要定期备份的数据
只需备份以下 4 项即可完整迁移：
- `data/config.json`（核心配置）
- `data/jobs.json`（下载与入库记录）
- `data/watchlist.sqlite3`（想看片单与豆瓣配置）
- `pansou.env`（搜索服务配置）

### 3. 常见问题排查

- **搜索结果较少，或设置里提示「国内直连模式（TG 需代理恢复）」**
  - 说明宿主机当前无法访问 `t.me`，PanSou 会自动只走国内网盘搜索插件，不影响基础使用；如果宿主机或旁路由具备透明代理，PanSou 会自动探测恢复 TG 频道与海外磁力源（APIBay / EZTV / 蜜柑计划）。
- **夸克下载偶尔报 `context canceled`**
  - 常见原因是目标 SMB NAS 休眠断连或夸克临时限流。映仓已内置 SMB 自愈、直链预检和自动重试；若仍失败，检查 OpenList 中 NAS 存储是否在线，在任务页点「重试」即可。
- **修改 `config.json` 后未生效**
  - `config.json` 在启动时加载，修改后需重启容器：`docker compose restart movie-web`。
- **手机/电脑浏览器界面还是旧版本**
  - 强制刷新页面（电脑 `Ctrl+F5`，手机清除站点缓存或下拉刷新）即可加载最新静态资源。
