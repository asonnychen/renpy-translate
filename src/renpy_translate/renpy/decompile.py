"""RPYC 反编译：优先使用上游 ``unrpyc``，失败时以游戏自带 UnRen 脚本兜底。

- 遍历 ``game/**/*.rpyc``，逐个调用 ``unrpyc`` 反编译为同名 ``.rpy``
- ``overwrite=False`` 时保留已存在的同名 ``.rpy``，不覆盖用户脚本
- ``unrpyc`` 失败且游戏根目录存在 ``UnRen*.bat`` / ``UnRen*.cmd`` 时，以 ``--auto`` 兜底
  （UnRen 不随本项目分发）
- 无 ``.rpyc`` 抛 ``RPYC_NOT_FOUND``；全部失败抛 ``DECOMPILE_FAILED``
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

from ..core import context
from ..core.errors import ToolError
from ..core.logging import get_logger, truncate
from ..core.paths import rel_posix

logger = get_logger("renpy.decompile")

UNREN_TIMEOUT_SECONDS = 3600
_OUTPUT_SUMMARY_CHARS = 1000


def _resolve_paths(game_dir: Path | str) -> tuple[Path, Path]:
    """解析游戏根目录与 ``game/`` 子目录（兼容直接传入 ``game/`` 目录）。"""
    root = Path(game_dir)
    candidate = root / "game"
    if candidate.is_dir():
        return root, candidate
    if root.is_dir() and root.name.lower() == "game":
        return root.parent, root
    return root, candidate


def list_rpyc_files(game_dir: Path | str) -> list[Path]:
    """列出 ``game/`` 下全部 ``.rpyc`` 文件（按相对路径不区分大小写排序）。"""
    _root, game = _resolve_paths(game_dir)
    if not game.is_dir():
        return []
    files = [path for path in game.rglob("*.rpyc") if path.is_file()]
    files.sort(key=lambda item: rel_posix(item, game).casefold())
    return files


def _unrpyc_one(path: Path, *, overwrite: bool) -> tuple[str, str]:
    """调用上游 unrpyc 反编译单个文件，返回 (状态, 日志文本)。"""
    import unrpyc  # 延迟导入：缺失时交由外层兜底逻辑处理

    ctx = unrpyc.Context()
    unrpyc.decompile_rpyc(Path(path), ctx, overwrite=bool(overwrite), try_harder=False)
    logs = "\n".join(str(line) for line in ctx.log_contents)
    if ctx.error is not None:
        raise RuntimeError(f"{type(ctx.error).__name__}: {ctx.error}")
    return str(ctx.state or "ok"), logs


def _find_unren_script(project_root: Path) -> Path | None:
    """在游戏根目录查找可用的 UnRen 批处理脚本（不随应用分发）。"""
    if not project_root.is_dir():
        return None
    candidates = sorted(
        (
            path
            for path in project_root.iterdir()
            if path.is_file()
            and path.suffix.lower() in (".bat", ".cmd")
            and path.name.lower().startswith("unren")
        ),
        key=lambda item: item.name.casefold(),
    )
    if not candidates:
        return None
    # 优先 current，其次 legacy，最后取第一个
    for keyword in ("current", "legacy"):
        for path in candidates:
            if keyword in path.name.lower():
                return path
    return candidates[0]


def _run_unren_script(project_root: Path, script: Path) -> subprocess.CompletedProcess[str]:
    """以 ``--auto`` 模式执行本地 UnRen 脚本，返回进程结果。"""
    if os.name == "nt":
        command = ["cmd.exe", "/c", str(script), str(project_root), "zh", "--auto"]
    else:
        command = [str(script), str(project_root), "zh", "--auto"]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.run(
        command,
        cwd=str(project_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=UNREN_TIMEOUT_SECONDS,
        creationflags=creationflags,
        check=False,
    )


def _result(decompiled_count: int, failed: int, method: str, duration_ms: float) -> dict[str, Any]:
    """构造统一返回结构。"""
    return {
        "decompiled_count": decompiled_count,
        "failed": failed,
        "method": method,
        "duration_ms": duration_ms,
    }


def _run_unren_fallback(
    project_root: Path,
    pending: list[Path],
    trace_id: str,
) -> tuple[bool, str, int]:
    """尝试 UnRen 兜底，返回 (是否成功, 错误描述, 已产出文件数)。"""
    script = _find_unren_script(project_root)
    if script is None:
        return False, "游戏根目录没有 UnRen 脚本", 0
    command_text = f'{script} "{project_root}" zh --auto'
    started = time.perf_counter()
    try:
        completed = _run_unren_script(project_root, script)
    except Exception as exc:  # noqa: BLE001 - 兜底失败只记录，不中断
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        logger.exception(
            "UnRen 兜底执行异常 script=%s 耗时=%.3fms",
            script,
            duration_ms,
            extra={
                "event": "renpy.decompile.unren_failed",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {"script": script.name, "error": str(exc)},
            },
        )
        return False, f"UnRen 执行异常: {type(exc).__name__}: {exc}", 0

    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    output_summary = truncate((completed.stdout or "").strip(), _OUTPUT_SUMMARY_CHARS)
    if completed.returncode != 0:
        logger.error(
            "UnRen 兜底失败 script=%s returncode=%s 耗时=%.3fms",
            script,
            completed.returncode,
            duration_ms,
            extra={
                "event": "renpy.decompile.unren_failed",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    "script": script.name,
                    "command": command_text,
                    "returncode": completed.returncode,
                    "output": output_summary,
                },
            },
        )
        message = f"UnRen 退出码 {completed.returncode}"
        if output_summary:
            message += f": {output_summary[-300:]}"
        return False, message, 0

    produced = [path for path in pending if path.with_suffix(".rpy").is_file()]
    logger.info(
        "UnRen 兜底完成 script=%s returncode=0 produced=%d 耗时=%.3fms",
        script,
        len(produced),
        duration_ms,
        extra={
            "event": "renpy.decompile.unren",
            "trace_id": trace_id,
            "duration_ms": duration_ms,
            "detail": {
                "script": script.name,
                "command": command_text,
                "returncode": completed.returncode,
                "produced": len(produced),
                "output": output_summary,
            },
        },
    )
    if not produced:
        return False, "UnRen 执行成功但未生成任何 .rpy 文件", 0
    return True, "", len(produced)


def decompile_rpyc(
    game_dir: Path | str,
    *,
    overwrite: bool = False,
    use_unren: bool = True,
) -> dict[str, Any]:
    """反编译 ``game/`` 下的 ``.rpyc``。

    - ``overwrite=False`` 时保留已存在的同名 ``.rpy``
    - 优先 ``unrpyc``；若失败且 ``use_unren=True`` 且游戏根存在 UnRen 脚本，则以 ``--auto`` 兜底
    - 无 ``.rpyc`` 抛 ``RPYC_NOT_FOUND``；全部失败抛 ``DECOMPILE_FAILED``
    - 返回 ``{"decompiled_count", "failed", "method", "duration_ms"}``；
      ``failed`` 为仍未产出 ``.rpy`` 的文件数量
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        project_root, game = _resolve_paths(game_dir)
        files = list_rpyc_files(game_dir)
        if not files:
            raise ToolError(
                "RPYC_NOT_FOUND",
                "game/ 下没有 .rpyc 文件，无需反编译",
                {"game_dir": str(project_root), "count": 0},
            )

        pending: list[Path] = []
        skipped = 0
        for rpyc in files:
            if rpyc.with_suffix(".rpy").exists() and not overwrite:
                skipped += 1
                continue
            pending.append(rpyc)

        succeeded = 0
        failed_paths: list[str] = []
        for rpyc in pending:
            rel = rel_posix(rpyc, game)
            try:
                state, logs = _unrpyc_one(rpyc, overwrite=overwrite)
                if state == "skip":
                    skipped += 1
                    logger.info(
                        "unrpyc 跳过已存在脚本 path=%s",
                        rel,
                        extra={
                            "event": "renpy.decompile.file_skipped",
                            "trace_id": trace_id,
                            "detail": {"path": rel, "state": state},
                        },
                    )
                    continue
                if state == "error" or state == "bad_header":
                    raise RuntimeError(logs or f"unrpyc 返回状态 {state}")
                succeeded += 1
                logger.info(
                    "unrpyc 反编译成功 path=%s state=%s",
                    rel,
                    state,
                    extra={
                        "event": "renpy.decompile.file",
                        "trace_id": trace_id,
                        "detail": {"path": rel, "state": state},
                    },
                )
            except Exception as exc:  # noqa: BLE001 - 单文件失败继续处理其余文件
                failed_paths.append(rel)
                logger.warning(
                    "unrpyc 反编译单文件失败 path=%s: %s",
                    rel,
                    exc,
                    extra={
                        "event": "renpy.decompile.file_failed",
                        "trace_id": trace_id,
                        "detail": {"path": rel, "error": str(exc)},
                    },
                )

        unrpyc_error = ""
        if failed_paths:
            unrpyc_error = f"unrpyc 未能反编译 {len(failed_paths)} 个文件: " + ", ".join(
                failed_paths[:5]
            )
            logger.warning(
                "%s，准备尝试 UnRen 兜底",
                unrpyc_error,
                extra={
                    "event": "renpy.decompile.unrpyc_failed",
                    "trace_id": trace_id,
                    "detail": {"failed": len(failed_paths), "files": failed_paths[:20]},
                },
            )

        unren_error = ""
        if failed_paths and use_unren:
            ok, unren_error, produced = _run_unren_fallback(project_root, pending, trace_id)
            if ok:
                failed_count = max(0, len(pending) - produced)
                duration_ms = round((time.perf_counter() - started) * 1000, 3)
                logger.info(
                    "RPYC 反编译完成 method=unren decompiled=%d failed=%d skipped=%d 耗时=%.3fms",
                    produced,
                    failed_count,
                    skipped,
                    duration_ms,
                    extra={
                        "event": "renpy.decompile",
                        "trace_id": trace_id,
                        "duration_ms": duration_ms,
                        "detail": {
                            "method": "unren",
                            "decompiled_count": produced,
                            "failed": failed_count,
                            "skipped": skipped,
                        },
                    },
                )
                return _result(produced, failed_count, "unren", duration_ms)

        failed_count = len(failed_paths)
        duration_ms = round((time.perf_counter() - started) * 1000, 3)

        # 全部待处理文件都失败（且没有可用的兜底结果）时抛业务错误
        if pending and succeeded == 0 and failed_count > 0:
            detail_parts = [f"unrpyc: {unrpyc_error}"]
            if unren_error:
                detail_parts.append(f"unren: {unren_error}")
            message = "RPYC 反编译失败：" + "；".join(detail_parts)
            logger.error(
                "RPYC 反编译全部失败 files=%d 耗时=%.3fms %s",
                len(pending),
                duration_ms,
                message,
                extra={
                    "event": "renpy.decompile.failed",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {
                        "files": len(pending),
                        "failed": failed_count,
                        "skipped": skipped,
                        "unrpyc_error": unrpyc_error,
                        "unren_error": unren_error,
                    },
                },
            )
            raise ToolError(
                "DECOMPILE_FAILED",
                message,
                {
                    "game_dir": str(project_root),
                    "method": "failed",
                    "failed": failed_count,
                    "unrpyc_error": unrpyc_error,
                    "unren_error": unren_error,
                },
            )

        method = "unrpyc"
        logger.info(
            "RPYC 反编译完成 method=unrpyc decompiled=%d failed=%d skipped=%d 耗时=%.3fms",
            succeeded,
            failed_count,
            skipped,
            duration_ms,
            extra={
                "event": "renpy.decompile",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    "method": method,
                    "decompiled_count": succeeded,
                    "failed": failed_count,
                    "skipped": skipped,
                },
            },
        )
        return _result(succeeded, failed_count, method, duration_ms)


__all__ = [
    "UNREN_TIMEOUT_SECONDS",
    "decompile_rpyc",
    "list_rpyc_files",
]
