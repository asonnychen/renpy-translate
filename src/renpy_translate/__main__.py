"""命令行入口：``uv run renpy-translate-mcp`` 或 ``python -m renpy_translate``。"""

from __future__ import annotations

import sys


def main() -> int:
    """启动 stdio 传输的 MCP 服务器。"""
    from .core.cleanup import run_cleanup, start_background_cleanup
    from .core.logging import get_logger, setup_logging

    setup_logging()
    logger = get_logger("main")
    cleanup = run_cleanup()
    logger.info(
        "服务器启动",
        extra={"event": "server.start", "detail": {"cleanup": cleanup}},
    )
    start_background_cleanup()

    from .server import create_server

    server = create_server()
    try:
        server.run()  # 默认 stdio
    except KeyboardInterrupt:  # pragma: no cover - 交互式中断
        logger.info("服务器被中断退出", extra={"event": "server.stop"})
        return 130
    logger.info("服务器正常退出", extra={"event": "server.stop"})
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
