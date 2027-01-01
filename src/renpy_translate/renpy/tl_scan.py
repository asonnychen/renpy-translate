"""TL 脚本里 ``translate`` 块的解析与扫描。

字体包注入（``base_box`` 合并）与角色译名写入（``zz_renpy_translate_names.rpy``）共用：
Ren'Py 不允许同一个 ``old``（或同一个翻译 label）在同一语言下被定义两次，写入前必须知道
``game/tl/<lang>`` 里已经有哪些条目，否则写出的文件会让游戏启动时抛
``A translation for ... already exists``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_HEADER_PATTERN = re.compile(
    r"^translate\s+([A-Za-z_][A-Za-z0-9_]*)\s+(strings|[A-Za-z_][A-Za-z0-9_]*)\s*:\s*(?:#.*)?$"
)
_STRING_PAIR_PATTERN = re.compile(
    r"""^\s*(old|new)\s+("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*(?:#.*)?$"""
)
# 这些块不产生翻译条目（python / style / default 块里没有 old/new 对）
_NON_LABEL_BLOCKS = frozenset({"python", "style", "default"})
_ESCAPE_MAP = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}


@dataclass(frozen=True)
class TlEntry:
    """TL 脚本中的一条翻译条目（strings 的 old/new 对，或一个 label 块）。"""

    path: Path
    language: str
    kind: str
    identity: str
    value: str
    line_no: int
    end_line: int

    @property
    def key(self) -> tuple[str, str, str]:
        """条目唯一键：``(语言, 类型, 标识)``。"""
        return (self.language, self.kind, self.identity)

    @property
    def valid(self) -> bool:
        """译文是否有效（非空且不等于原文）。"""
        return bool(self.value.strip()) and self.value != self.identity


def decode_literal(token: str) -> str:
    """解码 Ren'Py 单/双引号字符串字面量（处理常见转义）。"""
    raw = token.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        raw = raw[1:-1]
    out: list[str] = []
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == "\\" and index + 1 < len(raw):
            nxt = raw[index + 1]
            out.append(_ESCAPE_MAP.get(nxt, nxt))
            index += 2
            continue
        out.append(char)
        index += 1
    return "".join(out)


def parse_entries(path: Path, text: str) -> list[TlEntry]:
    """解析文本里的 ``translate <lang> strings:`` 对与 ``translate <lang> <label>:`` 块。"""
    lines = text.splitlines()
    entries: list[TlEntry] = []
    index = 0
    while index < len(lines):
        header = _HEADER_PATTERN.match(lines[index])
        if not header:
            index += 1
            continue
        language, target = header.group(1), header.group(2)
        end = index + 1
        while end < len(lines):
            raw = lines[end]
            if raw.strip() and not raw.lstrip().startswith("#") and not raw[0].isspace():
                break
            end += 1
        if target == "strings":
            pending: tuple[int, str] | None = None
            for line_index in range(index + 1, end):
                code = lines[line_index].strip()
                if not code or code.startswith("#") or code == "pass":
                    continue
                match = _STRING_PAIR_PATTERN.match(lines[line_index])
                if not match:
                    continue
                keyword, literal = match.group(1), decode_literal(match.group(2))
                if keyword == "old":
                    pending = (line_index + 1, literal)
                elif pending is not None:
                    old_line, old_value = pending
                    entries.append(
                        TlEntry(
                            path=path,
                            language=language,
                            kind="strings",
                            identity=old_value,
                            value=literal,
                            line_no=old_line,
                            end_line=line_index + 1,
                        )
                    )
                    pending = None
        elif target not in _NON_LABEL_BLOCKS:
            body = "\n".join(
                line.strip()
                for line in lines[index + 1 : end]
                if line.strip() and not line.lstrip().startswith("#")
            )
            entries.append(
                TlEntry(
                    path=path,
                    language=language,
                    kind="label",
                    identity=target,
                    value=body,
                    line_no=index + 1,
                    end_line=end,
                )
            )
        index = end
    return entries


def read_text(path: Path) -> str:
    """读取脚本文本（忽略 BOM 与非法字节）。"""
    return path.read_bytes().decode("utf-8-sig", errors="ignore")


def scan_entries(
    root: Path,
    *,
    exclude_dir_names: frozenset[str] | set[str] = frozenset(),
    exclude_files: frozenset[str] | set[str] = frozenset(),
) -> list[TlEntry]:
    """递归扫描 ``root`` 下所有 ``.rpy`` 的翻译条目。

    - ``exclude_dir_names``：需要跳过的目录名（不区分大小写，匹配任一路径分段）
    - ``exclude_files``：需要跳过的文件名（不区分大小写）
    - 符号链接文件一律跳过；条目的 ``path`` 为相对 ``root`` 的路径
    """
    entries: list[TlEntry] = []
    if not root.is_dir():
        return entries
    skip_dirs = {name.casefold() for name in exclude_dir_names}
    skip_files = {name.casefold() for name in exclude_files}
    for path in sorted(root.rglob("*.rpy")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            rel = path.relative_to(root)
        except ValueError:  # pragma: no cover - rglob 结果必然在 root 内
            continue
        if any(part.casefold() in skip_dirs for part in rel.parts[:-1]):
            continue
        if rel.name.casefold() in skip_files:
            continue
        entries.extend(parse_entries(rel, read_text(path)))
    return entries


def string_identities(
    entries: list[TlEntry], *, language: str | None = None
) -> set[str]:
    """取出 ``strings`` 条目的 ``old`` 集合（可按语言过滤）。"""
    return {
        entry.identity
        for entry in entries
        if entry.kind == "strings" and (language is None or entry.language == language)
    }


__all__ = [
    "TlEntry",
    "decode_literal",
    "parse_entries",
    "read_text",
    "scan_entries",
    "string_identities",
]
