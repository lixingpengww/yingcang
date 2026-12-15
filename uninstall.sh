#!/usr/bin/env bash
# YingCang (映仓) safe uninstaller — preserves NAS media files and asks before removing data
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-$PWD/yingcang}"
if [[ ! -f "${INSTALL_DIR}/compose.yaml" && -f "./compose.yaml" ]]; then
  INSTALL_DIR="$PWD"
fi

echo "=== 映仓 (YingCang) 卸载脚本 ==="
echo "目标目录: ${INSTALL_DIR}"
echo "说明: 你的 NAS 影片文件不会被删除。"

if [[ -f "${INSTALL_DIR}/compose.yaml" ]]; then
  cd "${INSTALL_DIR}"
  if docker compose version >/dev/null 2>&1; then
    docker compose down --remove-orphans
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose down --remove-orphans
  fi
fi

echo "✅ 容器已停止并移除。"
echo "如需彻底清除配置与片单数据，请手动执行: rm -rf \"${INSTALL_DIR}\""
