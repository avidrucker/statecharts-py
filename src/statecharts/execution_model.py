"""Default execution model: expressions are plain Python callables.

A guard/action expression is either a callable ``(env, data) -> value`` or a
literal value.  This keeps charts as data structures of *callables* (inspectable,
not eval'd strings).
"""
from __future__ import annotations

from typing import Any


class CallableExecutionModel:
    """Calls callables and returns anything else as it is.

    A callable is code of the host application. It is trusted like the rest of that application and
    runs as ordinary Python, without any sandbox.
    """

    def run(self, env: Any, data: dict, expr: Any) -> Any:
        if callable(expr):
            return expr(env, data)
        return expr
