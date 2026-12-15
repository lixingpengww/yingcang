#!/bin/sh
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
  mkdir -p /app/data /app/secrets /app/torrent-cache
  chown -R "${PUID}:${PGID}" /app/data /app/secrets /app/torrent-cache 2>/dev/null || true
  exec su-exec "${PUID}:${PGID}" "$@"
fi

exec "$@"
