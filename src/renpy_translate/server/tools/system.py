"""系统与日志类工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ... import __version__
from ...core.cleanup import run_cleanup
from ...core.config import get_config
from ...core.database import LOG_TABLES
from ...core.logging import app_db, redact_value
from ...core.paths import app_data_dir
from ..registry import tool

SERVER_NAME = "renpy-translate"


def register(mcp: MCPServer) -> None:
    """注册系统与日志工具。"""

    @tool(mcp, title="服务器信息", read_only=True)
    def server_info() -> dict[str, Any]:
        """返回服务器名称、版本、依赖与当前配置摘要。用于确认服务器已就绪。

        返回：``{name, version, python, mcp_sdk, app_data_dir, config}``。
        """
        import platform
        from importlib.metadata import PackageNotFoundError, version

        try:
            sdk_version = version("mcp")
        except PackageNotFoundError:  # pragma: no cover - 依赖缺失时兜底
            sdk_version = "unknown"
        return {
            "name": SERVER_NAME,
            "version": __version__,
            "python": platform.python_version(),
            "mcp_sdk": sdk_version,
            "app_data_dir": str(app_data_dir()),
            "config": get_config().as_dict(),
        }

    @tool(mcp, title="读取日志", read_only=True)
    def read_logs(
        table: str = "system_logs",
        limit: int = 50,
        offset: int = 0,
        trace_id: str | None = None,
        level: str | None = None,
    ) -> dict[str, Any]:
        """读取日志表。

        参数：
        - ``table``：``tool_logs`` / ``llm_logs`` / ``job_logs`` / ``system_logs``
        - ``limit``：1–500，默认 50
        - ``offset``：分页偏移
        - ``trace_id`` / ``level``：可选过滤

        返回：``{table, rows: [...], count}``；内容已脱敏与截断。
        """
        if table not in LOG_TABLES:
            return {
                "ok": False,
                "code": "INVALID_ARGUMENT",
                "message": f"未知日志表: {table}",
                "hint": f"可选: {', '.join(LOG_TABLES)}",
            }
        clauses: list[str] = []
        params: list[Any] = []
        if trace_id:
            clauses.append("trace_id = ?")
            params.append(trace_id)
        if level:
            clauses.append("level = ?")
            params.append(level.upper())
        sql = f"SELECT * FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([max(1, min(500, int(limit))), max(0, int(offset))])
        rows = app_db().query(sql, params)
        return {"table": table, "rows": redact_value(rows), "count": len(rows)}

    @tool(mcp, title="查询日志保留天数", read_only=True)
    def log_retention_get() -> dict[str, Any]:
        """返回四张日志表各自的保留天数与合法范围。

        返回：``{retention_days: {table: days}, range: {min, max, default}}``。
        """
        from ...core.config import (
            RETENTION_DEFAULT_DAYS,
            RETENTION_MAX_DAYS,
            RETENTION_MIN_DAYS,
        )

        return {
            "retention_days": get_config().retention_days(),
            "range": {
                "min": RETENTION_MIN_DAYS,
                "max": RETENTION_MAX_DAYS,
                "default": RETENTION_DEFAULT_DAYS,
            },
        }

    @tool(mcp, title="设置日志保留天数", idempotent=True)
    def log_retention_set(table: str, days: int) -> dict[str, Any]:
        """设置某张日志表的保留天数并写回配置文件。

        参数：
        - ``table``：``tool_logs`` / ``llm_logs`` / ``job_logs`` / ``system_logs``
        - ``days``：1–365，默认 30

        返回：``{table, retention_days, config_path}``。设置后下一次清理生效，
        可立即调用 ``cleanup_logs``。
        """
        if table not in LOG_TABLES:
            return {
                "ok": False,
                "code": "INVALID_ARGUMENT",
                "message": f"未知日志表: {table}",
                "hint": f"可选: {', '.join(LOG_TABLES)}",
            }
        config = get_config()
        value = config.set_retention_days(table, days)
        path = config.save()
        return {"table": table, "retention_days": value, "config_path": str(path)}

    @tool(mcp, title="立即清理日志", idempotent=True)
    def cleanup_logs() -> dict[str, Any]:
        """按当前保留天数立即清理四张日志表与过期日志文件。

        返回：``{tables: {table: {retention_days, deleted}}, files_removed, duration_ms}``。
        """
        return run_cleanup()

    @tool(mcp, title="登记模型调用")
    def record_llm_call(
        purpose: str,
        model: str,
        endpoint: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        attempt: int = 1,
        status_code: int | None = None,
        duration_ms: float | None = None,
        finish_reason: str | None = None,
        request_preview: str | None = None,
        response_preview: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        """登记一次模型调用（翻译由宿主子 agent 执行时用于留痕）。

        参数：
        - ``purpose``：``translate`` / ``review`` / ``character_cards`` / ``glossary``
        - ``model``：模型名
        - 其余为可选的调用细节；预览内容会脱敏并截断

        返回：``{recorded: true}``。
        """
        from ...core.logging import log_llm_call

        log_llm_call(
            purpose=purpose,
            model=model,
            endpoint=endpoint,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            attempt=attempt,
            status_code=status_code,
            duration_ms=duration_ms,
            finish_reason=finish_reason,
            request_preview=request_preview,
            response_preview=response_preview,
            error=error,
        )
        return {"recorded": True}
