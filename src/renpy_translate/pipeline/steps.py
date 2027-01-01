"""流水线步骤：把各业务模块串成「抽取 / 补丁 / 回填」等可复用步骤。

工具层与一键流水线都调用这里，保证两条路径行为一致。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..core.errors import ToolError
from ..core.logging import get_logger
from ..core.paths import rel_posix
from ..store import items as items_store
from ..store.models import ItemDraft
from ..store.project import ensure_project, open_db

logger = get_logger("pipeline.steps")

REPLACE_MARKERS = ("# renpy-translate: replace-only", "# renpybox: replace-only")


def _has_replace_marker(path: Path) -> bool:
    """判断 TL 文件是否带 replace-only 标记（属于 SOURCE 来源）。"""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False
    return any(marker in text for marker in REPLACE_MARKERS)


def _extract_from_files(
    game_dir: str | Path,
    paths: list[Path],
    *,
    source_kind: str,
    root: Path,
) -> dict[str, Any]:
    """解析给定 TL 文件并写入条目。"""
    from ..renpy.extract import extract_items
    from ..renpy.parser import parse_tl_file

    db = open_db(root)
    stats: dict[str, Any] = {
        "files": 0,
        "blocks": 0,
        "items": 0,
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "errors": [],
    }
    for path in paths:
        try:
            doc = parse_tl_file(path)
        except Exception as exc:  # noqa: BLE001 - 单文件失败不阻断整体抽取
            message = f"{rel_posix(path, root)}: {type(exc).__name__}: {exc}"
            stats["errors"].append(message)
            logger.warning(
                "解析 TL 文件失败",
                extra={"event": "pipeline.extract.parse_failed", "detail": {"error": message}},
            )
            continue
        drafts = extract_items(doc, rel_path=rel_posix(path, root), source_kind=source_kind)
        upsert = items_store.upsert_items(db, drafts)
        stats["files"] += 1
        stats["blocks"] += doc.block_count
        stats["items"] += len(drafts)
        stats["inserted"] += upsert["inserted"]
        stats["updated"] += upsert["updated"]
        stats["unchanged"] += upsert["unchanged"]
    return stats


def extract_tl_items(game_dir: str | Path, lang: str = "schinese") -> dict[str, Any]:
    """翻译抽取到 TL：解析 ``game/tl/<lang>`` 的 translate / strings 块并写入条目。

    带 replace-only 标记的补充 TL 文件归入 SOURCE，不在这里重复抽取。
    返回：``{files, blocks, items, inserted, updated, unchanged, errors}``。
    """
    started = time.perf_counter()
    project = ensure_project(game_dir, lang)
    root = Path(project.game_dir)
    if not project.tl_dir.is_dir():
        raise ToolError("TL_DIR_NOT_FOUND", f"TL 目录不存在: {project.tl_dir}")

    from ..renpy.parser import iter_tl_files

    paths = [path for path in iter_tl_files(project.tl_dir) if not _has_replace_marker(path)]
    stats = _extract_from_files(game_dir, paths, source_kind="TL", root=root)
    stats["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    logger.info("TL 抽取完成", extra={"event": "pipeline.extract.tl", "detail": stats})
    return stats


def extract_source_items(game_dir: str | Path, lang: str = "schinese") -> dict[str, Any]:
    """源码翻译：抽取带 replace-only 标记的补充 TL 文件条目。"""
    started = time.perf_counter()
    project = ensure_project(game_dir, lang)
    root = Path(project.game_dir)
    if not project.tl_dir.is_dir():
        return {
            "files": 0,
            "blocks": 0,
            "items": 0,
            "inserted": 0,
            "updated": 0,
            "unchanged": 0,
            "errors": [],
            "duration_ms": 0.0,
        }

    from ..renpy.parser import iter_tl_files

    paths = [path for path in iter_tl_files(project.tl_dir) if _has_replace_marker(path)]
    stats = _extract_from_files(game_dir, paths, source_kind="SOURCE", root=root)
    stats["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    logger.info("源码条目抽取完成", extra={"event": "pipeline.extract.source", "detail": stats})
    return stats


def extract_direct_rpy_items(game_dir: str | Path, lang: str = "schinese") -> dict[str, Any]:
    """直接翻译 RPY：扫描源码里的单行 Say 语句并写入条目（不改源码）。"""
    started = time.perf_counter()
    project = ensure_project(game_dir, lang)
    root = Path(project.game_dir)

    from ..renpy.direct_rpy import plan_direct_rpy

    entries = plan_direct_rpy(root, lang=lang)
    drafts = [
        ItemDraft(
            source_kind="DIRECT_RPY",
            file=str(entry["file"]),
            line_no=int(entry["line_no"]),
            block_kind="SOURCE",
            role="DIALOGUE",
            src=str(entry["src"]),
            speaker=entry.get("speaker"),
            context={"skeleton": entry.get("skeleton")},
        )
        for entry in entries
    ]
    upsert = items_store.upsert_items(open_db(root), drafts)
    stats = {
        "items": len(drafts),
        "inserted": upsert["inserted"],
        "updated": upsert["updated"],
        "unchanged": upsert["unchanged"],
        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
    }
    logger.info("直接翻译条目抽取完成", extra={"event": "pipeline.extract.direct", "detail": stats})
    return stats


def engine_extract_step(
    game_dir: str | Path,
    lang: str = "schinese",
    *,
    sdk_path: str | None = None,
    fallback_skeleton: bool = True,
) -> dict[str, Any]:
    """RPY 抽取设置：优先官方引擎，无 SDK 时降级为自建骨架。

    返回：``{method, lang, tl_dir, generated_files, blocks, skipped, warnings, duration_ms}``。
    """
    started = time.perf_counter()
    project = ensure_project(game_dir, lang)
    root = Path(project.game_dir)

    from ..renpy.engine_extract import build_tl_skeleton, detect_renpy_sdk, run_engine_extract

    sdk = detect_renpy_sdk(sdk_path)
    if sdk is not None:
        try:
            result = run_engine_extract(root, lang, sdk_path=str(sdk))
            result.setdefault("method", "renpy")
            result["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
            logger.info(
                "官方抽取完成", extra={"event": "pipeline.extract.engine", "detail": result}
            )
            return result
        except ToolError as exc:
            if not fallback_skeleton or exc.code != "RENPY_SDK_NOT_FOUND":
                raise
    if not fallback_skeleton:
        raise ToolError("RENPY_SDK_NOT_FOUND", "未找到 Ren'Py SDK，且未允许降级为自建骨架")

    result = build_tl_skeleton(root, lang)
    result.setdefault("method", "skeleton")
    result["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    logger.info("自建骨架完成", extra={"event": "pipeline.extract.skeleton", "detail": result})
    return result


def write_supplement(
    game_dir: str | Path,
    lang: str = "schinese",
    *,
    mode: str = "precise",
    overwrite: bool = False,
) -> dict[str, Any]:
    """源码翻译：扫描未覆盖字符串 → 写补充 TL → 抽取为 SOURCE 条目。

    返回：``{scanned, written_files, blocks, skipped, extract}``。
    """
    started = time.perf_counter()
    project = ensure_project(game_dir, lang)
    root = Path(project.game_dir)

    from ..renpy.source_scan import scan_source_strings, write_supplement_tl

    entries = scan_source_strings(root, project.tl_dir, lang, mode=mode)
    pending = [entry for entry in entries if not entry.get("covered")]
    written = write_supplement_tl(root, project.tl_dir, lang, pending, overwrite=overwrite)
    written_files = written.get("written_files") or []
    extract = extract_source_items(root, lang)
    result = {
        "scanned": len(entries),
        "uncovered": len(pending),
        "written_files": len(written_files),
        "written_file_paths": [str(path) for path in written_files],
        "blocks": written.get("blocks", 0),
        "skipped": written.get("skipped", 0),
        "extract": extract,
        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
    }
    logger.info("补充抽取完成", extra={"event": "pipeline.extract.supplement", "detail": result})
    return result


def build_hook_patch(game_dir: str | Path, lang: str = "schinese") -> dict[str, Any]:
    """HOOK 翻译：按当前译文生成运行时替换补丁。

    返回：``{output_path, old_new_count, supplement_count, conflict_count, total_count}``。
    """
    started = time.perf_counter()
    project = ensure_project(game_dir, lang)
    root = Path(project.game_dir)

    from ..renpy.replace_patch import build_replace_plan, write_replace_script

    plan = build_replace_plan(root, lang, project.tl_dir)
    pairs = [tuple(pair) for pair in plan.get("pairs", [])]
    output = write_replace_script(
        Path(plan["output_path"]), pairs, lang=lang, tl_dir=project.tl_dir
    )
    result = {
        "output_path": str(output),
        "old_new_count": plan.get("old_new_count", 0),
        "supplement_count": plan.get("supplement_count", 0),
        "conflict_count": plan.get("conflict_count", 0),
        "total_count": plan.get("total_count", 0),
        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
    }
    logger.info("HOOK 补丁生成完成", extra={"event": "pipeline.hook.build", "detail": result})
    return result
