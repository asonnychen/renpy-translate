"""批次规划：按文件与条目顺序累积切块并落库。"""

from __future__ import annotations

import itertools
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from ..core.database import Database
from ..core.logging import get_logger
from ..store import batches as batches_store

logger = get_logger("batches.planner")


def _row_items(
    db: Database,
    *,
    source_kind: str | None,
    file: str | None,
    status: str | None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if source_kind:
        clauses.append("source_kind = ?")
        params.append(source_kind)
    if file:
        clauses.append("file = ?")
        params.append(file)
    if status:
        clauses.append("status = ?")
        params.append(status)
    sql = "SELECT * FROM items"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY file, line_no, role, id"
    return db.query(sql, params)


def _unique_key(db: Database, stamp: str, seq: int) -> tuple[str, int]:
    """生成唯一 ``b_<YYYYmmddHHMMSS>_<序号>``，冲突时递增序号。"""
    while True:
        key = f"b_{stamp}_{seq:03d}"
        existing = db.query_one("SELECT id FROM batches WHERE batch_key = ?", (key,))
        if existing is None:
            return key, seq
        seq += 1


def plan_batches(
    db: Database,
    *,
    source_kind: str | None = None,
    file: str | None = None,
    status: str = "pending",
    batch_items: int = 40,
    batch_chars: int = 6000,
) -> dict[str, Any]:
    """把满足条件的条目按文件和顺序切成批次并写入 ``batches`` 表。

    每批最多 ``batch_items`` 条或 ``batch_chars`` 字符（单个超长条目自成一批）；
    批次不跨文件。返回 ``{"batches":[...],"total_items","total_batches"}``。
    """
    started = time.perf_counter()
    limit_items = max(1, int(batch_items))
    limit_chars = max(1, int(batch_chars))
    rows = _row_items(db, source_kind=source_kind, file=file, status=status)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    seq = 1
    batches: list[dict[str, Any]] = []

    def flush(file_name: str, members: Sequence[dict[str, Any]], chars: int) -> None:
        nonlocal seq
        if not members:
            return
        batch_key, seq = _unique_key(db, stamp, seq)
        seq += 1
        item_ids = [int(member["id"]) for member in members]
        batches_store.create_batch(db, batch_key, item_ids)
        batches.append(
            {
                "batch_key": batch_key,
                "item_ids": item_ids,
                "item_count": len(item_ids),
                "chars": chars,
                "file": file_name,
            }
        )

    for file_name, group in itertools.groupby(rows, key=lambda row: row["file"]):
        current: list[dict[str, Any]] = []
        current_chars = 0
        for item in group:
            item_chars = len(str(item.get("src") or ""))
            if current and (
                len(current) >= limit_items or current_chars + item_chars > limit_chars
            ):
                flush(str(file_name), current, current_chars)
                current = []
                current_chars = 0
            current.append(item)
            current_chars += item_chars
        flush(str(file_name), current, current_chars)

    total_items = sum(batch["item_count"] for batch in batches)
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "批次规划完成",
        extra={
            "event": "batches.plan",
            "detail": {
                "items": total_items,
                "batches": len(batches),
                "batch_items": limit_items,
                "batch_chars": limit_chars,
                "source_kind": source_kind,
                "file": file,
                "status": status,
            },
            "duration_ms": duration_ms,
        },
    )
    return {
        "batches": batches,
        "total_items": total_items,
        "total_batches": len(batches),
    }
