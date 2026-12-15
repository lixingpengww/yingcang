# 映仓（YingCang）· 轻量级家庭影视下载与追更工作台

一款专为低内存 ARM 软路由 / 轻量 NAS 设计的个人家庭影视聚合搜索、选片下载、追更片单与 NAS 入库 Web 工作台。

> **核心理念**：发现影片 → 多源聚合查找 → 核验真实文件 → **由你手动挑选版本** → 经 OpenList / qBittorrent 顺序下载并校验后保存到个人 NAS。全流程轻量可控（主服务内存占用约 60~128 MB），不擅自下载未经确认的文件。

---

## 主要特性

- **多来源并发聚合检索**
  - 网盘分享：个人夸克、115 网盘、百度网盘、本地小雅目录（可选）及 [PanSou](https://github.com/fish2018/pansou) 多站点/频道聚合；
  - 公开磁力与索引器：支持配置 Prowlarr / Jackett Torznab 接口，内置轻量公开电影（APIBay）、剧集（TVmaze + EZTV）与新番（蜜柑计划 RSS）补查；
  - 滑窗自动核验分享链接，自动跳过失效链接，兼容防和谐改后缀大文件。
- **按文件大小排序 & 不跳页连续选片**
  - 默认按文件/整季总大小从大到小排序（支持切换升序或来源优先）；
  - 独立常驻「搜片结果」视图，点击下载留在当前页，支持一口气连续挑选多部资源。
- **电视剧整季合集化与自动分库**
  - 同一分享目录多集资源自动折叠为单张「整季合集卡」，支持「一键下载全部」与内嵌抽屉选集；
  - 任务页自动按剧集合并折叠显示进度，支持整季取消/重试/删除记录；
  - 自动区分电影与电视剧，分别保存到 NAS 电影目录与电视剧目录。
- **想看片单与豆瓣同步**
  - 内置片单巡检引擎（`watchlist.sqlite3`），支持绑定公开豆瓣 UID 自动同步「想看」并定时搜片（仅生成候选，仍由你确认下载）。
- **多网盘下载与 BT 协同**
  - **夸克 / 115 / 百度网盘**：支持页面扫码登录或 Cookie 接入，经 OpenList 直传或断点续传至 NAS；
  - **磁力 / 种子**：支持批量磁力导入、`.torrent` 本地秒解文件清单、文件预检、qBittorrent 缓存下载后校验转存，以及 **115 云端离线秒离**。
- **内置原画直出播放**
  - 读取已入库的 NAS 片库目录，支持网页直播及一键拉起 PotPlayer / VLC / Infuse。

---

## 技术栈与目录结构

- **后端**：Python 3.13 + Flask + Gunicorn + SQLite（片单）+ JSON（任务持久化）
- **前端**：原生 HTML / CSS / Vanilla JS（零前端构建依赖，适配桌面、平板与移动端）
- **依赖服务**：
  - [OpenList](https://github.com/OpenListTeam/OpenList)（用于挂载网盘与目标 NAS 目录）
  - [PanSou](https://github.com/fish2018/pansou)（可选，用于网盘/TG 聚合搜索）
  - [qBittorrent](https://github.com/qbittorrent/qBittorrent)（可选，用于磁力下载）

```text
.
├── app.py                 # Flask 主服务、API 路由与任务调度
├── services.py            # 夸克 / OpenList / 搜索与分享核验
├── p115.py                # 115 网盘扫码登录、目录浏览与离线任务
├── baidu.py               # 百度网盘扫码登录、目录浏览与断点续传
├── torrents.py            # qBittorrent 磁力预检、下载与 NAS 转存
├── indexers.py            # Torznab 索引器与 .torrent 本地解析
├── extra_sources.py       # 轻量公开电影/剧集/动漫磁力补查
├── media.py               # 豆瓣发现、海报缓存代理与体积解析
├── studio.py              # 想看片单、豆瓣 UID 同步与定时巡检
├── scheduling.py          # 下载/转存队列并发调度规则
├── templates/             # Web 页面模板
├── static/                # 前端脚本与样式
├── tests/                 # 单元测试（160+ 用例）
├── Dockerfile
├── compose.yaml
├── config.example.json    # 主服务配置模板
└── pansou.env.example     # PanSou 环境变量模板
```

---

## 快速开始（Docker Compose）

> 如果你想把整套环境（含 OpenList、PanSou、qBittorrent、Tailscale 外网访问与常见问题排查）一步步部署起来，可以直接阅读完整版 [DEPLOY.md](./DEPLOY.md)。

### 1. 准备配置文件

```bash
mkdir -p data secrets search-cache torrent-cache
cp config.example.json data/config.json
cp pansou.env.example pansou.env
chmod 600 data/config.json pansou.env
```

### 2. 生成登录密码哈希与随机密钥

在任意装有 Python 和 Werkzeug 的环境中运行（或使用容器内 Python）：

```bash
python3 -c '
import secrets
from werkzeug.security import generate_password_hash
print("session_secret:", secrets.token_urlsafe(32))
print("password_hash :", generate_password_hash("YOUR_STRONG_PASSWORD", method="pbkdf2:sha256:600000"))
'
```

### 3. 编辑 `data/config.json` 与 `pansou.env`

按需填入你的本地服务地址与凭据（**切勿提交真实配置文件到公开仓库**）：

- `username` / `password_hash` / `session_secret`：下载台登录账号与会话密钥；
- `openlist_url` / `openlist_token`：你的 OpenList 地址及管理员 Token；
- `nas_destination` / `nas_tv_destination`：OpenList 中挂载的 NAS 电影与电视剧路径（例如 `/NAS/影视/电影`、`/NAS/影视/电视剧`）；
- `pansou_url` / `pansou_username` / `pansou_password`：需与 `pansou.env` 中的 `AUTH_USERS` 保持一致（不需要可留空）；
- `qbittorrent_url` / `qbittorrent_username` / `qbittorrent_password`：qBittorrent WebUI 信息（不需要磁力可留空）。

### 4. 构建并启动

```bash
# 如需仅监听局域网指定 IP，可设置 BIND_ADDR=192.168.1.2:8091
docker compose up -d --build
```

启动后访问 `http://<你的设备IP>:8091`，登录后在「连接与设置」中扫码连接夸克 / 115 / 百度网盘即可使用。

---

## 运行单元测试

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

---

## 安全与隐私说明

- 所有敏感配置（`data/config.json`、`pansou.env`、网盘 Cookie、Token、SQLite 数据与下载缓存）均已加入 `.gitignore`；
- 建议仅在内网或通过 Tailscale / WireGuard 等私有 VPN 访问本服务，不要直接将端口暴露到公网；
- 本项目仅提供个人媒体管理与任务调度工具，不内置也不托管任何影视版权内容。

## License

[MIT](./LICENSE)
