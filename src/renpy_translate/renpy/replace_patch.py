"""old/new 运行时替换补丁（HOOK 翻译）。

- ``build_replace_plan``：合并两类来源，生成替换配对：
  1. TL 目录中带 ``replace-only`` 标记且已翻译（``old != new``）的 strings 条目；
  2. 独立补漏译文（``tl/miss/miss_ready_replace.rpy``、``tl/miss_ready_replace.rpy``
     及旧版 ``.txt``）。
  同一原文对应多个不同译文时记为冲突并整条跳过；补充抽取来源优先于独立补漏。
- ``write_replace_script``：渲染 ``translate <lang> python:`` 块，安装包裹
  ``config.replace_text`` 的替换函数（先调用旧 Hook，再按原文从长到短 ``str.replace``，
  并避免重复包裹自身 Hook）。默认先备份已有补丁，原子写并删除旧 ``.rpyc``。
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from ..core import context
from ..core.errors import ToolError
from ..core.logging import get_logger
from .escapes import decode_escapes
from .parser import parse_tl_file

logger = get_logger("renpy.replace_patch")

MISS_DIR = "miss"
MISS_RPY = "miss_ready_replace.rpy"
LEGACY_MISS_TXT = "miss_ready_replace.txt"
HOOK_FILENAME = "replace_text_auto.rpy"
BACKUP_DIR_NAME = "backups"
REPLACE_ONLY_MARKERS = ("renpybox: replace-only", "renpy-translate: replace-only")

_IGNORED_FILES = frozenset(
    {
        "replace_text_auto.rpy",
        "set_default_language_at_startup.rpy",
    }
)
_REPLACE_MARKER_RE = re.compile(
    r"^#\s*(?:renpybox|renpy-translate)\s*:\s*replace-only\s*$", re.IGNORECASE
)
_LOCATION_COMMENT_RE = re.compile(r"^#\s*game[/\\].*:\d+(?:-\d+)?\s*$")
_SKIP_PARTS = frozenset({"miss", "_filtered_suspicious", "backups"})


# --------------------------------------------------------------------------- 词法工具


def _read_quoted(text: str, pos: int) -> tuple[int, str, str] | None:
    """读取从 ``pos`` 开始的字符串字面量，返回 ``(结束位置, 原始内容, 引号)``。"""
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
        i += 1
    return None


def _parse_old_new_line(line: str) -> tuple[str, str] | None:
    """解析一行 ``old "原文"`` / ``new "译文"``，返回 ``(关键字, 解码值)``。"""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    match = re.match(r"^(old|new)\s+", stripped)
    if match is None:
        return None
    keyword = match.group(1)
    pos = match.end()
    while pos < len(stripped) and stripped[pos] in " \t":
        pos += 1
    quoted = _read_quoted(stripped, pos)
    if quoted is None:
        return None
    end, raw, _quote = quoted
    rest = stripped[end:].strip()
    if rest and not rest.startswith("#"):
        return None
    return keyword, decode_escapes(raw)


def _has_replace_only_marker(lines: list[str], old_line_no: int) -> bool:
    """判断 1-based old 行号紧邻上方是否有 replace-only 标记。

    向上跳过空行与 ``# game/...:行号`` 位置注释；支持
    ``# renpybox: replace-only`` 与 ``# renpy-translate: replace-only`` 两种标记。
    """
    cursor = old_line_no - 2
    while cursor >= 0:
        stripped = lines[cursor].strip()
        if not stripped or _LOCATION_COMMENT_RE.match(stripped):
            cursor -= 1
            continue
        return bool(_REPLACE_MARKER_RE.match(stripped))
    return False


def _dedupe_with_conflicts(
    pairs: list[tuple[str, str]],
) -> tuple[dict[str, str], int]:
    """按原文去重，同一原文出现不同译文时记冲突并整条跳过。"""
    mapping: dict[str, str] = {}
    conflicts: set[str] = set()
    for original, translation in pairs:
        if not original or not translation or original == translation:
            continue
        if original in conflicts:
            continue
        previous = mapping.get(original)
        if previous is None:
            mapping[original] = translation
        elif previous != translation:
            conflicts.add(original)
            mapping.pop(original, None)
    return mapping, len(conflicts)


# --------------------------------------------------------------------------- 计划构建


def collect_translated_old_new_pairs(
    tl_dir: Path | str,
    *,
    marked_only: bool = True,
    language: str | None = None,
) -> tuple[list[tuple[str, str]], int]:
    """收集 TL 目录中已翻译的 strings old/new。

    返回 ``(按原文从长到短排序的配对, 冲突数)``。``marked_only=True`` 时只收集
    带 replace-only 标记的条目。
    """
    root = Path(tl_dir)
    if not root.is_dir():
        return [], 0
    wanted = str(language or "").strip().casefold()
    mapping: dict[str, str] = {}
    conflicts: set[str] = set()
    files = sorted(
        root.rglob("*.rpy"),
        key=lambda path: path.relative_to(root).as_posix().casefold(),
    )
    for path in files:
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        dir_parts = {part.casefold() for part in relative.parts[:-1]}
        if dir_parts & _SKIP_PARTS:
            continue
        if any(part.startswith(".") for part in relative.parts[:-1]):
            continue
        name = path.name.casefold()
        if name.startswith("miss_ready_replace") or name in _IGNORED_FILES:
            continue
        try:
            text = path.read_bytes().decode("utf-8-sig", errors="replace")
            lines = text.splitlines()
            doc = parse_tl_file(path)
        except Exception as exc:  # noqa: BLE001 - 损坏文件跳过并记录
            logger.warning(
                "读取 TL 文件 old/new 失败 path=%s error=%s",
                path,
                exc,
                extra={
                    "event": "renpy.replace_patch.read_failed",
                    "detail": {"path": str(path), "error": str(exc)},
                },
            )
            continue
        for block in doc.blocks:
            if block.kind != "STRINGS":
                continue
            if wanted and block.lang.casefold() != wanted:
                continue
            for entry in block.entries:
                old_line_no = entry.template_line_no
                if old_line_no is None:
                    continue
                if marked_only and not _has_replace_only_marker(lines, int(old_line_no)):
                    continue
                original = entry.src
                translation = entry.dst
                if not original or not translation or original == translation:
                    continue
                if original in conflicts:
                    continue
                previous = mapping.get(original)
                if previous is None:
                    mapping[original] = translation
                elif previous != translation:
                    conflicts.add(original)
                    mapping.pop(original, None)
    pairs = sorted(mapping.items(), key=lambda item: (-len(item[0]), item[0]))
    return pairs, len(conflicts)


def _resolve_miss_path(tl_dir: Path) -> Path | None:
    """按优先级寻找独立补漏译文文件（rpy 优先，其次旧版 txt）。"""
    candidates = [
        tl_dir / MISS_DIR / MISS_RPY,
        tl_dir / MISS_RPY,
        tl_dir / MISS_DIR / LEGACY_MISS_TXT,
        tl_dir / LEGACY_MISS_TXT,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def parse_miss_rpy(tl_dir: Path | str) -> list[tuple[str, str]]:
    """读取独立补漏译文（``miss_ready_replace.rpy`` / ``.txt``）中已翻译的 old/new。"""
    root = Path(tl_dir)
    miss_path = _resolve_miss_path(root)
    if miss_path is None:
        return []
    try:
        content = miss_path.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError as exc:
        logger.warning(
            "读取补漏文件失败 path=%s error=%s",
            miss_path,
            exc,
            extra={
                "event": "renpy.replace_patch.miss_read_failed",
                "detail": {"path": str(miss_path), "error": str(exc)},
            },
        )
        return []
    lines = content.splitlines()
    pairs: list[tuple[str, str]] = []
    index = 0
    while index < len(lines):
        parsed = _parse_old_new_line(lines[index])
        if parsed is not None and parsed[0] == "old":
            cursor = index + 1
            while cursor < len(lines):
                stripped = lines[cursor].strip()
                if not stripped or stripped.startswith("#"):
                    cursor += 1
                    continue
                break
            if cursor < len(lines):
                new_parsed = _parse_old_new_line(lines[cursor])
                if new_parsed is not None and new_parsed[0] == "new":
                    original = parsed[1]
                    translation = new_parsed[1]
                    if original and translation and original != translation:
                        pairs.append((original, translation))
                    index = cursor + 1
                    continue
        index += 1
    return pairs


def _resolve_tl_dir(game_dir: Path | str, lang: str, tl_dir: Path | str | None) -> Path:
    """解析 TL 目录：显式传入优先，否则按游戏根或 ``game/`` 目录推断。"""
    if tl_dir is not None:
        return Path(tl_dir).expanduser().resolve()
    base = Path(game_dir).expanduser().resolve()
    game_sub = base / "game"
    content_dir = game_sub if game_sub.is_dir() else base
    return (content_dir / "tl" / lang).resolve()


def build_replace_plan(
    game_dir: Path | str,
    lang: str,
    tl_dir: Path | str | None = None,
) -> dict[str, Any]:
    """合并两类来源生成运行时替换计划。

    返回：``{output_path, pairs, old_new_count, supplement_count, conflict_count,
    total_count}``；``pairs`` 每项为 ``[old, new]``，按原文长度从长到短排序。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    lang_clean = str(lang or "chinese").strip() or "chinese"
    with context.bind(trace_id):
        resolved_tl = _resolve_tl_dir(game_dir, lang_clean, tl_dir)
        old_new_pairs, old_new_conflicts = collect_translated_old_new_pairs(
            resolved_tl, marked_only=True, language=lang_clean
        )
        old_new_map = dict(old_new_pairs)
        raw_supplement = parse_miss_rpy(resolved_tl)
        supplement_map, extra_conflicts = _dedupe_with_conflicts(raw_supplement)
        supplement_map = {
            original: translation
            for original, translation in supplement_map.items()
            if original and translation and original != translation
        }

        # 补充抽取来源（带 replace-only 标记的 TL）优先于独立补漏
        combined = dict(supplement_map)
        combined.update(old_new_map)
        pairs_raw = sorted(combined.items(), key=lambda item: (-len(item[0]), item[0]))
        output_path = (resolved_tl / HOOK_FILENAME).resolve()
        supplement_count = sum(1 for original in supplement_map if original not in old_new_map)
        conflict_count = old_new_conflicts + extra_conflicts
        pairs = [[original, translation] for original, translation in pairs_raw]
        result = {
            "output_path": str(output_path),
            "pairs": pairs,
            "old_new_count": len(old_new_map),
            "supplement_count": supplement_count,
            "conflict_count": conflict_count,
            "total_count": len(pairs),
        }
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        logger.info(
            "构建 old/new 替换计划完成 pairs=%d old_new=%d supplement=%d conflicts=%d 耗时=%.3fms",
            result["total_count"],
            result["old_new_count"],
            result["supplement_count"],
            result["conflict_count"],
            duration_ms,
            extra={
                "event": "renpy.replace_patch.plan",
                "duration_ms": duration_ms,
                "detail": {
                    "tl_dir": str(resolved_tl),
                    "old_new_count": result["old_new_count"],
                    "supplement_count": result["supplement_count"],
                    "conflict_count": result["conflict_count"],
                    "total_count": result["total_count"],
                },
            },
        )
        return result


# --------------------------------------------------------------------------- 脚本生成


def _normalize_pairs(pairs: Any) -> list[tuple[str, str]]:
    """过滤空译文/同译文并去重，按原文长度降序排列。"""
    mapping: dict[str, str] = {}
    if not pairs:
        return []
    for pair in pairs:
        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
            original, translation = pair[0], pair[1]
        else:
            continue
        if not isinstance(original, str) or not isinstance(translation, str):
            continue
        if not original or not translation or original == translation:
            continue
        mapping[original] = translation
    return sorted(mapping.items(), key=lambda item: (-len(item[0]), item[0]))


def _render_replace_script(pairs: list[tuple[str, str]], lang: str) -> str:
    """渲染 ``translate <lang> python:`` 运行时替换脚本正文。"""
    pair_lines: list[str] = []
    for original, translation in pairs:
        pair_lines.append("            (" + repr(original) + ", " + repr(translation) + "),")
    if not pair_lines:
        pair_lines.append("            # 无可用替换条目")
    lines = [
        "# Auto-generated replace_text hook",
        "# -*- coding: utf-8 -*-",
        "# 由 renpy-translate 生成：按原文从长到短做运行时字符串替换",
        "",
        f"translate {lang} python:",
        "",
        "    def _rat_install_replace_text():",
        "        _rat_pairs = [",
        *pair_lines,
        "        ]",
        '        _rat_previous = getattr(config, "replace_text", None)',
        "        _rat_seen = set()",
        '        while getattr(_rat_previous, "_rat_auto_hook", False):',
        "            if id(_rat_previous) in _rat_seen:",
        "                _rat_previous = None",
        "                break",
        "            _rat_seen.add(id(_rat_previous))",
        '            _rat_previous = getattr(_rat_previous, "_rat_previous", None)',
        "",
        "        def _rat_replace_text(text, _previous=_rat_previous, _pairs=_rat_pairs):",
        "            if callable(_previous):",
        "                text = _previous(text)",
        "            if not isinstance(text, str):",
        "                return text",
        "            for _old, _new in _pairs:",
        "                if _old and _old in text:",
        "                    text = text.replace(_old, _new)",
        "            return text",
        "",
        "        _rat_replace_text._rat_auto_hook = True",
        "        _rat_replace_text._rat_previous = _rat_previous",
        "        config.replace_text = _rat_replace_text",
        "",
        "    _rat_install_replace_text()",
        "    del _rat_install_replace_text",
        "",
    ]
    return "\n".join(lines)


def _backup_existing_replace_hook(output_path: Path, backup_dir: Path) -> Path | None:
    """备份已有补丁为 ``replace_text_auto_before_old_new_<时间>.rpy.txt``。"""
    output = Path(output_path)
    if not output.is_file():
        return None
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup = directory / f"replace_text_auto_before_old_new_{stamp}.rpy.txt"
    suffix = 1
    while backup.exists():
        backup = directory / f"replace_text_auto_before_old_new_{stamp}_{suffix}.rpy.txt"
        suffix += 1
    shutil.copy2(output, backup)
    return backup


def write_replace_script(
    output_path: Path | str,
    pairs: Any,
    *,
    lang: str = "schinese",
    tl_dir: Path | str | None = None,
    backup: bool = True,
) -> Path:
    """生成或覆盖 ``replace_text_auto.rpy``。

    - 已有补丁默认先备份到 ``backups/replace_text_auto_before_old_new_<时间>.rpy.txt``
    - 原子写并删除旧 ``.rpyc``；写失败回滚到备份或删除新建文件
    - ``pairs`` 为空：存在旧补丁（含 ``.rpyc``）时备份并删除；完全没有旧补丁时抛
      ``OLD_NEW_TRANSLATION_NOT_FOUND``
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    output = Path(output_path)
    lang_clean = str(lang or "chinese").strip() or "chinese"
    normalized = _normalize_pairs(pairs)
    script = _render_replace_script(normalized, lang_clean)
    with context.bind(trace_id):
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            existed = output.is_file()
            original_bytes = output.read_bytes() if existed else None
            backup_root = (Path(tl_dir) if tl_dir is not None else output.parent) / BACKUP_DIR_NAME
            backup_path: Path | None = None

            if not normalized:
                compiled = output.with_suffix(".rpyc")
                if existed or compiled.exists():
                    if backup and existed:
                        backup_path = _backup_existing_replace_hook(output, backup_root)
                    output.unlink(missing_ok=True)
                    compiled.unlink(missing_ok=True)
                    logger.info(
                        "已清理没有补充译文支撑的旧 replace_text 补丁 path=%s backup=%s",
                        output,
                        backup_path or "",
                        extra={
                            "event": "renpy.replace_patch.cleanup",
                            "detail": {
                                "output_path": str(output),
                                "backup_path": str(backup_path) if backup_path else "",
                            },
                        },
                    )
                    return output
                raise ToolError(
                    "OLD_NEW_TRANSLATION_NOT_FOUND",
                    "当前语言目录没有找到已翻译的补充抽取条目",
                )

            if backup and existed:
                backup_path = _backup_existing_replace_hook(output, backup_root)
            temp = output.with_name(output.name + ".tmp")
            try:
                with open(temp, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(script)
                    handle.flush()
                    os.fsync(handle.fileno())
                temp.replace(output)
                compiled = output.with_suffix(".rpyc")
                if compiled.exists():
                    compiled.unlink()
            except Exception:
                try:
                    if temp.exists():
                        temp.unlink()
                except OSError:
                    pass
                # 写失败回滚到备份或删除新建文件
                try:
                    if backup_path is not None and backup_path.is_file():
                        shutil.copy2(backup_path, output)
                    elif original_bytes is not None:
                        output.write_bytes(original_bytes)
                    elif not existed and output.exists():
                        output.unlink()
                except OSError:
                    logger.exception("回滚 replace_text_auto 失败 path=%s", output)
                logger.exception(
                    "写入 replace_text_auto 失败 path=%s pairs=%d",
                    output,
                    len(normalized),
                )
                raise
        except ToolError:
            raise
        except OSError as exc:
            logger.exception("写入运行时替换补丁失败 path=%s", output)
            raise ToolError(
                "WRITEBACK_FAILED", f"写入运行时替换补丁失败: {output}（{exc}）"
            ) from exc

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        logger.info(
            "写入运行时替换补丁完成 path=%s pairs=%d backup=%s 耗时=%.3fms",
            output,
            len(normalized),
            backup_path or "",
            duration_ms,
            extra={
                "event": "renpy.replace_patch.write",
                "duration_ms": duration_ms,
                "detail": {
                    "output_path": str(output),
                    "lines": len(script.splitlines()),
                    "pair_count": len(normalized),
                    "backup_path": str(backup_path) if backup_path else "",
                    "language": lang_clean,
                },
            },
        )
        return output


__all__ = [
    "BACKUP_DIR_NAME",
    "HOOK_FILENAME",
    "REPLACE_ONLY_MARKERS",
    "build_replace_plan",
    "collect_translated_old_new_pairs",
    "parse_miss_rpy",
    "write_replace_script",
]
