"""缓存层数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field

SOURCE_KINDS: tuple[str, ...] = ("TL", "DIRECT_RPY", "SOURCE", "HOOK")
BLOCK_KINDS: tuple[str, ...] = ("LABEL", "STRINGS", "PYTHON", "OTHER", "SOURCE")
ROLES: tuple[str, ...] = ("DIALOGUE", "NAME", "STRING")
STATUSES: tuple[str, ...] = ("pending", "translated", "reviewing", "fixed", "failed", "skipped")
CHARACTER_KINDS: tuple[str, ...] = ("character", "dynamic", "say", "alias")
CHARACTER_STATUSES: tuple[str, ...] = ("draft", "confirmed", "rejected")
GLOSSARY_STATUSES: tuple[str, ...] = ("candidate", "active", "rejected", "conflict")
BATCH_STATUSES: tuple[str, ...] = ("planned", "claimed", "submitted", "failed")


@dataclass
class ItemDraft:
    """抽取产物：写入 ``items`` 表前的一份草稿。"""

    source_kind: str
    file: str
    line_no: int
    block_kind: str
    role: str
    src: str
    name_src: str | None = None
    speaker: str | None = None
    context: dict | None = None


@dataclass
class CharacterDraft:
    """角色扫描产物。"""

    identifier: str
    src_name: str
    kind: str = "say"
    aliases: list[str] = field(default_factory=list)
    evidence: dict | None = None
