"""禁翻表判定服务：按规则批量判定条目并标记为不翻译。

流程：
1. 幂等补齐内置规则（``seed_builtin_rules``）
2. 按项目目标语言加载规则（``already_target`` 仅中文目标启用），拿不到项目时退回全部规则
3. 逐条判定来源文本，命中规则则 ``status=skipped``、译文直接写回原文并记 ``skip_reason``
4. ``dry_run=True`` 时只统计不落库
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from typing import Any

from ..core.database import Database, loads
from ..core.errors import ToolError
from ..core.logging import get_logger
from ..store import items as items_store
from ..store import notranslate as rules_store
from ..store import project as project_store
from .rules import Rule, classify, load_rules, load_rules_for_lang

logger = get_logger("notranslate.service")


def _resolve_lang(db: Database) -> str | None:
    """解析项目目标语言；没有项目记录时返回 ``None``。"""
    try:
        row = db.query_one("SELECT game_dir, lang FROM project WHERE id = 1")
    except sqlite3.Error:
        return None
    if not row:
        return None
    game_dir = str(row.get("game_dir") or "").strip()
    if game_dir:
        try:
            return project_store.get_project(game_dir).lang
        except ToolError:
            # 游戏目录不可用（测试库或目录已移动）时退回直接读 project 表
            pass
    lang = str(row.get("lang") or "").strip()
    return lang or None


def _load_rules_for_db(db: Database) -> tuple[list[Rule], str | None]:
    """先补齐内置规则，再按项目语言取规则。"""
    rules_store.seed_builtin_rules(db)
    lang = _resolve_lang(db)
    if lang:
        return load_rules_for_lang(db, lang), lang
    return load_rules(db), None


def _select_items(db: Database, item_ids: Sequence[int] | None) -> list[dict[str, Any]]:
    """取待判定条目；``item_ids`` 为空时取全部 ``pending`` 条目。"""
    if item_ids:
        unique: list[int] = []
        seen: set[int] = set()
        for raw in item_ids:
            item_id = int(raw)
            if item_id not in seen:
                seen.add(item_id)
                unique.append(item_id)
        return items_store.get_items(db, unique)
    rows = db.query("SELECT * FROM items WHERE status = 'pending' ORDER BY id")
    for row in rows:
        if isinstance(row.get("context"), str):
            row["context"] = loads(row["context"])
    return rows


def classify_items(
    db: Database,
    *,
    item_ids: Sequence[int] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """按禁翻规则判定条目。

    - ``item_ids`` 为空（``None`` 或空序列）时处理全部 ``status='pending'`` 的条目
    - 命中的条目调用 ``items_store.mark_skipped``（译文写回原文 + 记 ``skip_reason``）
    - ``dry_run=True`` 只统计不落库

    返回：``{"checked","skipped","by_category":{...},"dry_run"}``。
    """
    started = time.perf_counter()
    try:
        rules, lang = _load_rules_for_db(db)
        items = _select_items(db, item_ids)
        checked = 0
        skipped = 0
        by_category: dict[str, int] = {}
        for item in items:
            checked += 1
            result = classify(str(item.get("src") or ""), rules)
            if not result.skip:
                continue
            category = result.category or "unknown"
            by_category[category] = by_category.get(category, 0) + 1
            skipped += 1
            if not dry_run:
                reason = result.reason or f"{category}: 命中禁翻规则 #{result.rule_id}"
                items_store.mark_skipped(db, int(item["id"]), reason)
        payload: dict[str, Any] = {
            "checked": checked,
            "skipped": skipped,
            "by_category": by_category,
            "dry_run": bool(dry_run),
        }
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info(
            "禁翻表判定完成",
            extra={
                "event": "notranslate.classify",
                "detail": {
                    **payload,
                    "rules": len(rules),
                    "lang": lang,
                    "item_ids": list(item_ids) if item_ids else None,
                },
                "duration_ms": duration_ms,
            },
        )
        return payload
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转为可读错误并留堆栈
        logger.exception(
            "禁翻表判定失败",
            extra={
                "event": "notranslate.classify.failed",
                "detail": {
                    "item_ids": list(item_ids) if item_ids else None,
                    "dry_run": bool(dry_run),
                    "error": str(exc),
                },
            },
        )
        raise ToolError("INTERNAL_ERROR", f"禁翻表判定失败: {exc}") from exc
