"""目录监控与文件读取。

设计要点：
- 用 watchdog 监听目录事件，触发即时 `pump`；同时定时 `poll` 保底。
- 每个文件以 (dev, inode) 为身份，offset 记录在 StateStore。
- 支持日志轮转：若原路径打开的 fd 检测到文件被 rename/truncate/替换（inode 变化），
  则读完旧 inode 剩余数据后关闭，重新以新 inode 打开。
"""
from __future__ import annotations

import fnmatch
import logging
import os
import threading
import time
from dataclasses import dataclass

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .buffer import BufferManager
from .config import AgentConfig, SourceCfg
from .state import FileState, StateStore
from .uploader import Uploader


@dataclass
class _OpenFile:
    path: str
    dev: int
    inode: int
    fh: any  # noqa: ANN401
    offset: int


class _Handler(FileSystemEventHandler):
    def __init__(self, watcher: "Watcher") -> None:
        super().__init__()
        self.watcher = watcher

    def on_any_event(self, event) -> None:  # type: ignore[override]
        # 有任何事件都唤醒一次 pump，让 pump 自己判断新增/追加/轮转
        self.watcher.wake()


class Watcher:
    def __init__(
        self,
        cfg: AgentConfig,
        state: StateStore,
        buffer: BufferManager,
        uploader: Uploader,
        logger: logging.Logger,
    ) -> None:
        self.cfg = cfg
        self.state = state
        self.buffer = buffer
        self.uploader = uploader
        self.logger = logger

        self._open_files: dict[str, _OpenFile] = {}  # key: state.key(dev, inode)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._observer: Observer | None = None

    # ---------- 生命周期 ----------
    def start(self) -> None:
        self._observer = Observer()
        handler = _Handler(self)
        for src in self.cfg.sources:
            if not os.path.exists(src.path):
                self.logger.warning("source path not exists, skip: %s", src.path)
                continue
            self._observer.schedule(handler, src.path, recursive=src.recursive)
            self.logger.info(
                "watching source=%s path=%s recursive=%s patterns=%s",
                src.name, src.path, src.recursive, src.patterns,
            )
        self._observer.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=5)
            except Exception:
                pass
        # 关闭所有句柄，刷新 state
        for k, of in list(self._open_files.items()):
            try:
                of.fh.close()
            except Exception:
                pass
            self._open_files.pop(k, None)
        try:
            self.state.flush()
        except Exception as e:
            self.logger.warning("flush state on stop failed: %s", e)

    def wake(self) -> None:
        self._wake.set()

    # ---------- 主循环 ----------
    def run(self) -> None:
        poll_interval = self.cfg.collector.poll_interval
        flush_interval = self.cfg.collector.flush_interval
        last_state_flush = 0.0

        while not self._stop.is_set():
            try:
                self._scan_and_read()
            except Exception as e:
                self.logger.exception("scan_and_read error: %s", e)

            # 按时间强制刷新 buffer
            try:
                ready = self.buffer.flush_if_due()
                if ready is not None:
                    self._emit_batch(ready)
            except Exception as e:
                self.logger.exception("flush_if_due error: %s", e)

            # 定期落盘 state
            now = time.time()
            if now - last_state_flush > 5.0:
                try:
                    self.state.flush()
                    last_state_flush = now
                except Exception as e:
                    self.logger.warning("state flush error: %s", e)

            # 事件驱动 + 定时轮询
            triggered = self._wake.wait(min(poll_interval, flush_interval))
            self._wake.clear()
            _ = triggered

        # 收尾：把剩余 buffer 也发出
        try:
            remaining = self.buffer.force_flush()
            if remaining is not None:
                self._emit_batch(remaining)
        except Exception as e:
            self.logger.warning("final flush error: %s", e)

    # ---------- 内部实现 ----------
    def _match(self, src: SourceCfg, filename: str) -> bool:
        return any(fnmatch.fnmatch(filename, p) for p in src.patterns)

    def _iter_source_files(self, src: SourceCfg):
        if not os.path.isdir(src.path):
            return
        if src.recursive:
            for root, _dirs, files in os.walk(src.path):
                for fn in files:
                    if self._match(src, fn):
                        yield os.path.join(root, fn)
        else:
            try:
                for fn in os.listdir(src.path):
                    fp = os.path.join(src.path, fn)
                    if os.path.isfile(fp) and self._match(src, fn):
                        yield fp
            except FileNotFoundError:
                return

    def _scan_and_read(self) -> None:
        for src in self.cfg.sources:
            for fpath in self._iter_source_files(src):
                try:
                    self._read_file(fpath)
                except Exception as e:
                    self.logger.warning("read %s failed: %s", fpath, e)

        # 处理已消失的文件（源文件被删除后，把仍打开的 fd 读完剩余数据后关闭）
        self._cleanup_stale_handles()

    def _stat(self, path: str) -> tuple[int, int, int] | None:
        try:
            st = os.stat(path)
            return st.st_dev, st.st_ino, st.st_size
        except (FileNotFoundError, PermissionError):
            return None

    def _open(self, path: str, start_offset: int) -> _OpenFile | None:
        try:
            fh = open(path, "rb")
        except (FileNotFoundError, PermissionError) as e:
            self.logger.warning("open %s failed: %s", path, e)
            return None
        try:
            st = os.fstat(fh.fileno())
        except OSError:
            fh.close()
            return None

        # 若期望的 offset 超过当前文件大小（例如文件被 truncate），从头开始
        if start_offset > st.st_size:
            start_offset = 0
        fh.seek(start_offset)
        return _OpenFile(path=path, dev=st.st_dev, inode=st.st_ino, fh=fh, offset=start_offset)

    def _read_file(self, path: str) -> None:
        info = self._stat(path)
        if info is None:
            return
        dev, inode, size = info
        key = self.state.key(dev, inode)

        of = self._open_files.get(key)

        if of is None:
            # 决定起始 offset
            prev = self.state.get(dev, inode)
            if prev is not None:
                start = prev.offset
            else:
                # 新文件：根据配置决定从头还是从末尾开始
                if self.cfg.collector.read_from_beginning_for_new_file:
                    start = 0
                else:
                    start = size
            of = self._open(path, start)
            if of is None:
                return
            of.path = path
            self._open_files[key] = of

        # 追加读取
        if size < of.offset:
            # 文件被 truncate（inode 不变但大小回退），重置从头
            self.logger.info("file truncated, rewind: %s", path)
            try:
                of.fh.seek(0)
            except OSError:
                pass
            of.offset = 0

        if size > of.offset:
            self._pump(of)

        # 更新状态
        self.state.upsert(
            FileState(path=path, dev=dev, inode=inode, offset=of.offset, size=size)
        )

    def _pump(self, of: _OpenFile) -> None:
        """从 fh 当前位置一路读到 EOF，按行切分并入库。"""
        max_line = self.cfg.collector.max_line_bytes
        remainder = b""

        while not self._stop.is_set():
            try:
                chunk = of.fh.read(65536)
            except OSError as e:
                self.logger.warning("read chunk error %s: %s", of.path, e)
                return
            if not chunk:
                break

            of.offset += len(chunk)
            data = remainder + chunk
            lines = data.split(b"\n")
            remainder = lines.pop()  # 最后一段可能不完整（无换行）

            for raw in lines:
                if len(raw) > max_line:
                    raw = raw[:max_line] + b"...[TRUNCATED]"
                try:
                    text = raw.decode("utf-8", errors="replace")
                except Exception:
                    text = repr(raw)
                entry = {
                    "file": of.path,
                    "ts": time.time(),
                    "line": text,
                }
                ready = self.buffer.append(entry, len(raw))
                if ready is not None:
                    self._emit_batch(ready)

        # 未换行的尾部：回退 offset，让下次读继续处理
        if remainder:
            of.offset -= len(remainder)
            try:
                of.fh.seek(of.offset)
            except OSError:
                pass

    def _emit_batch(self, batch) -> None:
        payload = batch.to_payload(self.cfg.host, self.cfg.service)
        # 上传（失败会自动落盘）
        self.uploader.send(payload)

    def _cleanup_stale_handles(self) -> None:
        """检测：
        - 被删除的文件（源路径不再存在或 inode 已换）→ 读完剩余后关闭；
        """
        to_close: list[str] = []
        for key, of in list(self._open_files.items()):
            cur = self._stat(of.path)
            if cur is None:
                # 路径消失（可能被删）—— 读完剩余再关闭
                try:
                    self._pump(of)
                except Exception:
                    pass
                to_close.append(key)
                continue
            dev, inode, _size = cur
            if dev != of.dev or inode != of.inode:
                # 该路径现在指向新文件（轮转/替换）——旧 fd 读完再关闭，新文件下一轮 scan 会打开
                try:
                    self._pump(of)
                except Exception:
                    pass
                to_close.append(key)

        for key in to_close:
            of = self._open_files.pop(key, None)
            if of is not None:
                try:
                    of.fh.close()
                except Exception:
                    pass
                # 该 inode 已终结，可从 state 中移除
                self.state.remove(of.dev, of.inode)
