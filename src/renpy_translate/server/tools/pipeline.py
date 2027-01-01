"""流水线与任务工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool


def register(mcp: MCPServer) -> None:
    """注册流水线与任务工具。"""

    @tool(mcp, title="一键流水线", destructive=True)
    def run_pipeline(
        game_dir: str,
        lang: str = "schinese",
        stages: list[str] | None = None,
        mode: str = "auto",
        stop_after: str | None = None,
        auto_apply: bool = True,
        export_format: str = "json",
        inject_font: bool = False,
        language_entry: bool = True,
        default_language: bool = False,
        rebuild_hook: bool = False,
        background: bool = False,
    ) -> dict[str, Any]:
        """串起检测 → 解包 → 反编译 → 抽取 → 导出 → 翻译（外交）→ 回填 → 字体 → 语言。

        参数：
        - ``stages``：要执行的阶段；默认全部（``detect`` ``unpack`` ``decompile`` ``extract``
          ``export`` ``translate`` ``apply`` ``font`` ``language`` ``done``）
        - ``mode``：抽取方式 ``auto`` / ``TL`` / ``ENGINE`` / ``SOURCE`` / ``DIRECT_RPY`` / ``ALL``
        - ``stop_after``：执行到该阶段后停止
        - ``auto_apply``：翻译阶段完成后是否继续回填
        - ``export_format``：``json`` / ``xlsx`` / ``csv``
        - ``inject_font`` / ``language_entry`` / ``default_language`` / ``rebuild_hook``：收尾开关
        - ``background``：为 true 时后台执行并返回 ``job_id``

        **翻译不在服务端执行**：流水线规划好批次后返回 ``awaiting_translation=true``，
        由宿主派生子 agent 调 ``read_batch`` / ``write_batch`` 完成翻译，
        再调 ``apply_translations`` 或再次运行本工具收尾。
        返回：``{ok, stages, awaiting_translation, batches, failed_stage, duration_ms}``。
        """
        from ...pipeline.onekey import run_pipeline as _run

        return _run(
            game_dir,
            lang,
            stages=stages,
            mode=mode,
            stop_after=stop_after,
            auto_apply=auto_apply,
            export_format=export_format,
            inject_font=inject_font,
            language_entry=language_entry,
            default_language=default_language,
            rebuild_hook=rebuild_hook,
            background=background,
        )

    @tool(mcp, title="任务状态", read_only=True)
    def job_status(job_id: str) -> dict[str, Any]:
        """查询后台任务状态与结果。

        返回：``{id, kind, status, total, done, failed, params, result, error, started_at,
        finished_at}``。``status`` ∈ ``running`` / ``succeeded`` / ``failed`` / ``canceled``。
        """
        from ...core.jobs import get_job_manager

        return get_job_manager().status(job_id)

    @tool(mcp, title="任务列表", read_only=True)
    def job_list(
        limit: int = 20, kind: str | None = None, status: str | None = None
    ) -> dict[str, Any]:
        """列出任务（按开始时间倒序）。返回：``{jobs, count}``。"""
        from ...core.jobs import get_job_manager

        jobs = get_job_manager().list_jobs(limit=limit, kind=kind, status=status)
        return {"jobs": jobs, "count": len(jobs)}

    @tool(mcp, title="取消任务")
    def job_cancel(job_id: str) -> dict[str, Any]:
        """请求取消运行中的任务；任务在下一个检查点退出，已落库数据保留。

        返回：``{job_id, requested}``。任务不在运行返回 ``requested=false``。
        """
        from ...core.jobs import get_job_manager

        return {"job_id": job_id, "requested": get_job_manager().cancel(job_id)}
