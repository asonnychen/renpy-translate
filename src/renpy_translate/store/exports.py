"""导出记录。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.database import Database, now_ms


def record_export(db: Database, path: Path | str, fmt: str, item_count: int) -> dict[str, Any]:
    """登记一次导出。"""
    cursor = db.execute(
        "INSERT INTO exports (path, format, item_count, created_at) VALUES (?, ?, ?, ?)",
        (str(path), fmt, int(item_count), now_ms()),
    )
    return {
        "id": int(cursor.lastrowid or 0),
        "path": str(path),
        "format": fmt,
        "item_count": int(item_count),
    }


def list_exports(db: Database, limit: int = 50) -> list[dict[str, Any]]:
    """列出导出记录（按时间倒序）。"""
    rows = db.query(
        "SELECT * FROM exports ORDER BY id DESC LIMIT ?", (max(1, min(500, int(limit))),)
    )
    return [dict(row) for row in rows]
