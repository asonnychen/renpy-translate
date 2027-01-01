"""一键流水线：检测 → 解包 → 反编译 → 抽取 → 导出 → 翻译（外交）→ 回填 → 字体 → 语言。

翻译阶段不在服务端执行：流水线规划好批次后返回 ``awaiting_translation``，
由宿主派生子 agent 完成翻译，再调用 ``apply_translations`` 或再次运行流水线收尾。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..core import paths
from ..core.errors import ToolError
from ..core.logging import get_logger
from ..store.project import ensure_project, open_db

logger = get_logger("pipeline.onekey")

STAGES: tuple[str, ...] = (
    "detect",
    "unpack",
    "decompile",
    "extract",
    "export",
    "translate",
    "apply",
    "font",
    "language",
    "done",
)

EXTRACT_MODES: tuple[str, ...] = ("auto", "TL", "ENGINE", "SOURCE", "DIRECT_RPY", "ALL")


def _stage(name: str, ok: bool, detail: Any) -> dict[str, Any]:
    return {"stage": name, "ok": ok, "detail": detail}


def _run_detect(root: Path, lang: str) -> tuple[dict[str, Any], dict[str, Any]]:
    from ..renpy.inspect import inspect_project, recommend_mode

    inspection = inspect_project(root, lang)
    recommendation = recommend_mode(inspection)
    return inspection, recommendation


def _run_extract(
    root: Path, lang: str, mode: str, recommendation: dict[str, Any]
) -> dict[str, Any]:
    from .steps import (
        engine_extract_step,
        extract_direct_rpy_items,
        extract_tl_items,
        write_supplement,
    )

    resolved = mode
    if mode == "auto":
        resolved = str(recommendation.get("recommended") or "SOURCE")

    detail: dict[str, Any] = {"mode": mode, "resolved": resolved}
    if resolved in {"TL", "ALL"}:
        detail["tl"] = extract_tl_items(root, lang)
    if resolved in {"ENGINE", "ALL"}:
        detail["engine"] = engine_extract_step(root, lang)
        detail["tl_after_engine"] = extract_tl_items(root, lang)
    if resolved in {"SOURCE", "ALL"}:
        detail["source"] = write_supplement(root, lang, mode="precise")
    if resolved in {"DIRECT_RPY", "ALL"}:
        detail["direct_rpy"] = extract_direct_rpy_items(root, lang)
    return detail


def _run_export(root: Path, fmt: str) -> dict[str, Any]:
    from ..exporters.exporter import export_items

    dest = paths.exports_dir(root) / f"items_{time.strftime('%Y%m%d_%H%M%S')}.{fmt}"
    paths.ensure_dir(dest.parent)
    return export_items(open_db(root), dest, fmt)


def _pending_count(db: Any) -> int:
    return int(db.scalar("SELECT COUNT(*) FROM items WHERE status = 'pending'") or 0)


def run_pipeline(
    game_dir: str | Path,
    lang: str = "schinese",
    *,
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
    """执行流水线。

    参数：
    - ``stages``：要执行的阶段列表，默认全部
    - ``mode``：抽取方式，``auto`` / ``TL`` / ``ENGINE`` / ``SOURCE`` / ``DIRECT_RPY`` / ``ALL``
    - ``stop_after``：执行到该阶段后停止
    - ``auto_apply``：翻译阶段完成后是否继续回填
    - ``export_format``：导出格式，``json`` / ``xlsx`` / ``csv``
    - ``inject_font`` / ``language_entry`` / ``default_language`` / ``rebuild_hook``：收尾动作开关

    返回：``{ok, stages, awaiting_translation, batches, failed_stage, duration_ms}``。
    """
    if mode not in EXTRACT_MODES:
        raise ToolError("INVALID_ARGUMENT", f"未知抽取方式: {mode}", {"modes": list(EXTRACT_MODES)})
    wanted = [stage for stage in (stages or list(STAGES)) if stage in STAGES]
    if not wanted:
        raise ToolError("INVALID_ARGUMENT", "stages 为空或全部无效", {"stages": list(STAGES)})

    def body(ctx: Any) -> dict[str, Any]:
        started = time.perf_counter()
        project = ensure_project(game_dir, lang)
        root = Path(project.game_dir)
        db = open_db(root)
        results: list[dict[str, Any]] = []
        inspection: dict[str, Any] = {}
        recommendation: dict[str, Any] = {}
        awaiting = False
        batches: list[dict[str, Any]] = []
        failed_stage: str | None = None

        for stage in wanted:
            ctx.check_cancelled()
            try:
                if stage == "detect":
                    inspection, recommendation = _run_detect(root, lang)
                    results.append(
                        _stage(
                            stage,
                            True,
                            {"inspection": inspection, "recommendation": recommendation},
                        )
                    )
                elif stage == "unpack":
                    if inspection.get("rpa_files"):
                        from ..renpy.rpa import unpack_rpa

                        results.append(_stage(stage, True, unpack_rpa(root)))
                    else:
                        results.append(_stage(stage, True, {"skipped": "没有 RPA 归档"}))
                elif stage == "decompile":
                    if int(inspection.get("rpyc_without_rpy") or 0) > 0:
                        from ..renpy.decompile import decompile_rpyc

                        results.append(_stage(stage, True, decompile_rpyc(root)))
                    else:
                        results.append(_stage(stage, True, {"skipped": "没有待反编译的 rpyc"}))
                elif stage == "extract":
                    results.append(
                        _stage(stage, True, _run_extract(root, lang, mode, recommendation))
                    )
                elif stage == "export":
                    results.append(_stage(stage, True, _run_export(root, export_format)))
                elif stage == "translate":
                    from ..batches.planner import plan_batches

                    plan = plan_batches(db)
                    batches = plan.get("batches", [])
                    pending = _pending_count(db)
                    awaiting = pending > 0
                    results.append(
                        _stage(
                            stage,
                            True,
                            {
                                "awaiting_translation": awaiting,
                                "pending_items": pending,
                                "total_batches": plan.get("total_batches", 0),
                                "batches": batches,
                            },
                        )
                    )
                    if awaiting and auto_apply:
                        break
                elif stage == "apply":
                    from .apply import apply_translations

                    results.append(
                        _stage(
                            stage,
                            True,
                            apply_translations(root, lang, rebuild_hook=rebuild_hook),
                        )
                    )
                elif stage == "font":
                    if inject_font:
                        from ..renpy.fonts import inject_font as _inject

                        results.append(_stage(stage, True, _inject(root, lang)))
                    else:
                        results.append(_stage(stage, True, {"skipped": "inject_font=false"}))
                elif stage == "language":
                    detail: dict[str, Any] = {}
                    if language_entry:
                        from ..renpy.language import ensure_language_entry

                        detail["entry"] = ensure_language_entry(root, lang)
                    if default_language:
                        from ..renpy.language import set_default_language

                        detail["default"] = set_default_language(root, lang)
                    results.append(_stage(stage, True, detail or {"skipped": "未开启任何语言动作"}))
                elif stage == "done":
                    results.append(_stage(stage, True, {"items": _pending_count(db)}))
            except ToolError as exc:
                failed_stage = stage
                results.append(_stage(stage, False, exc.to_dict()))
                logger.error(
                    "流水线阶段失败 stage=%s code=%s",
                    stage,
                    exc.code,
                    extra={
                        "event": "pipeline.stage.failed",
                        "detail": {"stage": stage, "code": exc.code},
                    },
                )
                break
            except Exception as exc:  # noqa: BLE001 - 阶段异常必须落成结构化结果
                failed_stage = stage
                results.append(
                    _stage(
                        stage,
                        False,
                        {"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}"},
                    )
                )
                logger.exception("流水线阶段异常 stage=%s", stage)
                break
            ctx.progress(len(results), len(wanted), f"阶段 {stage} 完成")
            if stop_after and stage == stop_after:
                break

        payload = {
            "ok": failed_stage is None,
            "stages": results,
            "awaiting_translation": awaiting,
            "batches": batches,
            "failed_stage": failed_stage,
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        }
        logger.info(
            "流水线结束",
            extra={
                "event": "pipeline.finish",
                "detail": {"ok": payload["ok"], "failed_stage": failed_stage, "awaiting": awaiting},
            },
        )
        if failed_stage is not None:
            raise ToolError(
                "INTERNAL_ERROR"
                if results[-1]["detail"].get("code") == "INTERNAL_ERROR"
                else str(results[-1]["detail"].get("code") or "INTERNAL_ERROR"),
                f"流水线在阶段 {failed_stage} 失败",
                payload,
            )
        return payload

    if background:
        from ..core.jobs import get_job_manager

        job_id = get_job_manager().start(
            "pipeline",
            body,
            params={"game_dir": str(game_dir), "lang": lang, "mode": mode},
            project=str(game_dir),
        )
        return {
            "job_id": job_id,
            "kind": "pipeline",
            "status": "running",
            "hint": "用 job_status 轮询",
        }
    from ..core.jobs import get_job_manager

    return get_job_manager().run_sync(
        "pipeline",
        body,
        params={"game_dir": str(game_dir), "lang": lang, "mode": mode},
        project=str(game_dir),
    )
