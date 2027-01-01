"""快照与导出记录。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from ..core.database import Database, now_ms
from ..core.logging import get_logger

logger = get_logger("store.snapshots")


def record_snapshot(
    db: Database, kind: str, path: Path | str, *, note: str | None = None
) -> dict[str, Any]:
    """登记一次快照。"""
    cursor = db.execute(
        "INSERT INTO snapshots (kind, path, note, created_at) VALUES (?, ?, ?, ?)",
        (kind, str(path), note, now_ms()),
    )
    return {"id": int(cursor.lastrowid or 0), "kind": kind, "path": str(path), "note": note}


def list_snapshots(
    db: Database, *, kind: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """列出快照（按时间倒序）。"""
    sql = "SELECT * FROM snapshots"
    params: list[Any] = []
    if kind:
        sql += " WHERE kind = ?"
        params.append(kind)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(500, int(limit))))
    return [dict(row) for row in db.query(sql, params)]


def prune_snapshots(db: Database, keep: int = 10) -> int:
    """只保留最近 ``keep`` 份快照，其余连同目录删除，返回删除份数。"""
    rows = db.query("SELECT id, path FROM snapshots ORDER BY id DESC")
    removed = 0
    for row in rows[max(1, int(keep)) :]:
        path = Path(str(row["path"]))
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.is_file():
                path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("删除快照失败 path=%s error=%s", path, exc)
        db.execute("DELETE FROM snapshots WHERE id = ?", (row["id"],))
        removed += 1
    if removed:
        logger.info(
            "清理旧快照", extra={"event": "store.snapshots.prune", "detail": {"removed": removed}}
        )
    return removed
