"""导出与导回工具。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from ...core import paths
from ..registry import tool


def register(mcp: MCPServer) -> None:
    """注册导出与导回工具。"""

    @tool(mcp, title="导出待翻译内容")
    def export_items(
        game_dir: str,
        fmt: str = "json",
        status: str | None = None,
        source_kind: str | None = None,
        include_skipped: bool = True,
        dest: str | None = None,
    ) -> dict[str, Any]:
        """把条目导出成 json / xlsx / csv。

        参数：
        - ``fmt``：``json`` / ``xlsx`` / ``csv``
        - ``status`` / ``source_kind``：可选过滤
        - ``include_skipped``：是否包含判定为不翻译的条目（默认包含，带 ``skip_reason``）
        - ``dest``：导出路径；留空则写到 ``<游戏根>/.renpy-translate/exports/``

        返回：``{path, format, item_count, columns}``。
        """
        from ...exporters.exporter import export_items as _export
        from ...store.project import open_db

        root = Path(game_dir)
        target = (
            Path(dest)
            if dest
            else paths.exports_dir(root) / (f"items_{time.strftime('%Y%m%d_%H%M%S')}.{fmt}")
        )
        paths.ensure_dir(target.parent)
        return _export(
            open_db(game_dir),
            target,
            fmt,
            status=status,
            source_kind=source_kind,
            include_skipped=include_skipped,
        )

    @tool(mcp, title="导回译文")
    def import_translations(
        game_dir: str, src: str, fmt: str | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        """从 json / xlsx / csv 导回译文。

        参数：
        - ``src``：导入文件路径
        - ``fmt``：留空按扩展名推断
        - ``dry_run``：为 true 时只校验不落库

        匹配优先按 ``item_id``，缺失时按 ``file + line_no + role``。
        校验不通过的条目进 ``rejected`` 并带原因，不影响其余条目。
        返回：``{matched, updated, rejected, dry_run}``。
        """
        from ...exporters.exporter import import_translations as _import
        from ...store.project import open_db

        return _import(open_db(game_dir), src, fmt, dry_run=dry_run)
