"""术语服务：证据收集 → 写入候选 → 校验，返回统计。"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from ..core.database import Database
from ..core.logging import get_logger
from ..store import glossary as glossary_store
from .collect import collect_evidence, evidence_for_src, line_ratio_for_src, load_items
from .validate import validate_rules

logger = get_logger("glossary.service")


def _enrich_candidates(db: Database, candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """给外部传入的候选补齐证据（优先复用收集结果，缺失时按库内条目统计）。"""
    evidence_by_text = {str(e["text"]): e for e in collect_evidence(db)}
    items = load_items(db)
    enriched: list[dict[str, Any]] = []
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        src = str(raw.get("src") or raw.get("text") or "").strip()
        if not src:
            continue
        evidence = dict(raw.get("evidence") or {}) if isinstance(raw.get("evidence"), dict) else {}
        collected = evidence_by_text.get(src)
        if collected is not None and not evidence.get("samples"):
            evidence.setdefault("count", collected["count"])
            evidence.setdefault("files", list(collected["files"]))
            evidence.setdefault("samples", list(collected["samples"]))
            evidence.setdefault("positions", list(collected.get("positions") or []))
        if not evidence.get("samples"):
            computed = evidence_for_src(items, src)
            evidence.setdefault("count", computed["count"])
            evidence.setdefault("files", list(computed["files"]))
            evidence.setdefault("samples", list(computed["samples"]))
            evidence.setdefault("positions", list(computed["positions"]))
        if evidence.get("line_ratio") is None:
            evidence["line_ratio"] = line_ratio_for_src(items, src)
        entry = dict(raw)
        entry["src"] = src
        entry["evidence"] = evidence
        enriched.append(entry)
    return enriched


def run_glossary(
    db: Database, *, candidates: Sequence[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """执行术语流程：收集证据、写入候选并校验，返回统计结果。

    ``candidates`` 由调用方（模型或用户）提供；缺省时把证据收集结果作为无译名候选写入，
    这些候选会因缺少 ``dst`` 被校验淘汰。
    """
    started = time.perf_counter()
    evidence = collect_evidence(db)
    if candidates is None:
        to_write: list[dict[str, Any]] = [
            {
                "src": entry["text"],
                "info": None,
                "category": None,
                "evidence": {
                    "count": entry["count"],
                    "files": list(entry["files"]),
                    "samples": list(entry["samples"]),
                    "positions": list(entry.get("positions") or []),
                    "line_ratio": entry.get("line_ratio", 1.0),
                },
            }
            for entry in evidence
        ]
    else:
        to_write = _enrich_candidates(db, candidates)

    upsert_stats = glossary_store.upsert_rules(db, to_write)
    validation = validate_rules(db, to_write)
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    stats: dict[str, Any] = {
        "evidence": len(evidence),
        "candidates": len(to_write),
        "inserted": int(upsert_stats.get("inserted", 0)),
        "updated": int(upsert_stats.get("updated", 0)),
        "active": int(validation.get("active", 0)),
        "rejected": int(validation.get("rejected", 0)),
        "conflict": int(validation.get("conflict", 0)),
        "duration_ms": duration_ms,
    }
    logger.info(
        "术语任务完成",
        extra={
            "event": "glossary.run",
            "detail": stats,
            "duration_ms": duration_ms,
        },
    )
    return stats
