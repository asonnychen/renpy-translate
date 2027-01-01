"""回填：把缓存里的译文写回游戏。

按 ``source_kind`` 分派：

- ``TL`` / ``SOURCE``：逐文件写回 TL（只改字符串字面量），写前快照整个 ``tl_dir``
- ``DIRECT_RPY``：改写源码台词（自带备份与回滚）
- 角色显示名：写 ``game/tl/<lang>/zz_renpy_translate_names.rpy`` 的 strings old/new
- ``HOOK``：可选重建运行时替换补丁

任何一步失败都会回滚到快照，并在返回里如实给出 ``restored``。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..core import paths
from ..core.config import get_config
from ..core.errors import ToolError
from ..core.logging import get_logger
from ..store import characters as characters_store
from ..store import snapshots as snapshots_store
from ..store.project import ensure_project, open_db

logger = get_logger("pipeline.apply")

WRITABLE_STATUSES = ("translated", "fixed")
NAME_FILE_NAME = "zz_renpy_translate_names.rpy"


def _timestamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _collect_items(db: Any, source_kinds: list[str] | None) -> list[dict[str, Any]]:
    """取出可写回的条目（已有译文且状态为已译 / 已修正）。"""
    rows = db.query(
        "SELECT * FROM items WHERE dst IS NOT NULL AND status IN (?, ?)", WRITABLE_STATUSES
    )
    if source_kinds:
        allowed = set(source_kinds)
        rows = [row for row in rows if row["source_kind"] in allowed]
    return rows


def _write_names_file(root: Path, tl_dir: Path, lang: str, db: Any) -> int:
    """把角色译名写成 ``translate <lang> strings:`` 的 old/new 条目。"""
    from ..renpy.escapes import encode_escapes

    pairs: dict[str, str] = {}
    for character in characters_store.list_characters(db):
        src_name = str(character.get("src_name") or "").strip()
        dst_name = str(character.get("dst_name") or "").strip()
        if src_name and dst_name and dst_name != src_name:
            pairs[src_name] = dst_name
    for row in db.query(
        "SELECT name_src, name_dst FROM items WHERE role = 'NAME'"
        " AND name_src IS NOT NULL AND name_dst IS NOT NULL"
    ):
        src_name = str(row["name_src"]).strip()
        dst_name = str(row["name_dst"]).strip()
        if src_name and dst_name and dst_name != src_name:
            pairs.setdefault(src_name, dst_name)

    if not pairs:
        return 0

    lines = [
        "# 由 renpy-translate 生成：角色显示名译名",
        f"translate {lang} strings:",
        "",
    ]
    for src_name in sorted(pairs):
        lines.append(f'    old "{encode_escapes(src_name)}"')
        lines.append(f'    new "{encode_escapes(pairs[src_name])}"')
        lines.append("")
    target = tl_dir / NAME_FILE_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(target)
    return len(pairs)


def apply_translations(
    game_dir: str | Path,
    lang: str = "schinese",
    *,
    source_kinds: list[str] | None = None,
    snapshot: bool = True,
    rebuild_hook: bool = False,
    write_names: bool = True,
) -> dict[str, Any]:
    """把缓存译文写回游戏。

    参数：
    - ``source_kinds``：只回填指定来源（``TL`` / ``SOURCE`` / ``DIRECT_RPY``），默认全部
    - ``snapshot``：写前是否快照 ``tl_dir``（默认 true）
    - ``rebuild_hook``：回填后是否重建运行时替换补丁
    - ``write_names``：是否写角色显示名条目

    返回：``{snapshot, written_files, written_lines, skipped_items, direct_rpy, names_written,
    hook, restored, duration_ms}``。
    """
    started = time.perf_counter()
    project = ensure_project(game_dir, lang)
    root = Path(project.game_dir)
    db = open_db(root)
    items = _collect_items(db, source_kinds)

    tl_mapping: dict[str, dict[int, str]] = {}
    direct_mapping: dict[str, dict[int, str]] = {}
    skipped = 0
    for row in items:
        if not row.get("dst"):
            skipped += 1
            continue
        if row["role"] == "NAME":
            continue
        bucket = direct_mapping if row["source_kind"] == "DIRECT_RPY" else tl_mapping
        tl_entry = bucket.setdefault(str(row["file"]), {})
        tl_entry[int(row["line_no"])] = str(row["dst"])

    result: dict[str, Any] = {
        "snapshot": None,
        "written_files": 0,
        "written_lines": 0,
        "skipped_items": skipped,
        "direct_rpy": None,
        "names_written": 0,
        "hook": None,
        "restored": True,
    }

    snapshot_path: Path | None = None
    if tl_mapping or write_names:
        if snapshot and project.tl_dir.is_dir():
            from ..renpy.snapshot import snapshot_dir

            base = paths.snapshots_dir(root)
            snapshot_path = base / f"tl_{_timestamp()}"
            suffix = 1
            while snapshot_path.exists():
                snapshot_path = base / f"tl_{_timestamp()}_{suffix}"
                suffix += 1
            snapshot_dir(project.tl_dir, snapshot_path)
            snapshots_store.record_snapshot(db, "tl", snapshot_path, note="apply_translations")
            result["snapshot"] = str(snapshot_path)
            keep = int(get_config().get("safety.keep_snapshots", 10) or 10)
            snapshots_store.prune_snapshots(db, keep=keep)

    try:
        if tl_mapping:
            from ..renpy.writeback import apply_translations as writeback_file

            for rel_path, mapping in sorted(tl_mapping.items()):
                target = root / rel_path
                if not target.is_file():
                    raise ToolError("FILE_NOT_FOUND", f"回填目标不存在: {rel_path}")
                writeback_file(target, mapping)
                result["written_files"] += 1
                result["written_lines"] += len(mapping)

        if direct_mapping:
            from ..renpy.direct_rpy import apply_direct_rpy

            result["direct_rpy"] = apply_direct_rpy(root, direct_mapping, backup=True)

        if write_names and project.tl_dir.is_dir():
            result["names_written"] = _write_names_file(root, project.tl_dir, lang, db)

        if rebuild_hook:
            from .steps import build_hook_patch

            result["hook"] = build_hook_patch(root, lang)
    except Exception:
        logger.exception("回填失败，开始回滚")
        result["restored"] = False
        if snapshot_path is not None:
            try:
                from ..renpy.snapshot import restore_snapshot

                restore_snapshot(snapshot_path, project.tl_dir)
                result["restored"] = True
            except Exception:  # noqa: BLE001 - 回滚失败必须如实上报
                logger.exception("回滚快照失败")
        result["ok"] = False
        result["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
        raise

    result["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    logger.info("回填完成", extra={"event": "pipeline.apply", "detail": result})
    return result
