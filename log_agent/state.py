"""断点续传状态：记录每个文件的读取 offset。

用 (device, inode) 作为文件唯一键，避免文件被重命名/软链带来的误判。
状态持久化到 JSON 文件，Agent 重启后可继续。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass, asdict


@dataclass
class FileState:
    path: str          # 最近一次看到的路径（信息用途）
    dev: int
    inode: int
    offset: int = 0    # 已读取的字节偏移
    size: int = 0      # 上次记录时的文件大小


class StateStore:
    def __init__(self, state_dir: str):
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        self.state_file = os.path.join(state_dir, "offsets.json")
        self._lock = threading.Lock()
        self._data: dict[str, FileState] = {}
        self._load()

    @staticmethod
    def key(dev: int, inode: int) -> str:
        return f"{dev}:{inode}"

    def _load(self) -> None:
        if not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
            for k, v in raw.items():
                self._data[k] = FileState(**v)
        except Exception:
            # 状态文件损坏时忽略，允许重新初始化（tail 模式下不至于回放大量历史）
            self._data = {}

    def get(self, dev: int, inode: int) -> FileState | None:
        return self._data.get(self.key(dev, inode))

    def upsert(self, st: FileState) -> None:
        with self._lock:
            self._data[self.key(st.dev, st.inode)] = st

    def remove(self, dev: int, inode: int) -> None:
        with self._lock:
            self._data.pop(self.key(dev, inode), None)

    def snapshot(self) -> dict[str, FileState]:
        with self._lock:
            return dict(self._data)

    def flush(self) -> None:
        """原子写入状态文件。"""
        with self._lock:
            payload = {k: asdict(v) for k, v in self._data.items()}
        tmp_fd, tmp_path = tempfile.mkstemp(prefix=".offsets_", dir=self.state_dir)
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp_path, self.state_file)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
