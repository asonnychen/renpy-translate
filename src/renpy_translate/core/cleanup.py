"""日志清理。

- 四张日志表各自可配置保留天数（默认 30 天，范围 1–365）
- 启动时执行一次，之后每 6 小时执行一次
- 单表单次最多删 5000 行，循环到无过期行为止，避免长事务锁库
- 结果写 ``system_logs``；清理自身失败只记告警，不影响主流程
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from . import paths
from .config import Config, get_config
from .database import LOG_TABLES, now_ms
from .logging import LOG_FILE_NAME, get_logger, write_log

logger = get_logger("core.cleanup")

CLEANUP_BATCH_SIZE = 5000
DEFAULT_INTERVAL_HOURS = 6
DAY_MS = 24 * 3600 * 1000


def _delete_expired(table: str, days: int) -> int:
    """删除单张日志表中早于保留期的行，返回删除行数。"""
    from .logging import app_db

    cutoff = now_ms() - days * DAY_MS
    deleted = 0
    db = app_db()
    while True:
        cursor = db.execute(
            f"DELETE FROM {table} WHERE id IN (SELECT id FROM {table} WHERE ts <= ? LIMIT ?)",
            (cutoff, CLEANUP_BATCH_SIZE),
        )
        count = int(cursor.rowcount or 0)
        deleted += count
        if count < CLEANUP_BATCH_SIZE:
            break
    return deleted


def _delete_old_files(log_dir: Path, days: int) -> int:
    """删除早于保留期的轮转日志文件，返回删除文件数。"""
    if not log_dir.is_dir():
        return 0
    cutoff = time.time() - days * DAY_MS / 1000
    removed = 0
    for path in log_dir.glob(f"{LOG_FILE_NAME}*"):
        try:
            if path.is_file() and path.stat().st_mtime <= cutoff:
                path.unlink()
                removed += 1
        except OSError as exc:
            logger.warning("删除过期日志文件失败 path=%s error=%s", path, exc)
    return removed


def run_cleanup(config: Config | None = None) -> dict[str, Any]:
    """执行一次清理，返回每张表的删除行数与耗时。"""
    started = time.perf_counter()
    cfg = config or get_config()
    retention = cfg.retention_days()
    result: dict[str, Any] = {"tables": {}, "files_removed": 0}
    try:
        for table in LOG_TABLES:
            days = retention.get(table, 30)
            try:
                result["tables"][table] = {
                    "retention_days": days,
                    "deleted": _delete_expired(table, days),
                }
            except Exception as exc:  # noqa: BLE001 - 单表失败不影响其它表
                logger.warning("清理日志表失败 table=%s error=%s", table, exc)
                result["tables"][table] = {"retention_days": days, "error": str(exc)}
        result["files_removed"] = _delete_old_files(
            paths.logs_dir(), min(retention.values()) if retention else 30
        )
    except Exception as exc:  # noqa: BLE001 - 清理整体失败不影响主流程
        logger.warning("日志清理失败: %s", exc)
        result["error"] = str(exc)
    result["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    write_log(
        "system_logs",
        event="cleanup.run",
        message="日志清理完成",
        detail=result,
        duration_ms=result["duration_ms"],
        logger="core.cleanup",
        thread=threading.current_thread().name,
    )
    return result


def start_background_cleanup(
    config: Config | None = None, *, interval_hours: float = DEFAULT_INTERVAL_HOURS
) -> threading.Thread:
    """启动后台周期清理线程（守护线程，异常不外抛）。"""

    def loop() -> None:
        while True:
            time.sleep(max(0.1, interval_hours) * 3600)
            try:
                run_cleanup(config)
            except Exception:  # noqa: BLE001 - 守护线程必须存活
                logger.exception("周期清理异常")

    thread = threading.Thread(target=loop, name="renpy-translate-cleanup", daemon=True)
    thread.start()
    return thread
