"""源码字符串扫描与补充 TL 生成（源码翻译方式）。

- ``scan_source_strings``：扫描 ``game/`` 下源码里的 UI 文本、菜单选项、输入与提示，
  以及（aggressive 模式）其他字符串字面量，跳过已被 TL 覆盖的字符串、仅作为对话
  出现的文本、资源路径、占位符与代码标识符。
- ``write_supplement_tl``：把未覆盖条目写成 ``game/tl/<lang>/<相对源码路径>.rpy``，
  内容带 ``# renpy-translate: replace-only`` 标记与 old/new 配对（初始 new 等于 old）。
  **不修改 ``game/*.rpy``**；写入后删除同名 ``.rpyc``。
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path, PurePosixPath
from typing import Any

from ..core import context, paths
from ..core.errors import ToolError
from ..core.logging import get_logger
from .escapes import decode_escapes, encode_escapes
from .parser import parse_tl_file
from .validate import validate_tl_text

logger = get_logger("renpy.source_scan")

REPLACE_ONLY_MARKER = "renpy-translate: replace-only"
LEGACY_REPLACE_ONLY_MARKER = "renpybox: replace-only"
SUPPLEMENT_MODES: tuple[str, ...] = ("precise", "aggressive")

# 字符串字面量：三引号 / 单双引号，支持反斜杠转义与反斜杠续行
_STR_PAT = (
    r'"""(?:\\.|\\\n|"{1,2}|[^\\"])*?"""'
    r"|'''(?:\\.|\\\n|'{1,2}|[^\\'])*?'''"
    r'|"(?:\\.|\\\n|[^\\"])*"'
    r"|'(?:\\.|\\\n|[^\\'])*'"
)
_UI_RE = re.compile(r"\b(?P<kw>text|textbutton|label)\s+[uU]?(?P<lit>" + _STR_PAT + r")")
_INPUT_RE = re.compile(r"\brenpy\.input\s*\(\s*[uU]?(?P<lit>" + _STR_PAT + r")")
_NOTIFY_RE = re.compile(r"\brenpy\.notify\s*\(\s*[uU]?(?P<lit>" + _STR_PAT + r")")
_MENU_RE = re.compile(
    r"""^\s*(?P<q>["'])(?P<text>(?:\\.|(?!(?P=q)).)*)(?P=q)"""
    r"""\s*(?:\([^)]*\))?\s*(?:if\s+.+?)?\s*:\s*$"""
)
_DIALOGUE_RE = re.compile(r"""^\s*(?:[A-Za-z_]\w*(?:\s+[-@+\w]+)*\s+)?(?:["']|renpy\.say\s*\()""")

_SKIP_EXTENSIONS = (
    "mp3",
    "wav",
    "ogg",
    "opus",
    "m4a",
    "flac",
    "aac",
    "wma",
    "mp4",
    "mkv",
    "webm",
    "avi",
    "mov",
    "wmv",
    "flv",
    "png",
    "jpg",
    "jpeg",
    "webp",
    "bmp",
    "gif",
    "tga",
    "dds",
    "psd",
    "ico",
    "svg",
    "ttf",
    "otf",
    "woff",
    "woff2",
    "rpa",
    "rpyc",
    "rpy",
    "json",
    "xml",
    "yaml",
    "yml",
    "txt",
    "csv",
    "ini",
    "cfg",
)
_RESOURCE_RE = re.compile(
    r"^[\w\-. ]+\.(?:" + "|".join(_SKIP_EXTENSIONS) + r")$",
    re.IGNORECASE,
)
_PATH_PREFIXES = (
    "images/",
    "audio/",
    "music/",
    "sound/",
    "video/",
    "gui/",
    "fonts/",
)
_PURE_PUNCT_RE = re.compile(r"^[\d\s.,+\-:;%$#@!?*/\\()[\]{}]+$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOTTED_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]")
_TAG_RE = re.compile(r"\{[^{}]*\}")
_PLACEHOLDER_RE = re.compile(r"\[[^\[\]]*\]")
_UI_KEYWORDS = {
    "start",
    "save",
    "load",
    "settings",
    "options",
    "config",
    "pref",
    "yes",
    "no",
    "ok",
    "back",
    "return",
    "skip",
    "auto",
    "menu",
    "history",
    "gallery",
    "about",
    "quit",
    "continue",
    "retry",
    "next",
    "previous",
    "exit",
    "resume",
    "language",
    "help",
    "pause",
    "new",
    "game",
    "main",
    "title",
    "music",
    "sound",
    "voice",
    "play",
    "stop",
    "on",
    "off",
}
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

# TL 覆盖扫描时跳过的文件（独立补漏与补丁不属于普通 strings 翻译）
_COVERAGE_SKIP_PARTS = frozenset({"miss", "_filtered_suspicious", "backups"})
_COVERAGE_IGNORED_FILES = frozenset(
    {"replace_text_auto.rpy", "set_default_language_at_startup.rpy"}
)


# --------------------------------------------------------------------------- 文本判断


def _contains_cjk(text: str) -> bool:
    """判断文本中是否包含中日韩字符。"""
    return _CJK_RE.search(text) is not None


def should_skip_text(text: str | None) -> bool:
    """判断文本是否应跳过抽取（资源名、路径、占位符、代码标识符、纯符号等）。"""
    candidate = str(text or "").strip()
    if not candidate:
        return True
    lower = candidate.lower()
    if _RESOURCE_RE.match(candidate):
        return True
    if any(
        snippet in lower for snippet in (".png", ".jpg", ".mp3", ".ogg", ".webp", ".ttf", ".otf")
    ):
        return True
    if "/" in lower or "\\" in lower or re.match(r"^[a-z]:[\\/]", lower):
        if any(prefix in lower for prefix in _PATH_PREFIXES) or re.search(
            r"[\\/][^\\/]+\.[a-z0-9]{1,5}", lower
        ):
            return True
        if lower.startswith(("/", "./", "../", "~/", "\\")):
            return True
    if re.search(r"\b(?:persistent|store|config|renpy)\.[\w.]+\b", candidate):
        return True
    temp = _TAG_RE.sub("", candidate)
    temp = _PLACEHOLDER_RE.sub("", temp)
    temp = temp.replace(r"\[", "[").replace(r"\]", "]").strip()
    if not temp:
        return True
    if _PURE_PUNCT_RE.match(temp):
        return True
    if (temp.startswith("[") and temp.endswith("]")) or (
        temp.startswith("{") and temp.endswith("}")
    ):
        if "{/" not in temp and " " not in temp:
            return True
    has_cjk = _contains_cjk(temp)
    if not has_cjk:
        has_alpha = any(ch.isalpha() for ch in temp)
        if not has_alpha:
            return True
        if temp.lower() in _UI_KEYWORDS:
            return False
        has_upper = any(ch.isupper() for ch in temp)
        if " " not in temp:
            if "_" in temp:
                return True
            if _IDENT_RE.match(temp):
                if temp.isupper() and len(temp) <= 4:
                    return True
                if temp.islower() and len(temp) > 8:
                    return True
                if len(temp) > 1 and any(ch.isupper() for ch in temp[1:]):
                    return True
            if _DOTTED_RE.match(temp):
                return True
        elif not has_upper and not has_cjk:
            return False
    return False


# --------------------------------------------------------------------------- 词法工具


def _read_quoted(text: str, pos: int) -> tuple[int, str, str] | None:
    """读取从 ``pos`` 开始的单行字符串字面量。

    返回 ``(结束位置, 原始内容, 引号)``；未闭合或跨行时返回 ``None``。
    """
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


def _indent_of(body: str) -> str:
    """取行首缩进（空格或制表符）。"""
    stripped = body.lstrip(" \t")
    return body[: len(body) - len(stripped)]


def _make_skeleton(body: str, lit_start: int, lit_end: int, quote: str) -> dict[str, Any]:
    """构建字面量骨架：记录缩进、引号、前缀与后缀，便于只替换字面量。"""
    return {
        "indent": _indent_of(body),
        "quote": quote,
        "prefix": body[:lit_start],
        "suffix": body[lit_end:],
        "line": body,
    }


def _make_entry(
    *,
    rel_file: str,
    line_no: int,
    kind: str,
    value: str,
    body: str,
    lit_start: int,
    lit_end: int,
    quote: str,
    covered: bool = False,
) -> dict[str, Any]:
    """构造扫描条目。"""
    return {
        "file": rel_file,
        "line_no": line_no,
        "kind": kind,
        "src": value,
        "skeleton": _make_skeleton(body, lit_start, lit_end, quote),
        "covered": covered,
    }


# --------------------------------------------------------------------------- 路径处理


def _resolve_layout(game_dir: Path | str) -> tuple[Path, Path]:
    """解析目录布局，返回 ``(基准目录, game 内容目录)``。

    兼容两种传参：传入游戏根（含 ``game/`` 子目录）或直接传入 ``game/`` 内容目录。
    返回的基准目录是调用方传入并解析后的路径，用于生成相对路径。
    """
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


def _iter_source_files(content_dir: Path, tl_dir: Path | None = None) -> list[Path]:
    """遍历源码 ``.rpy`` 文件，跳过 TL、缓存、备份与隐藏目录。"""
    files: list[Path] = []
    tl_resolved: Path | None = None
    if tl_dir is not None:
        try:
            tl_resolved = tl_dir.resolve()
        except OSError:
            tl_resolved = tl_dir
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
        if tl_resolved is not None and paths.is_within(path, tl_resolved):
            continue
        name = path.name.lower()
        if name in _BUILTIN_UI_FILES or name in _SKIP_FILES:
            continue
        if path.parent.name.lower() == "base_box":
            continue
        files.append(path)
    return files


def _content_relative_entry(base: Path, content_dir: Path, raw_file: str) -> str:
    """把条目里的 ``file`` 归一化为相对 ``content_dir`` 的 POSIX 路径。"""
    raw = str(raw_file or "").replace("\\", "/").strip()
    if not raw:
        raise ToolError("INVALID_ARGUMENT", "条目的 file 不能为空")
    pp = PurePosixPath(raw)
    if pp.is_absolute():
        try:
            resolved = Path(raw).resolve()
        except OSError as exc:
            raise ToolError("INVALID_ARGUMENT", f"路径无法解析: {raw}（{exc}）") from exc
        if not paths.is_within(resolved, content_dir):
            raise ToolError(
                "PATH_OUTSIDE_PROJECT",
                f"路径超出游戏目录: {raw}",
                {"root": str(content_dir), "path": str(resolved)},
            )
        return resolved.relative_to(content_dir.resolve()).as_posix()
    candidates: list[list[str]] = []
    parts = list(pp.parts)
    if parts and parts[0].lower() == "game":
        candidates.append(parts[1:])
    candidates.append(parts)
    for cand_parts in candidates:
        if not cand_parts or any(part in ("..", "") for part in cand_parts):
            continue
        rel = "/".join(cand_parts)
        target = (content_dir / rel).resolve()
        if paths.is_within(target, content_dir.resolve()):
            return target.relative_to(content_dir.resolve()).as_posix()
    raise ToolError(
        "PATH_OUTSIDE_PROJECT",
        f"路径超出游戏目录: {raw}",
        {"root": str(content_dir), "path": raw},
    )


# --------------------------------------------------------------------------- 覆盖检测


def collect_covered_strings(tl_dir: Path | str | None, lang: str) -> set[str]:
    """收集 TL 目录中当前语言的 strings 原文（old），用于判断是否已覆盖。"""
    covered: set[str] = set()
    if tl_dir is None:
        return covered
    root = Path(tl_dir)
    if not root.is_dir():
        return covered
    wanted = str(lang or "").strip().casefold()
    for path in sorted(
        root.rglob("*.rpy"),
        key=lambda item: item.relative_to(root).as_posix().casefold(),
    ):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        dir_parts = {part.casefold() for part in relative.parts[:-1]}
        if dir_parts & _COVERAGE_SKIP_PARTS:
            continue
        if any(part.startswith(".") for part in relative.parts[:-1]):
            continue
        name = path.name.casefold()
        if name.startswith("miss_ready_replace") or name in _COVERAGE_IGNORED_FILES:
            continue
        try:
            doc = parse_tl_file(path)
        except Exception as exc:  # noqa: BLE001 - 单个损坏文件跳过
            logger.warning(
                "读取 TL 文件失败，覆盖检测跳过 path=%s error=%s",
                path,
                exc,
                extra={
                    "event": "renpy.source_scan.coverage_read_failed",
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
                if entry.src:
                    covered.add(entry.src)
    return covered


# --------------------------------------------------------------------------- 精确扫描


def _extract_precise_line(
    body: str, code: str, line_no: int, rel_file: str
) -> list[dict[str, Any]]:
    """从单行源码中提取 precise 类候选（UI、输入、通知、菜单选项）。"""
    hits: list[dict[str, Any]] = []

    def add(kind: str, lit_start: int, parsed: tuple[int, str, str]) -> None:
        lit_end, raw, quote = parsed
        value = decode_escapes(raw)
        if not value.strip():
            return
        value = value.strip()
        hits.append(
            _make_entry(
                rel_file=rel_file,
                line_no=line_no,
                kind=kind,
                value=value,
                body=body,
                lit_start=lit_start,
                lit_end=lit_end,
                quote=quote,
            )
        )

    menu_match = _MENU_RE.match(code)
    if menu_match is not None:
        q_start = menu_match.start("q")
        parsed = _read_quoted(code, q_start)
        if parsed is not None and parsed[0] <= len(code):
            add("menu", q_start, parsed)

    for match in _UI_RE.finditer(code):
        lit_start = match.start("lit")
        parsed = _read_quoted(code, lit_start)
        if parsed is not None:
            add(match.group("kw"), lit_start, parsed)

    for match in _INPUT_RE.finditer(code):
        lit_start = match.start("lit")
        parsed = _read_quoted(code, lit_start)
        if parsed is not None:
            add("input", lit_start, parsed)

    for match in _NOTIFY_RE.finditer(code):
        lit_start = match.start("lit")
        parsed = _read_quoted(code, lit_start)
        if parsed is not None:
            add("notify", lit_start, parsed)

    return hits


def _is_dialogue_line(body: str) -> bool:
    """判断一行是否属于对话语句（用于 aggressive 模式跳过仅作为对话的文本）。"""
    stripped = body.strip()
    if not stripped or stripped.startswith("#"):
        return False
    code = _strip_comment(body)
    if not code.strip():
        return False
    if _MENU_RE.match(code):
        return False
    if _UI_RE.search(code) or _INPUT_RE.search(code) or _NOTIFY_RE.search(code):
        return False
    if code.rstrip().endswith(":"):
        return False
    return bool(_DIALOGUE_RE.match(body))


def _scan_all_literals(text: str) -> list[dict[str, Any]]:
    """扫描源码全部字符串字面量（跳过注释），返回含行号与位置的字面量列表。"""
    results: list[dict[str, Any]] = []
    i = 0
    n = len(text)
    line_no = 1
    line_start = 0
    while i < n:
        ch = text[i]
        if ch == "\n":
            line_no += 1
            i += 1
            line_start = i
            continue
        if ch == "#":
            end = text.find("\n", i)
            if end < 0:
                break
            i = end
            continue
        if ch not in "\"'":
            i += 1
            continue
        quote_char = ch
        start_line = line_no
        start_col = i - line_start
        if text.startswith(quote_char * 3, i):
            delim = quote_char * 3
            j = i + 3
            raw_start = j
            closed = False
            while j < n:
                if text[j] == "\\":
                    if j + 1 < n and text[j + 1] == "\n":
                        line_no += 1
                        line_start = j + 2
                    j += 2
                    continue
                if text.startswith(delim, j):
                    raw = text[raw_start:j]
                    end_col = j + 3 - line_start
                    end_line = line_no
                    j += 3
                    closed = True
                    break
                if text[j] == "\n":
                    line_no += 1
                    line_start = j + 1
                j += 1
            if not closed:
                raw = text[raw_start:]
                end_line = line_no
                end_col = n - line_start
                j = n
            results.append(
                {
                    "value": decode_escapes(raw.replace("\\\n", "")),
                    "line_no": start_line,
                    "end_line": end_line,
                    "start_col": start_col,
                    "end_col": end_col,
                    "quote": delim,
                }
            )
            i = j
            continue
        j = i + 1
        raw_start = j
        closed = False
        end_line = line_no
        end_col = start_col
        while j < n:
            if text[j] == "\\":
                if j + 1 < n and text[j + 1] == "\n":
                    line_no += 1
                    line_start = j + 2
                j += 2
                continue
            if text[j] == quote_char:
                raw = text[raw_start:j]
                end_col = j + 1 - line_start
                end_line = line_no
                j += 1
                closed = True
                break
            if text[j] == "\n":
                raw = text[raw_start:j]
                end_line = line_no
                end_col = j - line_start
                break
            j += 1
        else:
            raw = text[raw_start:]
            end_col = n - line_start
        if closed:
            value = decode_escapes(raw)
        else:
            # 未闭合的字面量按行截断，避免吞掉后续代码
            value = decode_escapes(raw)
        results.append(
            {
                "value": value,
                "line_no": start_line,
                "end_line": end_line,
                "start_col": start_col,
                "end_col": end_col,
                "quote": quote_char,
            }
        )
        i = j
    return results


def _literal_body_and_span(
    text: str, lines: list[str], item: dict[str, Any]
) -> tuple[str, int, int] | None:
    """把字面量位置转换为所在行正文与行内偏移。"""
    line_no = int(item["line_no"])
    if line_no < 1 or line_no > len(lines):
        return None
    body = lines[line_no - 1]
    start = int(item["start_col"])
    if int(item["end_line"]) != line_no:
        return None
    end = int(item["end_col"])
    if start < 0 or end > len(body) or end < start:
        return None
    return body, start, end


# --------------------------------------------------------------------------- 对外接口


def scan_source_strings(
    game_dir: Path | str,
    tl_dir: Path | str | None,
    lang: str,
    *,
    mode: str = "precise",
) -> list[dict[str, Any]]:
    """扫描源码里未被 TL 覆盖的字符串。

    参数：
    - ``game_dir``：游戏根（含 ``game/``）或直接 ``game/`` 内容目录
    - ``tl_dir``：``game/tl/<lang>``，用于判断已覆盖原文
    - ``lang``：目标语言
    - ``mode``：``precise``（text / textbutton / label / renpy.input / renpy.notify / 菜单选项）
      或 ``aggressive``（额外扫描源码字符串字面量）

    返回条目：``[{file, line_no, kind, src, skeleton, covered}]``。
    已被 TL ``strings`` 覆盖的原文同样返回并标记 ``covered=True``；
    调用方按 ``covered`` 过滤出真正需要补充抽取的条目。
    """
    started = time.perf_counter()
    normalized_mode = str(mode or "").strip().lower()
    if normalized_mode not in SUPPLEMENT_MODES:
        raise ToolError(
            "INVALID_ARGUMENT",
            f"不支持的扫描模式: {mode}",
            {"allowed": list(SUPPLEMENT_MODES)},
        )
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id):
        base, content_dir = _resolve_layout(game_dir)
        tl_root: Path | None = None
        if tl_dir is not None:
            tl_root = Path(tl_dir)
        covered = collect_covered_strings(tl_root, lang)
        files = _iter_source_files(content_dir, tl_root)
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()

        # 第一轮：precise 命中优先，保证同一文本的 kind 与位置取精确扫描结果
        precise_results: list[dict[str, Any]] = []
        aggressive_candidates: list[tuple[Path, str, list[str]]] = []
        for path in files:
            rel_file = path.resolve().relative_to(base).as_posix()
            try:
                text = path.read_bytes().decode("utf-8-sig", errors="replace")
            except OSError as exc:
                logger.warning(
                    "读取源码文件失败 path=%s error=%s",
                    path,
                    exc,
                    extra={
                        "event": "renpy.source_scan.read_failed",
                        "detail": {"path": str(path), "error": str(exc)},
                    },
                )
                continue
            lines = text.splitlines()
            for index, raw_line in enumerate(lines, start=1):
                body = raw_line
                stripped = body.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                code = _strip_comment(body)
                if not code.strip():
                    continue
                precise_results.extend(_extract_precise_line(body, code, index, rel_file))
            if normalized_mode == "aggressive":
                aggressive_candidates.append((path, text, lines))

        for item in precise_results:
            value = str(item["src"]).strip()
            if not value or value in seen:
                continue
            if should_skip_text(value):
                continue
            seen.add(value)
            item["src"] = value
            item["covered"] = value in covered
            entries.append(item)

        if normalized_mode == "aggressive":
            for path, text, lines in aggressive_candidates:
                rel_file = path.resolve().relative_to(base).as_posix()
                for literal in _scan_all_literals(text):
                    value = str(literal["value"]).strip()
                    if not value or value in seen:
                        continue
                    line_no = int(literal["line_no"])
                    if 1 <= line_no <= len(lines) and _is_dialogue_line(lines[line_no - 1]):
                        continue
                    # 多行字面量（三引号跨行）不进入补充 TL，避免骨架无法定位
                    if int(literal["end_line"]) != line_no:
                        continue
                    span = _literal_body_and_span(text, lines, literal)
                    if span is None:
                        continue
                    body, start, end = span
                    if should_skip_text(value):
                        continue
                    seen.add(value)
                    entries.append(
                        _make_entry(
                            rel_file=rel_file,
                            line_no=line_no,
                            kind="literal",
                            value=value,
                            body=body,
                            lit_start=start,
                            lit_end=end,
                            quote=str(literal["quote"]),
                            covered=value in covered,
                        )
                    )

        entries.sort(key=lambda item: (str(item["file"]), int(item["line_no"])))
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        covered_entries = sum(1 for entry in entries if entry.get("covered"))
        logger.info(
            "源码字符串扫描完成 mode=%s files=%d entries=%d covered=%d 耗时=%.3fms",
            normalized_mode,
            len(files),
            len(entries),
            covered_entries,
            duration_ms,
            extra={
                "event": "renpy.source_scan.scan",
                "duration_ms": duration_ms,
                "detail": {
                    "mode": normalized_mode,
                    "lang": lang,
                    "files": len(files),
                    "entries": len(entries),
                    "covered_entries": covered_entries,
                    "covered_strings": len(covered),
                },
            },
        )
        return entries


def _render_supplement_block(lang: str, sources: list[str]) -> str:
    """渲染带 replace-only 标记的 strings 补丁块。"""
    lines: list[str] = [f"translate {lang} strings:", ""]
    for source in sources:
        literal = '"' + encode_escapes(source, '"') + '"'
        lines.append(f"    # {REPLACE_ONLY_MARKER}")
        lines.append(f"    old {literal}")
        lines.append(f"    new {literal}")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def write_supplement_tl(
    game_dir: Path | str,
    tl_dir: Path | str,
    lang: str,
    entries: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """把未覆盖条目写成补充 TL 文件（不改写 ``game/*.rpy``）。

    目标文件为 ``<tl_dir>/<相对源码路径>``，内容为带
    ``# renpy-translate: replace-only`` 标记的 ``translate <lang> strings:`` 块，
    初始 ``new`` 与 ``old`` 相同。写入成功后删除同名 ``.rpyc``。

    参数 ``overwrite=False`` 时已存在的目标文件整体跳过；``overwrite=True`` 时
    带 replace-only 标记的补充文件整份重写，普通 TL 文件则追加新块以免覆盖既有译文。

    返回：``{written_files, blocks, skipped, duration_ms}``。
    """
    started = time.perf_counter()
    lang_clean = str(lang or "").strip()
    if not lang_clean:
        raise ToolError("INVALID_ARGUMENT", "lang 不能为空")
    if not isinstance(entries, (list, tuple)):
        raise ToolError("INVALID_ARGUMENT", "entries 必须是条目列表")
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id):
        base, content_dir = _resolve_layout(game_dir)
        tl_root = Path(tl_dir).expanduser()
        try:
            tl_root = tl_root.resolve()
        except OSError as exc:
            raise ToolError("INVALID_ARGUMENT", f"路径无法解析: {tl_dir}（{exc}）") from exc
        if tl_root.exists() and not tl_root.is_dir():
            raise ToolError("INVALID_ARGUMENT", f"tl_dir 不是目录: {tl_root}")
        covered = collect_covered_strings(tl_root, lang_clean)

        grouped: dict[str, list[str]] = {}
        skipped = 0
        seen: set[str] = set()
        for raw_entry in entries:
            if not isinstance(raw_entry, dict):
                skipped += 1
                continue
            raw_src = raw_entry.get("src")
            raw_file = raw_entry.get("file")
            if not isinstance(raw_src, str) or not raw_src.strip() or not raw_file:
                skipped += 1
                continue
            if raw_entry.get("covered") is True:
                skipped += 1
                continue
            source = raw_src.strip()
            if source in covered or source in seen or should_skip_text(source):
                skipped += 1
                continue
            try:
                rel = _content_relative_entry(base, content_dir, str(raw_file))
            except ToolError:
                raise
            if not rel.endswith(".rpy"):
                skipped += 1
                continue
            bucket = grouped.setdefault(rel, [])
            if source in bucket:
                skipped += 1
                continue
            bucket.append(source)
            seen.add(source)

        written_files: list[str] = []
        blocks = 0
        for rel, sources in grouped.items():
            target = paths.resolve_within(tl_root, rel)
            existed = target.is_file()
            if existed and not overwrite:
                skipped += len(sources)
                logger.info(
                    "补充 TL 目标已存在，跳过 path=%s entries=%d",
                    target,
                    len(sources),
                    extra={
                        "event": "renpy.source_scan.skip_existing",
                        "detail": {"path": str(target), "entries": len(sources)},
                    },
                )
                continue
            block_text = _render_supplement_block(lang_clean, sources)
            if existed:
                try:
                    existing = target.read_bytes().decode("utf-8-sig", errors="replace")
                except OSError:
                    existing = ""
                if REPLACE_ONLY_MARKER in existing or LEGACY_REPLACE_ONLY_MARKER in existing:
                    new_text = block_text
                elif existing.strip():
                    new_text = existing.rstrip("\n") + "\n\n" + block_text
                else:
                    new_text = block_text
            else:
                new_text = block_text
            errors = validate_tl_text(new_text)
            if errors:
                skipped += len(sources)
                logger.warning(
                    "补充 TL 块校验失败，跳过 path=%s errors=%s",
                    target,
                    errors[:3],
                    extra={
                        "event": "renpy.source_scan.invalid",
                        "detail": {"path": str(target), "errors": errors[:5]},
                    },
                )
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(target.name + ".tmp")
                with open(temp, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(new_text)
                    handle.flush()
                    os.fsync(handle.fileno())
                temp.replace(target)
            except OSError as exc:
                logger.exception("写入补充 TL 失败 path=%s", target)
                raise ToolError("WRITEBACK_FAILED", f"写入补充 TL 失败: {target}（{exc}）") from exc
            compiled = target.with_suffix(".rpyc")
            if compiled.exists():
                try:
                    compiled.unlink()
                except OSError as exc:
                    logger.warning(
                        "删除旧 .rpyc 失败 path=%s error=%s",
                        compiled,
                        exc,
                        extra={
                            "event": "renpy.source_scan.rpyc_unlink_failed",
                            "detail": {"path": str(compiled), "error": str(exc)},
                        },
                    )
            written_files.append(
                paths.rel_posix(target, base)
                if paths.is_within(target, base)
                else target.as_posix()
            )
            blocks += len(sources)
            logger.info(
                "写入补充 TL 完成 path=%s lines=%d entries=%d",
                target,
                len(new_text.splitlines()),
                len(sources),
                extra={
                    "event": "renpy.source_scan.write_file",
                    "detail": {
                        "path": str(target),
                        "lines": len(new_text.splitlines()),
                        "entries": len(sources),
                    },
                },
            )

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        result = {
            "written_files": written_files,
            "blocks": blocks,
            "skipped": skipped,
            "duration_ms": duration_ms,
        }
        logger.info(
            "补充 TL 写入结束 files=%d blocks=%d skipped=%d 耗时=%.3fms",
            len(written_files),
            blocks,
            skipped,
            duration_ms,
            extra={
                "event": "renpy.source_scan.write_supplement",
                "duration_ms": duration_ms,
                "detail": {
                    "lang": lang_clean,
                    "files": len(written_files),
                    "blocks": blocks,
                    "skipped": skipped,
                },
            },
        )
        return result


__all__ = [
    "LEGACY_REPLACE_ONLY_MARKER",
    "REPLACE_ONLY_MARKER",
    "SUPPLEMENT_MODES",
    "collect_covered_strings",
    "scan_source_strings",
    "should_skip_text",
    "write_supplement_tl",
]
