"""审校问题存取（问题即处理历史）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..core.database import Database, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("store.review")


def add_issues(db: Database, issues: Sequence[dict]) -> int:
    """批量写入审校问题，返回写入条数。

    问题字段：``item_id``、``kind``、``severity``、``status``、``reason``、
    ``auto_fix``、``before_dst``。
    """
    now = now_ms()
    count = 0
    for issue in issues:
        if issue.get("item_id") is None:
            continue
        db.execute(
            "INSERT INTO review_issues (item_id, kind, severity, status, reason, auto_fix,"
            " before_dst, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(issue["item_id"]),
                str(issue.get("kind") or "unknown"),
                str(issue.get("severity") or "warn"),
                str(issue.get("status") or "open"),
                issue.get("reason"),
                1 if issue.get("auto_fix") else 0,
                issue.get("before_dst"),
                now,
                now,
            ),
        )
        count += 1
    if count:
        logger.info("写入审校问题", extra={"event": "store.review.add", "detail": {"count": count}})
    return count


def list_issues(
    db: Database,
    *,
    item_id: int | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """列出审校问题（按 id 倒序）。"""
    clauses: list[str] = []
    params: list[Any] = []
    if item_id is not None:
        clauses.append("item_id = ?")
        params.append(int(item_id))
    if status:
        clauses.append("status = ?")
        params.append(status)
    sql = "SELECT * FROM review_issues"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(1000, int(limit))))
    return [dict(row) for row in db.query(sql, params)]


def resolve_issue(
    db: Database, issue_id: int, status: str, *, before_dst: str | None = None
) -> dict[str, Any]:
    """更新问题状态（``fixed`` / ``ignored`` / ``unfixable`` / ``open``）。"""
    row = db.query_one("SELECT * FROM review_issues WHERE id = ?", (int(issue_id),))
    if row is None:
        raise ToolError("INVALID_ARGUMENT", f"审校问题不存在: {issue_id}")
    db.execute(
        "UPDATE review_issues SET status = ?, before_dst = COALESCE(?, before_dst),"
        " updated_at = ? WHERE id = ?",
        (status, before_dst, now_ms(), int(issue_id)),
    )
    updated = db.query_one("SELECT * FROM review_issues WHERE id = ?", (int(issue_id),))
    return dict(updated) if updated else {}
