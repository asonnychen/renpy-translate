"""翻译批次测试：规划切块、批次读取上下文、提交校验与状态流转。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from renpy_translate.batches.io import read_batch, write_batch
from renpy_translate.batches.planner import plan_batches
from renpy_translate.core.database import Database
from renpy_translate.core.errors import ToolError
from renpy_translate.store import batches as batches_store
from renpy_translate.store import characters as characters_store
from renpy_translate.store import glossary as glossary_store
from renpy_translate.store import items as items_store
from renpy_translate.store.models import CharacterDraft, ItemDraft
from renpy_translate.store.project import bind_project, open_db

BATCH_KEY_RE = re.compile(r"^b_\d{14}_\d{3}$")


def _make_db(tmp_path: Path) -> Database:
    root = tmp_path / "proj"
    (root / "game").mkdir(parents=True)
    bind_project(root, "schinese")
    return open_db(root)


def _add_item(
    db: Database,
    line_no: int,
    src: str,
    *,
    file_name: str = "script.rpy",
    speaker: str | None = None,
    name_src: str | None = None,
    source_kind: str = "TL",
    role: str = "DIALOGUE",
) -> dict[str, Any]:
    items_store.upsert_items(
        db,
        [
            ItemDraft(
                source_kind=source_kind,
                file=file_name,
                line_no=line_no,
                block_kind="LABEL",
                role=role,
                src=src,
                speaker=speaker,
                name_src=name_src,
            )
        ],
    )
    row = next(
        item
        for item in items_store.list_items(db, limit=1000)
        if item["file"] == file_name and item["line_no"] == line_no and item["role"] == role
    )
    return row


def _add_character(db: Database, identifier: str, src_name: str, dst_name: str) -> None:
    characters_store.upsert_characters(
        db, [CharacterDraft(identifier=identifier, src_name=src_name)]
    )
    row = next(
        item for item in characters_store.list_characters(db) if item["identifier"] == identifier
    )
    characters_store.update_character(db, int(row["id"]), dst_name=dst_name, status="confirmed")


def _add_term(db: Database, src: str, dst: str) -> None:
    glossary_store.upsert_rules(db, [{"src": src, "dst": dst}])
    rows = {row["src"]: row for row in glossary_store.list_rules(db)}
    glossary_store.set_rule_status(db, int(rows[src]["id"]), "active")


# --------------------------------------------------------------------- plan_batches


def test_plan_batches_chunks_by_file_and_item_limit(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    for index in range(1, 6):
        _add_item(db, index, f"Hello world script {index}")
    for index in range(1, 4):
        _add_item(db, index, f"Hello world screens {index}", file_name="screens.rpy")

    result = plan_batches(db, batch_items=40, batch_chars=6000)
    assert result["total_items"] == 8
    assert result["total_batches"] == 2
    by_file = {batch["file"]: batch for batch in result["batches"]}
    assert set(by_file) == {"script.rpy", "screens.rpy"}
    assert by_file["script.rpy"]["item_count"] == 5
    assert by_file["screens.rpy"]["item_count"] == 3
    for batch in result["batches"]:
        assert BATCH_KEY_RE.match(batch["batch_key"])
        row = batches_store.get_batch(db, batch["batch_key"])
        assert row["status"] == "planned"
        assert row["item_ids"] == batch["item_ids"]
        items = items_store.get_items(db, batch["item_ids"])
        assert batch["chars"] == sum(len(item["src"]) for item in items)

    script_batches = plan_batches(db, batch_items=2, batch_chars=6000, file="script.rpy")
    assert script_batches["total_items"] == 5
    assert [batch["item_count"] for batch in script_batches["batches"]] == [2, 2, 1]
    previous_keys = {batch["batch_key"] for batch in result["batches"]}
    new_keys = {batch["batch_key"] for batch in script_batches["batches"]}
    assert previous_keys.isdisjoint(new_keys)


def test_plan_batches_chunks_by_char_limit_and_filters(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _add_item(db, 1, "aaaa", file_name="screens.rpy")
    _add_item(db, 2, "bbbb", file_name="screens.rpy")
    _add_item(db, 3, "cccc", file_name="screens.rpy")
    source_item = _add_item(db, 1, "source text", file_name="extra.rpy", source_kind="SOURCE")

    char_limited = plan_batches(db, batch_items=40, batch_chars=8, file="screens.rpy")
    assert [batch["item_count"] for batch in char_limited["batches"]] == [2, 1]
    assert [batch["chars"] for batch in char_limited["batches"]] == [8, 4]

    by_kind = plan_batches(db, source_kind="SOURCE", batch_items=40, batch_chars=6000)
    assert by_kind["total_items"] == 1
    assert by_kind["batches"][0]["item_ids"] == [source_item["id"]]

    # 已标记 skipped 的条目不会被 pending 过滤命中
    items_store.mark_skipped(db, source_item["id"], "测试跳过")
    pending_source = plan_batches(db, source_kind="SOURCE", batch_items=40, batch_chars=6000)
    assert pending_source["total_items"] == 0
    assert pending_source["total_batches"] == 0


# --------------------------------------------------------------------- read_batch


def test_read_batch_fields_context_and_ai_judge(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    i1 = _add_item(db, 1, "Yes", speaker="e", name_src="Eileen")
    i2 = _add_item(db, 2, "I always want to know more about you.", speaker="e", name_src="Eileen")
    i3 = _add_item(db, 3, "100%", speaker="m", name_src="Mysterious Girl")
    _add_character(db, "e", "Eileen", "艾琳")
    _add_term(db, "always", "总是")

    planned = plan_batches(db, batch_items=40, batch_chars=6000)
    key = planned["batches"][0]["batch_key"]
    data = read_batch(db, key)

    assert data["batch_key"] == key
    assert data["mode"] == "translate"
    assert "JSON" in data["instructions"]
    views = {view["item_id"]: view for view in data["items"]}
    assert set(views) == {i1["id"], i2["id"], i3["id"]}
    required = {
        "item_id",
        "file",
        "line_no",
        "role",
        "speaker",
        "src",
        "name_src",
        "status",
        "ai_judge",
        "skip_reason",
    }
    for view in data["items"]:
        assert required <= set(view)
    assert views[i1["id"]]["ai_judge"] is True
    assert views[i2["id"]]["ai_judge"] is False
    assert views[i3["id"]]["ai_judge"] is False
    assert views[i1["id"]]["speaker"] == "e"
    assert views[i1["id"]]["name_src"] == "Eileen"

    context = data["context"]
    assert set(context) >= {
        "characters",
        "glossary",
        "notranslate",
        "protected_hint",
        "target_lang",
    }
    assert context["target_lang"] == "schinese"
    assert any("e: Eileen -> 艾琳" in line for line in context["characters"])
    assert any("always -> 总是" in line for line in context["glossary"])
    assert context["notranslate"]
    assert all("pattern" in rule and "kind" in rule for rule in context["notranslate"])
    assert context["protected_hint"]

    review = read_batch(db, key, mode="review")
    assert review["mode"] == "review"
    assert all("dst" in view for view in review["items"])
    assert "只读" in review["instructions"]


def test_read_batch_validates_mode_and_batch_key(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    with pytest.raises(ToolError) as missing:
        read_batch(db, "b_20200101000000_001")
    assert missing.value.code == "BATCH_NOT_FOUND"

    _add_item(db, 1, "Hello world")
    key = plan_batches(db)["batches"][0]["batch_key"]
    with pytest.raises(ToolError) as invalid:
        read_batch(db, key, mode="unknown")
    assert invalid.value.code == "INVALID_ARGUMENT"


# --------------------------------------------------------------------- write_batch


def test_write_batch_accepts_and_marks_submitted(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    i1 = _add_item(db, 1, "Hello, [name]!")
    i2 = _add_item(db, 2, "Line one\\nLine two")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(
        db,
        key,
        [
            {"item_id": i1["id"], "dst": "你好，[name]！"},
            {"item_id": i2["id"], "dst": "第一行\\n第二行"},
        ],
    )
    assert result == {
        "accepted": 2,
        "rejected": [],
        "warnings": [],
        "batch_status": "submitted",
    }
    assert items_store.get_item(db, i1["id"])["dst"] == "你好，[name]！"
    updated2 = items_store.get_item(db, i2["id"])
    assert updated2["dst"] == "第一行\\n第二行"
    assert updated2["status"] == "translated"
    batch = batches_store.get_batch(db, key)
    assert batch["status"] == "submitted"
    assert batch["result"]["accepted"] == 2


def test_write_batch_rejects_unknown_item_id(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _add_item(db, 1, "Hello world")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(db, key, [{"item_id": 999999, "dst": "你好世界"}])
    assert result["accepted"] == 0
    assert len(result["rejected"]) == 1
    assert result["rejected"][0]["item_id"] == 999999
    assert "不属于" in result["rejected"][0]["reason"]
    assert result["batch_status"] == "failed"
    assert batches_store.get_batch(db, key)["status"] == "failed"


def test_write_batch_rejects_duplicate_item_id(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "Hello, [name]!")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(
        db,
        key,
        [
            {"item_id": item["id"], "dst": "你好，[name]！"},
            {"item_id": item["id"], "dst": "你好，[name]！"},
        ],
    )
    assert result["accepted"] == 1
    assert len(result["rejected"]) == 1
    assert "重复" in result["rejected"][0]["reason"]
    assert result["batch_status"] == "failed"


def test_write_batch_rejects_empty_dst_and_skip_without_reason(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    i1 = _add_item(db, 1, "Hello, [name]!")
    i2 = _add_item(db, 2, "Good morning.")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(
        db,
        key,
        [
            {"item_id": i1["id"], "dst": "   "},
            {"item_id": i2["id"], "skip": True},
        ],
    )
    assert result["accepted"] == 0
    assert len(result["rejected"]) == 2
    assert all(entry["reason"] for entry in result["rejected"])
    assert result["batch_status"] == "failed"
    assert items_store.get_item(db, i1["id"])["status"] == "pending"
    assert items_store.get_item(db, i2["id"])["status"] == "pending"


def test_write_batch_skip_with_reason_marks_skipped(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "100%")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(
        db,
        key,
        [{"item_id": item["id"], "skip": True, "reason": "纯数字无需翻译"}],
    )
    assert result == {
        "accepted": 1,
        "rejected": [],
        "warnings": [],
        "batch_status": "submitted",
    }
    updated = items_store.get_item(db, item["id"])
    assert updated["status"] == "skipped"
    assert updated["skip_reason"] == "纯数字无需翻译"
    assert updated["dst"] == "100%"


def test_write_batch_rejects_protect_structure_mismatch(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "Hello, [name]!")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(db, key, [{"item_id": item["id"], "dst": "你好！"}])
    assert result["accepted"] == 0
    assert "保护结构" in result["rejected"][0]["reason"]
    assert result["batch_status"] == "failed"
    assert items_store.get_item(db, item["id"])["status"] == "pending"


def test_write_batch_rejects_newline_mismatch(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "Line one\\nLine two")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(db, key, [{"item_id": item["id"], "dst": "第一行第二行"}])
    assert result["accepted"] == 0
    assert "换行" in result["rejected"][0]["reason"]
    assert result["batch_status"] == "failed"


def test_write_batch_notranslate_must_not_deviate(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "100%")
    key = plan_batches(db)["batches"][0]["batch_key"]

    failed = write_batch(db, key, [{"item_id": item["id"], "dst": "百分之百"}])
    assert failed["accepted"] == 0
    assert "禁翻表" in failed["rejected"][0]["reason"]
    assert failed["batch_status"] == "failed"
    assert items_store.get_item(db, item["id"])["status"] == "pending"

    accepted = write_batch(db, key, [{"item_id": item["id"], "dst": "100%"}])
    assert accepted["accepted"] == 1
    assert accepted["rejected"] == []
    assert accepted["batch_status"] == "submitted"
    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "100%"
    assert updated["status"] == "translated"


def test_write_batch_term_missing_is_warning_but_accepted(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _add_term(db, "Alice", "爱丽丝")
    item = _add_item(db, 1, "Alice is here.")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(db, key, [{"item_id": item["id"], "dst": "她在这里。"}])
    assert result["accepted"] == 1
    assert result["rejected"] == [], "软警告不得混进 rejected"
    assert len(result["warnings"]) == 1
    assert result["warnings"][0]["item_id"] == item["id"]
    assert result["warnings"][0]["reason"].startswith("term_missing")
    assert "爱丽丝" in result["warnings"][0]["reason"]
    assert result["batch_status"] == "submitted"
    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "她在这里。"
    assert updated["status"] == "translated"


def test_write_batch_review_mode_is_read_only(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "Hello, [name]!")
    key = plan_batches(db)["batches"][0]["batch_key"]

    result = write_batch(db, key, [{"item_id": item["id"], "dst": "你好，[name]！"}], mode="review")
    assert result["accepted"] == 1
    assert result["rejected"] == []
    assert result["batch_status"] == "planned"
    updated = items_store.get_item(db, item["id"])
    assert updated["status"] == "pending"
    assert updated["dst"] is None
    assert batches_store.get_batch(db, key)["status"] == "planned"

    with pytest.raises(ToolError) as invalid:
        write_batch(db, key, [], mode="nope")
    assert invalid.value.code == "INVALID_ARGUMENT"
