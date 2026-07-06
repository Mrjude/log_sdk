#!/usr/bin/env bash
# 启动日志采集 Agent
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
cd "$ROOT"

CONFIG="${1:-$ROOT/config/agent.yaml}"

if [ ! -f "$CONFIG" ]; then
    echo "[FATAL] config not found: $CONFIG"
    echo "请先 cp config/agent.yaml.example config/agent.yaml 并按需修改。"
    exit 2
fi

export PYTHONPATH="$ROOT:${PYTHONPATH:-}"
exec python3 -m log_agent --config "$CONFIG"
