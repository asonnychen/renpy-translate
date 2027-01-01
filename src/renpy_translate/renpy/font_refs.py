"""字体引用扫描与替换的共享词法工具。

只处理源码文本，不触碰文件系统：
- 识别字体相关的赋值（``*font`` / ``*_font`` / ``font_name`` / ``["font"]`` 等）、
  ``FontGroup(...)`` 内的字符串、以字体扩展名结尾的间接引用（常量、列表、``.add(...)``），
  以及文本中的 ``{font=...}`` 标签。
- 注释（``#`` 开头到行尾）不参与扫描与替换。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

FONT_EXTENSIONS: tuple[str, ...] = (".ttf", ".otf", ".ttc", ".otc")
SOURCE_SCRIPT_SUFFIXES: frozenset[str] = frozenset({".rpy", ".rpym"})
COMPILED_SCRIPT_SUFFIXES: frozenset[str] = frozenset({".rpyc", ".rpymc"})
SCRIPT_SUFFIXES: frozenset[str] = SOURCE_SCRIPT_SUFFIXES | COMPILED_SCRIPT_SUFFIXES

# 文本内联字体标签：{font=xxx} / {font="xxx"} / {font='xxx'}，忽略转义写法 {{font=...}}
INLINE_FONT_TAG_PATTERN = re.compile(
    r"""(?<!\{)\{font[ \t]*=[ \t]*(?:"([^"\r\n]+)"|'([^'\r\n]+)'|([^}\r\n]+?))[ \t]*\}"""
)

# 词法扫描：注释、FontGroup( 调用、圆括号/方括号、各类字符串字面量
_LEX_PATTERN = re.compile(
    r"""\#[^\n]*
    |(?P<call>\bFontGroup\s*\()
    |(?P<open>[\[(])
    |(?P<close>[\])])
    |(?P<text>\"\"\"(?:\\.|(?!\"\"\")[^\\])*\"\"\"|'''(?:\\.|(?!''')[^\\])*'''|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')
    """,
    re.DOTALL | re.VERBOSE,
)

# 赋值号左侧的字体字段名：xxx_font / font_name / ["font"] 等
_FONT_LHS_PATTERN = re.compile(
    r"""(?:\b\w*font(?:_name)?|\[\s*["']font(?:_name)?["']\s*\])\s*=\s*\Z"""
    r"""|(?<![\w.])font(?:_name)?[ \t]+\Z""",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FontRefSpan:
    """一处字体引用在文本中的位置与值。"""

    start: int
    end: int
    value: str
    quote: str = ""
    from_tag: bool = False


def normalize_font_ref(value: str) -> str:
    """规范化字体引用：去空白、去首尾成对引号。"""
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    return text


def font_ref_key(value: str) -> str:
    """比较用的引用键：规范化为正斜杠并忽略大小写。"""
    return normalize_font_ref(value).replace("\\", "/").casefold()


def _iter_ref_spans(content: str) -> Iterator[FontRefSpan]:
    """遍历文本中的字体引用值区间（赋值、FontGroup、间接引用与内联标签）。"""
    groups: list[str] = []
    for token in _LEX_PATTERN.finditer(content):
        literal = token.group(0)
        if literal.startswith("#"):
            continue
        if token.group("call") is not None:
            groups.append("FontGroup")
            continue
        if token.group("open") is not None:
            groups.append(literal)
            continue
        if token.group("close") is not None:
            if groups:
                groups.pop()
            continue

        start, end = token.span("text")
        quote_char = literal[0]
        width = 3 if literal.startswith(quote_char * 3) else 1
        value = literal[width:-width]
        value_start = start + width
        value_end = end - width

        line_start = content.rfind("\n", 0, start) + 1
        prefix = content[line_start:start].rstrip()
        in_group = any(item == "FontGroup" for item in groups)
        indirect = value.casefold().endswith(FONT_EXTENSIONS) and (
            prefix.endswith(("=", ".add(")) or (bool(groups) and groups[-1] == "[")
        )
        if value.strip() and (
            in_group or indirect or _FONT_LHS_PATTERN.search(content, line_start, start)
        ):
            yield FontRefSpan(value_start, value_end, value, quote_char, False)
            continue

        # 普通字符串内的 {font=...} 标签：只把标签里的字体值当作引用
        for tag in INLINE_FONT_TAG_PATTERN.finditer(value):
            group_index = next(i for i in (1, 2, 3) if tag.group(i) is not None)
            left, right = tag.span(group_index)
            yield FontRefSpan(
                value_start + left,
                value_start + right,
                value[left:right],
                quote_char,
                True,
            )


def extract_font_refs(content: str) -> list[str]:
    """提取文本中的全部字体引用（保留出现顺序，不合并重复）。"""
    return [normalize_font_ref(span.value) for span in _iter_ref_spans(content)]


def replace_font_refs(content: str, original_keys: set[str], target: str) -> tuple[str, int]:
    """把命中 ``original_keys``（已规范化）的字体引用值替换为 ``target``。"""
    pieces: list[str] = []
    cursor = 0
    count = 0
    for span in _iter_ref_spans(content):
        if font_ref_key(span.value) not in original_keys:
            continue
        pieces.append(content[cursor : span.start])
        replacement = target.replace(span.quote, "\\" + span.quote) if span.quote else target
        pieces.append(replacement)
        cursor = span.end
        count += 1
    if not count:
        return content, 0
    pieces.append(content[cursor:])
    return "".join(pieces), count


def replace_inline_font_tags(text: str, target: str) -> tuple[str, int]:
    """替换一段文本中的全部 ``{font=...}`` 标签值（保留引号风格）。"""
    count = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        if match.group(1) is not None:
            quote = '"'
        elif match.group(2) is not None:
            quote = "'"
        else:
            quote = ""
        value = target.replace(quote, "\\" + quote) if quote else target
        return f"{{font={quote}{value}{quote}}}"

    result = INLINE_FONT_TAG_PATTERN.sub(_replace, text)
    return result, count
