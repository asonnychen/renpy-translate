"""禁翻表规则匹配。

规则数据存在 ``store/notranslate.py``（内置规则 + 用户增删），这里只做匹配与判定。

匹配语义：
- ``regex``：``re.fullmatch``，忽略大小写
- ``literal``：整串相等（忽略大小写）
- ``prefix`` / ``suffix``：前 / 后缀匹配（忽略大小写）
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..core.database import Database
from ..core.logging import get_logger
from ..store.notranslate import list_rules, rules_for_lang

logger = get_logger("notranslate.rules")

CATEGORIES: tuple[str, ...] = (
    "number",
    "url",
    "path",
    "code",
    "tag",
    "placeholder",
    "symbol",
    "already_target",
    "unit",
    "ai_judged",
)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

#: 判定优先级：越具体越靠前，避免 IP 被版本号或纯数字规则抢先命中
CATEGORY_PRIORITY: dict[str, int] = {
    "url": 0,
    "path": 1,
    "code": 2,
    "placeholder": 3,
    "tag": 4,
    "symbol": 5,
    "number": 6,
    "unit": 7,
    "already_target": 8,
}


def _sorted_rules(rows: list[dict[str, Any]]) -> list[Rule]:
    """按类别优先级 + id 排序，保证判定结果稳定。"""
    rules = [_to_rule(row) for row in rows]
    return sorted(rules, key=lambda rule: (CATEGORY_PRIORITY.get(rule.category, 50), rule.id))


@dataclass(frozen=True)
class Rule:
    """一条禁翻规则。"""

    id: int
    pattern: str
    kind: str
    category: str
    enabled: bool
    note: str | None = None
    source: str = "builtin"


@dataclass(frozen=True)
class Classification:
    """一次判定结果。"""

    skip: bool
    category: str | None = None
    reason: str | None = None
    rule_id: int | None = None


def _to_rule(row: dict[str, Any]) -> Rule:
    return Rule(
        id=int(row["id"]),
        pattern=str(row["pattern"]),
        kind=str(row["kind"]),
        category=str(row["category"]),
        enabled=bool(row.get("enabled", 1)),
        note=row.get("note"),
        source=str(row.get("source") or "builtin"),
    )


def load_rules(db: Database) -> list[Rule]:
    """读取全部已启用规则。"""
    return _sorted_rules(list(list_rules(db, enabled_only=True)))


def load_rules_for_lang(db: Database, lang: str) -> list[Rule]:
    """按目标语言读取已启用规则（``already_target`` 仅中文目标启用）。"""
    return _sorted_rules(list(rules_for_lang(db, lang)))


def _matches(rule: Rule, text: str) -> bool:
    """单条规则是否命中。"""
    candidate = text.strip()
    if not candidate:
        return False
    pattern = rule.pattern
    if rule.kind == "regex":
        try:
            return re.fullmatch(pattern, candidate, re.IGNORECASE) is not None
        except re.error as exc:
            logger.warning(
                "禁翻规则正则非法 rule_id=%s error=%s",
                rule.id,
                exc,
                extra={"event": "notranslate.rule.invalid", "detail": {"rule_id": rule.id}},
            )
            return False
    if rule.kind == "literal":
        return candidate.casefold() == pattern.casefold()
    if rule.kind == "prefix":
        return candidate.casefold().startswith(pattern.casefold())
    if rule.kind == "suffix":
        return candidate.casefold().endswith(pattern.casefold())
    return False


def classify(text: str, rules: Sequence[Rule]) -> Classification:
    """判定文本是否不翻译；命中第一条规则即返回。"""
    for rule in rules:
        if not rule.enabled:
            continue
        if _matches(rule, text):
            reason = f"{rule.category}: {rule.note or rule.pattern}"
            return Classification(skip=True, category=rule.category, reason=reason, rule_id=rule.id)
    return Classification(skip=False)


def needs_ai_judgement(text: str, rules: Sequence[Rule]) -> bool:
    """规则无法判定、需要模型判断是否为「无意义文本」时返回 ``True``。

    命中规则（已确定不翻译）返回 ``False``；其余情况下，短文本或极短的外文短语
    交给模型判断（例如缩写、拟声词、符号组合）。
    """
    if classify(text, rules).skip:
        return False
    stripped = text.strip()
    if not stripped:
        return False
    if len(stripped) <= 12:
        return True
    if not _CJK_RE.search(stripped) and len(stripped.split()) <= 2:
        return True
    return False
