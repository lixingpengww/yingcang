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
| **多源并发聚合** | 个人夸克 / 115 / 百度网盘、可选小雅目录、[PanSou](https://github.com/fish2018/pansou) 聚合、Torznab 索引器，内置 APIBay / TVmaze+EZTV / 蜜柑计划 RSS 轻量补查 |
| **影片详情与已入库提示** | 发现页点击海报先弹出豆瓣简介、评分、主演与**实时 NAS 已入库状态核验**，已入库可直接跳转播放 |
| **方格选集 & 整季合集** | 电视剧同目录多集自动折叠为整季合集卡，抽屉默认采用 `01~40` 方格选集，支持**反选**、**`11-40` 区间快捷勾选**与文件名列表切换；点击下载留在当前页不跳走 |
| **连载剧增量追更** | 想看片单支持为剧集绑定夸克 / 115 / 百度分享链接，自动过滤预告片与广告、增量识别新集，并可开启发现新集自动入队 |
| **自动规范命名 & 防和谐还原** | 可选在入库后自动按 `剧名 S01E01.mkv` / `电影名 (年份).mkv` 规范命名，便于 Infuse / Kodi / Jellyfin 刮削，并自动还原 `.zip` / `.mkv1` 等防和谐后缀 |
| **零盘占用 `.strm` 秒播** | 支持单集或整季一键生成 `.strm` 文件写入 NAS（不占用本地硬盘空间），配套 `/api/stream/302` 直链跳转接口 |
| **中文字幕一键存 NAS** | 在片库播放弹窗中一键检索公开字幕库，点击「存到 NAS」自动保存为同名 `.zh.srt/.ass` 到视频同目录 |
| **多渠道推送通知** | 内置 Bark、Home Assistant、Telegram Bot 与通用 Webhook，入库完成、下载失败或网盘登录过期自动推送，并支持底部悬浮下载状态条 |
| **零门槛网页初始化** | 首次无配置启动自动进入 Web Setup Wizard，可视化测试 OpenList 连通性并生成安全加密配置；容器内置 `su-exec` 非 root 降权运行 |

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

## 🚀 手动快速开始

支持 **GHCR 多架构预构建镜像（`linux/amd64` & `linux/arm64`）** + **首次启动网页配置向导**，无需手写密码哈希，3 条命令即可跑起来（完整图文与排错请见 **[DEPLOY.md](./DEPLOY.md)**）：

```bash
# 1. 克隆仓库并准备目录
git clone https://github.com/lixingpengww/yingcang.git yingcang
cd yingcang
mkdir -p data secrets search-cache torrent-cache
cp pansou.env.example pansou.env

# 2. 拉取预构建多架构镜像并启动（或加 --build 本地构建）
docker compose pull
docker compose up -d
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
├── organizer.py           # 刮削规范命名、防和谐后缀还原、STRM 生成与字幕检索
├── notifier.py            # Bark / Home Assistant / Telegram / Webhook 消息推送
├── scheduling.py          # 下载与 NAS 转存队列调度器
├── entrypoint.sh          # Docker 非 root 降权启动入口 (su-exec)
├── templates/ & static/   # 零构建响应式 Web 界面 + 首次初始化向导
├── docs/screenshots/      # 界面预览截图
├── tests/                 # 自动化单元测试套件
├── .github/workflows/     # GitHub Actions CI & GHCR 多架构镜像自动发布
├── Dockerfile & compose.yaml
├── CHANGELOG.md
├── config.example.json
└── pansou.env.example
```

## 🧪 运行测试

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

## 🙏 致谢与参考项目

本项目的实现与交互设计受益于以下优秀的开源项目与社区资料，在此一并致谢：

- **[fish2018/pansou](https://github.com/fish2018/pansou)** & **[fish2018/pansou-web](https://github.com/fish2018/pansou-web)**：高性能多插件与 Telegram 频道网盘聚合搜索服务
- **[OpenListTeam/OpenList](https://github.com/OpenListTeam/OpenList)**：网盘挂载与 NAS 文件直传的核心存储网关
- **[jxxghp/MoviePilot](https://github.com/jxxghp/MoviePilot)**：影视发行标签识别、刮削命名规范、剧集选集交互与多渠道通知思路参考
- **[maoyinglong/fnos-strm-autopilot](https://github.com/maoyinglong/fnos-strm-autopilot)**：想看片单、定时巡检、`.strm` 秒播与确认选版本工作流参考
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
