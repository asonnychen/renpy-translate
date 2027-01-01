"""工具层的任务封装：耗时操作统一走 ``core.jobs``。

- ``background=False``（默认）：同步执行并返回结果
- ``background=True``：后台线程执行，立即返回 ``job_id``，用 ``job_status`` 轮询
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...core.jobs import JobContext, get_job_manager

JobFn = Callable[[JobContext], dict[str, Any]]


def run_job(
    kind: str,
    fn: JobFn,
    *,
    params: dict[str, Any],
    project: str | None = None,
    background: bool = False,
) -> dict[str, Any]:
    """执行（或后台启动）一个任务。"""
    manager = get_job_manager()
    if background:
        job_id = manager.start(kind, fn, params=params, project=project)
        return {
            "job_id": job_id,
            "kind": kind,
            "status": "running",
            "hint": "用 job_status 轮询进度；需要中止用 job_cancel",
        }
    return manager.run_sync(kind, fn, params=params, project=project)
