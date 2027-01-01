"""从解析后的 TL 文档提取待翻译条目草稿。"""

from __future__ import annotations

import time
from collections import Counter

from ..core.logging import get_logger
from ..store.models import ItemDraft
from .models import TlBlock, TlDocument, TlEntry

logger = get_logger("renpy.extract")


def _entry_context(block: TlBlock, entry: TlEntry) -> dict:
    """组装条目上下文：所属块名、块类型与模板行号。"""
    return {
        "label": block.name,
        "block_kind": block.kind,
        "template_line_no": entry.template_line_no,
    }


def extract_items(
    doc: TlDocument,
    *,
    rel_path: str,
    source_kind: str = "TL",
) -> list[ItemDraft]:
    """把 ``doc`` 中的条目展开为 ``ItemDraft`` 列表。

    - ``STRINGS`` 块：每个 old/new 对产出一条 ``role=STRING``。
    - ``LABEL`` 块：每个模板/目标对产出一条 ``role=DIALOGUE``；
      若说话人是字符串字面量（``"说话人" "对白"``），额外产出一条 ``role=NAME``。
    - ``PYTHON`` / ``OTHER`` 块不产出条目。
    """
    started = time.perf_counter()
    try:
        drafts: list[ItemDraft] = []
        for block in doc.blocks:
            if block.kind == "STRINGS":
                for entry in block.entries:
                    drafts.append(
                        ItemDraft(
                            source_kind=source_kind,
                            file=rel_path,
                            line_no=entry.line_no,
                            block_kind=block.kind,
                            role="STRING",
                            src=entry.src,
                            name_src=None,
                            speaker=None,
                            context=_entry_context(block, entry),
                        )
                    )
            elif block.kind == "LABEL":
                for entry in block.entries:
                    if entry.speaker_kind == "string" and entry.name_src is not None:
                        drafts.append(
                            ItemDraft(
                                source_kind=source_kind,
                                file=rel_path,
                                line_no=entry.line_no,
                                block_kind=block.kind,
                                role="NAME",
                                src=entry.name_src,
                                name_src=entry.name_src,
                                speaker=entry.speaker,
                                context=_entry_context(block, entry),
                            )
                        )
                    drafts.append(
                        ItemDraft(
                            source_kind=source_kind,
                            file=rel_path,
                            line_no=entry.line_no,
                            block_kind=block.kind,
                            role="DIALOGUE",
                            src=entry.src,
                            name_src=entry.name_src,
                            speaker=entry.speaker,
                            context=_entry_context(block, entry),
                        )
                    )
    except Exception:
        logger.exception("提取 TL 条目失败 rel_path=%s", rel_path)
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    role_counts = dict(Counter(draft.role for draft in drafts))
    logger.info(
        "提取 TL 条目完成 rel_path=%s blocks=%d items=%d roles=%s errors=%d 耗时=%.3fms",
        rel_path,
        doc.block_count,
        len(drafts),
        role_counts,
        len(doc.errors),
        duration_ms,
        extra={
            "event": "renpy.extract",
            "duration_ms": duration_ms,
            "detail": {
                "rel_path": rel_path,
                "source_kind": source_kind,
                "blocks": doc.block_count,
                "items": len(drafts),
                "roles": role_counts,
                "errors": len(doc.errors),
            },
        },
    )
    if doc.errors:
        logger.warning(
            "提取时文档包含 %d 处解析问题 rel_path=%s",
            len(doc.errors),
            rel_path,
            extra={
                "event": "renpy.extract.warning",
                "detail": {"rel_path": rel_path, "errors": doc.errors[:20]},
            },
        )
    return drafts
