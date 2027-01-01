"""直接翻译 RPY：扫描源码单行 Say 语句并只替换字符串字面量写回。

- ``plan_direct_rpy``：只收集单行 Say，跳过 ``tl/``、``.renpy-translate/``、
  ``backups/``、隐藏目录、带显式 ``id`` 子句的语句与多行对话。
- ``apply_direct_rpy``：按 ``file -> {line_no: 译文}`` 只替换目标行字面量，保留
  缩进、引号、行尾与其他语句；写前备份，原子写，写后重新解析校验，失败自动回滚。
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path, PurePosixPath
from typing import Any

from ..core import context, paths
from ..core.errors import ToolError
from ..core.logging import get_logger
from .escapes import decode_escapes, encode_escapes

logger = get_logger("renpy.direct_rpy")

# 不能作为说话人标识的 Ren'Py / Python 语句关键字
_NON_SAY_KEYWORDS = frozenset(
    {
        "at",
        "as",
        "assert",
        "async",
        "await",
        "behind",
        "call",
        "camera",
        "class",
        "default",
        "def",
        "del",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "from",
        "global",
        "hide",
        "if",
        "image",
        "import",
        "in",
        "init",
        "is",
        "jump",
        "label",
        "layeredimage",
        "lambda",
        "menu",
        "new",
        "nonlocal",
        "not",
        "old",
        "onlayer",
        "or",
        "pass",
        "pause",
        "play",
        "python",
        "queue",
        "raise",
        "return",
        "scene",
        "screen",
        "show",
        "stop",
        "style",
        "testcase",
        "transform",
        "translate",
        "try",
        "voice",
        "while",
        "window",
        "with",
        "yield",
        "zorder",
        "text",
        "textbutton",
        "nvl",
        "say",
    }
)
_IDENT_HEAD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ATTR_TOKEN_RE = re.compile(r"^[@+\-]?[A-Za-z0-9_]+$")
_ID_CLAUSE_RE = re.compile(r"(?:^|[\s(])id\s*(?:=\s*)?[\"']?[A-Za-z_][A-Za-z0-9_]*")
_TAIL_ALLOWED_HEADS = frozenset(
    {"with", "nointeract", "nvl", "at", "behind", "onlayer", "as", "zorder"}
)

_BUILTIN_UI_FILES = frozenset({"common.rpy", "common_box.rpy", "screens_box.rpy", "style_box.rpy"})
_SKIP_FILES = frozenset(
    {
        "replace_text_auto.rpy",
        "set_default_language_at_startup.rpy",
        "miss_ready_replace.rpy",
    }
)
_EXCLUDED_DIRS = frozenset(
    {
        "tl",
        "backups",
        ".renpy-translate",
        ".rat",
        ".git",
        "__pycache__",
        "node_modules",
        ".venv",
        "dist",
        "_filtered_suspicious",
    }
)


# --------------------------------------------------------------------------- 路径工具


def _resolve_layout(game_dir: Path | str) -> tuple[Path, Path]:
    """解析目录布局，返回 ``(基准目录, game 内容目录)``。"""
    base = Path(game_dir).expanduser()
    try:
        base = base.resolve()
    except OSError as exc:
        raise ToolError("INVALID_ARGUMENT", f"路径无法解析: {game_dir}（{exc}）") from exc
    if not base.is_dir():
        raise ToolError("GAME_DIR_NOT_FOUND", f"游戏目录不存在: {base}")
    game_sub = base / "game"
    content_dir = game_sub if game_sub.is_dir() else base
    return base, content_dir


def _iter_source_files(content_dir: Path) -> list[Path]:
    """遍历源码 ``.rpy`` 文件，跳过 TL、缓存、备份与隐藏目录。"""
    files: list[Path] = []
    for path in sorted(
        content_dir.rglob("*.rpy"),
        key=lambda item: item.relative_to(content_dir).as_posix().casefold(),
    ):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(content_dir).parts
        dir_parts = rel_parts[:-1]
        if any(part.lower() in _EXCLUDED_DIRS or part.startswith(".") for part in dir_parts):
            continue
        name = path.name.lower()
        if name in _BUILTIN_UI_FILES or name in _SKIP_FILES:
            continue
        if path.parent.name.lower() == "base_box":
            continue
        files.append(path)
    return files


def _resolve_content_file(
    base: Path, content_dir: Path, raw_file: str
) -> tuple[Path | None, str, str | None]:
    """把 ``file`` 解析为内容目录内的绝对路径，返回 ``(path, 相对路径, 错误)``。"""
    raw = str(raw_file or "").replace("\\", "/").strip()
    if not raw:
        return None, raw, "file 为空"
    pp = PurePosixPath(raw)
    candidates: list[Path] = []
    if Path(raw).is_absolute() or raw.startswith("/"):
        candidates.append(Path(raw))
    else:
        parts = [part for part in pp.parts if part not in ("", ".")]
        if parts and parts[0].lower() == "game":
            candidates.append(content_dir.joinpath(*parts[1:]))
        candidates.append(content_dir.joinpath(*parts))
        candidates.append(base.joinpath(*parts))
    content_resolved = content_dir.resolve()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not paths.is_within(resolved, content_resolved):
            continue
        rel = resolved.relative_to(content_resolved).as_posix()
        if resolved.is_file():
            return resolved, rel, None
    return None, raw, "文件不存在或不在 game 目录内"


# --------------------------------------------------------------------------- 行解析


def _split_line_ending(line: str) -> tuple[str, str]:
    """把一行拆为正文与行尾（保留原始 CRLF/LF/CR）。"""
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _read_quoted(text: str, pos: int) -> tuple[int, str, str] | None:
    """读取从 ``pos`` 开始的单行字符串字面量，返回 ``(结束位置, 原始内容, 引号)``。"""
    if pos >= len(text) or text[pos] not in "\"'":
        return None
    quote_char = text[pos]
    if text.startswith(quote_char * 3, pos):
        delim = quote_char * 3
        i = pos + 3
        start = i
        while i < len(text):
            if text[i] == "\\":
                i += 2
                continue
            if text.startswith(delim, i):
                return i + 3, text[start:i], delim
            if text[i] == "\n":
                return None
            i += 1
        return None
    i = pos + 1
    start = i
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote_char:
            return i + 1, text[start:i], quote_char
        if ch == "\n":
            return None
        i += 1
    return None


def _strip_comment(body: str) -> str:
    """去掉字符串之外的行内 ``#`` 注释，保留前缀偏移不变。"""
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "#":
            return body[:i]
        if ch in "\"'":
            lit = _read_quoted(body, i)
            if lit is None:
                return body
            i = lit[0]
            continue
        i += 1
    return body


def _tail_allowed(tail: str) -> bool:
    """判断对话字面量之后的尾部是否合法；显式 ``id`` 子句与运算表达式返回 False。"""
    text = tail.strip()
    if not text:
        return True
    if _ID_CLAUSE_RE.search(text):
        return False
    if text[0] in "+-*/%=.,:;[]{}<>!&|^~":
        return False
    if text.startswith("("):
        depth = 0
        i = 0
        while i < len(text):
            ch = text[i]
            if ch in "\"'":
                lit = _read_quoted(text, i)
                if lit is None:
                    return False
                i = lit[0]
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if depth != 0:
            return False
        text = text[i + 1 :].strip()
        if not text:
            return True
    head = text.split()[0]
    return head in _TAIL_ALLOWED_HEADS


def _parse_single_line_say(body: str) -> dict[str, Any] | None:
    """解析单行 Say 语句。

    返回 ``{speaker, speaker_kind, src, quote, literal_start, literal_end,
    prefix, suffix}``；不是单行 Say 或带显式 ``id`` 子句时返回 ``None``。
    """
    code = _strip_comment(body)
    if not code.strip():
        return None
    # 菜单选项、块头等以冒号结尾的行不是 Say
    if code.rstrip().endswith(":"):
        return None
    start = len(code) - len(code.lstrip(" \t"))
    if start >= len(code):
        return None
    ch = code[start]

    def build(
        lit_start: int,
        lit_end: int,
        quote: str,
        raw: str,
        speaker: str | None,
        speaker_kind: str,
    ) -> dict[str, Any]:
        return {
            "speaker": speaker,
            "speaker_kind": speaker_kind,
            "src": decode_escapes(raw),
            "quote": quote,
            "literal_start": lit_start,
            "literal_end": lit_end,
            "prefix": body[:lit_start],
            "suffix": body[lit_end:],
        }

    if ch in "\"'":
        first = _read_quoted(code, start)
        if first is None:
            return None
        end1, raw1, quote1 = first
        j = end1
        while j < len(code) and code[j] in " \t":
            j += 1
        if j < len(code) and code[j] in "\"'":
            second = _read_quoted(code, j)
            if second is None:
                return None
            end2, raw2, quote2 = second
            if not _tail_allowed(code[end2:]):
                return None
            return build(j, end2, quote2, raw2, decode_escapes(raw1), "string")
        if not _tail_allowed(code[end1:]):
            return None
        return build(start, end1, quote1, raw1, None, "none")

    match = _IDENT_HEAD_RE.match(code, start)
    if match is None:
        return None
    speaker = match.group(0)
    if speaker in _NON_SAY_KEYWORDS:
        return None
    k = match.end()
    while k < len(code):
        ch = code[k]
        if ch in " \t":
            k += 1
            continue
        if ch in "\"'":
            lit = _read_quoted(code, k)
            if lit is None:
                return None
            end, raw, quote = lit
            if not _tail_allowed(code[end:]):
                return None
            return build(k, end, quote, raw, speaker, "identifier")
        token_start = k
        while k < len(code) and code[k] not in " \t\"'":
            k += 1
        token = code[token_start:k]
        if not _ATTR_TOKEN_RE.match(token):
            return None
    return None


def _advance_multiline_state(body: str, state: str | None) -> str | None:
    """更新三引号多行状态，返回行尾时仍未闭合的三引号定界符或 ``None``。"""
    i = 0
    n = len(body)
    while i < n:
        if state is not None:
            if body[i] == "\\":
                i += 2
                continue
            if body.startswith(state, i):
                state = None
                i += 3
                continue
            i += 1
            continue
        ch = body[i]
        if ch == "#":
            break
        if ch in "\"'":
            if body.startswith(ch * 3, i):
                j = i + 3
                closed = False
                while j < n:
                    if body[j] == "\\":
                        j += 2
                        continue
                    if body.startswith(ch * 3, j):
                        j += 3
                        closed = True
                        break
                    j += 1
                if closed:
                    i = j
                    continue
                state = ch * 3
                return state
            j = i + 1
            closed = False
            while j < n:
                if body[j] == "\\":
                    j += 2
                    continue
                if body[j] == ch:
                    j += 1
                    closed = True
                    break
                j += 1
            i = j if closed else n
            continue
        i += 1
    return state


def _make_plan_skeleton(parsed: dict[str, Any], body: str) -> dict[str, Any]:
    """构建写回骨架：记录缩进、引号与字面量前后缀。"""
    indent = body[: len(body) - len(body.lstrip(" \t"))]
    return {
        "indent": indent,
        "quote": parsed["quote"],
        "prefix": parsed["prefix"],
        "suffix": parsed["suffix"],
        "line": body,
    }


# --------------------------------------------------------------------------- 规划


def plan_direct_rpy(game_dir: Path | str, *, lang: str = "schinese") -> list[dict[str, Any]]:
    """扫描源码中的单行 Say 语句（只读，不修改任何文件）。

    跳过 ``tl/``、``.renpy-translate/``、``backups/``、隐藏目录、显式 ``id`` 子句与
    多行对话。返回每项：``{file, line_no, speaker, src, skeleton}``。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id):
        base, content_dir = _resolve_layout(game_dir)
        files = _iter_source_files(content_dir)
        entries: list[dict[str, Any]] = []
        skipped_multiline = 0
        for path in files:
            rel_file = path.resolve().relative_to(base).as_posix()
            try:
                text = path.read_bytes().decode("utf-8-sig", errors="replace")
            except OSError as exc:
                logger.warning(
                    "读取源码失败 path=%s error=%s",
                    path,
                    exc,
                    extra={
                        "event": "renpy.direct_rpy.read_failed",
                        "detail": {"path": str(path), "error": str(exc)},
                    },
                )
                continue
            lines = text.splitlines()
            state: str | None = None
            for index, body in enumerate(lines, start=1):
                previous_state = state
                state = _advance_multiline_state(body, state)
                if previous_state is not None:
                    skipped_multiline += 1
                    continue
                if state is not None:
                    skipped_multiline += 1
                    continue
                parsed = _parse_single_line_say(body)
                if parsed is None:
                    continue
                entries.append(
                    {
                        "file": rel_file,
                        "line_no": index,
                        "speaker": parsed["speaker"],
                        "src": parsed["src"],
                        "skeleton": _make_plan_skeleton(parsed, body),
                    }
                )
        entries.sort(key=lambda item: (str(item["file"]), int(item["line_no"])))
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        logger.info(
            "直接翻译 RPY 规划完成 files=%d entries=%d 耗时=%.3fms",
            len(files),
            len(entries),
            duration_ms,
            extra={
                "event": "renpy.direct_rpy.plan",
                "duration_ms": duration_ms,
                "detail": {
                    "lang": lang,
                    "files": len(files),
                    "entries": len(entries),
                    "skipped_multiline": skipped_multiline,
                },
            },
        )
        return entries


# --------------------------------------------------------------------------- 写回


def _validate_written_source(
    original_text: str, new_text: str, changed_lines: dict[int, str]
) -> list[str]:
    """写后校验：行数不变、仅目标行字面量变化、引号闭合且结构未变。"""
    errors: list[str] = []
    old_lines = original_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    if len(old_lines) != len(new_lines):
        errors.append(f"行数变化：写前 {len(old_lines)} 行，写后 {len(new_lines)} 行")
        return errors
    for line_no, (old_line, new_line) in enumerate(
        zip(old_lines, new_lines, strict=False), start=1
    ):
        if line_no not in changed_lines:
            if old_line != new_line:
                errors.append(f"第 {line_no} 行非目标行发生变化")
            continue
        old_body, old_ending = _split_line_ending(old_line)
        new_body, new_ending = _split_line_ending(new_line)
        if old_ending != new_ending:
            errors.append(f"第 {line_no} 行行尾发生变化")
        new_parsed = _parse_single_line_say(new_body)
        if new_parsed is None:
            errors.append(f"第 {line_no} 行重解析失败（引号可能未闭合或结构损坏）")
            continue
        old_parsed = _parse_single_line_say(old_body)
        if old_parsed is None:
            errors.append(f"第 {line_no} 行原语句无法解析，无法校验结构")
            continue
        for key in ("prefix", "quote", "suffix"):
            if old_parsed[key] != new_parsed[key]:
                errors.append(f"第 {line_no} 行结构发生变化（{key}）")
                break
        expected = changed_lines[line_no]
        if new_parsed["src"] != expected:
            errors.append(f"第 {line_no} 行解码后的译文与预期不一致")
    return errors


def _make_backup_dir(base: Path) -> Path:
    """创建 ``<game_dir>/.renpy-translate/backups/direct_rpy_<时间>/`` 备份目录。"""
    root = paths.backups_dir(base)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    candidate = root / f"direct_rpy_{stamp}"
    suffix = 2
    while candidate.exists():
        candidate = root / f"direct_rpy_{stamp}_{suffix}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """原子写：``<file>.tmp`` + fsync + ``os.replace``。"""
    temp = path.with_name(path.name + ".tmp")
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except Exception:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise


def apply_direct_rpy(
    game_dir: Path | str,
    mapping: dict[str, dict[int, str]],
    *,
    backup: bool = True,
) -> dict[str, Any]:
    """把译文写回源码中的目标行，只替换字符串字面量。

    参数 ``mapping``：``{相对路径: {行号: 译文}}``，文件路径相对传入的 ``game_dir``。
    写前备份到 ``<game_dir>/.renpy-translate/backups/direct_rpy_<YYYYmmdd_HHMMSS>/``；
    原子写；写后重新解析校验，失败自动回滚。

    返回：``{written_files, written_lines, backup_dir, failed, restored, duration_ms}``。
    """
    started = time.perf_counter()
    if not isinstance(mapping, dict):
        raise ToolError("INVALID_ARGUMENT", "mapping 必须是字典")
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id):
        base, content_dir = _resolve_layout(game_dir)
        written_files: list[str] = []
        written_lines = 0
        failed: list[dict[str, Any]] = []
        restored = False
        backup_dir: Path | None = None

        for raw_file in sorted(mapping, key=lambda item: str(item)):
            line_map = mapping.get(raw_file)
            if not line_map:
                continue
            file_path, rel_content, resolve_error = _resolve_content_file(
                base, content_dir, raw_file
            )
            if file_path is None:
                failed.append(
                    {"file": raw_file, "line_no": None, "reason": resolve_error or "文件不可用"}
                )
                logger.warning(
                    "直接翻译写回跳过文件 file=%s reason=%s",
                    raw_file,
                    resolve_error,
                    extra={
                        "event": "renpy.direct_rpy.file_failed",
                        "detail": {"file": str(raw_file), "reason": resolve_error},
                    },
                )
                continue
            try:
                raw_bytes = file_path.read_bytes()
                had_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
                original_text = (
                    raw_bytes.decode("utf-8-sig") if had_bom else raw_bytes.decode("utf-8")
                )
            except (OSError, UnicodeDecodeError) as exc:
                failed.append({"file": raw_file, "line_no": None, "reason": f"读取失败: {exc}"})
                logger.exception("读取待写回源码失败 file=%s", file_path)
                continue

            lines = original_text.splitlines(keepends=True)
            new_lines = list(lines)
            changes: dict[int, str] = {}
            for raw_line_no, raw_translation in sorted(
                line_map.items(), key=lambda item: str(item[0])
            ):
                try:
                    line_no = int(raw_line_no)
                except (TypeError, ValueError):
                    failed.append(
                        {
                            "file": raw_file,
                            "line_no": raw_line_no,
                            "reason": "行号不合法",
                        }
                    )
                    continue
                if not isinstance(raw_translation, str):
                    failed.append(
                        {"file": raw_file, "line_no": line_no, "reason": "译文不是字符串"}
                    )
                    continue
                if not raw_translation:
                    continue
                if line_no < 1 or line_no > len(lines):
                    failed.append(
                        {
                            "file": raw_file,
                            "line_no": line_no,
                            "reason": "行号超出文件范围",
                        }
                    )
                    continue
                body, ending = _split_line_ending(lines[line_no - 1])
                parsed = _parse_single_line_say(body)
                if parsed is None:
                    failed.append(
                        {
                            "file": raw_file,
                            "line_no": line_no,
                            "reason": "目标行不是可写回的单行 Say 语句",
                        }
                    )
                    continue
                encoded = encode_escapes(raw_translation, parsed["quote"])
                new_body = (
                    parsed["prefix"]
                    + parsed["quote"]
                    + encoded
                    + parsed["quote"]
                    + parsed["suffix"]
                )
                new_lines[line_no - 1] = new_body + ending
                changes[line_no] = raw_translation

            if not changes:
                continue
            new_text = "".join(new_lines)
            new_bytes = new_text.encode("utf-8")
            if had_bom:
                new_bytes = b"\xef\xbb\xbf" + new_bytes

            # 写前备份（整文件字节级复制）
            backup_file: Path | None = None
            if backup:
                try:
                    if backup_dir is None:
                        backup_dir = _make_backup_dir(base)
                    backup_file = paths.resolve_within(backup_dir, rel_content)
                    backup_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file_path, backup_file)
                except (OSError, ToolError) as exc:
                    failed.append(
                        {
                            "file": raw_file,
                            "line_no": None,
                            "reason": f"备份失败，未写入: {exc}",
                        }
                    )
                    logger.exception("直接翻译写回备份失败 path=%s", file_path)
                    continue

            logger.info(
                "直接翻译写回开始 path=%s lines=%d backup=%s",
                file_path,
                len(changes),
                backup_file or "",
                extra={
                    "event": "renpy.direct_rpy.write_file",
                    "detail": {
                        "path": str(file_path),
                        "lines": sorted(changes),
                        "backup": str(backup_file) if backup_file else "",
                    },
                },
            )
            try:
                _atomic_write_bytes(file_path, new_bytes)
            except Exception as exc:  # noqa: BLE001 - 写入失败按文件回滚并如实上报
                logger.exception("直接翻译写回失败 path=%s", file_path)
                # 写入未完成时确保文件仍是原始字节
                restored_here = False
                try:
                    current = file_path.read_bytes() if file_path.is_file() else None
                    if current != raw_bytes:
                        _atomic_write_bytes(file_path, raw_bytes)
                        restored_here = True
                except OSError:
                    logger.exception("直接翻译写回失败后恢复原文件失败 path=%s", file_path)
                if restored_here:
                    restored = True
                failed.append(
                    {
                        "file": raw_file,
                        "line_no": None,
                        "reason": f"写入失败: {exc}",
                        "restored": restored_here,
                    }
                )
                continue

            # 写后重新解析校验
            try:
                written_bytes = file_path.read_bytes()
                written_text = (
                    written_bytes.decode("utf-8-sig") if had_bom else written_bytes.decode("utf-8")
                )
            except (OSError, UnicodeDecodeError) as exc:
                written_text = ""
                validation_errors = [f"写后读取失败: {exc}"]
            else:
                validation_errors = _validate_written_source(original_text, written_text, changes)
            if validation_errors:
                logger.warning(
                    "直接翻译写后校验失败，开始回滚 path=%s errors=%s",
                    file_path,
                    validation_errors[:3],
                    extra={
                        "event": "renpy.direct_rpy.validation_failed",
                        "detail": {
                            "path": str(file_path),
                            "errors": validation_errors[:5],
                        },
                    },
                )
                restore_ok = False
                try:
                    _atomic_write_bytes(file_path, raw_bytes)
                    restore_ok = file_path.read_bytes() == raw_bytes
                except OSError:
                    logger.exception("直接翻译校验失败后回滚失败 path=%s", file_path)
                if restore_ok:
                    restored = True
                failed.append(
                    {
                        "file": raw_file,
                        "line_no": None,
                        "reason": "写后校验失败: " + "; ".join(validation_errors[:3]),
                        "restored": restore_ok,
                    }
                )
                continue

            written_files.append(str(raw_file))
            written_lines += len(changes)
            logger.info(
                "直接翻译写回完成 path=%s lines=%d",
                file_path,
                len(changes),
                extra={
                    "event": "renpy.direct_rpy.written",
                    "detail": {
                        "path": str(file_path),
                        "lines": sorted(changes),
                        "written_lines": len(changes),
                    },
                },
            )

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        result = {
            "written_files": written_files,
            "written_lines": written_lines,
            "backup_dir": str(backup_dir) if backup_dir is not None else None,
            "failed": failed,
            "restored": restored,
            "duration_ms": duration_ms,
        }
        logger.info(
            "直接翻译写回结束 files=%d lines=%d failed=%d restored=%s 耗时=%.3fms",
            len(written_files),
            written_lines,
            len(failed),
            restored,
            duration_ms,
            extra={
                "event": "renpy.direct_rpy.apply",
                "duration_ms": duration_ms,
                "detail": {
                    "written_files": len(written_files),
                    "written_lines": written_lines,
                    "failed": len(failed),
                    "restored": restored,
                    "backup_dir": str(backup_dir) if backup_dir else "",
                },
            },
        )
        return result


__all__ = ["apply_direct_rpy", "plan_direct_rpy"]
