"""目录的字节级快照与恢复（用于写回前备份与失败回滚）。"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("renpy.snapshot")


def _count_tree(root: Path) -> tuple[int, int]:
    """统计目录下文件数量与总字节数。"""
    files = [path for path in root.rglob("*") if path.is_file()]
    return len(files), sum(path.stat().st_size for path in files)


def _is_within(child: Path, parent: Path) -> bool:
    """判断 ``child`` 是否位于 ``parent`` 之内（含两者相等）。"""
    try:
        child.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def snapshot_dir(source: Path | str, dest: Path | str) -> Path:
    """把 ``source`` 整目录字节级复制到快照目录 ``dest``，返回快照路径。

    - ``source`` 必须存在且为目录；
    - ``dest`` 不能位于 ``source`` 内部，且必须不存在或为空目录；
    - 非 UTF-8 等二进制文件按字节原样复制。
    """
    src = Path(source)
    target = Path(dest)
    started = time.perf_counter()
    try:
        if not src.is_dir():
            raise ToolError(
                "FILE_NOT_FOUND",
                f"待快照目录不存在: {src}",
                {"source": str(src)},
            )
        if _is_within(target, src):
            raise ToolError(
                "INVALID_ARGUMENT",
                f"快照目录不能位于源目录内部: {target}",
                {"source": str(src), "dest": str(target)},
            )
        if target.exists():
            if not target.is_dir():
                raise ToolError(
                    "INVALID_ARGUMENT",
                    f"快照目标不是目录: {target}",
                    {"source": str(src), "dest": str(target)},
                )
            if any(target.iterdir()):
                raise ToolError(
                    "INVALID_ARGUMENT",
                    f"快照目录已存在且非空: {target}",
                    {"source": str(src), "dest": str(target)},
                )
        else:
            target.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, target, dirs_exist_ok=True)
        file_count, total_bytes = _count_tree(target)
    except Exception:
        logger.exception("创建目录快照失败 source=%s dest=%s", src, target)
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "创建目录快照完成 source=%s dest=%s files=%d bytes=%d 耗时=%.3fms",
        src,
        target,
        file_count,
        total_bytes,
        duration_ms,
        extra={
            "event": "renpy.snapshot.create",
            "duration_ms": duration_ms,
            "detail": {
                "source": str(src),
                "dest": str(target),
                "files": file_count,
                "bytes": total_bytes,
            },
        },
    )
    return target


def restore_snapshot(snapshot: Path | str, target: Path | str) -> None:
    """用快照目录覆盖恢复 ``target``，使目录内容与快照逐字节一致。

    - ``target`` 不存在时自动创建；
    - ``snapshot`` 不能位于 ``target`` 内部（否则清空目标时会删掉快照本身），
      ``target`` 也不能位于 ``snapshot`` 内部。
    """
    source = Path(snapshot)
    dest = Path(target)
    started = time.perf_counter()
    try:
        if not source.is_dir():
            raise ToolError(
                "SNAPSHOT_NOT_FOUND",
                f"快照目录不存在: {source}",
                {"snapshot": str(source)},
            )
        if _is_within(source, dest):
            raise ToolError(
                "INVALID_ARGUMENT",
                f"快照目录不能位于待恢复目录内部: {source}",
                {"snapshot": str(source), "target": str(dest)},
            )
        if _is_within(dest, source):
            raise ToolError(
                "INVALID_ARGUMENT",
                f"待恢复目录不能位于快照目录内部: {dest}",
                {"snapshot": str(source), "target": str(dest)},
            )
        dest.mkdir(parents=True, exist_ok=True)
        for child in list(dest.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.copytree(source, dest, dirs_exist_ok=True)
        file_count, total_bytes = _count_tree(dest)
    except Exception:
        logger.exception("恢复目录快照失败 snapshot=%s target=%s", source, dest)
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "恢复目录快照完成 snapshot=%s target=%s files=%d bytes=%d 耗时=%.3fms",
        source,
        dest,
        file_count,
        total_bytes,
        duration_ms,
        extra={
            "event": "renpy.snapshot.restore",
            "duration_ms": duration_ms,
            "detail": {
                "snapshot": str(source),
                "target": str(dest),
                "files": file_count,
                "bytes": total_bytes,
            },
        },
    )
