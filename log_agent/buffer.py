"""批次缓冲区 + 磁盘 pending 队列。

采集到的行先进入内存缓冲区，达到阈值/超时后打包成"批次"提交给 uploader。
上传失败时批次会落盘到 pending/ 目录，等待补传。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any


class Batch:
    __slots__ = ("batch_id", "created_ts", "lines", "bytes_size")

    def __init__(self) -> None:
        self.batch_id = str(uuid.uuid4())
        self.created_ts = time.time()
        self.lines: list[dict[str, Any]] = []
        self.bytes_size = 0

    def add(self, entry: dict[str, Any], line_bytes: int) -> None:
        self.lines.append(entry)
        self.bytes_size += line_bytes

    def is_empty(self) -> bool:
        return not self.lines

    def to_payload(self, host: str, service: str) -> dict[str, Any]:
        return {
            "host": host,
            "service": service,
            "batch_id": self.batch_id,
            "ts": self.created_ts,
            "logs": self.lines,
        }


class BufferManager:
    def __init__(
        self,
        state_dir: str,
        batch_max_lines: int,
        batch_max_bytes: int,
        flush_interval: float,
    ) -> None:
        self.batch_max_lines = batch_max_lines
        self.batch_max_bytes = batch_max_bytes
        self.flush_interval = flush_interval

        self._lock = threading.Lock()
        self._current = Batch()

        self.pending_dir = os.path.join(state_dir, "pending")
        os.makedirs(self.pending_dir, exist_ok=True)

    # ---------- 内存缓冲区 ----------
    def append(self, entry: dict[str, Any], line_bytes: int) -> Batch | None:
        """写入一行。返回已就绪需要立即上传的批次（如果攒够了）。"""
        with self._lock:
            self._current.add(entry, line_bytes)
            if (
                len(self._current.lines) >= self.batch_max_lines
                or self._current.bytes_size >= self.batch_max_bytes
            ):
                ready = self._current
                self._current = Batch()
                return ready
        return None

    def flush_if_due(self) -> Batch | None:
        """按时间触发的强制刷新。"""
        with self._lock:
            if self._current.is_empty():
                return None
            if time.time() - self._current.created_ts < self.flush_interval:
                return None
            ready = self._current
            self._current = Batch()
            return ready

    def force_flush(self) -> Batch | None:
        with self._lock:
            if self._current.is_empty():
                return None
            ready = self._current
            self._current = Batch()
            return ready

    # ---------- 磁盘 pending 队列 ----------
    def persist(self, payload: dict[str, Any]) -> str:
        fname = f"{int(time.time()*1000)}_{payload.get('batch_id','x')}.json"
        fpath = os.path.join(self.pending_dir, fname)
        tmp = fpath + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, fpath)
        return fpath

    def list_pending(self) -> list[str]:
        try:
            files = [
                os.path.join(self.pending_dir, f)
                for f in os.listdir(self.pending_dir)
                if f.endswith(".json")
            ]
        except FileNotFoundError:
            return []
        files.sort()
        return files

    @staticmethod
    def load_pending(path: str) -> dict[str, Any] | None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    @staticmethod
    def drop_pending(path: str) -> None:
        try:
            os.unlink(path)
        except OSError:
            pass
