"""真实 stdio 传输冒烟测试：确认服务器能被子进程拉起并正常握手。

这是最接近 MCP 宿主行为的验证：stdout 必须只承载协议消息，日志只能走 stderr。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

REPO_ROOT = Path(__file__).resolve().parents[1]


async def test_stdio_handshake_and_tools(isolated_home: Path) -> None:
    env = dict(os.environ)
    env["RENPY_TRANSLATE_HOME"] = str(isolated_home)
    env["RENPY_TRANSLATE_LOG_LEVEL"] = "WARNING"
    env["RENPY_TRANSLATE_LOG_FILE"] = "0"
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "renpy_translate"],
        env=env,
        cwd=str(REPO_ROOT),
    )
    async with Client(params) as client:
        listed = await client.list_tools()
        names = {tool.name for tool in listed.tools}
        assert "server_info" in names
        assert "apply_translations" in names
        assert len(names) >= 50

        result = await client.call_tool("server_info", {})
        payload = result.structured_content or {}
        assert payload["name"] == "renpy-translate"
        assert payload["ok"] is True
