"""MCP 服务器装配。"""

from __future__ import annotations

from mcp.server import MCPServer

from .. import __version__
from .tools import MODULES

INSTRUCTIONS = """Ren'Py 游戏翻译工具集。

标准顺序：检测 → 解包 → 反编译 → 抽取 → 导出 → 翻译 → 回填 → 字体与语言入口。
翻译由宿主派生的子 agent 完成：先 plan_batches，再 read_batch / write_batch，
提交时服务端会校验保护结构、行数、禁翻表与术语，不通过会退回待译。

所有写操作都会先做快照或备份，失败自动回滚；耗时操作可用 job_status 轮询。
"""


def create_server() -> MCPServer:
    """创建并装配 MCP 服务器（不启动传输）。"""
    mcp = MCPServer(
        "renpy-translate",
        version=__version__,
        instructions=INSTRUCTIONS,
        log_level=None,  # 日志由 core.logging 自行配置，避免 SDK 接管根 logger
    )
    for module in MODULES:
        module.register(mcp)
    return mcp
