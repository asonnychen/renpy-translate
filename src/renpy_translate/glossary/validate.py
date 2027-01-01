"""术语规则校验（确定性，不调用模型）。

按顺序执行，任一条命中即淘汰或降级：
1. ``src`` 含保护结构（``[..]`` / ``{..}`` / ``%``）→ ``rejected``；
2. 缺少译名 ``dst`` → ``rejected``；
3. 字面命中：出现次数 >= 2 且样本中字面可见，否则 ``rejected``；
4. 普通词误伤：停用词、``dst`` 等于 ``src``、子串出现在 >= 30% 的行内 → ``rejected``；
5. 既有冲突：同 ``src`` 已有 ``active`` 但 ``dst`` 不同 → 新规则 ``conflict``（保留既有 active）；
   同 ``dst`` 指向多个 ``src`` → 全部 ``conflict``；
6. 大小写碰撞：同 ``src`` 存在多种大小写形态 → ``case_sensitive=1``。
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from ..core.database import Database, dumps, now_ms
from ..core.logging import get_logger
from ..store import glossary as glossary_store
from .collect import STOPWORDS, evidence_for_src, line_ratio_for_src, load_items

logger = get_logger("glossary.validate")

_PROTECTED_RE = re.compile(r"\[[^\[\]]*\]|\{[^{}]*\}|%")
COMMON_LINE_RATIO = 0.30


def _field(raw: Any, name: str, default: Any = None) -> Any:
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def _normalize_candidate(raw: Any, items: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """把候选统一为规则字典，并补齐缺失的证据。"""
    src = str(_field(raw, "src") or _field(raw, "text") or "").strip()
    if not src:
        return None
    dst_raw = _field(raw, "dst")
    dst: str | None
    if dst_raw is None:
        dst = None
    else:
        dst = str(dst_raw).strip()
    evidence_raw = _field(raw, "evidence")
    evidence: dict[str, Any] = dict(evidence_raw) if isinstance(evidence_raw, Mapping) else {}
    for key in ("count", "files", "samples", "positions", "line_ratio"):
        value = _field(raw, key)
        if value is not None and key not in evidence:
            evidence[key] = value
    computed: dict[str, Any] | None = None

    def fill(key: str) -> Any:
        nonlocal computed
        if computed is None:
            computed = evidence_for_src(items, src)
        value = evidence.get(key)
        if value is None or (isinstance(value, (list, int)) and not value):
            evidence[key] = computed[key]
        return evidence[key]

    fill("samples")
    fill("files")
    fill("positions")
    if not evidence.get("count"):
        fill("count")
    if evidence.get("line_ratio") is None:
        evidence["line_ratio"] = line_ratio_for_src(items, src)
    info_raw = _field(raw, "info")
    if info_raw is None:
        info_raw = _field(raw, "note")
    category_raw = _field(raw, "category")
    return {
        "src": src,
        "dst": dst,
        "info": str(info_raw) if info_raw is not None else None,
        "category": str(category_raw) if category_raw is not None else None,
        "case_sensitive": bool(_field(raw, "case_sensitive", False)),
        "evidence": evidence,
        "status": "active",
        "reason": None,
    }


def _set_status(rule: dict[str, Any], status: str, reason: str) -> dict[str, Any]:
    rule["status"] = status
    rule["reason"] = reason
    return rule


def _persist(db: Database, rule: dict[str, Any]) -> None:
    """把校验结果写回 ``glossary_rules``；既有 active 规则不被新候选降级。"""
    src = str(rule["src"])
    row = db.query_one("SELECT * FROM glossary_rules WHERE src = ?", (src,))
    if row is None:
        return
    evidence = dict(rule.get("evidence") or {})
    if rule.get("reason"):
        evidence["reason"] = rule["reason"]
    now = now_ms()
    was_active = str(row.get("status") or "") == "active"
    case_sensitive = 1 if (rule.get("case_sensitive") or row.get("case_sensitive")) else 0
    if was_active and rule["status"] != "active":
        # 保留既有 active 规则的译名与状态，只补充证据与大小写标记
        db.execute(
            "UPDATE glossary_rules SET case_sensitive = ?, evidence = ?, updated_at = ?"
            " WHERE id = ?",
            (case_sensitive, dumps(evidence), now, row["id"]),
        )
        return
    db.execute(
        "UPDATE glossary_rules SET dst = ?, info = COALESCE(info, ?),"
        " category = COALESCE(category, ?), case_sensitive = ?, status = ?, evidence = ?,"
        " updated_at = ? WHERE id = ?",
        (
            rule["dst"] if rule["dst"] is not None else row.get("dst"),
            rule["info"],
            rule["category"],
            case_sensitive,
            rule["status"],
            dumps(evidence),
            now,
            row["id"],
        ),
    )


def validate_rules(db: Database, candidates: Sequence[dict]) -> dict[str, int]:
    """校验候选规则并写回数据库状态，返回 ``{"active","rejected","conflict"}`` 计数。"""
    started = time.perf_counter()
    items = load_items(db)
    existing = glossary_store.list_rules(db)
    existing_active: dict[str, dict[str, Any]] = {
        str(row["src"]): row for row in existing if row.get("status") == "active" and row.get("src")
    }
    existing_lower: dict[str, set[str]] = defaultdict(set)
    for row in existing:
        if row.get("status") == "active" and row.get("src"):
            existing_lower[str(row["src"]).lower()].add(str(row["src"]))

    normalized: list[dict[str, Any]] = []
    for raw in candidates or ():
        candidate = _normalize_candidate(raw, items)
        if candidate is not None:
            normalized.append(candidate)
    if normalized:
        glossary_store.upsert_rules(
            db,
            [
                {
                    "src": cand["src"],
                    "dst": cand["dst"],
                    "info": cand["info"],
                    "category": cand["category"],
                    "case_sensitive": cand["case_sensitive"],
                    "evidence": cand["evidence"],
                }
                for cand in normalized
            ],
        )

    # 合并同批候选：完全相同的 src 只保留首个；同 src 不同 dst 记为冲突
    merged: dict[str, dict[str, Any]] = {}
    duplicate_conflict: set[str] = set()
    for cand in normalized:
        src = cand["src"]
        if src in merged:
            if (merged[src].get("dst") or "") != (cand.get("dst") or ""):
                duplicate_conflict.add(src)
            continue
        merged[src] = cand

    rules: list[dict[str, Any]] = []
    for src, cand in merged.items():
        rule = dict(cand)
        rule["evidence"] = dict(cand.get("evidence") or {})
        rules.append(rule)

        # 5. 保护结构（优先判断，避免后续误判为普通词）
        if _PROTECTED_RE.search(src):
            _set_status(rule, "rejected", "src 含保护结构，应由保护结构机制处理")
            continue
        if not rule["dst"]:
            _set_status(rule, "rejected", "缺少译名 dst")
            continue

        # 1. 字面命中：出现次数 >= 2 且样本中能字面匹配到 src
        evidence = rule["evidence"]
        count = int(evidence.get("count", 0) or 0)
        samples = evidence.get("samples") or []
        literal_hit = any(src in str(sample) for sample in samples)
        if count < 2 or not literal_hit:
            _set_status(
                rule,
                "rejected",
                f"字面命中不足：出现 {count} 次，样本字面命中={literal_hit}",
            )
            continue

        # 3. 普通词误伤
        if src.lower() in STOPWORDS:
            _set_status(rule, "rejected", "普通词（停用词）")
            continue
        if rule["dst"].lower() == src.lower():
            _set_status(rule, "rejected", "dst 等于 src")
            continue
        ratio = evidence.get("line_ratio")
        if ratio is not None and float(ratio) >= COMMON_LINE_RATIO:
            _set_status(rule, "rejected", f"普通词（出现在 {float(ratio):.0%} 的行中）")
            continue

        if src in duplicate_conflict:
            _set_status(rule, "conflict", "同批候选同 src 不同 dst")
            continue

        # 4. 既有冲突：同 src 已有 active 规则
        existing_same_src = existing_active.get(src)
        if existing_same_src is not None:
            if str(existing_same_src.get("dst") or "").strip() == rule["dst"]:
                rule["info"] = existing_same_src.get("info") or rule["info"]
                rule["case_sensitive"] = (
                    bool(existing_same_src.get("case_sensitive")) or rule["case_sensitive"]
                )
                continue
            _set_status(
                rule,
                "conflict",
                f"与既有 active 规则冲突：既有 dst={existing_same_src.get('dst')}",
            )
            continue
        # 同 dst 指向既有 active 的其他 src → 冲突
        same_dst_other = next(
            (
                other
                for other in existing_active.values()
                if str(other.get("src")) != src
                and str(other.get("dst") or "").strip() == rule["dst"]
            ),
            None,
        )
        if same_dst_other is not None:
            _set_status(rule, "conflict", f"同 dst 指向多个 src：{same_dst_other.get('src')}")
            continue

    # 2. 大小写碰撞：同 src（忽略大小写）存在多种大小写形态 → case_sensitive=True
    case_groups: dict[str, set[str]] = defaultdict(set)
    for lower, forms in existing_lower.items():
        case_groups[lower].update(forms)
    for rule in rules:
        case_groups[str(rule["src"]).lower()].add(str(rule["src"]))
    for rule in rules:
        if len(case_groups.get(str(rule["src"]).lower(), set())) > 1:
            rule["case_sensitive"] = True
    # 既有 active 规则撞大小写形态时同步标记 case_sensitive
    for forms in case_groups.values():
        if len(forms) <= 1:
            continue
        for src_form in forms:
            existing_rule = existing_active.get(src_form)
            if existing_rule is not None and not existing_rule.get("case_sensitive"):
                db.execute(
                    "UPDATE glossary_rules SET case_sensitive = 1, updated_at = ? WHERE src = ?",
                    (now_ms(), src_form),
                )

    # 4b. 同 dst 指向多个 active src（本批）→ 全部置 conflict
    dst_groups: dict[str, set[str]] = defaultdict(set)
    for rule in rules:
        if rule["status"] == "active" and rule["dst"]:
            dst_groups[str(rule["dst"])].add(str(rule["src"]))
    for rule in rules:
        if rule["status"] == "active" and len(dst_groups.get(str(rule["dst"]), set())) > 1:
            others = sorted(dst_groups[str(rule["dst"])])
            _set_status(rule, "conflict", f"同 dst 指向多个 src：{', '.join(others)}")

    for rule in rules:
        _persist(db, rule)

    counts = {
        "active": sum(1 for rule in rules if rule["status"] == "active"),
        "rejected": sum(1 for rule in rules if rule["status"] == "rejected"),
        "conflict": sum(1 for rule in rules if rule["status"] == "conflict"),
    }
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "术语规则校验完成",
        extra={
            "event": "glossary.validate",
            "detail": {"total": len(rules), **counts},
            "duration_ms": duration_ms,
        },
    )
    return counts
