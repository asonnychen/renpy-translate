"""端到端流程：绑定 → 抽取 → 禁翻 → 角色卡 → 批次 → 提交 → 回填 → 复用。

全流程不联网，翻译由测试直接构造（模拟子 agent 的提交）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from renpy_translate.batches.io import read_batch, write_batch
from renpy_translate.batches.planner import plan_batches

from renpy_translate.notranslate.service import classify_items
from renpy_translate.pipeline.apply import apply_translations
from renpy_translate.pipeline.steps import extract_tl_items
from renpy_translate.store import items as items_store
from renpy_translate.store.project import bind_project, open_db


def _fake_translations(batch: dict[str, Any]) -> list[dict[str, Any]]:
    """按批次条目构造译文：保留保护结构，ai_judge 条目按不翻译提交。"""
    payload: list[dict[str, Any]] = []
    for item in batch["items"]:
        if item.get("ai_judge"):
            payload.append(
                {"item_id": item["item_id"], "skip": True, "reason": "测试：无意义短文本"}
            )
            continue
        payload.append({"item_id": item["item_id"], "dst": f"译{item['src']}"})
    return payload


def test_full_flow(sample_project: Path) -> None:
    bind_project(sample_project, "schinese")
    db = open_db(sample_project)

    extracted = extract_tl_items(sample_project, "schinese")
    assert extracted["items"] > 0
    assert extracted["errors"] == []

    stats = items_store.items_stats(db)
    assert stats["total"] == extracted["items"]
    assert stats["by_status"].get("pending", 0) > 0

    classified = classify_items(db)
    assert classified["checked"] > 0

    plan = plan_batches(db, batch_items=100, batch_chars=100000)
    assert plan["total_batches"] >= 1

    accepted_total = 0
    for batch_summary in plan["batches"]:
        batch = read_batch(db, batch_summary["batch_key"], mode="translate")
        assert batch["context"]["target_lang"] == "schinese"
        result = write_batch(
            db, batch_summary["batch_key"], _fake_translations(batch), mode="translate"
        )
        accepted_total += result["accepted"]

    assert accepted_total > 0
    assert items_store.items_stats(db)["by_status"].get("pending", 0) == 0

    applied = apply_translations(sample_project, "schinese")
    assert applied["restored"] is True
    assert applied["written_lines"] > 0
    assert applied["snapshot"]

    tl_file = sample_project / "game" / "tl" / "schinese" / "script.rpy"
    assert "译" in tl_file.read_text(encoding="utf-8")

    # 再次抽取：原文未变，译文保留，不应把已译条目打回待译
    again = extract_tl_items(sample_project, "schinese")
    assert again["inserted"] == 0
    assert items_store.items_stats(db)["by_status"].get("pending", 0) == 0


def test_reuse_by_hash(sample_project: Path) -> None:
    bind_project(sample_project, "schinese")
    db = open_db(sample_project)
    extract_tl_items(sample_project, "schinese")

    plan = plan_batches(db, batch_items=100, batch_chars=100000)
    for batch_summary in plan["batches"]:
        batch = read_batch(db, batch_summary["batch_key"])
        write_batch(db, batch_summary["batch_key"], _fake_translations(batch))

    # 手工插入一条与已译条目原文相同的待译条目，验证哈希复用
    first = items_store.list_items(db, status="translated", limit=1)[0]
    items_store.upsert_items(
        db,
        [
            items_store.ItemDraft(
                source_kind="TL",
                file="game/tl/schinese/extra.rpy",
                line_no=999,
                block_kind="LABEL",
                role="DIALOGUE",
                src=first["src"],
            )
        ],
    )
    reused = items_store.reuse_by_hash(db)
    assert reused >= 1


def test_apply_rolls_back_on_failure(sample_project: Path, monkeypatch: Any) -> None:
    """回填失败时必须回滚到快照，且如实返回 restored。"""
    bind_project(sample_project, "schinese")
    db = open_db(sample_project)
    extract_tl_items(sample_project, "schinese")
    plan = plan_batches(db, batch_items=100, batch_chars=100000)
    for batch_summary in plan["batches"]:
        batch = read_batch(db, batch_summary["batch_key"])
        write_batch(db, batch_summary["batch_key"], _fake_translations(batch))

    tl_file = sample_project / "game" / "tl" / "schinese" / "script.rpy"
    before = tl_file.read_bytes()

    from renpy_translate.renpy import writeback

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("模拟写入失败")

    monkeypatch.setattr(writeback, "apply_translations", boom)
    try:
        apply_translations(sample_project, "schinese")
    except RuntimeError:
        pass
    else:  # pragma: no cover - 期望抛错
        raise AssertionError("回填失败应当抛出异常")

    assert tl_file.read_bytes() == before
