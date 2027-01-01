"""链路追踪号（trace_id）的上下文传递。

每次 MCP 工具调用分配一个 trace_id，贯穿该次调用产生的所有日志、任务与子步骤。
"""

from __future__ import annotations

import contextlib
import contextvars
import uuid
from collections.abc import Iterator

_trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "renpy_translate_trace_id", default=None
)


def new_trace_id() -> str:
    """生成新的 trace_id（12 位十六进制）。"""
    return uuid.uuid4().hex[:12]


def get_trace_id() -> str | None:
    """读取当前上下文中的 trace_id。"""
    return _trace_id.get()


def set_trace_id(value: str | None) -> contextvars.Token[str | None]:
    """设置当前上下文的 trace_id，返回可用于复位的 token。"""
    return _trace_id.set(value)


@contextlib.contextmanager
def bind(trace_id: str | None = None) -> Iterator[str]:
    """在代码块内绑定 trace_id；未传则沿用当前值或新生成。"""
    value = trace_id or get_trace_id() or new_trace_id()
    token = _trace_id.set(value)
    try:
        yield value
    finally:
        _trace_id.reset(token)
