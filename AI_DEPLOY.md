# AI_DEPLOY.md — AI 自动化适配与部署手册

> 本文件专为 AI 编程助手（Claude Code / Codex / Cursor / Antigravity / Gemini CLI 等）编写，方便 AI 根据用户的实际硬件、系统与网络环境，**自动完成参数调优、配置生成、容器部署与连通性验收**。

---

## 0. 执行原则（AI 必须遵守）

1. **先探测、再规划、确认后再写入**：先运行第 1 节只读探测命令，根据硬件档位向用户确认 3 个必要信息（① 目标 NAS 在 OpenList 中的挂载路径；② OpenList 管理员 Token；③ 希望设置的网页登录密码；以及是否接入 qBittorrent）。
2. **禁止破坏宿主机既有网络与服务**：严禁修改默认路由、已有容器配置（OpenList / qBittorrent / Home Assistant 等）；如需覆盖任何现有文件，必须先做带时间戳备份。
3. **凭据零泄露**：所有自动生成的随机密钥、`password_hash`、`openlist_token`、`AUTH_JWT_SECRET` 直接写入文件并 `chmod 600`，不要在聊天输出中明文回显已有敏感凭据。
4. **安全默认**：建议绑定内网 IP 或配合 Tailscale/WireGuard 使用，不主动向公网开放端口。

---

## 1. 第一步：硬件与环境只读探测

在目标宿主机（本机或用户指定的 SSH 主机）执行以下只读命令收集环境画像：

```bash
echo "=== ARCH & OS ==="
uname -a
cat /etc/os-release 2>/dev/null | head -n 4

echo "=== CPU & MEMORY & DISK ==="
nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo
free -m
df -h . /mnt /data 2>/dev/null | head -n 10

echo "=== DOCKER ==="
docker --version
docker compose version
docker ps --format "table {{.Names}}\t{{.Image}}\t{{.Status}}"

echo "=== LOCAL SERVICES ==="
curl -sS -m 3 -o /dev/null -w "OPENLIST_5244=%{http_code}\n" http://127.0.0.1:5244/ || true
curl -sS -m 3 -o /dev/null -w "QBIT_8080=%{http_code}\n" http://127.0.0.1:8080/ || true
curl -sS -m 3 -o /dev/null -w "PANSOU_8888=%{http_code}\n" http://127.0.0.1:8888/api/health || true
curl -sS -m 5 -o /dev/null -w "TG_REACHABLE=%{http_code}\n" https://t.me/s/Quark_Movies || true
```

---

## 2. 第二步：根据探测结果自动选择硬件档位

### 硬件参数决策矩阵

| 档位 | 适用设备 | `movie-web` `mem_limit` | `pansou` `mem_limit` | `GOMEMLIMIT` | `GOMAXPROCS` | `CONCURRENCY` | `ASYNC_MAX_BACKGROUND_WORKERS` | `ASYNC_MAX_BACKGROUND_TASKS` |
|---|---|---|---|---|---|---|---|---|
| **Profile A（超轻量）** | 1GB 内存 ARM 软路由（如 AX1800 Pro / N1 / RPi3） | `128m` | `192m` | `128MiB`（若可用内存 < 250MB 则降为 `96MiB`） | `2` | `8`~`12` | `4`~`6` | `16`~`24` |
| **Profile B（标准 NAS）** | 2~4GB 内存 NAS / 小主机（飞牛 fnOS / 群晖 / 树莓派 4/5） | `256m` | `384m` | `256MiB` | `2`~`4` | `16` | `8` | `32` |
| **Profile C（高性能主机）** | ≥8GB 内存 X86 / ARM 服务器 | `512m` | `512m` | `384MiB` | `4` | `24` | `12` | `48` |

### 网络与依赖决策规则

1. **Docker 网络模式**：
   - Linux / OpenWrt / 飞牛 / 群晖主机且希望直接用 `127.0.0.1` 互通同机 OpenList/qBittorrent：保持 `network_mode: host`，可通过 `BIND_ADDR=<LAN_IP>:8091` 仅监听内网网卡。
   - macOS / Windows Docker Desktop（不支持 `host` 模式）：移除 `network_mode: host`，改为 `ports: ["8091:8091"]`，`movie-web` 内通过 `http://pansou:8888` 访问 PanSou、通过 `http://host.docker.internal:5244` 访问宿主机 OpenList。
2. **海外 / TG 网络判定**：
   - 若 `TG_REACHABLE=200`：保留 `pansou.env.example` 中全部 **54 插件 + 35 个精选 TG 频道**，且 `extra_sources.py` 的 APIBay / EZTV / 蜜柑计划可正常工作。
   - 若 `TG_REACHABLE!=200`：无需删减，PanSou 会自动探测降级仅运行国内网盘插件；若宿主机 DNS 污染导致插件超时，可为 `pansou` 挂载独立 `resolv.conf`（如 `223.5.5.5` / `119.29.29.29`）。
3. **OpenList 依赖判定**：
   - 若 `OPENLIST_5244=200`：复用已有 OpenList，请用户提供管理员 Token 及目标 NAS 挂载路径，并通过 `POST /api/fs/list` 验证该目录可读。
   - 若未安装 OpenList：询问用户是否一并在 `compose.yaml` 中新增 `openlistteam/openlist:latest` 服务（端口 `5244`）。
4. **qBittorrent 依赖判定**：
   - 若 `QBIT_8080=200` 且用户提供账号密码：填入 `qbittorrent_*` 字段，并确认 `torrent_host_cache` 与 OpenList 本地盘挂载 `torrent_openlist_root` 映射一致。
   - 若未安装或不需要 BT：`qbittorrent_url` 留空 `""` 即可（仍可使用夸克 / 115 / 百度及 115 磁力云端离线）。

---

## 3. 第三步：自动生成配置与部署流程

假设目标部署目录为 `DEPLOY_DIR`（例如 `/opt/yingcang` 或 `/mnt/data/movie-web`）：

### 3.1 初始化目录并生成随机密钥

```bash
mkdir -p "$DEPLOY_DIR/data" "$DEPLOY_DIR/secrets" "$DEPLOY_DIR/search-cache" "$DEPLOY_DIR/torrent-cache"
chmod 700 "$DEPLOY_DIR/data" "$DEPLOY_DIR/secrets"
```

使用 Python 生成安全凭据（切勿硬编码弱口令）：
- `session_secret`: `secrets.token_urlsafe(32)`
- `password_hash`: `werkzeug.security.generate_password_hash(USER_PASSWORD, method="pbkdf2:sha256:600000")`
- `pansou_password`: `secrets.token_urlsafe(16)`
- `AUTH_JWT_SECRET`: `secrets.token_urlsafe(32)`

### 3.2 `data/config.json` 字段规范

| 字段 | 必填 | 说明 |
|---|---|---|
| `username` | 是 | 登录用户名（默认 `admin`） |
| `session_secret` | 是 | Flask 会话随机密钥 |
| `password_hash` | 是 | Werkzeug PBKDF2 密码哈希 |
| `quark_cookie` | 是 | 夸克 Cookie 文件路径（容器内 `/app/secrets/quark_cookie.txt`，可先留空文件，登录后网页扫码写入） |
| `openlist_url` | 是 | OpenList 地址（如 `http://127.0.0.1:5244`） |
| `openlist_token` | 是 | OpenList 管理员 Token |
| `nas_destination` | 是 | OpenList 中电影保存路径（如 `/NAS/影视/电影`） |
| `nas_tv_destination` | 建议 | OpenList 中电视剧保存路径（如 `/NAS/影视/电视剧`；省略时自动把 `/电影` 替换为 `/电视剧`） |
| `pansou_url` | 否 | PanSou 地址（默认 `http://127.0.0.1:8888`，不用可留 `""`） |
| `pansou_username` / `pansou_password` | 用 PanSou 时必填 | 必须与 `pansou.env` 中 `AUTH_USERS` 完全一致 |
| `qbittorrent_url` / `username` / `password` | 否 | 不用 BT 时 `qbittorrent_url` 留 `""` |
| `torrent_cache` / `torrent_host_cache` / `torrent_openlist_root` | 用 BT 时必填 | 容器内缓存路径、宿主机真实路径、OpenList 本地盘映射路径 |
| `xiaoya_shares` / `xiaoya_index` | 否 | 已有小雅时可选挂载，不存在会自动忽略 |

写入后务必执行：
```bash
chmod 600 "$DEPLOY_DIR/data/config.json" "$DEPLOY_DIR/pansou.env"
```

### 3.3 校验与启动（优先 GHCR 预构建镜像，也支持本地构建）

```bash
cd "$DEPLOY_DIR"
# 若为二次更新部署，务必先检查是否存在无 task_id 的活跃转存任务
# 优先拉取多架构预构建镜像 (amd64 / arm64)，若网络无法拉取 GHCR 再回退本地 --build
docker compose pull && docker compose up -d || docker compose up -d --build
```

> **提示**：若用户希望通过浏览器自行完成初始配置，也可以直接不创建 `data/config.json` 启动容器 —— `movie-web` 会自动进入 `SETUP_MODE` 网页初始化向导（完成保存后向导自动锁定）。容器入口 `entrypoint.sh` 通过 `su-exec` 自动以非 root（`PUID`/`PGID`，默认 `1000:1000`）运行，确保挂载目录权限一致。

---

## 4. 第四步：自动化验收清单

部署完成后，AI 必须执行全部以下检查并向用户汇报结果：

1. **容器健康**：`docker compose ps` 确认 `movie-web`（healthy）与 `pansou-movie`（Up）正常。
2. **主服务存活**：`curl -sf http://127.0.0.1:8091/health` 返回 `{"status":"ok"}`。
3. **聚合搜索存活**：`curl -sf http://127.0.0.1:8888/api/health` 返回 `status: "ok"`，记录加载的 `plugin_count`、`channels_count` 与 `tg.reachable`。
4. **OpenList 路径可达**：确认 `nas_destination` 在 OpenList 中存在且可列目录（不存在时提示用户在 OpenList 挂载或创建子目录）。
5. **内存水位**：`free -m` 与 `docker stats --no-stream movie-web pansou-movie` 确认未触发 OOM 风险。
6. **后续人工一步**：告知用户访问 `http://<LAN_IP>:8091` 登录后，在「连接与设置」中扫码绑定夸克 / 115 / 百度网盘即可开始使用。
