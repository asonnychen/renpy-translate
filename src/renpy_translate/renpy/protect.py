"""保护结构：译文中必须原样保留的 Ren'Py 结构。

- ``[变量]`` 插值，如 ``[name]``、``[player.money]``
- ``{文本标签}``，如 ``{b}``、``{/b}``、``{color=#fff}``
- ``%`` 格式符，如 ``%s``、``%(name)d``、``%%``
- 显式换行 ``\\n``

所有需要比较「原文 vs 译文」结构一致性的模块都从这里取实现，不要各自复制正则。
"""

from __future__ import annotations

import re

_PROTECTED_RE = re.compile(
    r"\[[^\[\]]*\]"
    r"|\{[^{}]*\}"
    r"|%(%|\([^)]*\)[#0\-+]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa]"
    r"|[#0\-+]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa])"
)


def extract_protected(text: str) -> list[str]:
    """按出现顺序提取文本中的保护结构列表。"""
    if not text:
        return []
    return [match.group(0) for match in _PROTECTED_RE.finditer(text)]


def protected_equal(src: str, dst: str) -> bool:
    """判断原文与译文的保护结构集合与顺序是否完全一致。"""
    return extract_protected(src) == extract_protected(dst)


def explicit_newlines(text: str) -> int:
    """统计文本中显式换行（``\\n``）的个数，用于行数一致性校验。"""
    if not text:
        return 0
    return text.count("\\n")


def lines_equal(src: str, dst: str) -> bool:
    """判断原文与译文的显式换行数量是否一致。"""
    return explicit_newlines(src) == explicit_newlines(dst)
