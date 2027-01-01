"""Ren'Py 官方抽取（RPY 抽取设置）与无 SDK 时的自建 TL 骨架降级。

官方抽取命令核实结论（2026-01 联网核实）：

- 出处：Ren'Py 官方文档 Command Line Interface
  https://www.renpy.org/doc/html/cli.html （页面标注 current as of Ren'Py 8.5.3），
  "Translate" 小节与 "Generate/update translations" 快速示例：
  ``./renpy.sh /path/to/project translate french``
- 说明：命令形式为 ``renpy.sh [全局选项] <项目根目录> translate <语言> [选项]``，
  在 SDK 目录下运行，项目根目录即包含 ``game/`` 的目录；输出写入 ``game/tl/<language>``，
  只补充缺失的对话与字符串条目，不覆盖已有译文。
- Windows 下 SDK 目录中的可执行入口为 ``renpy.exe``（亦可用 ``renpy.py``，
  以 ``python renpy.py <项目根目录> translate <语言>`` 调用）。
- 其他可用选项（官方 CLI 文档）：``--count``、``--empty``、``--rot13``、``--piglatin``、
  ``--strings-only``、``--common-only``、``--no-todo`` 等；本模块默认只生成标准骨架。

自建骨架（``build_tl_skeleton``）算法参考 agent 技能
``renpy-translation/references/translation-identifiers.md`` 与
``renpy-translation/scripts/renpy_translation.py``：
对 label 内的单行 Say 语句，``digest = md5((canonical_code + "\\r\\n").encode("utf-8"))[:8]``，
标识符为 ``normalized_label + "_" + digest``，冲突时追加 ``_1``、``_2`` ……
"""

from __future__ import annotations

import glob
import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ..core import context
from ..core.config import get_config
from ..core.errors import ToolError
from ..core.logging import get_logger, truncate

logger = get_logger("renpy.engine_extract")

LAUNCHER_NAMES: tuple[str, ...] = ("renpy.exe", "renpy.sh", "renpy.py")
_OUTPUT_SUMMARY_CHARS = 2000
_LANG_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# 扫描源码时跳过的目录名（相对 game/ 的任一路径分段）
_SKIP_DIR_NAMES = {"tl", ".renpy-translate", "backups"}

# ---------------------------------------------------------------------------
# Say 语句解析（移植自 renpy-translation 脚本，用于自建 TL 骨架）
# ---------------------------------------------------------------------------

_LABEL_RE = re.compile(r"^\s*label\s+([A-Za-z_][A-Za-z0-9_.]*)\b")
# 与 renpy.lexer 保持一致的词法：说话人、图像属性、字符串字面量
_WORD_CHARS = r"0-9a-zA-Z_\u00a0-\ufffd"
_WHO_RE = re.compile(
    rf"[A-Za-z_\u00a0-\ufffd][{_WORD_CHARS}]*(?:\.[A-Za-z_\u00a0-\ufffd][{_WORD_CHARS}]*)*"
)
_IMAGE_WORD_RE = re.compile(rf"[-{_WORD_CHARS}]+")
_TRIPLE_LITERAL_RE = re.compile(
    r'(?P<raw>r?)(?P<lit>"""(?:[^\\"]|\\.|"(?!""))*"""|'
    r"'''(?:[^\\']|\\.|'(?!''))*'''|"
    r"```(?:[^\\`]|\\.|`(?!``))*```)"
)
_SINGLE_LITERAL_RE = re.compile(
    r'(?P<raw>r?)(?P<lit>"(?:[^\\"]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`(?:[^\\`]|\\.)*`)'
)
_DEQUOTE_RE = re.compile(r"\\(u([0-9a-fA-F]{1,4})|.)", re.DOTALL)

# 与 renpy.lexer 的 KEYWORDS / IMAGE_KEYWORDS 一致：这些词不能当作 Say 属性
_SAY_KEYWORDS = {"as", "if", "in", "return", "with", "while"}
_IMAGE_KEYWORDS = {"behind", "at", "onlayer", "with", "zorder", "transform"}
_RAW_PREFIXES = {"r", "u", "ur"}
# renpy.config.monologue_delimiter 的默认值
_MONOLOGUE_DELIMITER = "\n\n"

# 这些语句开启的块里没有 Say 语句（屏幕、样式、变换、Python、翻译块等）
_NONSAY_BLOCK_HEADS = {
    "screen",
    "style",
    "transform",
    "python",
    "init",
    "translate",
    "layeredimage",
    "image",
}

_NON_SAY_HEADS = {
    "call",
    "default",
    "define",
    "elif",
    "for",
    "hide",
    "if",
    "image",
    "jump",
    "label",
    "new",
    "old",
    "play",
    "queue",
    "return",
    "scene",
    "screen",
    "show",
    "stop",
    "style",
    "transform",
    "translate",
    "voice",
    "while",
    "with",
}


class _SkeletonParseError(ValueError):
    """单条 Say 语句无法用自建骨架表达（多行、显式 id 等）。"""


def _strip_inline_comment(line: str) -> str:
    """去掉行尾注释（引号内的 ``#`` 不算注释）。"""
    quote: str | None = None
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote is not None:
            escaped = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            continue
        if char in ('"', "'"):
            quote = char
        elif char == "#":
            return line[:index]
    return line


def _dequote(match: re.Match[str]) -> str:
    """与 renpy.lexer 的 dequote 一致；``\\u`` 缺少十六进制位时无法表达。"""
    char = match.group(1)
    if char == "{":
        return "{{"
    if char == "[":
        return "[["
    if char == "%":
        return "%%"
    if char == "n":
        return "\n"
    if char[0] == "u":
        digits = match.group(2)
        if digits:
            return chr(int(digits, 16))
        raise _SkeletonParseError("不支持的 \\u 转义，需要 Ren'Py 引擎生成")
    return char


def _encode_say_string(text: str) -> str:
    """与 renpy.translation.encode_say_string 一致，生成官方规范化的台词字符串。"""
    encoded = text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
    encoded = re.sub(r"(?<= ) ", "\\ ", encoded)
    return '"' + encoded + '"'


def _decode_literal(literal: str, raw: bool) -> str:
    """把源码字面量解码成 Ren'Py 解析后的台词文本。

    规则与 renpy.lexer 的 ``string`` / ``triple_string`` 一致：先折叠连续空白，再展开转义。
    """
    if literal[:3] in ('"""', "'''", "```"):
        inner = literal[3:-3]
        if raw:
            return inner
        collapsed = re.sub(r" *\n *", "\n", inner)
        parts: list[str] = []
        for part in collapsed.split(_MONOLOGUE_DELIMITER):
            stripped = part.strip()
            if not stripped:
                continue
            parts.append(_DEQUOTE_RE.sub(_dequote, re.sub(r"[ \n]+", " ", stripped)))
        if len(parts) != 1 or parts[0] == "{clear}":
            raise _SkeletonParseError("多段独白或 {clear} 段落不支持自建骨架")
        return parts[0]

    inner = literal[1:-1]
    if raw:
        return inner
    return _DEQUOTE_RE.sub(_dequote, re.sub(r"[ \n]+", " ", inner))


def _match_literal(text: str, pos: int) -> tuple[str, bool, int] | None:
    """在 ``pos`` 处匹配字符串字面量，返回 ``(字面量, 是否 raw, 结束位置)``。

    引号未闭合（多行字符串）时抛 :class:`_SkeletonParseError`；该位置不是字面量返回 ``None``。
    """
    for pattern in (_TRIPLE_LITERAL_RE, _SINGLE_LITERAL_RE):
        match = pattern.match(text, pos)
        if match is not None:
            return match.group("lit"), bool(match.group("raw")), match.end()
    rest = text[pos:]
    if rest[:1] == "r" and rest[1:2] in ('"', "'", "`"):
        rest = rest[1:]
    if rest[:3] in ('"""', "'''", "```") or rest[:1] in ('"', "'", "`"):
        raise _SkeletonParseError("多行或未闭合的对话不支持自建骨架")
    return None


def _match_literal_after_space(text: str, pos: int) -> tuple[str, bool, int] | None:
    """跳过空白后匹配字符串字面量。"""
    cursor = pos
    while cursor < len(text) and text[cursor] in " \t":
        cursor += 1
    return _match_literal(text, cursor)


def _scan_attributes(text: str, pos: int) -> tuple[int, list[str]]:
    """扫描 Say 属性（含 ``-`` 前缀），返回 ``(结束位置, 属性列表)``。"""
    attributes: list[str] = []
    cursor = pos
    while True:
        index = cursor
        while index < len(text) and text[index] in " \t":
            index += 1
        prefix = ""
        if index < len(text) and text[index] == "-":
            prefix = "-"
            index += 1
        match = _IMAGE_WORD_RE.match(text, index)
        if match is None:
            return cursor, attributes
        token = match.group(0)
        following = text[match.end() : match.end() + 1]
        if token in _RAW_PREFIXES and following in ('"', "'", "`"):
            return cursor, attributes
        if token in _SAY_KEYWORDS or token in _IMAGE_KEYWORDS:
            return cursor, attributes
        attributes.append(prefix + token)
        cursor = match.end()


def _match_paren(text: str) -> int | None:
    """返回 ``text`` 起始括号对应的闭合位置；未闭合返回 ``None``。"""
    depth = 0
    quote: str | None = None
    escaped = False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if quote is not None:
            if char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in ('"', "'"):
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


def _is_keyword(text: str, keyword: str) -> bool:
    """判断 ``text`` 是否以 ``keyword`` 开头且后面不是标识符字符。"""
    if not text.startswith(keyword):
        return False
    following = text[len(keyword) : len(keyword) + 1]
    return following == "" or not (following.isalnum() or following == "_")


def _parse_tail(tail: str) -> str:
    """解析并规范化 Say 尾部子句：``nointeract`` / 参数 / ``with``。

    显式 ``id`` 子句与无法识别的子句抛 :class:`_SkeletonParseError`。
    """
    text = tail.strip()
    nointeract = False
    arguments: str | None = None
    with_expr: str | None = None

    while text:
        if _is_keyword(text, "nointeract"):
            nointeract = True
            text = text[len("nointeract") :].strip()
            continue
        if _is_keyword(text, "with"):
            if with_expr is not None:
                raise _SkeletonParseError("say 语句只能有一个 with 子句")
            rest = text[len("with") :].strip()
            token = re.match(r"\S+", rest)
            if token is None:
                raise _SkeletonParseError("with 子句缺少表达式")
            with_expr = token.group(0)
            text = rest[token.end() :].strip()
            continue
        if _is_keyword(text, "id"):
            raise _SkeletonParseError("带有显式 id 子句，需要 Ren'Py 引擎生成")
        if text.startswith("("):
            end = _match_paren(text)
            if end is None:
                raise _SkeletonParseError("参数子句括号未闭合，需要 Ren'Py 引擎生成")
            if arguments is not None:
                raise _SkeletonParseError("say 语句只能有一组参数")
            arguments = text[: end + 1]
            text = text[end + 1 :].strip()
            continue
        raise _SkeletonParseError(f"无法识别的 Say 尾部子句: {text[:40]}")

    parts: list[str] = []
    if nointeract:
        parts.append("nointeract")
    if arguments is not None:
        parts.append(arguments)
    if with_expr is not None:
        parts.append(f"with {with_expr}")
    return " ".join(parts)


def _parse_say_code(line: str) -> str | None:
    """解析单行 Say 语句，返回与官方抽取一致的规范化代码；非 Say 语句返回 ``None``。

    支持有说话人与旁白（无说话人）两种形式，以及单引号、三引号等非常规引用。
    多行未闭合、显式 ``id`` 子句、无法识别的尾部子句抛 :class:`_SkeletonParseError`。
    """
    text = line.lstrip()
    if not text or text.startswith("#"):
        return None

    who: str | None = None
    attributes: list[str] = []
    temporary: list[str] = []

    who_match = _WHO_RE.match(text)
    head = who_match.group(0) if who_match is not None else None
    raw_literal = (
        head is not None
        and head in _RAW_PREFIXES
        and text[who_match.end() : who_match.end() + 1] in ('"', "'", "`")
    )

    if head is not None and not raw_literal and head not in _NON_SAY_HEADS:
        cursor, attributes = _scan_attributes(text, who_match.end())
        probe = cursor
        while probe < len(text) and text[probe] in " \t":
            probe += 1
        if text[probe : probe + 1] == "@":
            cursor, temporary = _scan_attributes(text, probe + 1)
        literal = _match_literal_after_space(text, cursor)
        if literal is None:
            return None
        who = head
    else:
        literal = _match_literal_after_space(text, 0)
        if literal is None:
            return None

    literal_text, raw, end = literal
    what = _decode_literal(literal_text, raw)
    tail = _parse_tail(_strip_inline_comment(text[end:]))

    parts: list[str] = []
    if who is not None:
        parts.append(who)
        parts.extend(attributes)
        if temporary:
            parts.append("@")
            parts.extend(temporary)
    parts.append(_encode_say_string(what))
    if tail:
        parts.append(tail)
    return " ".join(parts)


def _statement_digest(code: str) -> str:
    """规范化 Say 代码的翻译摘要（前 8 位十六进制）。"""
    payload = (code + "\r\n").encode("utf-8")
    return hashlib.md5(payload).hexdigest()[:8]


def _normalized_label(label: str) -> str:
    """label 中的 ``.`` 替换为 ``_``。"""
    return label.replace(".", "_")


def _next_identifier(label: str, digest: str, reserved: set[str]) -> str:
    """生成不重复的翻译标识符，冲突时追加 ``_1``、``_2`` ……"""
    base = f"{_normalized_label(label)}_{digest}"
    identifier = base
    suffix = 0
    while identifier in reserved:
        suffix += 1
        identifier = f"{base}_{suffix}"
    reserved.add(identifier)
    return identifier


def _resolve_paths(game_dir: Path | str) -> tuple[Path, Path]:
    """解析游戏根目录与 ``game/`` 子目录（兼容直接传入 ``game/`` 目录）。"""
    root = Path(game_dir)
    candidate = root / "game"
    if candidate.is_dir():
        return root, candidate
    if root.is_dir() and root.name.lower() == "game":
        return root.parent, root
    return root, candidate


def _require_dirs(game_dir: Path | str) -> tuple[Path, Path]:
    """校验并返回 (游戏根, game/ 子目录)。"""
    root = Path(game_dir)
    if not root.is_dir():
        raise ToolError("GAME_DIR_NOT_FOUND", f"游戏目录不存在: {root}", {"game_dir": str(root)})
    project_root, game = _resolve_paths(game_dir)
    if not game.is_dir():
        raise ToolError(
            "GAME_SUBDIR_MISSING",
            f"目录下没有 game/ 子目录，确认这是 Ren'Py 游戏根目录: {root}",
            {"game_dir": str(root)},
        )
    return project_root, game


def _validate_lang(lang: str) -> str:
    """校验语言代码（Ren'Py 要求语言名为合法标识符）。"""
    value = str(lang or "").strip()
    if not _LANG_RE.fullmatch(value):
        raise ToolError(
            "INVALID_ARGUMENT",
            f"语言代码不合法（需为合法标识符）: {lang!r}",
            {"lang": lang},
        )
    return value


# ---------------------------------------------------------------------------
# SDK 检测
# ---------------------------------------------------------------------------


def _common_sdk_dirs() -> list[Path]:
    """常见 Ren'Py SDK 安装位置的候选目录（存在才返回）。"""
    patterns: list[str] = []
    if os.name == "nt":
        patterns.extend(
            [
                r"C:\Program Files\RenPy*",
                r"D:\RenPy*",
                r"E:\RenPy*",
            ]
        )
    patterns.append(str(Path.home() / "RenPy*"))
    seen: set[str] = set()
    result: list[Path] = []
    for pattern in patterns:
        for matched in sorted(glob.glob(pattern)):
            key = matched.lower()
            if key in seen:
                continue
            seen.add(key)
            candidate = Path(matched)
            if candidate.is_dir():
                result.append(candidate)
    return result


def _find_launcher(sdk_dir: Path) -> Path | None:
    """在 SDK 目录中查找可用的 Ren'Py 命令行入口。"""
    if os.name == "nt":
        preferred = ("renpy.exe", "renpy.py", "renpy.sh")
    else:
        preferred = ("renpy.sh", "renpy.py", "renpy.exe")
    try:
        entries = {path.name.lower(): path for path in sdk_dir.iterdir() if path.is_file()}
    except OSError:
        return None
    for name in preferred:
        found = entries.get(name)
        if found is not None:
            return found
    return None


def _resolve_sdk_dir(raw: str | Path | None) -> Path | None:
    """把候选路径解析为 SDK 根目录；无效时返回 None。"""
    if raw is None:
        return None
    text = str(raw).strip().strip('"')
    if not text:
        return None
    path = Path(text).expanduser()
    try:
        if path.is_file():
            if path.name.lower() in LAUNCHER_NAMES:
                return path.resolve().parent
            return None
        if path.is_dir() and _find_launcher(path) is not None:
            return path.resolve()
    except OSError:
        return None
    return None


def detect_renpy_sdk(sdk_path: str | None = None) -> Path | None:
    """检测本机 Ren'Py SDK 根目录。

    依次尝试：传入参数 → 环境变量 ``RENPY_TRANSLATE_RENPY_SDK`` →
    配置 ``renpy.sdk_path`` → 常见安装位置；找不到返回 ``None``。
    """
    explicit: list[tuple[str, str | Path]] = []
    if sdk_path:
        explicit.append(("argument", sdk_path))
    env_value = os.environ.get("RENPY_TRANSLATE_RENPY_SDK", "").strip()
    if env_value:
        explicit.append(("env", env_value))
    config_value = get_config().get("renpy.sdk_path", "")
    if config_value:
        explicit.append(("config", str(config_value)))

    for source, raw in explicit:
        resolved = _resolve_sdk_dir(raw)
        if resolved is not None:
            logger.info(
                "检测到 Ren'Py SDK source=%s path=%s",
                source,
                resolved,
                extra={
                    "event": "renpy.sdk.detect",
                    "detail": {"source": source, "sdk_dir": str(resolved)},
                },
            )
            return resolved

    for candidate in _common_sdk_dirs():
        resolved = _resolve_sdk_dir(candidate)
        if resolved is not None:
            logger.info(
                "检测到 Ren'Py SDK source=common path=%s",
                resolved,
                extra={
                    "event": "renpy.sdk.detect",
                    "detail": {"source": "common", "sdk_dir": str(resolved)},
                },
            )
            return resolved
    return None


# ---------------------------------------------------------------------------
# 官方引擎抽取
# ---------------------------------------------------------------------------


def _to_text(value: str | bytes | None) -> str:
    """把子进程输出统一转为文本。"""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _launcher_command(launcher: Path) -> list[str]:
    """根据入口文件类型构造启动命令前缀。"""
    suffix = launcher.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(launcher)]
    if suffix == ".sh":
        return ["bash", str(launcher)]
    return [str(launcher)]


def _count_tl_files(tl_dir: Path) -> int:
    """统计 ``game/tl/<lang>`` 下的文件数（递归）。"""
    if not tl_dir.is_dir():
        return 0
    return sum(1 for path in tl_dir.rglob("*") if path.is_file())


def run_engine_extract(
    game_dir: Path | str,
    lang: str,
    *,
    sdk_path: str | None = None,
    timeout: int = 900,
) -> dict[str, Any]:
    """调用本机 Ren'Py SDK 的官方翻译生成，产出 ``game/tl/<lang>`` 骨架。

    命令：``renpy(.exe|.sh|.py) <项目根目录> translate <lang>``。
    找不到 SDK 抛 ``RENPY_SDK_NOT_FOUND``；调用失败或超时抛 ``ENGINE_EXTRACT_FAILED``
    （错误数据中带截断后的 stdout / stderr 摘要）。
    成功返回 ``{"lang", "tl_dir", "generated_files", "method": "renpy", "duration_ms"}``。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        project_root, game = _require_dirs(game_dir)
        language = _validate_lang(lang)
        if timeout is not None and timeout <= 0:
            raise ToolError(
                "INVALID_ARGUMENT",
                f"超时时间必须大于 0: {timeout}",
                {"timeout": timeout},
            )

        sdk = detect_renpy_sdk(sdk_path)
        if sdk is None:
            raise ToolError(
                "RENPY_SDK_NOT_FOUND",
                "未找到 Ren'Py SDK，指定 sdk_path 或改用自建 TL 骨架",
                {"sdk_path": sdk_path, "game_dir": str(project_root)},
            )
        launcher = _find_launcher(sdk)
        if launcher is None:
            raise ToolError(
                "RENPY_SDK_NOT_FOUND",
                f"SDK 目录中没有 renpy.exe / renpy.sh / renpy.py: {sdk}",
                {"sdk_dir": str(sdk)},
            )

        command = [
            *_launcher_command(launcher),
            str(project_root),
            "translate",
            language,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        logger.info(
            "调用 Ren'Py 官方抽取 command=%s timeout=%s",
            command,
            timeout,
            extra={
                "event": "renpy.engine.extract.start",
                "trace_id": trace_id,
                "detail": {"command": command, "cwd": str(sdk), "timeout": timeout},
            },
        )
        try:
            completed = subprocess.run(
                command,
                cwd=str(sdk),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=creationflags,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            stdout_summary = truncate(_to_text(exc.stdout).strip(), _OUTPUT_SUMMARY_CHARS)
            stderr_summary = truncate(_to_text(exc.stderr).strip(), _OUTPUT_SUMMARY_CHARS)
            logger.exception(
                "Ren'Py 官方抽取超时 command=%s timeout=%s 耗时=%.3fms",
                command,
                timeout,
                duration_ms,
                extra={
                    "event": "renpy.engine.extract.timeout",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {
                        "command": command,
                        "returncode": None,
                        "timeout": timeout,
                        "stdout": stdout_summary,
                        "stderr": stderr_summary,
                    },
                },
            )
            raise ToolError(
                "ENGINE_EXTRACT_FAILED",
                f"Ren'Py 官方抽取超时（{timeout} 秒）",
                {
                    "command": command,
                    "returncode": None,
                    "timeout": timeout,
                    "stdout": stdout_summary,
                    "stderr": stderr_summary,
                    "duration_ms": duration_ms,
                },
            ) from exc
        except OSError as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            logger.exception(
                "启动 Ren'Py 引擎失败 command=%s 耗时=%.3fms",
                command,
                duration_ms,
                extra={
                    "event": "renpy.engine.extract.error",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {"command": command, "error": str(exc)},
                },
            )
            raise ToolError(
                "ENGINE_EXTRACT_FAILED",
                f"启动 Ren'Py 引擎失败: {exc}",
                {"command": command, "error": str(exc), "duration_ms": duration_ms},
            ) from exc

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        stdout_summary = truncate((completed.stdout or "").strip(), _OUTPUT_SUMMARY_CHARS)
        stderr_summary = truncate((completed.stderr or "").strip(), _OUTPUT_SUMMARY_CHARS)
        log_detail = {
            "command": command,
            "returncode": completed.returncode,
            "stdout": stdout_summary,
            "stderr": stderr_summary,
        }
        if completed.returncode != 0:
            logger.error(
                "Ren'Py 官方抽取失败 returncode=%s command=%s 耗时=%.3fms",
                completed.returncode,
                command,
                duration_ms,
                extra={
                    "event": "renpy.engine.extract.failed",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {**log_detail, "duration_ms": duration_ms},
                },
            )
            raise ToolError(
                "ENGINE_EXTRACT_FAILED",
                f"Ren'Py 官方抽取失败，退出码 {completed.returncode}",
                {**log_detail, "duration_ms": duration_ms},
            )

        tl_dir = game / "tl" / language
        generated_files = _count_tl_files(tl_dir)
        result: dict[str, Any] = {
            "lang": language,
            "tl_dir": str(tl_dir),
            "generated_files": generated_files,
            "method": "renpy",
            "duration_ms": duration_ms,
        }
        logger.info(
            "Ren'Py 官方抽取完成 lang=%s files=%d 耗时=%.3fms",
            language,
            generated_files,
            duration_ms,
            extra={
                "event": "renpy.engine.extract",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    **log_detail,
                    "lang": language,
                    "tl_dir": str(tl_dir),
                    "generated_files": generated_files,
                },
            },
        )
        return result


# ---------------------------------------------------------------------------
# 自建 TL 骨架（无 SDK 降级）
# ---------------------------------------------------------------------------


def _iter_source_rpy(game: Path) -> list[Path]:
    """列出参与骨架生成的源码文件，跳过 tl / 缓存 / 备份 / 隐藏目录。"""
    result: list[Path] = []
    for path in game.rglob("*.rpy"):
        if not path.is_file():
            continue
        try:
            rel = path.relative_to(game)
        except ValueError:
            continue
        if rel.name.startswith("."):
            continue
        dir_parts = [part.lower() for part in rel.parts[:-1]]
        if any(part in _SKIP_DIR_NAMES or part.startswith(".") for part in dir_parts):
            continue
        result.append(path)
    result.sort(key=lambda item: item.relative_to(game).as_posix().casefold())
    return result


def _atomic_write_text(target: Path, content: str) -> None:
    """原子写入文本文件（UTF-8、LF 换行）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    try:
        temp.write_text(content, encoding="utf-8", newline="\n")
        temp.replace(target)
    except OSError:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise


def _render_block(lang: str, identifier: str, rel: str, line_no: int, code: str) -> str:
    """渲染一个 translate 块（含来源路径与原文两行注释，译文初始等于原文）。

    位置注释采用 Ren'Py 官方格式 ``# game/<相对 game 的路径>:<行号>``。
    """
    return (
        f"translate {lang} {identifier}:\n\n    # game/{rel}:{line_no}\n    # {code}\n    {code}\n"
    )


def _block_kind(code_line: str) -> str | None:
    """判断该行是否开启一个块，返回块类型；不是块起始行返回 ``None``。

    块类型：``script``（label / if / while 等，块内可能有 Say 语句）、``menu``（选项行）、
    ``nonsay``（屏幕、样式、变换、Python、翻译块等，块内没有 Say 语句）。
    """
    stripped = code_line.strip()
    if not stripped.endswith(":"):
        return None
    head = stripped.split(None, 1)[0].rstrip(":")
    if head == "menu":
        return "menu"
    if head in _NONSAY_BLOCK_HEADS:
        return "nonsay"
    return "script"


def _collect_blocks(
    source: Path,
    game: Path,
    lang: str,
    warnings: list[str],
    trace_id: str,
) -> tuple[list[str], int]:
    """解析单个源码文件，返回 (translate 块文本列表, 跳过的源码行数)。"""
    rel = source.relative_to(game).as_posix()
    try:
        text = source.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        reason = f"读取失败，已跳过: {exc}"
        warnings.append(f"{rel}: {reason}")
        logger.warning(
            "自建骨架读取源码失败 path=%s: %s",
            rel,
            exc,
            extra={
                "event": "renpy.engine.skeleton.skip",
                "trace_id": trace_id,
                "detail": {"file": rel, "reason": reason},
            },
        )
        return [], 1

    current_label: str | None = None
    reserved: set[str] = set()
    blocks: list[str] = []
    skipped_lines = 0
    # 块上下文栈：(缩进宽度, 块类型)，用于区分 Say 语句与菜单选项、屏幕文本等
    stack: list[tuple[int, str]] = []

    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        while stack and indent <= stack[-1][0]:
            stack.pop()

        label_match = _LABEL_RE.match(line)
        if label_match is not None:
            current_label = label_match.group(1)

        opener = _block_kind(_strip_inline_comment(line))
        if opener is not None:
            # 块起始行本身不是 Say 语句；menu 选项行同理
            stack.append((indent, opener))
            continue

        context_kind = stack[-1][1] if stack else "script"
        if context_kind in {"menu", "nonsay"}:
            # menu 的直接子行只能是选项；屏幕、样式、Python 等块里没有 Say 语句
            continue

        try:
            code = _parse_say_code(line)
        except _SkeletonParseError as exc:
            reason = str(exc)
            warnings.append(f"{rel}:{line_no}: {reason}，已跳过")
            skipped_lines += 1
            logger.warning(
                "自建骨架跳过 Say 语句 path=%s line=%d: %s",
                rel,
                line_no,
                reason,
                extra={
                    "event": "renpy.engine.skeleton.skip",
                    "trace_id": trace_id,
                    "detail": {"file": rel, "line": line_no, "reason": reason},
                },
            )
            continue
        if code is None:
            continue
        if current_label is None:
            reason = "Say 语句不在 label 内"
            warnings.append(f"{rel}:{line_no}: {reason}，已跳过")
            skipped_lines += 1
            logger.warning(
                "自建骨架跳过 Say 语句 path=%s line=%d: %s",
                rel,
                line_no,
                reason,
                extra={
                    "event": "renpy.engine.skeleton.skip",
                    "trace_id": trace_id,
                    "detail": {"file": rel, "line": line_no, "reason": reason},
                },
            )
            continue
        identifier = _next_identifier(current_label, _statement_digest(code), reserved)
        blocks.append(_render_block(lang, identifier, rel, line_no, code))

    return blocks, skipped_lines


def build_tl_skeleton(
    game_dir: Path | str,
    lang: str,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """无 SDK 时自建 ``game/tl/<lang>`` 骨架（降级方案）。

    - 扫描 ``game/**/*.rpy``（跳过 ``tl/``、``.renpy-translate/``、``backups/``、隐藏目录）
    - 对每个 label 内的单行 Say 语句生成 ``translate <lang> <label>_<digest>:`` 块，
      块内为来源路径、原文两行注释与初始译文行（与原文相同）
    - 支持有说话人与旁白（无说话人）两种形式，以及单引号、三引号等非常规引用；
      规范化代码与摘要算法对齐 Ren'Py 官方抽取（``Say.get_code()`` + ``md5(code + CRLF)[:8]``）
    - 多行未闭合对话、显式 ``id`` 子句、无法识别的尾部子句跳过并记入 ``warnings``；
      菜单选项与屏幕、样式、Python 等块内的文本不是 Say 语句，直接忽略
    - 目标文件已存在且 ``overwrite=False`` 时跳过并计入 ``skipped``
    - 返回 ``{"lang","tl_dir","generated_files","blocks","skipped","warnings",
      "method":"skeleton","duration_ms"}``
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        _project_root, game = _require_dirs(game_dir)
        language = _validate_lang(lang)
        tl_dir = game / "tl" / language
        warnings: list[str] = []
        generated_files = 0
        total_blocks = 0
        skipped_files = 0
        skipped_lines = 0

        try:
            sources = _iter_source_rpy(game)
            for source in sources:
                rel = source.relative_to(game).as_posix()
                target = tl_dir / Path(*rel.split("/"))
                if target.exists() and not overwrite:
                    skipped_files += 1
                    continue
                blocks, file_skipped = _collect_blocks(source, game, language, warnings, trace_id)
                skipped_lines += file_skipped
                if not blocks:
                    continue
                content = "\n".join(blocks)
                _atomic_write_text(target, content)
                generated_files += 1
                total_blocks += len(blocks)

            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            result: dict[str, Any] = {
                "lang": language,
                "tl_dir": str(tl_dir),
                "generated_files": generated_files,
                "blocks": total_blocks,
                "skipped": skipped_files,
                "warnings": warnings,
                "method": "skeleton",
                "duration_ms": duration_ms,
            }
            logger.info(
                "自建 TL 骨架完成 lang=%s files=%d blocks=%d skipped_files=%d "
                "skipped_lines=%d warnings=%d 耗时=%.3fms",
                language,
                generated_files,
                total_blocks,
                skipped_files,
                skipped_lines,
                len(warnings),
                duration_ms,
                extra={
                    "event": "renpy.engine.skeleton",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {
                        "lang": language,
                        "tl_dir": str(tl_dir),
                        "generated_files": generated_files,
                        "blocks": total_blocks,
                        "skipped": skipped_files,
                        "skipped_lines": skipped_lines,
                        "warnings": len(warnings),
                    },
                },
            )
            return result
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - 未预期异常统一转为业务错误
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            logger.exception(
                "自建 TL 骨架失败 lang=%s 耗时=%.3fms",
                language,
                duration_ms,
                extra={
                    "event": "renpy.engine.skeleton.failed",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {"lang": language, "error": str(exc)},
                },
            )
            raise ToolError(
                "ENGINE_EXTRACT_FAILED",
                f"自建 TL 骨架失败: {type(exc).__name__}: {exc}",
                {"lang": language, "tl_dir": str(tl_dir), "error": str(exc)},
            ) from exc


__all__ = [
    "LAUNCHER_NAMES",
    "build_tl_skeleton",
    "detect_renpy_sdk",
    "run_engine_extract",
]
