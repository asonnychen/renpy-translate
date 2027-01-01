"""术语规则存取。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..core.database import Database, dumps, loads, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("store.glossary")


def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["evidence"] = loads(data.get("evidence")) or {}
    data["case_sensitive"] = bool(data.get("case_sensitive"))
    return data


def upsert_rules(db: Database, candidates: Sequence[dict]) -> dict[str, int]:
    """按 ``src`` 幂等写入术语候选。

    候选字段：``src``（必填）、``dst``、``info``、``category``、``case_sensitive``、``evidence``。
    已存在的 ``src`` 只补空字段，不覆盖已有译名与状态。
    返回：``{"inserted","updated"}``。
    """
    now = now_ms()
    inserted = updated = 0
    for candidate in candidates:
        src = str(candidate.get("src") or "").strip()
        if not src:
            continue
        row = db.query_one("SELECT * FROM glossary_rules WHERE src = ?", (src,))
        if row is None:
            db.execute(
                "INSERT INTO glossary_rules (src, dst, info, category, case_sensitive, status,"
                " evidence, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'candidate', ?, ?, ?)",
                (
                    src,
                    candidate.get("dst"),
                    candidate.get("info"),
                    candidate.get("category"),
                    1 if candidate.get("case_sensitive") else 0,
                    dumps(candidate.get("evidence")),
                    now,
                    now,
                ),
            )
            inserted += 1
            continue
        db.execute(
            "UPDATE glossary_rules SET dst = COALESCE(dst, ?), info = COALESCE(info, ?),"
            " category = COALESCE(category, ?), evidence = COALESCE(evidence, ?), updated_at = ?"
            " WHERE id = ?",
            (
                candidate.get("dst"),
                candidate.get("info"),
                candidate.get("category"),
                dumps(candidate.get("evidence")),
                now,
                row["id"],
            ),
        )
        updated += 1
    logger.info(
        "写入术语候选",
        extra={
            "event": "store.glossary.upsert",
            "detail": {"candidates": len(candidates), "inserted": inserted, "updated": updated},
        },
    )
    return {"inserted": inserted, "updated": updated}


def list_rules(db: Database, *, status: str | None = None) -> list[dict[str, Any]]:
    """列出术语规则。"""
    sql = "SELECT * FROM glossary_rules"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY src"
    return [_row_to_dict(row) for row in db.query(sql, params)]


def set_rule_status(
    db: Database, rule_id: int, status: str, *, dst: str | None = None
) -> dict[str, Any]:
    """设置术语状态（可选同时定译名）。"""
    row = db.query_one("SELECT * FROM glossary_rules WHERE id = ?", (int(rule_id),))
    if row is None:
        raise ToolError("INVALID_ARGUMENT", f"术语不存在: {rule_id}")
    db.execute(
        "UPDATE glossary_rules SET status = ?, dst = COALESCE(?, dst), updated_at = ? WHERE id = ?",
        (status, dst, now_ms(), int(rule_id)),
    )
    updated = db.query_one("SELECT * FROM glossary_rules WHERE id = ?", (int(rule_id),))
    return _row_to_dict(updated) if updated else {}
