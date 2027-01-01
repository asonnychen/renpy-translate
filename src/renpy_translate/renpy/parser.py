"""Ren'Py TL 文件解析器：识别 translate 块、模板行/目标行与 old/new 配对。"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from pathlib import Path

from ..core.errors import ToolError
from ..core.logging import get_logger
from .escapes import decode_escapes
from .models import (
    ParseError,
    TlBlock,
    TlDocument,
    TlEntry,
    TlStatement,
    TlString,
)

logger = get_logger("renpy.parser")

_HEADER_RE = re.compile(r"^translate\s+([A-Za-z_][A-Za-z0-9_]*)\s+([^\s:#]+)\s*:\s*(?:#.*)?$")
# 位置元注释：``# game/script.rpy:12``、``# script.rpy:4``、``# game/tl/x.rpy:5-9``
# 要求带脚本扩展名，避免把 ``# e "Hello"`` 这类模板注释误判为元注释
_LOCATION_META_RE = re.compile(
    r"^#\s*[\w./\\-]+\.(?:rpy|rpym|rpyc|rpymc|py)\s*:\s*\d+(?:-\d+)?\s*$",
    re.IGNORECASE,
)
_TODO_META_RE = re.compile(r"^#\s*TODO\b", re.IGNORECASE)
_RENPY_SAY_RE = re.compile(r"renpy\s*\.\s*say\s*\(")
_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
# 说话人属性（image attributes）：允许 ``2tsblp`` 这类数字开头的属性名与 ``@`` / ``-`` / ``+`` 前缀
_ATTR_RE = re.compile(r"^(?:@|[-+])?[A-Za-z0-9_]\w*$")
_LABEL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
_OLD_NEW_RE = re.compile(r"^(old|new)\s+")


# --------------------------------------------------------------------------- 词法工具


def _scan_string(text: str, pos: int) -> TlString:
    """从 ``pos`` 扫描一个字符串字面量，未闭合或非法时抛 ``ParseError``。"""
    if pos >= len(text) or text[pos] not in "\"'":
        raise ParseError("此处不是字符串字面量")
    quote_char = text[pos]
    if text.startswith(quote_char * 3, pos):
        delim = quote_char * 3
        content_start = pos + 3
        i = content_start
        while i < len(text):
            if text[i] == "\\":
                i += 2
                continue
            if text.startswith(delim, i):
                raw = text[content_start:i]
                return TlString(
                    start=pos,
                    end=i + 3,
                    content_start=content_start,
                    content_end=i,
                    quote=delim,
                    raw=raw,
                    value=decode_escapes(raw),
                )
            i += 1
        raise ParseError("三引号字符串未闭合")
    content_start = pos + 1
    i = content_start
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote_char:
            raw = text[content_start:i]
            return TlString(
                start=pos,
                end=i + 1,
                content_start=content_start,
                content_end=i,
                quote=quote_char,
                raw=raw,
                value=decode_escapes(raw),
            )
        i += 1
    raise ParseError("字符串字面量未闭合（缺少右引号）")


def _strip_comment(text: str) -> str:
    """去掉字符串之外的行内 ``#`` 注释，保留前缀偏移不变。"""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            return text[:i]
        if ch in "\"'":
            try:
                lit = _scan_string(text, i)
            except ParseError:
                return text
            i = lit.end
            continue
        i += 1
    return text


def _scan_literals(code: str) -> list[TlString]:
    """扫描整行中的所有字符串字面量（按出现顺序）。"""
    literals: list[TlString] = []
    i = 0
    n = len(code)
    while i < n:
        if code[i] in "\"'":
            lit = _scan_string(code, i)
            literals.append(lit)
            i = lit.end
            continue
        i += 1
    return literals


def _make_skeleton(code: str, literals: list[TlString]) -> str:
    """生成结构骨架：把字面量替换为 ``<STR>`` 并去掉全部空白。"""
    parts: list[str] = []
    pos = 0
    for lit in literals:
        parts.append(code[pos : lit.start])
        parts.append("<STR>")
        pos = lit.end
    parts.append(code[pos:])
    return re.sub(r"\s+", "", "".join(parts))


def _check_brackets(code: str) -> None:
    """检查一行代码（不含注释）中字符串之外的括号是否配对。"""
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    i = 0
    n = len(code)
    while i < n:
        ch = code[i]
        if ch in "\"'":
            lit = _scan_string(code, i)
            i = lit.end
            continue
        if ch in "([{":
            stack.append(ch)
        elif ch in ")]}":
            if not stack or stack[-1] != pairs[ch]:
                raise ParseError(f"括号不匹配: {ch}")
            stack.pop()
        i += 1
    if stack:
        raise ParseError(f"括号未闭合: {''.join(stack)}")


def _split_args(code: str, lparen: int) -> list[tuple[int, int]]:
    """从 ``(`` 位置解析调用实参，返回各实参在 ``code`` 中的偏移区间。"""
    depth = 0
    i = lparen
    n = len(code)
    arg_start = lparen + 1
    spans: list[tuple[int, int]] = []

    def _push(start: int, end: int) -> None:
        while start < end and code[start].isspace():
            start += 1
        while end > start and code[end - 1].isspace():
            end -= 1
        if start < end:
            spans.append((start, end))

    while i < n:
        ch = code[i]
        if ch in "\"'":
            lit = _scan_string(code, i)
            i = lit.end
            continue
        if ch in "([{":
            depth += 1
            i += 1
            continue
        if ch in ")]}":
            depth -= 1
            if depth < 0:
                raise ParseError("括号不匹配")
            if depth == 0:
                if ch != ")":
                    raise ParseError("括号不匹配")
                _push(arg_start, i)
                return spans
            i += 1
            continue
        if ch == "," and depth == 1:
            _push(arg_start, i)
            arg_start = i + 1
        i += 1
    raise ParseError("括号未闭合（renpy.say 缺少右括号）")


def _split_keyword(code: str, start: int, end: int) -> tuple[str, int, int] | None:
    """若实参是 ``name=value`` 形式，返回 (name, value_start, value_end)。"""
    depth = 0
    i = start
    while i < end:
        ch = code[i]
        if ch in "\"'":
            lit = _scan_string(code, i)
            i = lit.end
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "=" and depth == 0:
            prev = code[i - 1] if i > start else ""
            nxt = code[i + 1] if i + 1 < end else ""
            if prev in "=!<>" or nxt == "=":
                i += 1
                continue
            name = code[start:i].strip()
            if not name or not _IDENT_RE.match(name):
                return None
            vs = i + 1
            while vs < end and code[vs].isspace():
                vs += 1
            ve = end
            while ve > vs and code[ve - 1].isspace():
                ve -= 1
            return name, vs, ve
        i += 1
    return None


def _literal_from_span(code: str, start: int, end: int) -> TlString:
    """把整段区间解析为单个字符串字面量。"""
    if start >= end or code[start] not in "\"'":
        raise ParseError("此处需要字符串字面量")
    lit = _scan_string(code, start)
    if lit.end != end:
        raise ParseError("字符串字面量后存在多余内容")
    return lit


# --------------------------------------------------------------------------- 语句解析


def _parse_renpy_say(code: str, lparen: int) -> TlStatement:
    """解析 ``renpy.say(who, what, ...)`` 调用。"""
    spans = _split_args(code, lparen)
    positional: list[tuple[int, int]] = []
    keywords: dict[str, tuple[int, int]] = {}
    for start, end in spans:
        kw = _split_keyword(code, start, end)
        if kw is not None:
            name, vs, ve = kw
            keywords[name] = (vs, ve)
        else:
            positional.append((start, end))

    who_span = keywords.get("who")
    if who_span is None and positional:
        who_span = positional[0]
    what_span = keywords.get("what")
    if what_span is None and len(positional) > 1:
        what_span = positional[1]
    if what_span is None:
        raise ParseError("renpy.say 缺少台词参数")
    dialogue = _literal_from_span(code, what_span[0], what_span[1])

    speaker_kind = "none"
    speaker: str | None = None
    speaker_literal: TlString | None = None
    if who_span is not None:
        ws, we = who_span
        if ws < we and code[ws] in "\"'":
            speaker_literal = _literal_from_span(code, ws, we)
            speaker_kind = "string"
            speaker = speaker_literal.value
        else:
            raw = code[ws:we].strip()
            if raw and raw != "None":
                speaker_kind = "identifier"
                speaker = raw

    literals = _scan_literals(code)
    return TlStatement(
        kind="renpy_say",
        speaker_kind=speaker_kind,
        speaker=speaker,
        speaker_literal=speaker_literal,
        dialogue=dialogue,
        literals=literals,
        skeleton=_make_skeleton(code, literals),
    )


def _parse_say(code: str, start: int) -> TlStatement:
    """解析 ``e "..."`` / ``"说话人" "对白"`` / 叙述者独白。"""
    i = start
    n = len(code)
    if i < n and code[i] in "\"'":
        first = _scan_string(code, i)
        j = first.end
        while j < n and code[j].isspace():
            j += 1
        if j < n and code[j] in "\"'":
            second = _scan_string(code, j)
            speaker_kind = "string"
            speaker: str | None = first.value
            speaker_literal: TlString | None = first
            dialogue = second
        else:
            speaker_kind = "none"
            speaker = None
            speaker_literal = None
            dialogue = first
    else:
        quote_pos = -1
        j = i
        while j < n:
            if code[j] in "\"'":
                quote_pos = j
                break
            j += 1
        if quote_pos < 0:
            raise ParseError("未找到字符串字面量")
        prefix = code[i:quote_pos].strip()
        tokens = prefix.split()
        if not tokens or not _IDENT_RE.match(tokens[0]):
            raise ParseError(f"无法识别的语句前缀: {prefix[:40]}")
        for token in tokens[1:]:
            if not _ATTR_RE.match(token):
                raise ParseError(f"无法识别的语句前缀: {prefix[:40]}")
        speaker_kind = "identifier"
        speaker = tokens[0]
        speaker_literal = None
        dialogue = _scan_string(code, quote_pos)

    literals = _scan_literals(code)
    return TlStatement(
        kind="say",
        speaker_kind=speaker_kind,
        speaker=speaker,
        speaker_literal=speaker_literal,
        dialogue=dialogue,
        literals=literals,
        skeleton=_make_skeleton(code, literals),
    )


def parse_statement(code: str) -> TlStatement:
    """解析一条 say / renpy.say 语句；失败抛 ``ParseError``。"""
    stripped_code = _strip_comment(code)
    stripped = stripped_code.strip()
    if not stripped:
        raise ParseError("空语句")
    _check_brackets(stripped_code)
    start = len(stripped_code) - len(stripped_code.lstrip())
    match = _RENPY_SAY_RE.match(stripped_code, start)
    if match is not None:
        return _parse_renpy_say(stripped_code, match.end() - 1)
    return _parse_say(stripped_code, start)


# --------------------------------------------------------------------------- 块解析


def _classify_block(name: str) -> str:
    """按块名分类：strings / python / label / other。"""
    if name == "strings":
        return "STRINGS"
    if name == "python":
        return "PYTHON"
    if _LABEL_NAME_RE.match(name):
        return "LABEL"
    return "OTHER"


def _is_meta_comment(stripped: str) -> bool:
    """位置注释 ``# game/xxx.rpy:12`` 与 ``# TODO:`` 属于元注释。"""
    return bool(_LOCATION_META_RE.match(stripped) or _TODO_META_RE.match(stripped))


def _make_label_entry(
    template_line_no: int,
    template_stmt: TlStatement,
    target_line_no: int,
    target_stmt: TlStatement,
) -> TlEntry:
    """由模板语句与目标语句生成 LABEL 块条目。"""
    name_src: str | None = None
    name_dst: str | None = None
    if template_stmt.speaker_kind == "string" and template_stmt.speaker_literal is not None:
        name_src = template_stmt.speaker_literal.value
        if target_stmt.speaker_kind == "string" and target_stmt.speaker_literal is not None:
            name_dst = target_stmt.speaker_literal.value
    elif template_stmt.speaker_kind == "identifier":
        name_src = template_stmt.speaker
    return TlEntry(
        block_kind="LABEL",
        role="DIALOGUE",
        line_no=target_line_no,
        template_line_no=template_line_no,
        src=template_stmt.dialogue.value,
        dst=target_stmt.dialogue.value,
        name_src=name_src,
        name_dst=name_dst,
        speaker=template_stmt.speaker,
        speaker_kind=template_stmt.speaker_kind,
        template_skeleton=template_stmt.skeleton,
        target_skeleton=target_stmt.skeleton,
        template_literal_count=len(template_stmt.literals),
        target_literal_count=len(target_stmt.literals),
        target_literal=target_stmt.dialogue,
    )


def _parse_strings_line(
    line: str,
    line_no: int,
    doc: TlDocument,
    block: TlBlock,
    pending_old: tuple[int, TlString] | None,
) -> tuple[int, TlString] | None:
    """解析 strings 块的一行 old/new，返回新的待配对 old。"""
    code = _strip_comment(line)
    stripped_code = code.strip()
    match = _OLD_NEW_RE.match(stripped_code)
    if match is None:
        doc.errors.append(f"第 {line_no} 行: strings 块中出现无法识别的语句: {stripped_code[:60]}")
        return pending_old
    keyword = match.group(1)

    def _fail(message: str) -> tuple[int, TlString] | None:
        doc.errors.append(message)
        if keyword == "new":
            # 格式错误的 new 终止当前配对，避免与后续 new 错配
            return None
        if pending_old is not None:
            doc.errors.append(f"第 {pending_old[0]} 行: old 缺少对应的 new")
        return None

    code_start = len(code) - len(code.lstrip())
    lit_start = code_start + match.end()
    while lit_start < len(code) and code[lit_start] in " \t":
        lit_start += 1
    if lit_start >= len(code) or code[lit_start] not in "\"'":
        return _fail(f"第 {line_no} 行: {keyword} 后缺少字符串字面量")
    try:
        literal = _scan_string(code, lit_start)
    except ParseError as exc:
        return _fail(f"第 {line_no} 行: 无法解析 {keyword} 语句: {exc}")
    after = code[literal.end :].strip()
    if after:
        return _fail(f"第 {line_no} 行: {keyword} 语句字符串后存在多余内容: {after[:40]}")

    if keyword == "old":
        if pending_old is not None:
            doc.errors.append(f"第 {pending_old[0]} 行: old 缺少对应的 new")
        return line_no, literal

    if pending_old is None:
        doc.errors.append(f"第 {line_no} 行: new 缺少对应的 old")
        return None
    old_line_no, old_literal = pending_old
    block.entries.append(
        TlEntry(
            block_kind="STRINGS",
            role="STRING",
            line_no=line_no,
            template_line_no=old_line_no,
            src=old_literal.value,
            dst=literal.value,
            template_skeleton="old<STR>",
            target_skeleton="new<STR>",
            template_literal_count=1,
            target_literal_count=1,
            target_literal=literal,
        )
    )
    return None


def _parse_tl_text_inner(text: str) -> TlDocument:
    """解析主循环（不负责日志）。"""
    lines = text.splitlines()
    doc = TlDocument()
    current: TlBlock | None = None
    pending_templates: list[tuple[int, TlStatement | None]] = []
    pending_old: tuple[int, TlString] | None = None
    skip_indented = False

    def finalize_block(end_line: int) -> None:
        nonlocal current, pending_templates, pending_old
        if current is None:
            return
        for tpl_line, tpl_stmt in pending_templates:
            if tpl_stmt is not None:
                doc.errors.append(f"第 {tpl_line} 行: 模板行缺少目标语句")
        pending_templates.clear()
        if pending_old is not None:
            doc.errors.append(f"第 {pending_old[0]} 行: old 缺少对应的 new")
            pending_old = None
        current.end_line = max(current.end_line, end_line)
        current = None

    i = 0
    total = len(lines)
    while i < total:
        line = lines[i]
        line_no = i + 1
        stripped = line.strip()
        indented = bool(line) and line[0] in " \t"

        if skip_indented:
            if not stripped or indented:
                i += 1
                continue
            skip_indented = False

        if not indented:
            if not stripped:
                i += 1
                continue
            if stripped.startswith("#"):
                i += 1
                continue
            if stripped.startswith("translate"):
                if current is not None:
                    finalize_block(line_no - 1)
                match = _HEADER_RE.match(stripped)
                if match is None:
                    doc.errors.append(
                        f"第 {line_no} 行: 无法解析的 translate 块头: {stripped[:80]}"
                    )
                    skip_indented = True
                    i += 1
                    continue
                lang, name = match.group(1), match.group(2)
                block = TlBlock(
                    kind=_classify_block(name),
                    lang=lang,
                    name=name,
                    header_line_no=line_no,
                    start_line=line_no,
                    end_line=line_no,
                )
                doc.blocks.append(block)
                current = block
                i += 1
                continue
            # 其他顶层 Ren'Py 语句合法，忽略并关闭当前块
            if current is not None:
                finalize_block(line_no - 1)
            i += 1
            continue

        # 以下为缩进行
        if current is None:
            i += 1
            continue
        current.end_line = line_no
        if not stripped:
            i += 1
            continue
        if current.kind in ("PYTHON", "OTHER"):
            i += 1
            continue

        if stripped.startswith("#"):
            if _is_meta_comment(stripped):
                i += 1
                continue
            if current.kind == "STRINGS":
                i += 1
                continue
            # LABEL 块：尝试识别模板行
            content = stripped[1:].strip()
            if not content:
                i += 1
                continue
            # 不含引号的模板行（如 `# nvl clear`）也要登记：模板与目标按出现顺序一一配对，
            # 否则目标行 `nvl clear` 会错拿对话的模板，导致紧随其后的对话报"缺少模板行"。
            # 块内所有非元注释行都是模板行，连续多行时不能只看下一行是否为代码
            if not any(q in content for q in ('"', "'")):
                pending_templates.append((line_no, None))
                i += 1
                continue
            try:
                statement = parse_statement(content)
            except ParseError as exc:
                doc.errors.append(f"第 {line_no} 行: 无法解析模板语句: {exc}")
                i += 1
                continue
            pending_templates.append((line_no, statement))
            i += 1
            continue

        if current.kind == "STRINGS":
            pending_old = _parse_strings_line(line, line_no, doc, current, pending_old)
            i += 1
            continue

        # LABEL 块的目标代码行
        if re.match(r"^(old|new)\b", stripped):
            doc.errors.append(f"第 {line_no} 行: LABEL 块中出现 old/new 语句")
            pending_templates.clear()
            i += 1
            continue
        if not pending_templates:
            doc.errors.append(f"第 {line_no} 行: 目标语句缺少模板行: {stripped[:60]}")
            i += 1
            continue
        template_line_no, template_stmt = pending_templates.pop(0)
        try:
            target_stmt = parse_statement(line)
        except ParseError as exc:
            # 目标行不含引号（如 `nvl clear`、`pause`）：非对话语句，与占位模板配对后跳过
            if not any(q in stripped for q in ('"', "'")):
                if template_stmt is not None:
                    doc.errors.append(f"第 {template_line_no} 行: 模板行缺少目标语句")
                i += 1
                continue
            doc.errors.append(f"第 {line_no} 行: 无法解析目标语句: {exc}")
            i += 1
            continue
        # 目标行不含字符串字面量：与占位模板配对后跳过，不产生条目
        if not target_stmt.literals:
            if template_stmt is not None:
                doc.errors.append(f"第 {template_line_no} 行: 模板行缺少目标语句")
            i += 1
            continue
        if template_stmt is None:
            doc.errors.append(f"第 {line_no} 行: 目标语句缺少模板行: {stripped[:60]}")
            i += 1
            continue
        if len(template_stmt.literals) != len(target_stmt.literals):
            doc.errors.append(
                f"第 {line_no} 行: 目标语句与模板的字符串字面量数量不一致"
                f"（模板 {len(template_stmt.literals)}，目标 {len(target_stmt.literals)}）"
            )
        elif template_stmt.skeleton != target_stmt.skeleton:
            doc.errors.append(
                f"第 {line_no} 行: 目标语句与模板结构不一致"
                f"（模板 {template_stmt.skeleton}，目标 {target_stmt.skeleton}）"
            )
        current.entries.append(
            _make_label_entry(template_line_no, template_stmt, line_no, target_stmt)
        )
        i += 1

    finalize_block(total)
    return doc


# --------------------------------------------------------------------------- 对外接口


def parse_tl_text(text: str) -> TlDocument:
    """解析 TL 文本；无法解析的语句记入 ``document.errors`` 并跳过，不抛异常。"""
    started = time.perf_counter()
    try:
        doc = _parse_tl_text_inner(text)
    except Exception:
        logger.exception("解析 TL 文本异常 text_len=%d", len(text))
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "解析 TL 文本完成 blocks=%d entries=%d errors=%d 耗时=%.3fms",
        doc.block_count,
        doc.entry_count,
        len(doc.errors),
        duration_ms,
        extra={
            "event": "renpy.parse",
            "duration_ms": duration_ms,
            "detail": {
                "text_len": len(text),
                "blocks": doc.block_count,
                "entries": doc.entry_count,
                "errors": len(doc.errors),
            },
        },
    )
    if doc.errors:
        logger.warning(
            "TL 解析发现 %d 处问题: %s",
            len(doc.errors),
            "; ".join(doc.errors[:5]),
            extra={
                "event": "renpy.parse.warning",
                "detail": {"errors": doc.errors[:20]},
            },
        )
    return doc


def parse_tl_file(path: Path | str) -> TlDocument:
    """读取并解析 TL 文件（UTF-8，兼容 BOM）。"""
    file_path = Path(path)
    started = time.perf_counter()
    try:
        raw = file_path.read_bytes()
        text = raw.decode("utf-8-sig")
        doc = parse_tl_text(text)
        doc.path = str(file_path)
    except Exception:
        logger.exception("解析 TL 文件失败 path=%s", file_path)
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "解析 TL 文件完成 path=%s bytes=%d blocks=%d entries=%d errors=%d 耗时=%.3fms",
        file_path,
        len(raw),
        doc.block_count,
        doc.entry_count,
        len(doc.errors),
        duration_ms,
        extra={
            "event": "renpy.parse_file",
            "duration_ms": duration_ms,
            "detail": {
                "path": str(file_path),
                "bytes": len(raw),
                "blocks": doc.block_count,
                "entries": doc.entry_count,
                "errors": len(doc.errors),
            },
        },
    )
    return doc


def iter_tl_files(tl_dir: Path | str) -> Iterator[Path]:
    """按相对 POSIX 路径稳定排序遍历 ``tl_dir`` 下所有 ``.rpy`` 文件。"""
    root = Path(tl_dir)
    if not root.is_dir():
        logger.error("遍历 TL 目录失败：目录不存在 tl_dir=%s", root)
        raise ToolError("TL_DIR_NOT_FOUND", f"TL 目录不存在: {root}", {"tl_dir": str(root)})
    files = sorted(
        (path for path in root.rglob("*") if path.is_file() and path.suffix.lower() == ".rpy"),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    logger.debug(
        "遍历 TL 目录完成 tl_dir=%s files=%d",
        root,
        len(files),
        extra={
            "event": "renpy.iter_tl_files",
            "detail": {"tl_dir": str(root), "files": len(files)},
        },
    )
    return iter(files)
