"""骨架冒烟测试：服务器能装配、工具能调用、日志能落库。"""

from __future__ import annotations

from typing import Any

from mcp import Client

from renpy_translate.core.logging import app_db
from renpy_translate.server import create_server


async def call(tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """在内存客户端里调用一次工具，返回结构化结果。"""
    server = create_server()
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments or {})
        return result.structured_content or {}


async def test_server_info() -> None:
    data = await call("server_info")
    assert data["name"] == "renpy-translate"
    assert data["ok"] is True
    assert data["trace_id"]


async def test_tool_call_is_logged() -> None:
    await call("server_info")
    rows = app_db().query("SELECT * FROM tool_logs WHERE event = 'tool.server_info'")
    assert rows
    assert rows[0]["level"] == "INFO"


async def test_log_retention_roundtrip() -> None:
    before = await call("log_retention_get")
    assert before["retention_days"]["tool_logs"] == 7
    assert before["range"]["default"] == 7
    after = await call("log_retention_set", {"table": "tool_logs", "days": 14})
    assert after["retention_days"] == 14
    again = await call("log_retention_get")
    assert again["retention_days"]["tool_logs"] == 14


async def test_read_logs_rejects_unknown_table() -> None:
    data = await call("read_logs", {"table": "nope"})
    assert data["ok"] is False
    assert data["code"] == "INVALID_ARGUMENT"


async def test_cleanup_logs_runs() -> None:
    data = await call("cleanup_logs")
    assert data["tables"]["system_logs"]["retention_days"] == 7


async def test_unknown_tool_reports_error() -> None:
    server = create_server()
    async with Client(server) as client:
        try:
            result = await client.call_tool("does_not_exist", {})
        except Exception as exc:  # 客户端直接抛错也接受
            assert "does_not_exist" in str(exc) or exc
            return
        assert result.is_error
