"""服务端鉴权。"""
from __future__ import annotations


class TokenAuth:
    def __init__(self, tokens: list[str]) -> None:
        # 允许配置 * 表示放通（仅调试用）
        self._allow_all = "*" in tokens
        self._tokens = set(t for t in tokens if t and t != "*")

    def check(self, token: str | None) -> bool:
        if self._allow_all:
            return True
        if not token:
            return False
        return token in self._tokens
