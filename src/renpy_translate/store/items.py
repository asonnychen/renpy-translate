"""条目存取：位置幂等 UPSERT、状态流转、哈希复用。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Any

from ..core.database import Database, dumps, loads, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger
from .models import ItemDraft

logger = get_logger("store.items")

_WS_RE = re.compile(r"\s+")
REUSABLE_STATUSES = ("translated", "fixed")


def normalize_src(text: str) -> str:
    """归一化原文：统一换行、折叠空白、去首尾空白。用于计算哈希与复用匹配。"""
    return _WS_RE.sub(" ", str(text).replace("\r\n", "\n").replace("\r", "\n")).strip()


def compute_src_hash(src: str) -> str:
    """``sha256(normalize(src))`` 前 32 位。"""
    return hashlib.sha256(normalize_src(src).encode("utf-8")).hexdigest()[:32]


def _row_to_dict(row: dict[str, Any], *, with_context: bool = True) -> dict[str, Any]:
    data = dict(row)
    if with_context and "context" in data:
        data["context"] = loads(data.get("context"))
    return data


def upsert_items(db: Database, drafts: Sequence[ItemDraft]) -> dict[str, int]:
    """按位置身份（``source_kind + file + line_no + role``）幂等写入条目。

    - 新位置：插入，``status=pending``
    - 原文未变：只更新辅助字段（``name_src`` / ``speaker`` / ``context``），保留已有译文
    - 原文变了：重置译文与状态为 ``pending``，清空 ``skip_reason``

    返回：``{"inserted","updated","unchanged"}``。
    """
    now = now_ms()
    inserted = updated = unchanged = 0
    for draft in drafts:
        row = db.query_one(
            "SELECT id, src FROM items WHERE source_kind = ? AND file = ? AND line_no = ?"
            " AND role = ?",
            (draft.source_kind, draft.file, int(draft.line_no), draft.role),
        )
        src_hash = compute_src_hash(draft.src)
        if row is None:
            db.execute(
                "INSERT INTO items (source_kind, file, line_no, block_kind, role, speaker, src,"
                " name_src, status, src_hash, context, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
                (
                    draft.source_kind,
                    draft.file,
                    int(draft.line_no),
                    draft.block_kind,
                    draft.role,
                    draft.speaker,
                    draft.src,
                    draft.name_src,
                    src_hash,
                    dumps(draft.context),
                    now,
                    now,
                ),
            )
            inserted += 1
            continue
        if row["src"] == draft.src:
            db.execute(
                "UPDATE items SET block_kind = ?, speaker = ?, name_src = ?, context = ?,"
                " updated_at = ? WHERE id = ?",
                (
                    draft.block_kind,
                    draft.speaker,
                    draft.name_src,
                    dumps(draft.context),
                    now,
                    row["id"],
                ),
            )
            unchanged += 1
            continue
        db.execute(
            "UPDATE items SET block_kind = ?, speaker = ?, src = ?, name_src = ?, src_hash = ?,"
            " dst = NULL, name_dst = NULL, status = 'pending', skip_reason = NULL,"
            " context = ?, updated_at = ? WHERE id = ?",
            (
                draft.block_kind,
                draft.speaker,
                draft.src,
                draft.name_src,
                src_hash,
                dumps(draft.context),
                now,
                row["id"],
            ),
        )
        updated += 1
    result = {"inserted": inserted, "updated": updated, "unchanged": unchanged}
    logger.info(
        "写入条目",
        extra={
            "event": "store.items.upsert",
            "detail": {"drafts": len(drafts), **result},
        },
    )
    return result


def list_items(
    db: Database,
    *,
    status: str | None = None,
    source_kind: str | None = None,
    file: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """按条件列出条目（按 id 升序）。"""
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if source_kind:
        clauses.append("source_kind = ?")
        params.append(source_kind)
    if file:
        clauses.append("file = ?")
        params.append(file)
    sql = "SELECT * FROM items"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id LIMIT ? OFFSET ?"
    params.extend([max(1, min(1000, int(limit))), max(0, int(offset))])
    return [_row_to_dict(row) for row in db.query(sql, params)]


def get_items(db: Database, item_ids: Sequence[int]) -> list[dict[str, Any]]:
    """按 id 批量取条目（保持传入顺序）。"""
    ids = [int(item_id) for item_id in item_ids]
    if not ids:
        return []
    placeholders = ", ".join("?" for _ in ids)
    rows = {
        int(row["id"]): _row_to_dict(row)
        for row in db.query(f"SELECT * FROM items WHERE id IN ({placeholders})", ids)
    }
    return [rows[item_id] for item_id in ids if item_id in rows]


def get_item(db: Database, item_id: int) -> dict[str, Any]:
    """取单个条目；不存在抛 ``INVALID_ARGUMENT``。"""
    row = db.query_one("SELECT * FROM items WHERE id = ?", (int(item_id),))
    if row is None:
        raise ToolError("INVALID_ARGUMENT", f"条目不存在: {item_id}")
    return _row_to_dict(row)


def items_stats(db: Database) -> dict[str, Any]:
    """条目统计：总数与按状态 / 来源 / 槽位的分布。"""
    total = int(db.scalar("SELECT COUNT(*) FROM items") or 0)

    def group(column: str) -> dict[str, int]:
        rows = db.query(f"SELECT {column} AS key, COUNT(*) AS n FROM items GROUP BY {column}")
        return {str(row["key"]): int(row["n"]) for row in rows}

    return {
        "total": total,
        "by_status": group("status"),
        "by_source_kind": group("source_kind"),
        "by_role": group("role"),
    }


def set_translation(
    db: Database,
    item_id: int,
    dst: str,
    *,
    name_dst: str | None = None,
    status: str = "translated",
) -> dict[str, Any]:
    """写入译文并更新状态，返回更新后的条目。"""
    db.execute(
        "UPDATE items SET dst = ?, name_dst = COALESCE(?, name_dst), status = ?,"
        " skip_reason = NULL, updated_at = ? WHERE id = ?",
        (dst, name_dst, status, now_ms(), int(item_id)),
    )
    return get_item(db, item_id)


def mark_skipped(db: Database, item_id: int, reason: str) -> dict[str, Any]:
    """标记为不翻译：译文直接写回原文并记录原因。"""
    item = get_item(db, item_id)
    db.execute(
        "UPDATE items SET dst = src, name_dst = name_src, status = 'skipped', skip_reason = ?,"
        " updated_at = ? WHERE id = ?",
        (reason, now_ms(), int(item_id)),
    )
    logger.info(
        "标记不翻译",
        extra={
            "event": "store.items.skip",
            "detail": {"item_id": int(item_id), "reason": reason, "src": item["src"]},
        },
    )
    return get_item(db, item_id)


def reset_status(db: Database, item_ids: Sequence[int], status: str = "pending") -> int:
    """批量重置状态（退回待译时用）。"""
    ids = [int(item_id) for item_id in item_ids]
    if not ids:
        return 0
    placeholders = ", ".join("?" for _ in ids)
    cursor = db.execute(
        f"UPDATE items SET status = ?, updated_at = ? WHERE id IN ({placeholders})",
        [status, now_ms(), *ids],
    )
    return int(cursor.rowcount or 0)


def reuse_by_hash(db: Database) -> int:
    """按 ``src_hash`` 复用已翻译条目的译文，返回复用条数。"""
    rows = db.query(
        "SELECT id, src_hash FROM items WHERE status = 'pending'"
        " AND src_hash IN (SELECT src_hash FROM items WHERE status IN (?, ?))",
        REUSABLE_STATUSES,
    )
    reused = 0
    for row in rows:
        donor = db.query_one(
            "SELECT dst, name_dst FROM items WHERE src_hash = ? AND status IN (?, ?)"
            " AND dst IS NOT NULL ORDER BY updated_at DESC LIMIT 1",
            (row["src_hash"], *REUSABLE_STATUSES),
        )
        if donor is None or not donor["dst"]:
            continue
        db.execute(
            "UPDATE items SET dst = ?, name_dst = ?, status = 'translated', updated_at = ?"
            " WHERE id = ?",
            (donor["dst"], donor["name_dst"], now_ms(), row["id"]),
        )
        reused += 1
    if reused:
        logger.info("哈希复用", extra={"event": "store.items.reuse", "detail": {"reused": reused}})
    return reused


def delete_items(db: Database, *, source_kind: str | None = None, file: str | None = None) -> int:
    """按来源或文件删除条目（重新抽取前清理）。"""
    clauses: list[str] = []
    params: list[Any] = []
    if source_kind:
        clauses.append("source_kind = ?")
        params.append(source_kind)
    if file:
        clauses.append("file = ?")
        params.append(file)
    sql = "DELETE FROM items"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    cursor = db.execute(sql, params)
    return int(cursor.rowcount or 0)
