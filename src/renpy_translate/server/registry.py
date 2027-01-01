"""工具注册辅助。

所有 MCP 工具都通过 :func:`tool` 注册，统一获得：

- 每次调用一个 trace_id，贯穿该次调用产生的所有日志
- 入参、返回摘要、耗时、异常写入 ``tool_logs``
- ``ToolError`` 转换为结构化错误（含错误码与处置提示），不抛给宿主
- 未预期异常记录堆栈并返回 ``INTERNAL_ERROR``
"""

from __future__ import annotations

import functools
import inspect
import time
from collections.abc import Callable
from typing import Any, TypeVar

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from ..core import context
from ..core.errors import ToolError
from ..core.logging import get_logger, log_tool_call

logger = get_logger("server.registry")

F = TypeVar("F", bound=Callable[..., Any])


def _bound_params(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict:
    """把调用参数还原成「参数名 -> 值」，用于日志。"""
    try:
        bound = inspect.signature(fn).bind(*args, **kwargs)
        bound.apply_defaults()
        return dict(bound.arguments)
    except TypeError:
        return {"args": list(args), "kwargs": kwargs}


def _wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
    """给工具函数套上追踪、日志与错误转换。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        trace_id = context.new_trace_id()
        params = _bound_params(fn, args, kwargs)
        project = params.get("game_dir") or params.get("project_root")
        started = time.perf_counter()
        with context.bind(trace_id):
            try:
                result = fn(*args, **kwargs)
            except ToolError as exc:
                duration_ms = round((time.perf_counter() - started) * 1000, 3)
                payload = exc.to_dict()
                payload["trace_id"] = trace_id
                log_tool_call(
                    fn.__name__,
                    params=params,
                    result=payload,
                    duration_ms=duration_ms,
                    ok=False,
                    error=exc.message,
                    project=str(project) if project else None,
                    trace_id=trace_id,
                )
                return payload
            except Exception as exc:  # noqa: BLE001 - 工具层必须兜住所有异常
                duration_ms = round((time.perf_counter() - started) * 1000, 3)
                logger.exception("工具执行异常 tool=%s", fn.__name__)
                payload = {
                    "ok": False,
                    "code": "INTERNAL_ERROR",
                    "message": f"{type(exc).__name__}: {exc}",
                    "hint": "查看 read_logs 获取堆栈",
                    "trace_id": trace_id,
                }
                log_tool_call(
                    fn.__name__,
                    params=params,
                    result=payload,
                    duration_ms=duration_ms,
                    ok=False,
                    error=str(exc),
                    project=str(project) if project else None,
                    trace_id=trace_id,
                )
                return payload
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            log_tool_call(
                fn.__name__,
                params=params,
                result=result,
                duration_ms=duration_ms,
                ok=True,
                project=str(project) if project else None,
                trace_id=trace_id,
            )
            if isinstance(result, dict):
                result.setdefault("ok", True)
                result.setdefault("trace_id", trace_id)
            return result

    return wrapper


def tool(
    mcp: MCPServer,
    *,
    name: str | None = None,
    title: str | None = None,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
) -> Callable[[F], F]:
    """把函数注册为 MCP 工具。

    - ``read_only``：只读工具（不写文件、不改库）
    - ``destructive``：会覆盖或删除用户数据
    - ``idempotent``：重复调用结果一致
    """

    def decorator(fn: F) -> F:
        mcp.add_tool(
            _wrap(fn),
            name=name or fn.__name__,
            title=title,
            description=(fn.__doc__ or "").strip(),
            annotations=ToolAnnotations(
                readOnlyHint=read_only,
                destructiveHint=destructive,
                idempotentHint=idempotent,
            ),
        )
        return fn

    return decorator
