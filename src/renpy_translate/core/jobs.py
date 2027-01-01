"""长任务管理。

解包、反编译、抽取、回填、字体注入、流水线等耗时操作统一走这里：

- ``run_sync``：阻塞执行并返回结果（同时落 ``jobs`` 与 ``job_logs``）
- ``start``：后台线程执行，立即返回 ``job_id``，用 ``job_status`` 轮询
- ``cancel``：置位取消标志，任务在下一个检查点抛 ``CANCELLED`` 退出

同一 ``kind`` + ``project`` 同时只允许一个任务，避免并发写同一批文件。
"""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import context
from .database import dumps, loads, now_ms
from .errors import ToolError
from .logging import get_logger, log_job, write_log

logger = get_logger("core.jobs")

PROGRESS_MIN_INTERVAL_MS = 200

JobFn = Callable[["JobContext"], dict[str, Any]]


@dataclass
class JobContext:
    """传给任务函数的上下文。"""

    job_id: str
    kind: str
    trace_id: str
    project: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    total: int = 0
    done: int = 0
    failed: int = 0
    _last_progress_ms: int = 0

    @property
    def cancelled(self) -> bool:
        """是否已被请求取消。"""
        return self.cancel_event.is_set()

    def check_cancelled(self) -> None:
        """在检查点调用；已取消则抛 ``CANCELLED``。"""
        if self.cancelled:
            raise ToolError("CANCELLED", f"任务已取消: {self.kind}")

    def progress(self, done: int, total: int | None = None, message: str = "") -> None:
        """上报进度（限流写入日志表）。"""
        self.done = int(done)
        if total is not None:
            self.total = int(total)
        now = now_ms()
        if now - self._last_progress_ms < PROGRESS_MIN_INTERVAL_MS and not message:
            return
        self._last_progress_ms = now
        log_job(
            self.job_id,
            event=f"job.{self.kind}.progress",
            message=message or f"{self.done}/{self.total}",
            detail={"kind": self.kind, "done": self.done, "total": self.total},
            progress_done=self.done,
            progress_total=self.total,
            project=self.project,
            trace_id=self.trace_id,
        )


class JobManager:
    """任务注册表：内存里保存运行中的任务，磁盘上保存全部任务记录。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._running: dict[str, JobContext] = {}

    # ------------------------------------------------------------------ 对外接口

    def start(
        self,
        kind: str,
        fn: JobFn,
        *,
        params: dict[str, Any] | None = None,
        project: str | None = None,
        total: int = 0,
    ) -> str:
        """后台执行任务，立即返回 ``job_id``。"""
        ctx = self._prepare(kind, params=params, project=project, total=total)
        thread = threading.Thread(
            target=self._run, args=(ctx, fn), name=f"job-{kind}-{ctx.job_id[-6:]}", daemon=True
        )
        thread.start()
        return ctx.job_id

    def run_sync(
        self,
        kind: str,
        fn: JobFn,
        *,
        params: dict[str, Any] | None = None,
        project: str | None = None,
        total: int = 0,
    ) -> dict[str, Any]:
        """同步执行任务并返回结果。"""
        ctx = self._prepare(kind, params=params, project=project, total=total)
        return self._run(ctx, fn)

    def status(self, job_id: str) -> dict[str, Any]:
        """查询任务状态。"""
        from .logging import app_db

        row = app_db().query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if row is None:
            raise ToolError("JOB_NOT_FOUND", f"任务不存在: {job_id}")
        return self._row_to_dict(row)

    def list_jobs(
        self, *, limit: int = 20, kind: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        """按开始时间倒序列出任务。"""
        from .logging import app_db

        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if status:
            clauses.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM jobs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [self._row_to_dict(row) for row in app_db().query(sql, params)]

    def cancel(self, job_id: str) -> bool:
        """请求取消运行中的任务；任务不在运行返回 ``False``。"""
        with self._lock:
            ctx = self._running.get(job_id)
        if ctx is None:
            return False
        ctx.cancel_event.set()
        log_job(
            job_id,
            event="job.cancel.requested",
            message="已请求取消",
            project=ctx.project,
            trace_id=ctx.trace_id,
        )
        return True

    def running(self) -> list[str]:
        """列出运行中的任务 id。"""
        with self._lock:
            return list(self._running)

    # ------------------------------------------------------------------ 内部实现

    def _prepare(
        self,
        kind: str,
        *,
        params: dict[str, Any] | None,
        project: str | None,
        total: int,
    ) -> JobContext:
        from .logging import app_db

        with self._lock:
            for ctx in self._running.values():
                if ctx.kind == kind and ctx.project == project:
                    raise ToolError(
                        "JOB_RUNNING",
                        f"已有同类任务在运行: {kind}",
                        {"job_id": ctx.job_id, "kind": kind},
                    )
        trace_id = context.get_trace_id() or context.new_trace_id()
        job_id = f"job_{uuid.uuid4().hex[:16]}"
        ctx = JobContext(job_id=job_id, kind=kind, trace_id=trace_id, project=project, total=total)
        with self._lock:
            self._running[job_id] = ctx
        app_db().execute(
            "INSERT INTO jobs (id, kind, status, project, trace_id, params, total, started_at)"
            " VALUES (?, ?, 'running', ?, ?, ?, ?, ?)",
            (job_id, kind, project, trace_id, dumps(params or {}), int(total), now_ms()),
        )
        log_job(
            job_id,
            event="job.start",
            message=f"任务开始: {kind}",
            detail={"kind": kind, "params": params or {}},
            progress_total=int(total),
            project=project,
            trace_id=trace_id,
        )
        return ctx

    def _run(self, ctx: JobContext, fn: JobFn) -> dict[str, Any]:
        from .logging import app_db

        started = time.perf_counter()
        status = "succeeded"
        error: str | None = None
        result: dict[str, Any] = {}
        with context.bind(ctx.trace_id):
            try:
                result = fn(ctx) or {}
            except ToolError as exc:
                status = "canceled" if exc.code == "CANCELLED" else "failed"
                error = f"[{exc.code}] {exc.message}"
                result = exc.to_dict()
                if status == "failed":
                    logger.error("任务失败 kind=%s error=%s", ctx.kind, error)
            except Exception as exc:  # noqa: BLE001 - 任务失败必须落库并可查
                status = "failed"
                error = f"{type(exc).__name__}: {exc}"
                result = {"ok": False, "code": "INTERNAL_ERROR", "message": error}
                logger.exception("任务异常 kind=%s", ctx.kind)
            finally:
                with self._lock:
                    self._running.pop(ctx.job_id, None)
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        app_db().execute(
            "UPDATE jobs SET status = ?, result = ?, error = ?, done = ?, failed = ?,"
            " finished_at = ? WHERE id = ?",
            (
                status,
                dumps(result),
                error,
                ctx.done,
                ctx.failed,
                now_ms(),
                ctx.job_id,
            ),
        )
        log_job(
            ctx.job_id,
            event=f"job.{status}",
            message=error or f"任务结束: {ctx.kind}",
            level="INFO" if status == "succeeded" else "ERROR",
            detail={
                "kind": ctx.kind,
                "result": result,
                "error": error,
                "traceback": (traceback.format_exc() if status == "failed" else None),
            },
            progress_done=ctx.done,
            progress_total=ctx.total,
            project=ctx.project,
            trace_id=ctx.trace_id,
        )
        write_log(
            "job_logs",
            event=f"job.{ctx.kind}.duration",
            message=f"{ctx.kind} 耗时 {duration_ms}ms",
            detail={"kind": ctx.kind, "status": status},
            duration_ms=duration_ms,
            job_id=ctx.job_id,
            project=ctx.project,
            trace_id=ctx.trace_id,
        )
        if status == "succeeded":
            return {"ok": True, "job_id": ctx.job_id, **result}
        return {
            "ok": False,
            "job_id": ctx.job_id,
            "code": result.get("code", "INTERNAL_ERROR"),
            "message": error or result.get("message", ""),
            "detail": result,
        }

    @staticmethod
    def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        data["params"] = loads(data.get("params"))
        data["result"] = loads(data.get("result"))
        return data


_manager: JobManager | None = None
_manager_lock = threading.RLock()


def get_job_manager() -> JobManager:
    """进程内单例任务管理器。"""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = JobManager()
        return _manager


def reset_job_manager() -> None:
    """丢弃单例（测试用）。"""
    global _manager
    with _manager_lock:
        _manager = None
