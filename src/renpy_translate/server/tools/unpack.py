"""解包与反编译工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool
from ._jobs import run_job


def register(mcp: MCPServer) -> None:
    """注册解包与反编译工具。"""

    @tool(mcp, title="列出 RPA 归档", read_only=True)
    def list_rpa_files(game_dir: str) -> dict[str, Any]:
        """列出 ``game/`` 下的 ``.rpa`` 归档。

        返回：``{rpa_files: [路径], count}``。没有归档时 ``count`` 为 0（不是错误）。
        """
        from ...renpy.rpa import list_rpa_files as _list

        files = _list(game_dir)
        return {"rpa_files": [str(path) for path in files], "count": len(files)}

    @tool(mcp, title="解包 RPA", destructive=True)
    def unpack_rpa(game_dir: str, background: bool = False) -> dict[str, Any]:
        """把 ``game/`` 下的 RPA 归档解包到 ``game/`` 目录。

        参数：
        - ``background``：为 true 时后台执行并返回 ``job_id``

        说明：允许覆盖同名文件，**原 RPA 文件始终保留**；只解包不打包。
        返回：``{archives, files, skipped, duration_ms}`` 或 ``{job_id, status}``。
        """
        from ...renpy.rpa import unpack_rpa as _unpack

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = _unpack(game_dir)
            ctx.progress(1, 1, "解包完成")
            return result

        return run_job(
            "unpack",
            job,
            params={"game_dir": game_dir},
            project=game_dir,
            background=background,
        )

    @tool(mcp, title="反编译 RPYC", destructive=True)
    def decompile_rpyc(
        game_dir: str, overwrite: bool = False, use_unren: bool = True, background: bool = False
    ) -> dict[str, Any]:
        """把 ``game/`` 下的 ``.rpyc`` 反编译成 ``.rpy``。

        参数：
        - ``overwrite``：为 false 时保留已存在的同名 ``.rpy``（默认）
        - ``use_unren``：unrpyc 失败时是否用游戏自带 UnRen 脚本兜底
        - ``background``：为 true 时后台执行并返回 ``job_id``

        返回：``{decompiled_count, failed, method, duration_ms}`` 或 ``{job_id, status}``。
        """
        from ...renpy.decompile import decompile_rpyc as _decompile

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = _decompile(game_dir, overwrite=overwrite, use_unren=use_unren)
            ctx.progress(1, 1, "反编译完成")
            return result

        return run_job(
            "decompile",
            job,
            params={"game_dir": game_dir, "overwrite": overwrite, "use_unren": use_unren},
            project=game_dir,
            background=background,
        )
