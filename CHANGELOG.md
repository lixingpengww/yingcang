# Changelog

All notable changes to **YingCang (映仓)** are documented here.

## [v1.2.0] - 2026-12-15

### Added
- **影视资源来源大幅拓展**：
  - 内置新增 **YTS.MX**（高清 BluRay/WEB-DL 电影库）、**Knaben**（多站聚合磁力元搜索，覆盖 1337x / RARBG / RuTracker / TPB 等）、**Nyaa**（动漫与日韩/东亚影视 RSS）与 **动漫花园（DMHY）** RSS；
  - 索引器配置升级支持**自定义搜索 RSS 源**（任意带 `{query}` 占位的 RSS 订阅源），与原有 Torznab（Prowlarr / Jackett）统一管理并自动并发聚合。
- **网页播放器全面升级**：
  - SQLite WAL 持久化播放进度，片库顶部新增**继续观看**横排卡片，点开自动续播；
  - 自动扫描 NAS 同目录 `.srt`/`.vtt` 外挂字幕并实时转成 UTF-8 WebVTT 挂载进 `<video>`（支持字幕编码自动纠偏与广告行清洗）；
  - 新增**倍速调节（1.0x~2.0x）**、剧集**上一集 / 下一集**自动连播，以及**扫码给手机 / 电视播** & **片库 WebDAV 扫码挂载**（适配 MarcoMovie / Infuse / VidHub / Kodi）。
- **入库自动化增强**：
  - 可选在入库 / 生成 STRM 时自动写入 Kodi/Infuse 兼容的 **`movie.nfo` / `tvshow.nfo` 与 `poster.jpg`**；
  - 可选开启**NAS 核对入库后自动清理夸克 / 115 临时转存副本**（严格保护个人网盘既有文件，绝不误删）。
- **内置轻量 AI MCP 接口 (`mcp_server.py`)**：通过「连接与设置」生成 Bearer 令牌即可让 Claude / Cursor / Antigravity 通过 `POST /api/mcp` 直接查 NAS 片库、跨多源搜片与管理想看片单。
- **日间 / 夜间双主题切换**：顶部栏一键切换并持久化保存。
- **一键脚本与开源安全门禁**：新增支持 `GH_PROXY` / `IMAGE_PROXY` 国内加速的 `install.sh` / `uninstall.sh`，新增 CI 自动化隐私防泄露检查脚本 `scripts/privacy_check.py` 以及 `SECURITY.md` / `DISCLAIMER.md`。

## [v1.1.0] - 2026-12-15

### Added
- **首次启动网页初始化向导 (`SETUP_MODE`)**：无 `config.json` 时自动进入可视化配置向导，填写管理员密码、OpenList 地址与 NAS 目录并实时测试连通，无需手写密码哈希。
- **剧集连载增量追更 (`绑定追更` + `检查新集`)**：支持为想看片单中的剧集绑定夸克 / 115 / 百度分享链接，自动过滤预告片与广告，按已同步记录增量发现新集，并可开启自动入队。
- **入库自动规范命名 & 防和谐后缀还原**：可选开启刮削友好命名（`剧名 S01E01.mkv` / `电影名 (年份).mkv`），并支持将 `.zip`/`.mkv1` 等防和谐伪装后缀自动还原为真实视频扩展名。
- **零盘占用 `.strm` 秒播 & 302 重定向代理**：支持在搜片结果或整季合集中一键生成 `.strm` 文件写入 NAS（供 Infuse / Kodi / Jellyfin / Emby 零占用秒播），并提供 `/api/stream/302` 直链跳转接口。
- **多渠道消息推送 (`notifier.py`)**：支持 Bark、Home Assistant、Telegram Bot 与通用 Webhook，入库完成、下载失败或网盘过期自动推送，支持界面一键发测试消息。
- **轻量化中文字幕匹配与一键存 NAS**：在片库播放弹窗中点击「找中文字幕」即可检索外挂字幕，并一键保存为同名 `.zh.srt/.ass` 到 NAS 视频同目录。
- **影片详情弹窗 + NAS 已入库状态核验**：发现页点击海报先弹出剧情简介、评分、主演与实时 NAS 入库检测，已入库可直接跳转播放。
- **剧集方格选集 & 区间勾选 + 片库搜索 + 全局下载悬浮条**：合集抽屉默认采用 `01~40` 方格选集（可切换文件名列表），支持 `反选` 与 `11-40` 区间快捷勾选；我的片库新增实时片名筛选；后台下载时自动展示底部悬浮状态条。
- **开源工程化**：新增 GitHub Actions 自动单测 + `linux/amd64` / `linux/arm64` 多架构 GHCR 镜像发布；Docker 容器默认通过 `su-exec` 降权以非 root 用户运行；新增 Issue 模板与 Changelog。

## [v1.0.0] - 2026-12-15

### Added
- 映仓首个公开发布版本：集成多源影视聚合搜索（PanSou、夸克、115、百度网盘、小雅目录、Torznab、APIBay、EZTV、蜜柑计划）、整季电视剧自动聚合下载、115 云端离线秒离、豆瓣想看自动同步巡检、OpenList 原画直出播放、AI 辅助部署指南（`AGENTS.md` / `AI_DEPLOY.md`）与完整部署文档（`DEPLOY.md`）。
