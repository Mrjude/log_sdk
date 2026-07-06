"""上传器：HTTP POST 到中心服务端，带 gzip、重试、pending 补传。"""
from __future__ import annotations

import gzip
import json
import logging
import threading
import time
from typing import Any

import requests

from .buffer import BufferManager
from .config import ServerCfg


class Uploader:
    def __init__(
        self,
        cfg: ServerCfg,
        buffer: BufferManager,
        logger: logging.Logger,
    ) -> None:
        self.cfg = cfg
        self.buffer = buffer
        self.logger = logger
        self._session = requests.Session()
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _post(self, payload: dict[str, Any]) -> bool:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "X-Log-Token": self.cfg.token,
        }
        if self.cfg.gzip:
            body = gzip.compress(body)
            headers["Content-Encoding"] = "gzip"

        try:
            resp = self._session.post(
                self.cfg.url,
                data=body,
                headers=headers,
                timeout=self.cfg.timeout,
            )
            if 200 <= resp.status_code < 300:
                return True
            self.logger.warning(
                "upload non-2xx: status=%s body=%s", resp.status_code, resp.text[:200]
            )
            return False
        except requests.RequestException as e:
            self.logger.warning("upload error: %s", e)
            return False

    def send(self, payload: dict[str, Any]) -> bool:
        """尝试发送 payload，失败重试到上限后落盘 pending 并返回 False。"""
        for attempt in range(self.cfg.max_retries + 1):
            if self._stop.is_set():
                break
            if self._post(payload):
                return True
            if attempt < self.cfg.max_retries:
                delay = self.cfg.backoff_base * (2 ** attempt)
                self.logger.info(
                    "retry upload in %.1fs (attempt %d/%d)",
                    delay, attempt + 1, self.cfg.max_retries,
                )
                if self._stop.wait(delay):
                    break

        # 全部失败 → 落盘
        try:
            path = self.buffer.persist(payload)
            self.logger.warning(
                "batch persisted to pending: %s (lines=%d)",
                path, len(payload.get("logs", [])),
            )
        except Exception as e:
            self.logger.error("persist pending failed: %s", e)
        return False

    def drain_pending_loop(self, interval: float = 5.0) -> None:
        """独立线程：周期性重放 pending 目录里的批次。"""
        while not self._stop.is_set():
            files = self.buffer.list_pending()
            for fpath in files:
                if self._stop.is_set():
                    break
                payload = self.buffer.load_pending(fpath)
                if payload is None:
                    self.buffer.drop_pending(fpath)
                    continue
                if self._post(payload):
                    self.buffer.drop_pending(fpath)
                    self.logger.info("pending replayed & removed: %s", fpath)
                else:
                    # 有失败就停止本轮，等下次
                    break
            self._stop.wait(interval)
