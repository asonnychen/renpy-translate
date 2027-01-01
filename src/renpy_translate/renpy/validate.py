"""TL 文本校验：引号/括号闭合、old/new 配对、结构一致与保护结构未被破坏。

保护结构的提取与比较统一来自 :mod:`renpy_translate.renpy.protect`，
本模块只做重新导出（:func:`extract_protected`），不复制正则。
"""

from __future__ import annotations

import time

from ..core.logging import get_logger
from .models import ParseError
from .parser import parse_tl_text
from .protect import extract_protected, protected_equal

logger = get_logger("renpy.validate")

__all__ = ["extract_protected", "validate_tl_text"]


def _scan_syntax(text: str) -> list[str]:
    """逐行扫描整份文本：字符串外的括号配对与字符串字面量闭合。"""
    errors: list[str] = []
    lines = text.splitlines()
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[tuple[str, int]] = []
    triple: str | None = None
    triple_line = 0

    for line_no, line in enumerate(lines, start=1):
        i = 0
        n = len(line)
        while i < n:
            if triple is not None:
                # 处于跨行三引号字符串内，寻找结束定界符
                if line[i] == "\\":
                    i += 2
                    continue
                if line.startswith(triple, i):
                    i += 3
                    triple = None
                    continue
                i += 1
                continue
            ch = line[i]
            if ch == "#":
                break
            if ch in "\"'":
                if line.startswith(ch * 3, i):
                    end = i + 3
                    while end < n:
                        if line[end] == "\\":
                            end += 2
                            continue
                        if line.startswith(ch * 3, end):
                            break
                        end += 1
                    if end >= n:
                        triple = ch * 3
                        triple_line = line_no
                        i = n
                        continue
                    i = end + 3
                    continue
                j = i + 1
                closed = False
                while j < n:
                    if line[j] == "\\":
                        j += 2
                        continue
                    if line[j] == ch:
                        closed = True
                        j += 1
                        break
                    j += 1
                if not closed:
                    errors.append(f"第 {line_no} 行: 字符串字面量未闭合（缺少右引号）")
                    i = n
                    break
                i = j
                continue
            if ch in "([{":
                stack.append((ch, line_no))
            elif ch in ")]}":
                if not stack or stack[-1][0] != pairs[ch]:
                    errors.append(f"第 {line_no} 行: 括号不匹配: {ch}")
                else:
                    stack.pop()
            i += 1

    if triple is not None:
        errors.append(f"第 {triple_line} 行: 三引号字符串未闭合")
    for opener, line_no in stack:
        errors.append(f"第 {line_no} 行: 括号未闭合: {opener}")
    return errors


def _validate_protected(entry_src: str, entry_dst: str, line_no: int) -> list[str]:
    """比较原文与译文的保护结构集合与顺序。"""
    if not entry_dst:
        return []
    if not protected_equal(entry_src, entry_dst):
        return [
            f"第 {line_no} 行: 保护结构不一致"
            f"（原文 {extract_protected(entry_src)}，译文 {extract_protected(entry_dst)}）"
        ]
    return []


def validate_tl_text(text: str) -> list[str]:
    """校验写回后的 TL 文本能否被 Ren'Py 正常加载。

    返回错误描述列表，空列表表示通过。检查项：
    - 引号闭合与括号配对；
    - 每个 ``old`` 有对应 ``new``，模板行与目标行成对；
    - ``new`` 与模板语句结构一致（字符串字面量数量与骨架一致）；
    - 插值、文本标签与 ``%`` 格式符未被破坏。
    """
    started = time.perf_counter()
    errors: list[str] = []
    try:
        doc = parse_tl_text(text)
        errors.extend(doc.errors)
        for block in doc.blocks:
            for entry in block.entries:
                errors.extend(_validate_protected(entry.src, entry.dst, entry.line_no))
                if entry.name_src and entry.name_dst:
                    errors.extend(
                        _validate_protected(entry.name_src, entry.name_dst, entry.line_no)
                    )
    except ParseError as exc:
        errors.append(f"解析失败: {exc}")
    except Exception as exc:  # 兜底：校验函数不应把异常抛给调用方
        logger.exception("校验 TL 文本时发生未预期异常")
        errors.append(f"校验异常: {type(exc).__name__}: {exc}")
    errors.extend(_scan_syntax(text))
    unique_errors = list(dict.fromkeys(errors))
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "校验 TL 文本完成 errors=%d 耗时=%.3fms",
        len(unique_errors),
        duration_ms,
        extra={
            "event": "renpy.validate",
            "duration_ms": duration_ms,
            "detail": {"errors": len(unique_errors), "samples": unique_errors[:5]},
        },
    )
    if unique_errors:
        logger.warning(
            "TL 校验未通过：%s",
            "; ".join(unique_errors[:5]),
            extra={
                "event": "renpy.validate.warning",
                "detail": {"errors": unique_errors[:20]},
            },
        )
    return unique_errors
