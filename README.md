# log_sdk — 轻量级日志实时采集与上报 SDK

一个可直接部署在业务服务器上的日志采集系统，包含：

- **Agent（客户端 SDK）**：`log_agent`，实时监控配置目录下的日志文件，按行采集、批量压缩、断点续传地上传到中心服务器。
- **Server（服务端）**：`log_server`，基于 FastAPI 的接收端，负责鉴权、落盘存储、简单查询。

## 特性

- 实时监控目录（`watchdog` 事件 + 定时轮询双保险）
- 支持多目录、多 glob 通配（如 `*.log`、`nohup_*.log`）
- 断点续传：按 `(device, inode)` 记录 offset，重启不丢不重
- 支持日志轮转（rename / 新 inode / truncate）
- 批量 + gzip 压缩上传，降低带宽
- 指数退避重试；网络异常时落盘 `pending/` 队列，恢复后自动补传
- Token 鉴权
- 按 `host / service / date` 分片存储，方便运维查阅

## 目录结构

```
log_sdk/
├── README.md
├── requirements.txt
├── config/
│   ├── agent.yaml.example
│   └── server.yaml.example
├── log_agent/            # 客户端 SDK
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py
│   ├── config.py
│   ├── state.py
│   ├── watcher.py
│   ├── buffer.py
│   ├── uploader.py
│   └── internal_log.py
├── log_server/           # 服务端
│   ├── __init__.py
│   ├── __main__.py
│   ├── server.py
│   ├── storage.py
│   └── auth.py
└── scripts/
    ├── start_agent.sh
    └── start_server.sh
```

## 安装

```bash
cd log_sdk
pip install -r requirements.txt
```

## 快速开始

### 1. 启动服务端（中心接收）

```bash
cp config/server.yaml.example config/server.yaml
# 编辑 config/server.yaml，配置监听端口、token、存储目录
bash scripts/start_server.sh
```

服务端将在 `http://0.0.0.0:9500` 提供接收接口。

### 2. 部署 Agent（业务服务器）

```bash
cp config/agent.yaml.example config/agent.yaml
# 编辑 config/agent.yaml，配置监控目录、服务端地址、token
bash scripts/start_agent.sh
```

Agent 启动后会：

1. 扫描已配置目录，从上次记录的 offset 继续读；新文件从头开始读。
2. 实时监听新增行并批量上报。
3. 网络异常时落盘 `.log_agent_state/pending/`，恢复后自动补发。

## HTTP 协议

- `POST /ingest`

  - Header：`X-Log-Token: <token>`, `Content-Encoding: gzip`（可选）
  - Body（JSON）：
    ```json
    {
      "host": "worker-01",
      "service": "qwen-service",
      "batch_id": "uuid",
      "ts": 1720000000.0,
      "logs": [
        {"file": "/var/log/app.log", "ts": 1720000000.0, "line": "..."},
        ...
      ]
    }
    ```
  - 返回：`{"ok": true, "received": N}`
- `GET /health` — 健康检查
- `GET /query?service=xxx&date=2026-07-05&keyword=error&limit=200`

  - 简单文本检索接口

## systemd 部署示例

在 `/etc/systemd/system/log-agent.service`：

```ini
[Unit]
Description=Log SDK Agent
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/log_sdk
ExecStart=/usr/bin/python3 -m log_agent --config /opt/log_sdk/config/agent.yaml
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now log-agent
```
