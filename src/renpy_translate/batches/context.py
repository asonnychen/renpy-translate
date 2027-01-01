"""批次上下文：角色译名、术语、禁翻规则与保护结构提示。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..characters.cards import build_injection as build_character_injection
from ..core.database import Database
from ..core.logging import get_logger
from ..glossary.inject import build_injection as build_glossary_injection
from ..store.notranslate import rules_for_lang, seed_builtin_rules

logger = get_logger("batches.context")

GLOSSARY_BUDGET_CHARS = 1200

PROTECTED_HINT = (
    "译文必须原样保留 [变量]、{文本标签} 与 % 格式符，顺序与数量与原文一致；"
    "显式换行 \\n 的数量也必须与原文一致。命中禁翻表的条目请原文照搬或返回 skip。"
)


def _target_lang(db: Database) -> str:
    row = db.query_one("SELECT lang FROM project WHERE id = 1")
    return str(row["lang"]) if row and row.get("lang") else "schinese"


def build_context(db: Database, items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """生成批次上下文：只注入本批次出现的角色、命中的术语与禁翻规则。"""
    target_lang = _target_lang(db)
    speakers: list[str] = []
    srcs: list[str] = []
    for item in items or ():
        for key in ("speaker", "name_src"):
            value = item.get(key)
            if value and str(value) not in speakers:
                speakers.append(str(value))
        src = item.get("src")
        if src:
            srcs.append(str(src))

    characters_text = build_character_injection(db, speakers)
    characters = [line for line in characters_text.splitlines() if line]
    glossary_text = build_glossary_injection(db, srcs, budget_chars=GLOSSARY_BUDGET_CHARS)
    glossary = [line for line in glossary_text.splitlines() if line]

    seed_builtin_rules(db)
    notranslate = [
        {
            "pattern": rule["pattern"],
            "kind": rule["kind"],
            "category": rule["category"],
            "note": rule.get("note"),
        }
        for rule in rules_for_lang(db, target_lang)
    ]

    context = {
        "characters": characters,
        "glossary": glossary,
        "notranslate": notranslate,
        "protected_hint": PROTECTED_HINT,
        "target_lang": target_lang,
    }
    logger.info(
        "构建批次上下文",
        extra={
            "event": "batches.context",
            "detail": {
                "items": len(items or ()),
                "characters": len(characters),
                "glossary": len(glossary),
                "notranslate": len(notranslate),
                "target_lang": target_lang,
            },
        },
    )
    return context
