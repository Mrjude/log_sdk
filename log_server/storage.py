"""服务端存储：按 service / host / 日期 分片写入文本文件，超过阈值滚动。"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from typing import Any, Iterable


_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.\-]")


def _safe(name: str) -> str:
    name = (name or "unknown").strip() or "unknown"
    return _SAFE_NAME.sub("_", name)[:64]


class Storage:
    def __init__(self, storage_dir: str, rotate_max_bytes: int) -> None:
        self.storage_dir = os.path.abspath(storage_dir)
        os.makedirs(self.storage_dir, exist_ok=True)
        self.rotate_max_bytes = rotate_max_bytes
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _lock_for(self, path: str) -> threading.Lock:
        with self._locks_guard:
            lk = self._locks.get(path)
            if lk is None:
                lk = threading.Lock()
                self._locks[path] = lk
            return lk

    def _current_path(self, service: str, host: str, date: str) -> str:
        d = os.path.join(self.storage_dir, _safe(service), _safe(host))
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{date}.log")

    def _rotate_if_needed(self, path: str) -> None:
        try:
            size = os.path.getsize(path)
        except FileNotFoundError:
            return
        if size < self.rotate_max_bytes:
            return
        # 找到下一个可用序号
        n = 1
        while True:
            new_path = f"{path}.{n}"
            if not os.path.exists(new_path):
                break
            n += 1
        try:
            os.rename(path, new_path)
        except OSError:
            pass

    def write_batch(
        self,
        host: str,
        service: str,
        logs: Iterable[dict[str, Any]],
    ) -> int:
        """把一批日志写入对应文件。返回写入行数。"""
        today = dt.datetime.now().strftime("%Y-%m-%d")
        path = self._current_path(service, host, today)
        lock = self._lock_for(path)

        count = 0
        with lock:
            self._rotate_if_needed(path)
            with open(path, "a", encoding="utf-8") as f:
                for entry in logs:
                    line = entry.get("line", "")
                    ts = entry.get("ts")
                    src = entry.get("file", "")
                    # 存储格式：时间戳 | 源文件 | 内容
                    if isinstance(ts, (int, float)):
                        ts_str = dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                    else:
                        ts_str = str(ts)
                    f.write(f"[{ts_str}] [{src}] {line}\n")
                    count += 1
        return count

    # ---------- 简单查询 ----------
    def query(
        self,
        service: str | None = None,
        host: str | None = None,
        date: str | None = None,
        keyword: str | None = None,
        limit: int = 200,
    ) -> list[str]:
        results: list[str] = []
        date = date or dt.datetime.now().strftime("%Y-%m-%d")

        # 枚举 service
        try:
            services = [service] if service else os.listdir(self.storage_dir)
        except FileNotFoundError:
            return []
        for sv in services:
            sv_dir = os.path.join(self.storage_dir, _safe(sv))
            if not os.path.isdir(sv_dir):
                continue
            hosts = [host] if host else os.listdir(sv_dir)
            for hs in hosts:
                hs_dir = os.path.join(sv_dir, _safe(hs))
                if not os.path.isdir(hs_dir):
                    continue
                fname = os.path.join(hs_dir, f"{date}.log")
                if not os.path.exists(fname):
                    continue
                try:
                    with open(fname, "r", encoding="utf-8", errors="replace") as f:
                        for line in f:
                            if keyword and keyword not in line:
                                continue
                            results.append(line.rstrip("\n"))
                            if len(results) >= limit:
                                return results
                except OSError:
                    continue
        return results
