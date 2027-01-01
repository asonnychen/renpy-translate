"""MCP 工具集。

每个模块暴露 ``register(mcp)``，由 :func:`renpy_translate.server.app.create_server` 统一调用。
"""

from __future__ import annotations

from . import (
    apply,
    characters,
    export,
    extract,
    font,
    glossary,
    notranslate,
    pipeline,
    project,
    system,
    translate,
    unpack,
)

MODULES = (
    system,
    project,
    unpack,
    extract,
    notranslate,
    export,
    characters,
    glossary,
    translate,
    apply,
    font,
    pipeline,
)

__all__ = ["MODULES"]
