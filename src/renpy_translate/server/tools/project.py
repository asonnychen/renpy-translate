"""项目与检测类工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool


def register(mcp: MCPServer) -> None:
    """注册项目与检测工具。"""

    @tool(mcp, title="绑定项目", idempotent=True)
    def project_bind(
        game_dir: str,
        lang: str = "schinese",
        src_lang: str = "auto",
        mode: str = "",
    ) -> dict[str, Any]:
        """绑定游戏目录并建立项目缓存库。

        参数：
        - ``game_dir``：游戏根目录绝对路径（必须含 ``game/`` 子目录）
        - ``lang``：目标语言代码，默认 ``schinese``
        - ``src_lang``：源语言，默认 ``auto``
        - ``mode``：当前采用的翻译方式，逗号分隔
          （``TL`` / ``ENGINE`` / ``DIRECT_RPY`` / ``HOOK`` / ``SOURCE``）

        返回：``{game_dir, tl_dir, lang, src_lang, mode, db_path, created}``。
        重复绑定只更新语言与方式，不影响已有条目。
        """
        from ...store.project import bind_project

        return bind_project(game_dir, lang, src_lang=src_lang, mode=mode)

    @tool(mcp, title="关闭项目连接")
    def project_close(game_dir: str) -> dict[str, Any]:
        """关闭该项目的数据库连接，释放文件句柄。

        项目数据保留在磁盘上，下次调用任何工具会重新打开。长时间不用某个游戏目录时调用，
        避免服务器长期持有 SQLite 文件（Windows 下会导致目录无法删除）。
        """
        from ...store.project import close_db

        close_db(game_dir)
        return {"game_dir": game_dir, "closed": True}

    @tool(mcp, title="项目信息", read_only=True)
    def project_info(game_dir: str) -> dict[str, Any]:
        """返回项目绑定信息与条目统计。

        返回：``{game_dir, tl_dir, tl_dir_exists, lang, src_lang, mode, items}``，
        其中 ``items`` 含总数与按状态 / 来源 / 槽位的分布。
        """
        from ...store.project import project_info as _project_info

        return _project_info(game_dir)

    @tool(mcp, title="检测项目现状", read_only=True)
    def inspect_project(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """检测游戏目录现状，作为选择翻译方式的依据。

        返回：``{rpa_files, rpyc_files, rpy_files, rpyc_without_rpy, tl_dir_exists, tl_files,
        tl_blocks, source_say_lines, source_ui_strings, uncovered_strings, renpy_sdk,
        unren_scripts, engine_version}``。
        """
        from ...renpy.inspect import inspect_project as _inspect

        return _inspect(game_dir, lang)

    @tool(mcp, title="推荐翻译方式", read_only=True)
    def recommend_translation_mode(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """根据项目现状推荐翻译方式并给出理由。

        返回：``{recommended, reasons, alternatives, need_unpack, need_decompile, inspection}``。
        ``recommended`` 取值 ``TL`` / ``ENGINE`` / ``DIRECT_RPY`` / ``HOOK`` / ``SOURCE``，
        可叠加时在 ``alternatives`` 里给出组合建议。推荐只是建议，执行前需用户确认。
        """
        from ...renpy.inspect import inspect_project as _inspect
        from ...renpy.inspect import recommend_mode

        inspection = _inspect(game_dir, lang)
        result = recommend_mode(inspection)
        result["inspection"] = inspection
        return result
