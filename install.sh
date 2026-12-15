#!/usr/bin/env bash
# YingCang (映仓) one-click installer & updater
# Supports mainland China mirror acceleration via GH_PROXY and IMAGE_PROXY:
#   GH_PROXY=https://ghfast.top/ IMAGE_PROXY=ghcr.nju.edu.cn bash -c "$(curl -fsSL https://raw.githubusercontent.com/lixingpengww/yingcang/main/install.sh)"
set -euo pipefail

REPO_SLUG="${REPO_SLUG:-lixingpengww/yingcang}"
BRANCH="${BRANCH:-main}"
INSTALL_DIR="${INSTALL_DIR:-$PWD/yingcang}"
GH_PROXY="${GH_PROXY:-}"
IMAGE_PROXY="${IMAGE_PROXY:-ghcr.io}"
BIND_ADDR="${BIND_ADDR:-0.0.0.0:8091}"
PUID="${PUID:-$(id -u)}"
PGID="${PGID:-$(id -g)}"

if [[ -n "$GH_PROXY" && "$GH_PROXY" != */ ]]; then
  GH_PROXY="${GH_PROXY}/"
fi
RAW_BASE="${GH_PROXY}https://raw.githubusercontent.com/${REPO_SLUG}/${BRANCH}"

echo "=== 映仓 (YingCang) 一键部署 / 更新脚本 ==="
echo "安装目录 : ${INSTALL_DIR}"
echo "镜像源   : ${IMAGE_PROXY}"
echo "监听地址 : ${BIND_ADDR}"

command -v docker >/dev/null 2>&1 || { echo "[错误] 未检测到 docker，请先安装 Docker。"; exit 1; }
if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  echo "[错误] 未检测到 docker compose 插件。"; exit 1
fi

mkdir -p "${INSTALL_DIR}"/{data,secrets,search-cache,torrent-cache}
chmod 700 "${INSTALL_DIR}/data" "${INSTALL_DIR}/secrets" 2>/dev/null || true

echo "-> 拉取最新 compose.yaml（不会覆盖你的 data/config.json 与 pansou.env）..."
curl -fsSL "${RAW_BASE}/compose.yaml" -o "${INSTALL_DIR}/compose.yaml"

if [[ ! -f "${INSTALL_DIR}/pansou.env" ]]; then
  echo "-> 首次安装，生成默认 pansou.env..."
  curl -fsSL "${RAW_BASE}/pansou.env.example" -o "${INSTALL_DIR}/pansou.env"
  RAND_PW="$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 20 || echo "changeme123456")"
  RAND_JWT="$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 || echo "changejwtsecret1234567890abcdef")"
  sed -i "s/REPLACE_WITH_RANDOM_PASSWORD/${RAND_PW}/g; s/REPLACE_WITH_RANDOM_SECRET/${RAND_JWT}/g" "${INSTALL_DIR}/pansou.env" 2>/dev/null || true
  chmod 600 "${INSTALL_DIR}/pansou.env"
fi

cat > "${INSTALL_DIR}/.env" <<EOF
IMAGE_PROXY=${IMAGE_PROXY}
BIND_ADDR=${BIND_ADDR}
PUID=${PUID}
PGID=${PGID}
EOF
chmod 600 "${INSTALL_DIR}/.env"

cd "${INSTALL_DIR}"
echo "-> 拉取镜像并启动容器..."
${COMPOSE} pull
${COMPOSE} up -d --remove-orphans

echo "-> 等待健康检查..."
for i in $(seq 1 15); do
  if curl -fsS http://127.0.0.1:8091/health >/dev/null 2>&1; then
    echo ""
    echo "✅ 映仓已启动成功！"
    if [[ ! -f "${INSTALL_DIR}/data/config.json" ]]; then
      echo "👉 首次启动请浏览器打开 http://<你的设备IP>:8091 完成网页初始化向导。"
    else
      echo "👉 请浏览器打开 http://<你的设备IP>:8091 登录使用。"
    fi
    exit 0
  fi
  sleep 2
done

echo "⚠️ 容器已启动，但 30 秒内健康检查尚未就绪，请运行 '${COMPOSE} logs -f movie-web' 查看日志。"
