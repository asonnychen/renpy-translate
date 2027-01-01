"""术语注入与审校阶段的固定译名检查。"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from ..core.database import Database
from ..core.logging import get_logger
from ..store import glossary as glossary_store

logger = get_logger("glossary.inject")


def _contains(rule: dict[str, Any], text: str, *, target: str | None = None) -> bool:
    """判断 ``rule.src``（或指定文本）是否按规则大小写方式出现在 ``text`` 中。"""
    needle = str(rule.get("src") or "") if target is None else target
    if not needle or not text:
        return False
    if bool(rule.get("case_sensitive")):
        return needle in text
    return needle.lower() in text.lower()


def _count_hits(rule: dict[str, Any], text: str) -> int:
    """统计 ``rule.src`` 在文本中的命中次数。"""
    src = str(rule.get("src") or "")
    if not src or not text:
        return 0
    if bool(rule.get("case_sensitive")):
        return text.count(src)
    return text.lower().count(src.lower())


def format_rule_line(rule: dict[str, Any]) -> str:
    """生成单行注入文本：``src -> dst #info``。"""
    info = str(rule.get("info") or "").strip()
    line = f"{rule.get('src')} -> {rule.get('dst')}"
    if info:
        line += f" #{info}"
    return line


def _active_rules(db: Database) -> list[dict[str, Any]]:
    return [
        rule
        for rule in glossary_store.list_rules(db, status="active")
        if rule.get("dst") and rule.get("src")
    ]


def build_injection(db: Database, srcs: Sequence[str], *, budget_chars: int = 1200) -> str:
    """只挑出在本次 ``srcs`` 中字面命中的 active 术语，按 ``src -> dst #info`` 逐行注入。

    按命中次数降序保留，超出 ``budget_chars`` 字符预算时截断。
    """
    started = time.perf_counter()
    budget = int(budget_chars)
    joined = "\n".join(str(src) for src in (srcs or ()) if src)
    if budget <= 0 or not joined:
        return ""
    matched: list[tuple[int, dict[str, Any]]] = []
    for rule in _active_rules(db):
        hits = _count_hits(rule, joined)
        if hits > 0:
            matched.append((hits, rule))
    matched.sort(key=lambda pair: (-pair[0], str(pair[1].get("src"))))
    lines: list[str] = []
    used = 0
    for _hits, rule in matched:
        line = format_rule_line(rule)
        cost = len(line) + (1 if lines else 0)
        if used + cost > budget:
            break
        lines.append(line)
        used += cost
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "生成术语注入文本",
        extra={
            "event": "glossary.inject",
            "detail": {"matched": len(matched), "injected": len(lines), "budget_chars": budget},
            "duration_ms": duration_ms,
        },
    )
    return "\n".join(lines)


def check_terms(db: Database, item: dict[str, Any]) -> list[dict[str, Any]]:
    """检查条目译文是否落实了原文出现的 active 术语。

    返回 ``[{"kind":"term_missing",...}]``：仅在原文出现术语且译文缺少固定译名时产出。
    """
    src_text = str(item.get("src") or "")
    dst_raw = item.get("dst")
    dst_text = "" if dst_raw is None else str(dst_raw)
    item_id = item.get("id")
    issues: list[dict[str, Any]] = []
    for rule in _active_rules(db):
        if not _contains(rule, src_text):
            continue
        expected = str(rule.get("dst") or "")
        if expected and expected in dst_text:
            continue
        issues.append(
            {
                "kind": "term_missing",
                "severity": "warn",
                "item_id": int(item_id) if item_id is not None else None,
                "term": str(rule.get("src") or ""),
                "expected": expected,
                "actual": dst_text,
                "reason": f"原文出现术语 {rule.get('src')}，译文未使用固定译名 {expected}",
            }
        )
    return issues
