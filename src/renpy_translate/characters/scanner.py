"""角色扫描：源码台词说话人、``Character`` 定义与 TL ``strings`` 姓名条目。

扫描来源：
- ``.rpy`` 源码里的台词说话人（``who "text"``、``renpy.say(who, "text")``）
- ``define x = Character("Name")`` / ``Dynamic Character`` 定义（含 ``define alias = x``）
- ``game/tl/<lang>`` 中 ``translate <lang> strings`` 的姓名条目（复用已有译名）

跳过 ``tl/``（仅读取其中的 strings 姓名条目）、``.renpy-translate/`` 与 ``backups/``。
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path

from ..core.logging import get_logger
from ..store.models import CharacterDraft

logger = get_logger("characters.scanner")

# 不是说话人的 Ren'Py 语句关键字（避免把 ``play music "x"`` 误判为说话人）
RESERVED_SPEAKERS: frozenset[str] = frozenset(
    {
        "add",
        "after",
        "and",
        "as",
        "assert",
        "async",
        "at",
        "audio",
        "await",
        "bar",
        "behind",
        "block",
        "button",
        "call",
        "camera",
        "centered",
        "class",
        "def",
        "default",
        "define",
        "del",
        "early",
        "elif",
        "else",
        "except",
        "extend",
        "finally",
        "fixed",
        "for",
        "frame",
        "from",
        "global",
        "grid",
        "has",
        "hbox",
        "hide",
        "hotspot",
        "if",
        "image",
        "imagebutton",
        "imagemap",
        "import",
        "in",
        "init",
        "input",
        "is",
        "jump",
        "key",
        "label",
        "lambda",
        "layer",
        "menu",
        "modal",
        "music",
        "new",
        "nonlocal",
        "not",
        "nvl",
        "old",
        "on",
        "onlayer",
        "or",
        "pass",
        "pause",
        "play",
        "predict",
        "python",
        "queue",
        "raise",
        "renpy",
        "return",
        "rpy",
        "scene",
        "screen",
        "show",
        "side",
        "sound",
        "stop",
        "style",
        "tag",
        "text",
        "textbutton",
        "timer",
        "transform",
        "translate",
        "try",
        "use",
        "vbar",
        "vbox",
        "vcentered",
        "viewport",
        "voice",
        "while",
        "window",
        "with",
        "yield",
        "zorder",
    }
)

# 被排除在源码扫描之外的特殊目录
EXCLUDED_DIRS: frozenset[str] = frozenset({"tl", ".renpy-translate", "backups"})

_SAY_IDENT_RE = re.compile(r"^([A-Za-z_]\w*)((?:\s+[@\-+]?\w+)*)\s+(?=[\"'])")
_DEFINE_RE = re.compile(
    r"^\s*define\s+([A-Za-z_]\w*)\s*=\s*(?:renpy\s*\.\s*character\s*\.\s*)?"
    r"(Character|Dynamic\s*c\s*haracter|Dynamic\s*Character)\s*\(",
    re.IGNORECASE,
)
_DEFINE_ALIAS_RE = re.compile(r"^\s*define\s+([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\s*(?:#.*)?$")
_RENPY_SAY_RE = re.compile(r"^renpy\s*\.\s*say\s*\(")
_STRINGS_BLOCK_RE = re.compile(r"^\s*translate\s+\S+\s+strings\s*:\s*$")
_OLD_RE = re.compile(r"^\s*old\s+")
_NEW_RE = re.compile(r"^\s*new\s+")

_MAX_SAMPLES = 3


# --------------------------------------------------------------------- 字符串字面量


def _decode_escapes(raw: str) -> str:
    """解码常见的字符串转义（``\\n`` / ``\\t`` / ``\\"`` 等）。"""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        nxt = raw[i + 1]
        mapping = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
        if nxt in mapping:
            out.append(mapping[nxt])
            i += 2
            continue
        out.append(nxt)
        i += 2
    return "".join(out)


def _scan_string(text: str, pos: int) -> tuple[str, int]:
    """扫描字符串字面量，返回 (解码后的值, 结束位置)。非法时抛 ``ValueError``。"""
    if pos >= len(text) or text[pos] not in "\"'":
        raise ValueError("此处不是字符串字面量")
    quote = text[pos]
    if text.startswith(quote * 3, pos):
        delim = quote * 3
        start = pos + 3
        i = start
        while i < len(text):
            if text[i] == "\\":
                i += 2
                continue
            if text.startswith(delim, i):
                return _decode_escapes(text[start:i]), i + 3
            i += 1
        raise ValueError("三引号字符串未闭合")
    start = pos + 1
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return _decode_escapes(text[start:i]), i + 1
        i += 1
    raise ValueError("字符串字面量未闭合")


def _split_call_args(inner: str) -> list[str]:
    """按顶层逗号切分函数调用实参。"""
    args: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch in "\"'":
            try:
                _, end = _scan_string(inner, i)
            except ValueError:
                break
            i = end
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(inner[start:i])
            start = i + 1
        i += 1
    tail = inner[start:]
    if tail.strip():
        args.append(tail)
    return [arg.strip() for arg in args if arg.strip()]


def _extract_literal(expr: str) -> str | None:
    """从表达式里取出第一个字符串字面量（支持 ``_("...")`` 包装）。"""
    expr = expr.strip()
    if not expr or expr == "None":
        return None
    for i, ch in enumerate(expr):
        if ch in "\"'":
            try:
                value, _end = _scan_string(expr, i)
            except ValueError:
                return None
            return value
    return None


def _find_matching_paren(text: str, lparen: int) -> int:
    """从 ``lparen`` 处的 ``(`` 开始找匹配的 ``)``，失败返回 -1。"""
    depth = 0
    i = lparen
    while i < len(text):
        ch = text[i]
        if ch in "\"'":
            try:
                _, i = _scan_string(text, i)
            except ValueError:
                return -1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return i if ch == ")" else -1
        i += 1
    return -1


# --------------------------------------------------------------------- 台词说话人


def _parse_renpy_say(stripped: str) -> dict[str, str] | None:
    """解析 ``renpy.say(who, what)`` 调用，返回 ``{speaker,speaker_kind,text}``。"""
    lparen = stripped.find("(")
    if lparen < 0:
        return None
    depth = 0
    i = lparen
    close = -1
    while i < len(stripped):
        ch = stripped[i]
        if ch in "\"'":
            try:
                _, i = _scan_string(stripped, i)
            except ValueError:
                return None
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                close = i
                break
        i += 1
    if close < 0:
        return None
    inner = stripped[lparen + 1 : close]
    who_expr: str | None = None
    what_expr: str | None = None
    positionals: list[str] = []
    for arg in _split_call_args(inner):
        if "=" in arg and not arg.lstrip().startswith(('"', "'")):
            key, _, value = arg.partition("=")
            key = key.strip()
            if key == "who":
                who_expr = value.strip()
            elif key == "what":
                what_expr = value.strip()
        else:
            positionals.append(arg)
    if who_expr is None and positionals:
        who_expr = positionals[0]
    if what_expr is None and len(positionals) > 1:
        what_expr = positionals[1]
    if who_expr is None:
        return None
    speaker_is_string = who_expr.strip().startswith(('"', "'"))
    if speaker_is_string:
        speaker = _extract_literal(who_expr) or ""
        speaker_kind = "string"
    else:
        raw = who_expr.strip()
        speaker = raw if re.match(r"^[A-Za-z_]\w*$", raw) else ""
        speaker_kind = "identifier"
    if not speaker or speaker in RESERVED_SPEAKERS:
        return None
    text = _extract_literal(what_expr) if what_expr else ""
    return {"speaker": speaker, "speaker_kind": speaker_kind, "text": text or ""}


def parse_say_lines(text: str) -> list[dict]:
    """从 ``.rpy`` 源码识别说话人台词行。

    支持 ``e "..."``、``e happy "..."``、``"Eileen" "..."`` 与
    ``renpy.say(e, "...")`` / ``renpy.say("Eileen", "...")``。
    返回 ``[{"line_no","speaker","speaker_kind","text"}]``；旁白与语句关键字不计入。
    """
    hits: list[dict] = []
    if not text:
        return hits
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _RENPY_SAY_RE.match(stripped):
            parsed = _parse_renpy_say(stripped)
            if parsed is not None:
                hits.append({"line_no": line_no, **parsed})
            continue
        if stripped[0] in "\"'":
            try:
                first, end = _scan_string(stripped, 0)
            except ValueError:
                continue
            j = end
            while j < len(stripped) and stripped[j].isspace():
                j += 1
            if j < len(stripped) and stripped[j] in "\"'":
                try:
                    second, _ = _scan_string(stripped, j)
                except ValueError:
                    continue
                if first.strip():
                    hits.append(
                        {
                            "line_no": line_no,
                            "speaker": first.strip(),
                            "speaker_kind": "string",
                            "text": second,
                        }
                    )
            continue
        match = _SAY_IDENT_RE.match(stripped)
        if match is None:
            continue
        speaker = match.group(1)
        if speaker in RESERVED_SPEAKERS:
            continue
        try:
            value, _ = _scan_string(stripped, match.end())
        except ValueError:
            continue
        hits.append(
            {
                "line_no": line_no,
                "speaker": speaker,
                "speaker_kind": "identifier",
                "text": value,
            }
        )
    return hits


# --------------------------------------------------------------------- Character 定义


def parse_character_defs(text: str) -> list[CharacterDraft]:
    """识别 ``define e = Character("Eileen")`` / ``Dynamic c haracter`` / ``define a = e``。"""
    drafts: list[CharacterDraft] = []
    if not text:
        return drafts
    defined: dict[str, CharacterDraft] = {}
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _DEFINE_RE.match(raw_line)
        if match is None:
            continue
        identifier = match.group(1)
        class_name = re.sub(r"\s+", "", match.group(2)).lower()
        kind = "dynamic" if class_name.startswith("dynamic") else "character"
        lparen = match.end() - 1
        close = _find_matching_paren(raw_line, lparen)
        if close < 0:
            continue
        inner = raw_line[lparen + 1 : close]
        name_expr: str | None = None
        for arg in _split_call_args(inner):
            key = None
            value = arg
            if "=" in arg and not arg.lstrip().startswith(('"', "'")):
                possible_key, _, possible_value = arg.partition("=")
                possible_key = possible_key.strip()
                if re.match(r"^[A-Za-z_]\w*$", possible_key):
                    key = possible_key
                    value = possible_value.strip()
            if key == "name":
                name_expr = value
                break
            if key is None and name_expr is None:
                name_expr = value
        if name_expr is None:
            continue
        src_name = _extract_literal(name_expr)
        if not src_name:
            continue
        draft = CharacterDraft(identifier=identifier, src_name=src_name, kind=kind)
        drafts.append(draft)
        defined[identifier] = draft
    # 第二遍：``define a = e`` 形式把已有角色定义为 alias
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _DEFINE_RE.match(raw_line) is not None:
            continue
        match = _DEFINE_ALIAS_RE.match(raw_line.rstrip())
        if match is None:
            continue
        alias_ident, target = match.group(1), match.group(2)
        if alias_ident in defined or target not in defined:
            continue
        base = defined[target]
        alias = CharacterDraft(
            identifier=alias_ident, src_name=base.src_name, kind="alias", aliases=[target]
        )
        drafts.append(alias)
        defined[alias_ident] = alias
    return drafts


# --------------------------------------------------------------------- TL strings


def parse_strings_names(tl_dir: Path | str | None) -> list[tuple[str, str]]:
    """读取 ``tl`` 目录下 ``translate <lang> strings`` 块的非空 ``old``/``new`` 对。"""
    if tl_dir is None:
        return []
    root = Path(tl_dir)
    if not root.is_dir():
        return []
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*.rpy")):
        if not path.is_file():
            continue
        try:
            raw = path.read_bytes()
            text = (
                raw.decode("utf-8-sig") if raw.startswith(b"\xef\xbb\xbf") else raw.decode("utf-8")
            )
        except (OSError, UnicodeDecodeError):
            logger.exception(
                "读取 TL 文件失败，跳过",
                extra={"event": "characters.strings.read_failed", "detail": {"path": str(path)}},
            )
            continue
        in_strings = False
        pending_old: str | None = None
        for raw_line in text.splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if _STRINGS_BLOCK_RE.match(raw_line):
                in_strings = True
                pending_old = None
                continue
            if not raw_line[:1].isspace():
                in_strings = False
                pending_old = None
                continue
            if not in_strings:
                continue
            old_match = _OLD_RE.match(raw_line)
            if old_match is not None:
                try:
                    pending_old, _ = _scan_string(raw_line, old_match.end())
                except ValueError:
                    pending_old = None
                continue
            new_match = _NEW_RE.match(raw_line)
            if new_match is not None:
                try:
                    value, _ = _scan_string(raw_line, new_match.end())
                except ValueError:
                    pending_old = None
                    continue
                old = (pending_old or "").strip()
                new = value.strip()
                pending_old = None
                if old and new and (old, new) not in seen:
                    seen.add((old, new))
                    pairs.append((old, new))
    return pairs


# --------------------------------------------------------------------- 扫描合并


def _draft_evidence(draft: CharacterDraft) -> dict:
    """取得（并规范化）角色草稿上的证据字典。"""
    if not isinstance(draft.evidence, dict):
        draft.evidence = {}
    draft.evidence.setdefault("count", 0)
    draft.evidence.setdefault("files", [])
    draft.evidence.setdefault("samples", [])
    return draft.evidence


def _draft(identifier: str, src_name: str, kind: str) -> CharacterDraft:
    return CharacterDraft(
        identifier=identifier,
        src_name=src_name or identifier,
        kind=kind,
        aliases=[],
        evidence={"count": 0, "files": [], "samples": []},
    )


def _record_occurrence(draft: CharacterDraft, rel_file: str, sample: str | None) -> None:
    evidence = _draft_evidence(draft)
    evidence["count"] = int(evidence.get("count", 0)) + 1
    files = evidence["files"]
    if rel_file and rel_file not in files:
        files.append(rel_file)
    samples = evidence["samples"]
    snippet = (sample or "").strip()
    if snippet and snippet not in samples and len(samples) < _MAX_SAMPLES:
        samples.append(snippet)


def _merge_def(drafts: OrderedDict[str, CharacterDraft], draft: CharacterDraft) -> None:
    existing = drafts.get(draft.identifier)
    if existing is None:
        merged = _draft(draft.identifier, draft.src_name, draft.kind)
        merged.aliases = [a for a in draft.aliases if a]
        drafts[draft.identifier] = merged
        return
    if draft.src_name and (not existing.src_name or existing.src_name == existing.identifier):
        existing.src_name = draft.src_name
    if draft.kind in ("character", "dynamic") and existing.kind not in ("character", "dynamic"):
        existing.kind = draft.kind
    for alias in draft.aliases:
        if alias and alias not in existing.aliases:
            existing.aliases.append(alias)


def _iter_source_files(game_root: Path) -> Iterable[Path]:
    files = []
    for path in game_root.rglob("*.rpy"):
        if not path.is_file():
            continue
        parts = path.relative_to(game_root).parts
        if any(part in EXCLUDED_DIRS for part in parts[:-1]):
            continue
        files.append(path)
    files.sort(key=lambda p: p.relative_to(game_root).as_posix())
    return files


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    return raw.decode("utf-8-sig") if raw.startswith(b"\xef\xbb\xbf") else raw.decode("utf-8")


def scan_characters(game_dir: Path | str, tl_dir: Path | str | None = None) -> list[CharacterDraft]:
    """扫描角色并合并定义、台词与 strings 姓名条目。

    ``game_dir`` 可以是包含 ``game/`` 的项目根目录，也可以直接是 ``game`` 目录；
    ``tl_dir`` 缺省时尝试读取 ``game/tl`` 下的全部 strings 条目（只读姓名）。
    """
    root = Path(game_dir)
    game_root = root / "game" if (root / "game").is_dir() else root
    drafts: OrderedDict[str, CharacterDraft] = OrderedDict()
    files = list(_iter_source_files(game_root)) if game_root.is_dir() else []
    for path in files:
        try:
            text = _read_text(path)
        except (OSError, UnicodeDecodeError):
            logger.exception(
                "读取源码文件失败，跳过",
                extra={"event": "characters.scan.read_failed", "detail": {"path": str(path)}},
            )
            continue
        rel = path.relative_to(game_root).as_posix()
        for draft in parse_character_defs(text):
            _merge_def(drafts, draft)
            _record_occurrence(drafts[draft.identifier], rel, None)
        for hit in parse_say_lines(text):
            speaker = str(hit.get("speaker") or "").strip()
            if not speaker or speaker in RESERVED_SPEAKERS or speaker == "extend":
                continue
            existing = drafts.get(speaker)
            if existing is None:
                existing = _draft(speaker, speaker, "say")
                drafts[speaker] = existing
            _record_occurrence(existing, rel, str(hit.get("text") or ""))

    # strings 姓名条目：挂到草稿证据上，供角色卡生成参考
    if tl_dir is not None:
        names = parse_strings_names(tl_dir)
    else:
        default_tl = game_root / "tl"
        names = parse_strings_names(default_tl) if default_tl.is_dir() else []
    for old, new in names:
        for draft in drafts.values():
            if old in (draft.src_name, draft.identifier):
                _draft_evidence(draft).setdefault("strings_dst", new)

    result = list(drafts.values())
    logger.info(
        "角色扫描完成",
        extra={
            "event": "characters.scan",
            "detail": {
                "game_dir": str(game_root),
                "files": len(files),
                "characters": len(result),
                "strings_names": len(names),
            },
        },
    )
    return result
