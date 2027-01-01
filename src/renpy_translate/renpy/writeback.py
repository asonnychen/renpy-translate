"""TL 写回：按行号只替换目标语句的字符串字面量，保留其余字节不变。"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from ..core.errors import ToolError
from ..core.logging import get_logger
from .escapes import encode_escapes
from .models import TlEntry
from .parser import parse_tl_text
from .validate import validate_tl_text

logger = get_logger("renpy.writeback")

# 同目录快照文件夹名：写回前把原文件复制为 <文件名>.bak 放入其中
BACKUP_DIR_NAME = ".bak"


def _split_line_ending(line: str) -> tuple[str, str]:
    """把一行拆为正文与行尾（保留原始 CRLF/LF/CR）。"""
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _backup_file(path: Path) -> Path:
    """把原文件复制为 ``.bak`` 到同目录的快照文件夹。"""
    backup_dir = path.parent / BACKUP_DIR_NAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / (path.name + ".bak")
    shutil.copyfile(path, backup)
    return backup


def apply_translations(path: Path | str, mapping: dict[int, str]) -> None:
    """按行号把译文写回 TL 文件的目标语句。

    - ``mapping`` 的键是目标语句所在行的 1-based 行号，值是解码后的译文文本。
    - 只替换目标行主字符串字面量的内容，缩进、引号、行尾与其余行字节不变。
    - 写前把原文件复制为 ``.bak`` 到同目录 ``.bak`` 文件夹；写前自校验，
      校验不通过则整体拒绝且不修改原文件。
    - 逐文件原子写：先写 ``<file>.tmp``，fsync 后 ``os.replace``。
    """
    file_path = Path(path)
    started = time.perf_counter()
    try:
        if not file_path.is_file():
            raise ToolError(
                "FILE_NOT_FOUND", f"TL 文件不存在: {file_path}", {"path": str(file_path)}
            )
        if not mapping:
            logger.info(
                "写回跳过：mapping 为空 path=%s",
                file_path,
                extra={
                    "event": "renpy.writeback.skip",
                    "detail": {"path": str(file_path)},
                },
            )
            return
        raw_bytes = file_path.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        try:
            text = raw_bytes.decode("utf-8-sig") if has_bom else raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ToolError(
                "WRITEBACK_FAILED",
                f"TL 文件不是合法的 UTF-8 编码: {file_path}（{exc}）",
                {"path": str(file_path)},
            ) from exc
        doc = parse_tl_text(text)
        targets: dict[int, TlEntry] = {}
        for block in doc.blocks:
            for entry in block.entries:
                if entry.target_literal is not None:
                    targets[entry.line_no] = entry
        lines = text.splitlines(keepends=True)
        new_lines = list(lines)
        changed_lines: list[int] = []
        for line_no in sorted(mapping):
            entry = targets.get(line_no)
            if entry is None or entry.target_literal is None:
                raise ToolError(
                    "INVALID_ARGUMENT",
                    f"第 {line_no} 行不是可写回的目标语句: {file_path}",
                    {"path": str(file_path), "line_no": line_no},
                )
            if not (1 <= line_no <= len(new_lines)):
                raise ToolError(
                    "INVALID_ARGUMENT",
                    f"第 {line_no} 行超出文件范围: {file_path}",
                    {"path": str(file_path), "line_no": line_no},
                )
            literal = entry.target_literal
            line = new_lines[line_no - 1]
            body, ending = _split_line_ending(line)
            if literal.content_end > len(body):
                raise ToolError(
                    "INVALID_ARGUMENT",
                    f"第 {line_no} 行字符串字面量偏移越界: {file_path}",
                    {"path": str(file_path), "line_no": line_no},
                )
            encoded = encode_escapes(mapping[line_no], literal.quote)
            new_body = body[: literal.content_start] + encoded + body[literal.content_end :]
            new_lines[line_no - 1] = new_body + ending
            changed_lines.append(line_no)

        new_text = "".join(new_lines)
        errors = validate_tl_text(new_text)
        if errors:
            raise ToolError(
                "VALIDATION_FAILED",
                f"写回校验失败（{file_path}）: " + "; ".join(errors[:5]),
                {"path": str(file_path), "errors": errors[:20]},
            )
        backup = _backup_file(file_path)
        new_bytes = new_text.encode("utf-8")
        if has_bom:
            new_bytes = b"\xef\xbb\xbf" + new_bytes
        tmp_path = file_path.with_name(file_path.name + ".tmp")
        try:
            with open(tmp_path, "wb") as fh:
                fh.write(new_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, file_path)
        except OSError as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise ToolError(
                "WRITEBACK_FAILED",
                f"写入 TL 文件失败: {file_path}（{exc}）",
                {"path": str(file_path)},
            ) from exc
    except Exception:
        logger.exception("写回 TL 文件失败 path=%s lines=%d", file_path, len(mapping))
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "写回 TL 文件完成 path=%s lines=%s backup=%s bytes=%d 耗时=%.3fms",
        file_path,
        changed_lines,
        backup,
        len(new_bytes),
        duration_ms,
        extra={
            "event": "renpy.writeback",
            "duration_ms": duration_ms,
            "detail": {
                "path": str(file_path),
                "changed_lines": changed_lines,
                "backup": str(backup),
                "bytes": len(new_bytes),
            },
        },
    )
