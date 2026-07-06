#!/usr/bin/env bash
# 启动日志接收服务端
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
cd "$ROOT"

CONFIG="${1:-$ROOT/config/server.yaml}"

if [ ! -f "$CONFIG" ]; then
    echo "[FATAL] config not found: $CONFIG"
    echo "请先 cp config/server.yaml.example config/server.yaml 并按需修改。"
    exit 2
fi

export PYTHONPATH="$ROOT:${PYTHONPATH:-}"
exec python3 -m log_server --config "$CONFIG"
