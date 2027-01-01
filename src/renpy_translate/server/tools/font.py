"""字体与语言工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool
from ._jobs import run_job


def register(mcp: MCPServer) -> None:
    """注册字体与语言工具。"""

    @tool(mcp, title="扫描字体引用", read_only=True)
    def font_scan(game_dir: str) -> dict[str, Any]:
        """扫描脚本里的字体引用与 ``game/`` 下的字体文件。

        返回：``{script_refs, font_files, compiled_only}``。
        """
        from ...renpy.fonts import scan_fonts

        return scan_fonts(game_dir)

    @tool(mcp, title="字体注入", destructive=True)
    def inject_font(
        game_dir: str,
        lang: str = "schinese",
        font_path: str | None = None,
        pack: str = "builtin",
        gui_hook: bool = False,
        background: bool = False,
    ) -> dict[str, Any]:
        """给游戏注入中文字体。

        参数：
        - ``font_path``：指定字体文件（``.ttf`` / ``.otf`` / ``.ttc`` / ``.otc``）；留空用内置字体包
        - ``pack``：``builtin``（内置字体包 + base_box 模板）
        - ``gui_hook``：是否生成 GUI Hook（``game/tl/<lang>/gui.rpy``）
        - ``background``：为 true 时后台执行并返回 ``job_id``

        写前备份到 ``game/fonts_backup/``；冲突时拒绝并零写入；失败自动回滚。
        返回：``{written, partial, gui_hook, backup_dir, files, font_files, duration_ms}``。
        """
        from ...renpy.fonts import inject_font as _inject

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = _inject(game_dir, lang, font_path=font_path, pack=pack, gui_hook=gui_hook)
            ctx.progress(1, 1, "字体注入完成")
            return result

        return run_job(
            "font",
            job,
            params={"game_dir": game_dir, "lang": lang, "pack": pack, "gui_hook": gui_hook},
            project=game_dir,
            background=background,
        )

    @tool(mcp, title="一键替换字体", destructive=True)
    def font_replace(
        game_dir: str, old_ref: str, new_font_path: str, background: bool = False
    ) -> dict[str, Any]:
        """把脚本里命中的原字体引用整体替换为新字体。

        参数：
        - ``old_ref``：原字体引用（如 ``fonts/old.ttf`` 或字体常量名）
        - ``new_font_path``：新字体文件路径

        备份到 ``game/fonts_backup/backup_<ts>/`` 并只保留最近 3 份；失败自动恢复，
        恢复不全时如实返回 ``restored=false`` 与 ``font_residue``。
        返回：``{written, partial, failed_files, backup_dir, restored, font_residue}``。
        """
        from ...renpy.fonts import replace_font as _replace

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = _replace(game_dir, old_ref, new_font_path)
            ctx.progress(1, 1, "字体替换完成")
            return result

        return run_job(
            "font",
            job,
            params={"game_dir": game_dir, "old_ref": old_ref, "new_font_path": new_font_path},
            project=game_dir,
            background=background,
        )

    @tool(mcp, title="添加语言入口", destructive=True)
    def ensure_language_entry(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """在偏好设置里叠加语言选择入口（不替换原偏好屏幕）。

        写入 ``game/hook_add_change_language_entrance.rpy``；已有本工具生成的内容会先备份再更新，
        用户自定义同名文件不覆盖。返回：``{path, written, languages, backup}``。
        """
        from ...renpy.language import ensure_language_entry as _ensure

        return _ensure(game_dir, lang)

    @tool(mcp, title="设置默认语言", destructive=True)
    def set_default_language(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """设置启动时的默认语言（每次启动生效，对已有存档也有效）。

        写入 ``game/set_default_language_at_startup.rpy``；若 ``game/options.rpy`` 已有
        ``define config.default_language`` 则同步其值（先备份并回传旧值）。
        返回：``{path, written, old_value, backup}``。
        """
        from ...renpy.language import set_default_language as _set

        return _set(game_dir, lang)
