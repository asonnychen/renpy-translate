"""Ren'Py TL 解析与写回的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field

# 解析器能识别的块类型（``SOURCE`` 等抽取侧块类型见 ``store.models.BLOCK_KINDS``）
BLOCK_KINDS: tuple[str, ...] = ("LABEL", "STRINGS", "PYTHON", "OTHER")
ROLES: tuple[str, ...] = ("DIALOGUE", "NAME", "STRING")


class ParseError(ValueError):
    """单条 TL 语句或块头无法解析。"""


@dataclass
class TlString:
    """行内的一个字符串字面量（偏移相对所在行文本）。"""

    start: int
    end: int
    content_start: int
    content_end: int
    quote: str
    raw: str
    value: str


@dataclass
class TlStatement:
    """解析后的 say / renpy.say 语句。"""

    kind: str
    speaker_kind: str
    speaker: str | None
    speaker_literal: TlString | None
    dialogue: TlString
    literals: list[TlString]
    skeleton: str


@dataclass
class TlEntry:
    """模板行与目标行配对后的一个条目（主槽位）。"""

    block_kind: str
    role: str
    line_no: int
    template_line_no: int | None
    src: str
    dst: str
    name_src: str | None = None
    name_dst: str | None = None
    speaker: str | None = None
    speaker_kind: str | None = None
    template_skeleton: str = ""
    target_skeleton: str = ""
    template_literal_count: int = 0
    target_literal_count: int = 0
    target_literal: TlString | None = None


@dataclass
class TlBlock:
    """一个 ``translate`` 块。"""

    kind: str
    lang: str
    name: str
    header_line_no: int
    start_line: int
    end_line: int = 0
    entries: list[TlEntry] = field(default_factory=list)


@dataclass
class TlDocument:
    """解析一个 TL 文件的产物。"""

    blocks: list[TlBlock] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    path: str | None = None

    @property
    def entries(self) -> list[TlEntry]:
        """按块顺序展开全部条目。"""
        return [entry for block in self.blocks for entry in block.entries]

    @property
    def block_count(self) -> int:
        """块数量。"""
        return len(self.blocks)

    @property
    def entry_count(self) -> int:
        """条目数量。"""
        return sum(len(block.entries) for block in self.blocks)
