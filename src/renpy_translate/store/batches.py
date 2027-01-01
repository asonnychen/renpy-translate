"""翻译批次存取。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..core.database import Database, dumps, loads, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("store.batches")


def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["item_ids"] = loads(data.get("item_ids")) or []
    data["result"] = loads(data.get("result")) or {}
    return data


def create_batch(
    db: Database,
    batch_key: str,
    item_ids: Sequence[int],
    *,
    agent: str | None = None,
    model: str | None = None,
    thinking: str | None = None,
) -> dict[str, Any]:
    """创建批次；``batch_key`` 重复时抛 ``INVALID_ARGUMENT``。"""
    existing = db.query_one("SELECT id FROM batches WHERE batch_key = ?", (batch_key,))
    if existing is not None:
        raise ToolError("INVALID_ARGUMENT", f"批次已存在: {batch_key}")
    now = now_ms()
    db.execute(
        "INSERT INTO batches (batch_key, item_ids, status, agent, model, thinking, result,"
        " created_at, updated_at) VALUES (?, ?, 'planned', ?, ?, ?, NULL, ?, ?)",
        (
            batch_key,
            dumps([int(item_id) for item_id in item_ids]),
            agent,
            model,
            thinking,
            now,
            now,
        ),
    )
    logger.info(
        "创建批次",
        extra={
            "event": "store.batches.create",
            "detail": {"batch_key": batch_key, "items": len(item_ids)},
        },
    )
    return get_batch(db, batch_key)


def get_batch(db: Database, batch_key: str) -> dict[str, Any]:
    """取批次；不存在抛 ``BATCH_NOT_FOUND``。"""
    row = db.query_one("SELECT * FROM batches WHERE batch_key = ?", (batch_key,))
    if row is None:
        raise ToolError("BATCH_NOT_FOUND", f"批次不存在: {batch_key}")
    return _row_to_dict(row)


def list_batches(
    db: Database, *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """列出批次（按 id 倒序）。"""
    sql = "SELECT * FROM batches"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(500, int(limit))))
    return [_row_to_dict(row) for row in db.query(sql, params)]


def update_batch(
    db: Database,
    batch_key: str,
    *,
    status: str | None = None,
    result: dict | None = None,
    agent: str | None = None,
    model: str | None = None,
    thinking: str | None = None,
) -> dict[str, Any]:
    """更新批次状态、结果或执行者信息（只改传入的字段）。"""
    current = get_batch(db, batch_key)
    db.execute(
        "UPDATE batches SET status = ?, result = ?, agent = ?, model = ?, thinking = ?,"
        " updated_at = ? WHERE batch_key = ?",
        (
            current["status"] if status is None else status,
            dumps(result if result is not None else current["result"]),
            current["agent"] if agent is None else agent,
            current["model"] if model is None else model,
            current["thinking"] if thinking is None else thinking,
            now_ms(),
            batch_key,
        ),
    )
    return get_batch(db, batch_key)
