"""批次读取与提交校验。"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from ..core.database import Database, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger
from ..glossary.inject import check_terms
from ..notranslate.rules import classify, load_rules_for_lang, needs_ai_judgement
from ..renpy.protect import (
    explicit_newlines,
    extract_protected,
    lines_equal,
    protected_equal,
)
from ..store import batches as batches_store
from ..store import items as items_store
from ..store.notranslate import seed_builtin_rules
from .context import build_context

logger = get_logger("batches.io")

MODES: tuple[str, ...] = ("translate", "review")

_TRANSLATE_INSTRUCTIONS = """\
请翻译本批次的 Ren'Py 文本，只输出 JSON 数组，不要输出解释或 Markdown 代码块。
每个元素格式：
{"item_id": 整数, "dst": "译文", "name_dst": "可选，说话人显示名译文", "skip": false, "reason": ""}
规则：
1. 只能提交本批次列出的 item_id，每个 item_id 只提交一次；
2. 必须原样保留 [变量]、{文本标签} 与 % 格式符，顺序与数量与原文一致；
   显式换行 \\n 的数量也必须一致；
3. 命中 context.notranslate 或 ai_judge=true 的条目若不应翻译，
   返回 {"item_id": .., "skip": true, "reason": "原因"}，否则原样照搬原文；
4. context.glossary 中的术语必须使用给定译名；
   context.characters 中的角色名必须使用给定译名；
5. 译文使用 context.target_lang 指定的目标语言。"""

_REVIEW_INSTRUCTIONS = """\
请审校本批次的 Ren'Py 译文（只读校验，不会写回条目），只输出 JSON 数组，
不要输出解释或 Markdown 代码块。
每个元素格式：
{"item_id": 整数, "dst": "修正后的译文", "name_dst": "可选", "skip": false, "reason": "修改原因"}
规则：
1. 只能处理本批次列出的 item_id；
2. 必须原样保留 [变量]、{文本标签} 与 % 格式符，顺序与数量与原文一致；
   显式换行 \\n 的数量也必须一致；
3. context.glossary 中的术语与 context.characters 中的角色名必须使用给定译名；
4. 无需修改的条目不提交。"""


def _check_mode(mode: str) -> None:
    if mode not in MODES:
        raise ToolError(
            "INVALID_ARGUMENT",
            f"不支持的批次模式: {mode}",
            {"allowed": list(MODES)},
        )


def _target_lang(db: Database) -> str:
    row = db.query_one("SELECT lang FROM project WHERE id = 1")
    return str(row["lang"]) if row and row.get("lang") else "schinese"


def read_batch(db: Database, batch_key: str, *, mode: str = "translate") -> dict[str, Any]:
    """读取批次：条目摘要、上下文与提交说明。``mode`` ∈ ``translate`` / ``review``。"""
    started = time.perf_counter()
    _check_mode(mode)
    batch = batches_store.get_batch(db, batch_key)
    target_lang = _target_lang(db)
    seed_builtin_rules(db)
    rules = load_rules_for_lang(db, target_lang)
    items = items_store.get_items(db, [int(i) for i in batch.get("item_ids") or []])
    item_views: list[dict[str, Any]] = []
    for item in items:
        src = str(item.get("src") or "")
        view: dict[str, Any] = {
            "item_id": int(item["id"]),
            "file": item.get("file"),
            "line_no": item.get("line_no"),
            "role": item.get("role"),
            "speaker": item.get("speaker"),
            "src": src,
            "name_src": item.get("name_src"),
            "status": item.get("status"),
            "ai_judge": needs_ai_judgement(src, rules),
            "skip_reason": item.get("skip_reason"),
        }
        if mode == "review":
            view["dst"] = item.get("dst") or ""
            view["name_dst"] = item.get("name_dst")
        item_views.append(view)
    context = build_context(db, items)
    instructions = _TRANSLATE_INSTRUCTIONS if mode == "translate" else _REVIEW_INSTRUCTIONS
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "读取批次",
        extra={
            "event": "batches.read",
            "detail": {
                "batch_key": batch_key,
                "mode": mode,
                "items": len(item_views),
                "target_lang": target_lang,
            },
            "duration_ms": duration_ms,
        },
    )
    return {
        "batch_key": batch_key,
        "mode": mode,
        "items": item_views,
        "context": context,
        "instructions": instructions,
    }


def write_batch(
    db: Database,
    batch_key: str,
    translations: Sequence[dict[str, Any]],
    *,
    mode: str = "translate",
) -> dict[str, Any]:
    """提交批次译文并做确定性校验。

    校验规则：item_id 属于批次；dst 非空（skip 时必须给 reason）；保护结构一致；
    显式换行数量一致；命中禁翻表不得偏离原文；active 术语缺失记 ``term_missing`` 警告
    （仍接受译文）。``mode="review"`` 只读校验，不写回条目与批次状态。
    返回 ``{"accepted","rejected":[{"item_id","reason"}],"warnings":[{"item_id","reason"}],
    "batch_status"}``：``rejected`` 只含被退回的条目，``warnings`` 是被接受但带警告的条目。
    """
    started = time.perf_counter()
    _check_mode(mode)
    batch = batches_store.get_batch(db, batch_key)
    batch_item_ids = [int(item_id) for item_id in batch.get("item_ids") or []]
    membership = set(batch_item_ids)
    items_by_id = {int(item["id"]): item for item in items_store.get_items(db, batch_item_ids)}
    target_lang = _target_lang(db)
    seed_builtin_rules(db)
    rules = load_rules_for_lang(db, target_lang)

    accepted = 0
    hard_rejected = 0
    warnings = 0
    rejected: list[dict[str, Any]] = []
    warning_items: list[dict[str, Any]] = []
    seen: set[int] = set()

    def reject(item_id: Any, reason: str) -> None:
        """硬退回：该条不写回，批次最终置为 failed。"""
        nonlocal hard_rejected
        hard_rejected += 1
        rejected.append({"item_id": item_id, "reason": reason})

    def warn(item_id: Any, reason: str) -> None:
        """软警告：条目已被接受，仅提示调用方（例如术语未落地）。"""
        warning_items.append({"item_id": item_id, "reason": reason})

    for raw in translations or ():
        if not isinstance(raw, dict):
            reject(None, "提交条目必须是对象")
            continue
        raw_id = raw.get("item_id")
        try:
            item_id = int(raw_id)
        except (TypeError, ValueError):
            reject(raw_id, "item_id 非法")
            continue
        if item_id in seen:
            reject(item_id, "重复提交同一 item_id")
            continue
        seen.add(item_id)
        if item_id not in membership:
            reject(
                item_id,
                f"item_id 不属于该批次（BATCH_ITEM_MISMATCH: {batch_key}）",
            )
            continue
        item = items_by_id.get(item_id)
        if item is None:
            reject(item_id, "条目不存在")
            continue

        if bool(raw.get("skip")):
            reason = str(raw.get("reason") or "").strip()
            if not reason:
                reject(item_id, "skip=true 时必须提供 reason")
                continue
            accepted += 1
            if mode == "translate":
                items_store.mark_skipped(db, item_id, reason)
            continue

        dst_raw = raw.get("dst")
        dst = "" if dst_raw is None else str(dst_raw)
        if not dst.strip():
            reject(item_id, "dst 不能为空")
            continue
        src = str(item.get("src") or "")
        if not protected_equal(src, dst):
            reject(
                item_id,
                f"保护结构不一致（原文 {extract_protected(src)}，译文 {extract_protected(dst)}）",
            )
            continue
        if not lines_equal(src, dst):
            reject(
                item_id,
                "显式换行数量不一致（原文 "
                f"{explicit_newlines(src)}，译文 {explicit_newlines(dst)}）",
            )
            continue
        classification = classify(src, rules)
        if classification.skip and dst.strip() != src.strip():
            reject(
                item_id,
                f"命中禁翻表（{classification.reason}），译文不得偏离原文，请原样返回或 skip",
            )
            continue

        accepted += 1
        name_dst = raw.get("name_dst")
        if mode == "translate":
            items_store.set_translation(
                db,
                item_id,
                dst,
                name_dst=str(name_dst) if isinstance(name_dst, str) and name_dst else None,
                status="translated",
            )
        # 术语缺失只作为警告，不拒绝译文
        for term_issue in check_terms(db, {**item, "dst": dst}):
            warnings += 1
            warn(item_id, f"term_missing: {term_issue.get('reason', '')}")

    if mode == "review":
        batch_status = str(batch.get("status") or "planned")
    elif hard_rejected > 0:
        updated = batches_store.update_batch(
            db,
            batch_key,
            status="failed",
            result={
                "accepted": accepted,
                "rejected": hard_rejected,
                "warnings": warnings,
                "finished_at": now_ms(),
            },
        )
        batch_status = str(updated.get("status") or "failed")
    elif accepted > 0:
        updated = batches_store.update_batch(
            db,
            batch_key,
            status="submitted",
            result={
                "accepted": accepted,
                "warnings": warnings,
                "finished_at": now_ms(),
            },
        )
        batch_status = str(updated.get("status") or "submitted")
    else:
        batch_status = str(batch.get("status") or "planned")

    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    log_detail = {
        "batch_key": batch_key,
        "mode": mode,
        "accepted": accepted,
        "rejected": hard_rejected,
        "warnings": warnings,
    }
    if hard_rejected or warnings:
        logger.warning(
            "批次提交存在退回或警告",
            extra={
                "event": "batches.write.rejected",
                "detail": {"code": "TRANSLATION_REJECTED", **log_detail},
                "duration_ms": duration_ms,
            },
        )
    logger.info(
        "批次提交完成",
        extra={
            "event": "batches.write",
            "detail": {**log_detail, "batch_status": batch_status},
            "duration_ms": duration_ms,
        },
    )
    return {
        "accepted": accepted,
        "rejected": rejected,
        "warnings": warning_items,
        "batch_status": batch_status,
    }
