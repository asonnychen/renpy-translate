"""Ren'Py 字符串字面量的转义与反转义。"""

from __future__ import annotations

_SIMPLE_ESCAPES: dict[str, str] = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "\\": "\\",
    '"': '"',
    "'": "'",
}

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def decode_escapes(raw: str) -> str:
    """把 Ren'Py 字符串字面量内的原始文本解码为实际文本。

    - 支持 ``\\n`` ``\\t`` ``\\r`` ``\\"`` ``\\'`` ``\\\\`` 等常见转义。
    - 支持 ``\\xHH`` / ``\\uHHHH`` / ``\\UHHHHHHHH`` 与八进制转义。
    - 未知转义（如 ``\\[``）保留反斜杠，避免丢失原文。
    """
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            out.append("\\")
            break
        nxt = raw[i + 1]
        if nxt in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[nxt])
            i += 2
            continue
        if nxt == "x" and _is_hex(raw, i + 2, 2):
            out.append(chr(int(raw[i + 2 : i + 4], 16)))
            i += 4
            continue
        if nxt == "u" and _is_hex(raw, i + 2, 4):
            out.append(chr(int(raw[i + 2 : i + 6], 16)))
            i += 6
            continue
        if nxt == "U" and _is_hex(raw, i + 2, 8):
            out.append(chr(int(raw[i + 2 : i + 10], 16)))
            i += 10
            continue
        if nxt in "01234567":
            j = i + 1
            digits = ""
            while j < n and len(digits) < 3 and raw[j] in "01234567":
                digits += raw[j]
                j += 1
            out.append(chr(int(digits, 8)))
            i = j
            continue
        # 未知转义：保留反斜杠与字符
        out.append("\\")
        out.append(nxt)
        i += 2
    return "".join(out)


def _is_hex(text: str, start: int, count: int) -> bool:
    """判断 ``text[start:start+count]`` 是否为合法的 count 位十六进制。"""
    if start + count > len(text):
        return False
    return all(c in _HEX_DIGITS for c in text[start : start + count])


def encode_escapes(value: str, quote: str = '"') -> str:
    """把实际译文编码为可放进 ``quote`` 引号内的字面量内容。"""
    q = quote[0] if quote else '"'
    out: list[str] = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == q:
            out.append("\\" + q)
        elif ch == "\0":
            out.append("\\x00")
        elif ord(ch) < 0x20:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    return "".join(out)
