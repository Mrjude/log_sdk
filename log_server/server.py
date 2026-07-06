"""基于 FastAPI 的日志接收服务端。"""
from __future__ import annotations

import argparse
import gzip
import json
import logging
import os
import sys
from typing import Any

import uvicorn
import yaml
from fastapi import FastAPI, HTTPException, Request

from .auth import TokenAuth
from .storage import Storage


def _setup_logger(level: str, log_file: str | None) -> logging.Logger:
    logger = logging.getLogger("log_server")
    if logger.handlers:
        return logger
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    fmt = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    if log_file:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    logger.propagate = False
    return logger


def create_app(cfg: dict[str, Any]) -> FastAPI:
    logger = _setup_logger(
        cfg.get("logging", {}).get("level", "INFO"),
        cfg.get("logging", {}).get("file"),
    )

    tokens: list[str] = list(cfg.get("tokens") or [])
    auth = TokenAuth(tokens)

    storage = Storage(
        storage_dir=cfg.get("storage_dir", "./log_storage"),
        rotate_max_bytes=int(cfg.get("rotate_max_bytes", 100 * 1024 * 1024)),
    )

    app = FastAPI(title="log_server", version="0.1.0")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True}

    @app.post("/ingest")
    async def ingest(request: Request) -> dict[str, Any]:
        token = request.headers.get("X-Log-Token")
        if not auth.check(token):
            raise HTTPException(status_code=401, detail="invalid token")

        raw = await request.body()
        if request.headers.get("Content-Encoding", "").lower() == "gzip":
            try:
                raw = gzip.decompress(raw)
            except OSError as e:
                raise HTTPException(status_code=400, detail=f"bad gzip: {e}")

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise HTTPException(status_code=400, detail=f"bad json: {e}")

        host = str(payload.get("host") or "unknown")
        service = str(payload.get("service") or "default")
        logs = payload.get("logs") or []
        if not isinstance(logs, list):
            raise HTTPException(status_code=400, detail="logs must be an array")

        try:
            count = storage.write_batch(host=host, service=service, logs=logs)
        except Exception as e:
            logger.exception("write batch failed: %s", e)
            raise HTTPException(status_code=500, detail="storage error")

        logger.info(
            "ingest ok host=%s service=%s batch=%s lines=%d",
            host, service, payload.get("batch_id"), count,
        )
        return {"ok": True, "received": count}

    @app.get("/query")
    def query(
        service: str | None = None,
        host: str | None = None,
        date: str | None = None,
        keyword: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 5000))
        lines = storage.query(
            service=service, host=host, date=date, keyword=keyword, limit=limit
        )
        return {"ok": True, "count": len(lines), "lines": lines}

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="log_server",
        description="日志采集 SDK 中心服务端",
    )
    parser.add_argument("-c", "--config", required=True, help="服务端 YAML 配置")
    args = parser.parse_args(argv)

    if not os.path.exists(args.config):
        print(f"[FATAL] config not found: {args.config}", file=sys.stderr)
        return 2

    with open(args.config, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    app = create_app(cfg)

    uvicorn.run(
        app,
        host=str(cfg.get("host", "0.0.0.0")),
        port=int(cfg.get("port", 9500)),
        log_level=str(cfg.get("logging", {}).get("level", "info")).lower(),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
