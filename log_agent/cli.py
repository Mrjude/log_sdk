"""log_agent 命令行入口。"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading

from .buffer import BufferManager
from .config import AgentConfig
from .internal_log import setup_logger
from .state import StateStore
from .uploader import Uploader
from .watcher import Watcher


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="log_agent",
        description="日志采集 SDK Agent：实时监控目录并上报到中心服务端",
    )
    parser.add_argument(
        "-c", "--config",
        required=True,
        help="Agent 配置文件路径（YAML）",
    )
    args = parser.parse_args(argv)

    if not os.path.exists(args.config):
        print(f"[FATAL] config not found: {args.config}", file=sys.stderr)
        return 2

    cfg = AgentConfig.load(args.config)
    os.makedirs(cfg.state.dir, exist_ok=True)

    logger = setup_logger("log_agent", cfg.logging.level, cfg.logging.file)
    logger.info(
        "starting agent host=%s service=%s sources=%d",
        cfg.host, cfg.service, len(cfg.sources),
    )

    state = StateStore(cfg.state.dir)
    buffer = BufferManager(
        state_dir=cfg.state.dir,
        batch_max_lines=cfg.collector.batch_max_lines,
        batch_max_bytes=cfg.collector.batch_max_bytes,
        flush_interval=cfg.collector.flush_interval,
    )
    uploader = Uploader(cfg.server, buffer, logger)
    watcher = Watcher(cfg, state, buffer, uploader, logger)

    # pending 补传线程
    pending_thread = threading.Thread(
        target=uploader.drain_pending_loop, args=(5.0,), daemon=True,
        name="pending-drain",
    )
    pending_thread.start()

    watcher.start()

    stop_flag = threading.Event()

    def _handle_sig(signum, _frame):
        logger.info("received signal %s, shutting down...", signum)
        stop_flag.set()
        watcher.stop()
        uploader.stop()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        watcher.run()   # 阻塞主循环
    except KeyboardInterrupt:
        _handle_sig(signal.SIGINT, None)
    finally:
        try:
            state.flush()
        except Exception:
            pass
        logger.info("agent stopped.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
