"""抽取类工具：五种翻译方式。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ...core.errors import ToolError
from ..registry import tool
from ._jobs import run_job


def register(mcp: MCPServer) -> None:
    """注册抽取工具。"""

    @tool(mcp, title="翻译抽取到 TL")
    def extract_tl(
        game_dir: str, lang: str = "schinese", background: bool = False
    ) -> dict[str, Any]:
        """解析 ``game/tl/<lang>`` 的 translate / strings 块，抽取条目写入缓存。

        参数：
        - ``background``：为 true 时后台执行并返回 ``job_id``

        带 replace-only 标记的补充 TL 归入 SOURCE，不在这里重复抽取。
        返回：``{files, blocks, items, inserted, updated, unchanged, errors, duration_ms}``。
        """
        from ...pipeline.steps import extract_tl_items

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = extract_tl_items(game_dir, lang)
            ctx.progress(1, 1, "TL 抽取完成")
            return result

        return run_job(
            "extract",
            job,
            params={"game_dir": game_dir, "lang": lang, "mode": "TL"},
            project=game_dir,
            background=background,
        )

    @tool(mcp, title="RPY 抽取设置（官方引擎）", destructive=True)
    def extract_engine(
        game_dir: str,
        lang: str = "schinese",
        sdk_path: str | None = None,
        fallback_skeleton: bool = True,
        background: bool = False,
    ) -> dict[str, Any]:
        """调用本机 Ren'Py SDK 生成 ``game/tl/<lang>`` 骨架（标识符与引擎一致）。

        参数：
        - ``sdk_path``：Ren'Py SDK 路径；留空则自动探测
        - ``fallback_skeleton``：找不到 SDK 或调用失败时是否降级为自建骨架（默认 true）
        - ``background``：为 true 时后台执行并返回 ``job_id``

        返回：``{method, lang, tl_dir, generated_files, blocks, skipped, warnings, duration_ms}``，
        ``method`` 为 ``renpy``（官方）或 ``skeleton``（自建）。
        """
        from ...pipeline.steps import engine_extract_step

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = engine_extract_step(
                game_dir, lang, sdk_path=sdk_path, fallback_skeleton=fallback_skeleton
            )
            ctx.progress(1, 1, "引擎抽取完成")
            return result

        return run_job(
            "extract",
            job,
            params={"game_dir": game_dir, "lang": lang, "mode": "ENGINE", "sdk_path": sdk_path},
            project=game_dir,
            background=background,
        )

    @tool(mcp, title="扫描源码字符串", read_only=True)
    def scan_source_strings(
        game_dir: str, lang: str = "schinese", mode: str = "precise"
    ) -> dict[str, Any]:
        """扫描源码里未被 TL 覆盖的字符串（UI、菜单、输入框、提示）。

        参数：
        - ``mode``：``precise``（默认，只抓 text / textbutton / label / input / notify / 菜单选项）
          或 ``aggressive``（额外扫描字符串字面量）

        返回：``{entries: [{file, line_no, kind, src, skeleton, covered}], count, uncovered}``。
        ``entries`` 含已被 TL ``strings`` 覆盖的条目（``covered=true``），
        ``uncovered`` 是未覆盖数量。
        """
        from ...renpy.source_scan import scan_source_strings as _scan
        from ...store.project import ensure_project

        project = ensure_project(game_dir, lang)
        entries = _scan(project.game_dir, project.tl_dir, lang, mode=mode)
        return {
            "entries": entries,
            "count": len(entries),
            "uncovered": sum(1 for entry in entries if not entry.get("covered")),
        }

    @tool(mcp, title="源码翻译（写补充 TL）")
    def write_supplement_tl(
        game_dir: str,
        lang: str = "schinese",
        mode: str = "precise",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """把未覆盖的源码字符串写成带 replace-only 标记的补充 TL，并抽取为 SOURCE 条目。

        **不改写 ``game/*.rpy``**。返回：``{scanned, uncovered, written_files, blocks, skipped,
        extract, duration_ms}``。
        """
        from ...pipeline.steps import write_supplement

        return write_supplement(game_dir, lang, mode=mode, overwrite=overwrite)

    @tool(mcp, title="直接翻译 RPY（抽取）")
    def extract_direct_rpy(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """扫描源码里的单行 Say 语句并写入 DIRECT_RPY 条目（不改源码）。

        返回：``{items, inserted, updated, unchanged, duration_ms}``。
        """
        from ...pipeline.steps import extract_direct_rpy_items

        return extract_direct_rpy_items(game_dir, lang)

    @tool(mcp, title="直接翻译 RPY（预览）", read_only=True)
    def plan_direct_rpy(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """预览「直接翻译 RPY」会改动哪些源码行（不改任何文件）。

        返回：``{entries: [{file, line_no, speaker, src, skeleton}], count}``。
        """
        from ...renpy.direct_rpy import plan_direct_rpy as _plan
        from ...store.project import ensure_project

        project = ensure_project(game_dir, lang)
        entries = _plan(project.game_dir, lang=lang)
        return {"entries": entries, "count": len(entries)}

    @tool(mcp, title="直接翻译 RPY（写回源码）", destructive=True)
    def apply_direct_rpy(
        game_dir: str, lang: str = "schinese", confirm: bool = False, background: bool = False
    ) -> dict[str, Any]:
        """把 DIRECT_RPY 条目的译文直接写回源码台词。

        参数：
        - ``confirm``：必须为 true 才会执行（直接改源码风险高）

        写前备份到 ``.renpy-translate/backups/``，写后校验，失败自动回滚。
        返回：``{written_files, written_lines, backup_dir, failed, restored, duration_ms}``。
        """
        if not confirm:
            raise ToolError(
                "INVALID_ARGUMENT",
                "直接改写源码需要 confirm=true",
                {"hint": "先用 plan_direct_rpy 预览改动范围"},
            )
        from ...pipeline.apply import apply_translations

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = apply_translations(
                game_dir, lang, source_kinds=["DIRECT_RPY"], snapshot=False, write_names=False
            )
            ctx.progress(1, 1, "源码写回完成")
            return result.get("direct_rpy") or result

        return run_job(
            "apply",
            job,
            params={"game_dir": game_dir, "lang": lang, "mode": "DIRECT_RPY"},
            project=game_dir,
            background=background,
        )

    @tool(mcp, title="HOOK 翻译（运行时替换补丁）", destructive=True)
    def build_hook_patch(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """按当前译文生成 ``replace_text_auto.rpy`` 运行时替换补丁。

        不改源码；包裹 ``config.replace_text``，按原文从长到短替换，覆盖 UI 与漏译文本。
        已有补丁会先备份。返回：``{output_path, old_new_count, supplement_count,
        conflict_count, total_count, duration_ms}``。
        """
        from ...pipeline.steps import build_hook_patch as _build

        return _build(game_dir, lang)
