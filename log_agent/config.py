"""配置加载与校验。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import yaml


@dataclass
class ServerCfg:
    url: str
    token: str
    timeout: float = 10.0
    gzip: bool = True
    max_retries: int = 3
    backoff_base: float = 1.0


@dataclass
class SourceCfg:
    name: str
    path: str
    patterns: list[str] = field(default_factory=lambda: ["*.log"])
    recursive: bool = True


@dataclass
class CollectorCfg:
    batch_max_lines: int = 500
    batch_max_bytes: int = 512 * 1024
    flush_interval: float = 2.0
    max_line_bytes: int = 65536
    poll_interval: float = 3.0
    read_from_beginning_for_new_file: bool = True


@dataclass
class StateCfg:
    dir: str = "./.log_agent_state"


@dataclass
class LoggingCfg:
    level: str = "INFO"
    file: str | None = None


@dataclass
class AgentConfig:
    host: str
    service: str
    server: ServerCfg
    sources: list[SourceCfg]
    collector: CollectorCfg
    state: StateCfg
    logging: LoggingCfg

    @staticmethod
    def load(path: str) -> "AgentConfig":
        with open(path, "r", encoding="utf-8") as f:
            raw: dict[str, Any] = yaml.safe_load(f)

        srv = raw.get("server") or {}
        server_cfg = ServerCfg(
            url=srv["url"],
            token=srv.get("token", ""),
            timeout=float(srv.get("timeout", 10.0)),
            gzip=bool(srv.get("gzip", True)),
            max_retries=int(srv.get("max_retries", 3)),
            backoff_base=float(srv.get("backoff_base", 1.0)),
        )

        sources = []
        for s in raw.get("sources") or []:
            sources.append(
                SourceCfg(
                    name=s["name"],
                    path=os.path.abspath(s["path"]),
                    patterns=list(s.get("patterns") or ["*.log"]),
                    recursive=bool(s.get("recursive", True)),
                )
            )
        if not sources:
            raise ValueError("agent.yaml: sources 至少配置一个采集源")

        c = raw.get("collector") or {}
        collector_cfg = CollectorCfg(
            batch_max_lines=int(c.get("batch_max_lines", 500)),
            batch_max_bytes=int(c.get("batch_max_bytes", 512 * 1024)),
            flush_interval=float(c.get("flush_interval", 2.0)),
            max_line_bytes=int(c.get("max_line_bytes", 65536)),
            poll_interval=float(c.get("poll_interval", 3.0)),
            read_from_beginning_for_new_file=bool(
                c.get("read_from_beginning_for_new_file", True)
            ),
        )

        st = raw.get("state") or {}
        state_cfg = StateCfg(dir=os.path.abspath(st.get("dir", "./.log_agent_state")))

        lg = raw.get("logging") or {}
        logging_cfg = LoggingCfg(
            level=str(lg.get("level", "INFO")),
            file=lg.get("file"),
        )

        return AgentConfig(
            host=raw.get("host") or os.uname().nodename,
            service=raw.get("service") or "default",
            server=server_cfg,
            sources=sources,
            collector=collector_cfg,
            state=state_cfg,
            logging=logging_cfg,
        )
