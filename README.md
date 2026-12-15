<div align="center">

<img src="./static/mark.svg" width="68" height="68" alt="YingCang Logo" />

# 映仓 · YingCang

**为 1GB 内存软路由与轻量 NAS 打造的家庭影视搜索、追更与入库工作台**

[![CI & Release](https://img.shields.io/github/actions/workflow/status/lixingpengww/yingcang/ci-release.yml?branch=main&style=flat-square&label=CI%20%26%20GHCR)](https://github.com/lixingpengww/yingcang/actions)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-GHCR%20Multi--Arch-2496ED?style=flat-square&logo=docker&logoColor=white)](./compose.yaml)
[![Arch](https://img.shields.io/badge/Arch-ARM64%20%7C%20x86__64-2ea44f?style=flat-square)](#作者实测硬件配置与性能)
[![Memory](https://img.shields.io/badge/RAM-~65MB-10b981?style=flat-square)](#作者实测硬件配置与性能)
[![AI Ready](https://img.shields.io/badge/AI%20Deploy-AGENTS.md%20Ready-8b5cf6?style=flat-square)](#-让你的-ai-一键自动部署)
[![License](https://img.shields.io/badge/License-MIT-f59e0b?style=flat-square)](./LICENSE)

[界面预览](#-界面预览) · [AI 一键部署](#-让你的-ai-一键自动部署) · [核心特性](#-核心特性) · [实测硬件配置](#-作者实测硬件配置与性能) · [手动部署指南](./DEPLOY.md)

</div>

---

> **设计理念**：发现影片 → 多源并发搜索 → 自动滑窗核验真实文件 → **按文件大小排序、由你亲手挑选版本** → 经 OpenList / qBittorrent 顺序下载校验并自动分库保存到个人 NAS。
> 零前端构建依赖、零重型媒体服务器内存负担，**1GB 内存的 ARM 软路由也能丝滑长期运行**。

---

## 🖼️ 界面预览

### 发现页 · 豆瓣热门与快速追更
> 桌面 6 列 / 平板 4 列 / 手机 3 列无空位自适应海报墙，一键搜索或加入「想看」片单。

![发现页](./docs/screenshots/discover.png)

### 搜片结果 · 按大小降序 + 电视剧整季折叠选集
> 同目录多集自动合成为 1 张整季合集卡，支持**一键下载全部**或**展开抽屉勾选**；点击下载**留在当前页不跳走**，方便一口气连续选片。

![搜片结果页](./docs/screenshots/search.png)

### 下载任务 · 整季合并进度卡与多源队列
> 夸克、115、百度网盘与 BT 磁力统一排队管理；同一部电视剧自动合并为 1 张卡片显示总进度与单集明细，支持整季停止/重试。

![下载任务页](./docs/screenshots/tasks.png)

### 移动端自适应
> 针对手机端优化触控布局与防缩放搜索框，出门在外连上 Tailscale 随时用手机给家里 NAS 下剧。

<p align="center">
  <img src="./docs/screenshots/mobile.png" width="320" alt="移动端界面预览" />
</p>

---

## 🤖 让你的 AI 一键自动部署

本仓库内置了面向 AI 编程助手的 **[`AGENTS.md`](./AGENTS.md)** 与 **[`AI_DEPLOY.md`](./AI_DEPLOY.md)**，包含完整的**硬件探测命令、1GB / 2~4GB / ≥8GB 三档自动调优矩阵、安全防误删护栏与部署验收清单**。

无论你用的是 **Claude Code、Codex、Cursor、Antigravity 还是 Gemini CLI**，只需要把下面这段话直接发给你的 AI，它就会自动读取你的硬件配置完成适配和部署：

```text
请参考仓库 https://github.com/lixingpengww/yingcang 里的 AGENTS.md 和 AI_DEPLOY.md：
1. 先只读探测我这台设备的 CPU 架构、内存、磁盘、Docker、OpenList、qBittorrent 和网络连通情况；
2. 根据我的硬件档位自动选择合适的内存限额与并发参数；
3. 向我确认 OpenList Token、NAS 电影/电视剧目录和网页登录密码后，自动生成配置并完成 Docker Compose 部署与健康验收。
```

> 偏好手动一步步搭建的朋友，请直接阅读图文步骤详尽的 **[完整手动部署教程 DEPLOY.md](./DEPLOY.md)**。

---

## 🏗️ 系统架构

```mermaid
flowchart LR
    U["电脑 / 手机浏览器<br/>(内网或 Tailscale)"] --> W["映仓 movie-web<br/>Flask + Vanilla JS (:8091)"]

    subgraph Search["多源并发检索"]
        P["PanSou 聚合 (:8888)<br/>54 插件 + 35 TG 频道"]
        E["轻量公开源<br/>APIBay · EZTV · 蜜柑计划"]
        T["Torznab 索引器<br/>Prowlarr / Jackett (可选)"]
    end

    subgraph Transfer["多网盘与 BT 传输"]
        C["夸克 / 115 / 百度网盘<br/>扫码登录 · 115 离线秒离"]
        Q["qBittorrent (:8080)<br/>IPv6 加速 · 缓存校验 (可选)"]
    end

    W --> P
    W --> E
    W --> T
    W --> C
    W --> Q
    C --> O["OpenList (:5244)<br/>挂载网盘与目标 NAS"]
    Q --> O
    O --> N["个人 NAS 存储<br/>/电影 & /电视剧 分库"]
    N --> TV["电视 / 手机播放器<br/>Infuse · VidHub · Kodi · 网页直出"]
```

---

## ✨ 核心特性

| 模块 | 能力说明 |
|---|---|
| **多源并发聚合** | 个人夸克 / 115 / 百度网盘、可选小雅目录、[PanSou](https://github.com/fish2018/pansou) 聚合、Torznab & **自定义搜索 RSS**，内置 **YTS、Knaben 多站聚合、APIBay、EZTV、蜜柑计划、Nyaa 与动漫花园 DMHY** |
| **影片详情与已入库提示** | 发现页点击海报先弹出豆瓣简介、评分、主演与**实时 NAS 已入库状态核验**，已入库可直接跳转播放；支持顶部**日间 / 夜间双主题切换** |
| **方格选集 & 整季合集** | 电视剧同目录多集自动折叠为整季合集卡，抽屉默认采用 `01~40` 方格选集，支持**反选**、**`11-40` 区间快捷勾选**与文件名列表切换；点击下载留在当前页不跳走 |
| **连载剧增量追更** | 想看片单支持为剧集绑定夸克 / 115 / 百度分享链接，自动过滤预告片与广告、增量识别新集，并可开启发现新集自动入队 |
| **入库全自动整理** | 可选开启刮削命名（`剧名 S01E01.mkv`）、防和谐后缀还原（`.zip`/`.mkv1` → `.mkv`）、**自动写入 `movie.nfo`/`tvshow.nfo` 与 `poster.jpg`**，以及**入库后自动清理夸克/115 临时转存副本** |
| **零盘占用 `.strm` 秒播** | 支持单集或整季一键生成 `.strm` 文件写入 NAS（不占用本地硬盘空间），配套 `/api/stream/302` 直链跳转接口 |
| **网页播放与电视扫码联动** | 片库顶部「继续观看」续播进度、**自动加载 NAS 同目录 `.srt/.vtt` 外挂字幕**（编码纠偏+清洗）、倍速与自动下一集；支持**扫码给手机/电视播**与 **WebDAV 扫码挂载**（兼容 MarcoMovie / Infuse / Kodi） |
| **中文字幕一键存 NAS** | 在片库播放弹窗中一键检索公开字幕库，自动统一 UTF-8 编码并清洗广告行后存为同名 `.zh.srt/.ass` 到 NAS |
| **多渠道通知 & AI MCP** | 内置 Bark、Home Assistant、Telegram Bot 与通用 Webhook 推送；内置轻量 **`POST /api/mcp`** 接口，供 Claude / Cursor / Antigravity 直连查片库与搜片 |
| **零门槛初始化与一键脚本** | 提供 `install.sh` 一键部署（支持 `GH_PROXY` / `IMAGE_PROXY` 国内加速）、首次启动 Web Setup Wizard、容器 `su-exec` 非 root 降权与 CI 自动化隐私防泄露检查 |

---

## 🖥️ 作者实测硬件配置与性能

这套系统最初就是为了在**极低配置的 1GB 内存软路由**上稳定长期跑起来而专门裁剪打磨的，以下为实际生产环境参考：

| 项目 | 实测配置 / 表现 |
|---|---|
| **运行宿主机** | 京东云无线宝亚瑟 AX1800 Pro（高通四核 ARM64 · **1GB RAM** · 128GB eMMC） |
| **宿主机系统** | OpenWrt / LibWrt + Docker / Docker Compose |
| **影视存储后端** | 局域网 SMB 家庭 NAS（经 OpenList 挂载为电影 / 电视剧目录） |
| **同机共存服务** | `movie-web` + `pansou-movie` + `OpenList` + `qBittorrent` + `Home Assistant` + `Beszel` |
| **实际内存占用** | `movie-web` 约 **55~75 MB**、`pansou-movie` 约 **45~85 MB**，整机稳定剩余可用内存 **~250–280 MB** |
| **实测检索表现** | 54 个插件 + 35 个 TG 频道并发，热门电影/剧集约 **4.5 秒**返回 **150~290 条**多源候选 |
| **外网访问方式** | Tailscale 私有组网（零公网端口暴露） |

> 如果你使用的是 **2GB~16GB 内存的飞牛 fnOS、群晖、极空间、树莓派 4/5 或 x86 小主机**，运行余量会更宽裕，可按 [`AI_DEPLOY.md`](./AI_DEPLOY.md) 中的 Profile B / C 调高并发。

---

## 🚀 一键脚本 / 手动快速开始

支持 **一行命令安装更新（兼容国内镜像加速）** + **GHCR 多架构预构建镜像（`linux/amd64` & `linux/arm64`）** + **首次启动网页配置向导**（完整图文与排错请见 **[DEPLOY.md](./DEPLOY.md)**）：

```bash
# 方式一：一行命令一键部署 / 无损更新（绝不覆盖你的 config.json）
bash -c "$(curl -fsSL https://raw.githubusercontent.com/lixingpengww/yingcang/main/install.sh)"

# 如国内网络拉取 GitHub / GHCR 较慢，可加代理与镜像加速前缀：
# GH_PROXY=https://ghfast.top/ IMAGE_PROXY=ghcr.nju.edu.cn bash -c "$(curl -fsSL https://ghfast.top/https://raw.githubusercontent.com/lixingpengww/yingcang/main/install.sh)"
```

或手动克隆使用 Docker Compose：

```bash
git clone https://github.com/lixingpengww/yingcang.git yingcang
cd yingcang
mkdir -p data secrets search-cache torrent-cache
cp pansou.env.example pansou.env
docker compose pull && docker compose up -d
```

启动后浏览器直接打开 `http://<你的设备IP>:8091`：
1. 若 `data/config.json` 尚未创建，会自动进入 **首次初始化向导** —— 填写管理员密码、OpenList 地址与 Token、NAS 电影/电视剧目录，点「测试 OpenList 连通性」通过后一键保存生效；
2. 登录后在 **「连接与设置」** 中扫码绑定夸克 / 115 / 百度网盘，按需开启自动规范命名与 Bark / Home Assistant / Telegram 消息推送。

---

## 📁 项目结构

```text
.
├── AGENTS.md              # AI 编程助手入口指引
├── AI_DEPLOY.md           # AI 硬件探测、三档参数矩阵与自动部署手册
├── DEPLOY.md              # 面向普通用户的完整手动部署与排错教程
├── app.py                 # Flask 主服务、API 路由与任务调度
├── services.py            # 夸克 / OpenList / 搜索与滑窗分享核验
├── p115.py                # 115 网盘扫码登录、目录浏览与云端离线
├── baidu.py               # 百度网盘扫码登录、目录浏览与断点续传
├── torrents.py            # qBittorrent 磁力预检、下载与 NAS 转存
├── indexers.py            # Prowlarr/Jackett Torznab 与 .torrent 本地解析
├── extra_sources.py       # 轻量公开电影/剧集/新番磁力补查
├── media.py               # 豆瓣发现、海报缓存代理与体积解析
├── studio.py              # 想看片单、豆瓣 UID 同步、连载追更与定时巡检
├── organizer.py           # 刮削规范命名、NFO/海报生成、防和谐还原、STRM 与字幕转换清洗
├── notifier.py            # Bark / Home Assistant / Telegram / Webhook 消息推送
├── mcp_server.py          # 轻量 JSON-RPC 2.0 AI MCP 服务端（查片库/搜片/想看）
├── scheduling.py          # 下载与 NAS 转存队列调度器
├── install.sh & uninstall.sh # 一键安装/更新/卸载脚本（支持国内镜像加速）
├── entrypoint.sh          # Docker 非 root 降权启动入口 (su-exec)
├── scripts/privacy_check.py  # CI 自动化隐私防泄露检查门禁
├── templates/ & static/   # 零构建响应式 Web 界面（日间/夜间双主题 + 初始化向导）
├── docs/screenshots/      # 界面预览截图
├── tests/                 # 自动化单元测试套件
├── .github/workflows/     # GitHub Actions CI & GHCR 多架构镜像自动发布
├── Dockerfile & compose.yaml
├── CHANGELOG.md & SECURITY.md & DISCLAIMER.md
├── config.example.json
└── pansou.env.example
```

## 🧪 运行测试与隐私检查

```bash
pip install -r requirements.txt
python scripts/privacy_check.py
python -m unittest discover -s tests -v
```

## 🙏 致谢与参考项目

本项目的实现与交互设计受益于以下优秀的开源项目与社区资料，在此一并致谢：

- **[fish2018/pansou](https://github.com/fish2018/pansou)** & **[fish2018/pansou-web](https://github.com/fish2018/pansou-web)**：高性能多插件与 Telegram 频道网盘聚合搜索服务
- **[OpenListTeam/OpenList](https://github.com/OpenListTeam/OpenList)**：网盘挂载与 NAS 文件直传的核心存储网关
- **[jxxghp/MoviePilot](https://github.com/jxxghp/MoviePilot)**：影视发行标签识别、刮削命名规范、剧集选集交互与多渠道通知思路参考
- **[maoyinglong/fnos-strm-autopilot](https://github.com/maoyinglong/fnos-strm-autopilot)**：想看片单、定时巡检、`.strm` 秒播与确认选版本工作流参考
- **[cropflre/nowen-video](https://github.com/cropflre/nowen-video)**：网页续播、外挂字幕挂载、NFO/海报写入、双主题与内置 MCP 接口设计参考
- **[monlor/docker-xiaoya](https://github.com/monlor/docker-xiaoya)**：一键安装更新脚本（`GH_PROXY`/`IMAGE_PROXY`）与网盘中转目录自动清理思路参考
- **[Pilipala9919/MarcoMovie](https://github.com/Pilipala9919/MarcoMovie)**：多端 WebDAV 扫码直绑体验、开源安全声明与公开内容防泄露检查参考
- **[qicfan/qmediasync](https://github.com/qicfan/qmediasync)**：网盘 STRM 同步、302 播放与元数据管理思路参考
- **[Prowlarr/Prowlarr](https://github.com/Prowlarr/Prowlarr)** & **[Jackett/Jackett](https://github.com/Jackett/Jackett)**：Torznab 索引器协议标准与做种数聚合参考
- **[qbittorrent/qBittorrent](https://github.com/qbittorrent/qBittorrent)**：稳定可靠的 BT / 磁力下载引擎
- **[jellyfin/jellyfin](https://github.com/jellyfin/jellyfin)**：家庭媒体库目录结构、字幕命名与原画直出播放体验参考
- **[Finb/Bark](https://github.com/Finb/Bark)**：轻量优雅的 iOS 实时消息推送协议参考
- **[laoma528/awesome-zhuiju-free](https://github.com/laoma528/awesome-zhuiju-free)**：影视与网盘资源生态整理参考

## 🔒 安全与免责声明

- 所有私有配置与运行数据（`data/config.json`、`pansou.env`、网盘 Cookie/Token、SQLite 数据库与缓存）均已在 [`.gitignore`](./.gitignore) 中严格忽略；
- 建议仅在家庭局域网或通过 Tailscale / WireGuard 等私有 VPN 访问，不要直接将服务端口暴露到公网；
- 本项目仅提供个人媒体检索调度与 NAS 整理工具，不提供、不存储也不分发任何影视版权内容。

## 📄 License

[MIT](./LICENSE)
