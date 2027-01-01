"""禁翻表判定服务测试：内置规则覆盖、语言过滤、dry_run 与落库。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from renpy_translate.core.database import PROJECT_SCHEMA, Database
from renpy_translate.core.logging import get_logger
from renpy_translate.notranslate.rules import classify, load_rules_for_lang
from renpy_translate.notranslate.service import classify_items
from renpy_translate.store import items as items_store
from renpy_translate.store import notranslate as rules_store
from renpy_translate.store import project as project_store
from renpy_translate.store.models import ItemDraft

logger = get_logger("tests.notranslate")

TL_FILE = "game/tl/schinese/script.rpy"


def _make_db(tmp_path: Path) -> Database:
    """创建没有项目记录的项目库（走 load_rules 兜底）。"""
    return Database(tmp_path / "translate.db", schema=PROJECT_SCHEMA)


def _bound_db(tmp_path: Path, lang: str = "schinese") -> Database:
    """绑定项目并返回项目库（用于语言相关的规则过滤）。"""
    root = tmp_path / "game_root"
    (root / "game").mkdir(parents=True, exist_ok=True)
    project_store.bind_project(root, lang=lang)
    return project_store.open_db(root)


def _insert(
    db: Database,
    src: str,
    *,
    line_no: int,
    role: str = "DIALOGUE",
    source_kind: str = "TL",
    speaker: str | None = "e",
    context: dict[str, Any] | None = None,
) -> int:
    """写入一条条目并返回 id。"""
    items_store.upsert_items(
        db,
        [
            ItemDraft(
                source_kind=source_kind,
                file=TL_FILE,
                line_no=line_no,
                block_kind="LABEL" if role == "DIALOGUE" else "STRINGS",
                role=role,
                src=src,
                speaker=speaker,
                context=context,
            ),
        ],
    )
    row = db.query_one(
        "SELECT id FROM items WHERE source_kind = ? AND file = ? AND line_no = ? AND role = ?",
        (source_kind, TL_FILE, line_no, role),
    )
    assert row is not None
    return int(row["id"])


# 内置规则应覆盖的类别与样例文本；值为允许命中的类别（部分文本会先命中更靠前的类别）
COVERAGE_CASES: list[tuple[str, tuple[str, ...]]] = [
    ("123", ("number",)),
    ("50%", ("number",)),
    ("$9.99", ("number",)),
    ("https://example.com/a?b=1", ("url",)),
    ("user@example.com", ("url",)),
    # IPv4 同时符合版本号规则（code 类别排在 url 之前），两类任一命中都算覆盖
    ("192.168.1.1", ("url", "code")),
    ("images/bg.png", ("path",)),
    ("game/script.rpy", ("path",)),
    ("[player_name]", ("tag",)),
    ("{b}", ("tag",)),
    ("%s", ("placeholder",)),
    ("%(name)d", ("placeholder",)),
    ("{0}", ("placeholder",)),
    ("%1", ("placeholder",)),
    ("$(var)", ("placeholder",)),
    ("{{foo}}", ("placeholder",)),
    ("!!!", ("symbol",)),
    ("…", ("symbol",)),
    ("😀", ("symbol",)),
    ("#ff00aa", ("code",)),
    ("v1.2.3", ("code",)),
    ("1920x1080", ("code",)),
    ("config.name", ("code",)),
    ("foo(bar)", ("code",)),
    ("10kg", ("unit",)),
    ("100 km/h", ("unit",)),
    ("你好世界", ("already_target",)),
]


@pytest.mark.parametrize(("text", "categories"), COVERAGE_CASES)
def test_builtin_rules_cover_categories(
    tmp_path: Path, text: str, categories: tuple[str, ...]
) -> None:
    """内置规则覆盖各类禁翻文本，且命中类别在预期范围内。"""
    db = _make_db(tmp_path)
    rules_store.seed_builtin_rules(db)
    rules = load_rules_for_lang(db, "schinese")
    result = classify(text, rules)
    assert result.skip is True, f"文本未被判定为禁翻: {text!r}"
    assert result.category in categories
    assert result.rule_id is not None
    assert result.reason


def test_plain_sentence_is_not_skipped(tmp_path: Path) -> None:
    """普通句子不应被误判为禁翻。"""
    db = _make_db(tmp_path)
    rules_store.seed_builtin_rules(db)
    rules = load_rules_for_lang(db, "schinese")
    assert classify("Hello, this is a real sentence to translate.", rules).skip is False
    assert classify("Good morning", rules).skip is False
    assert classify("", rules).skip is False


def test_already_target_disabled_for_non_chinese_language(tmp_path: Path) -> None:
    """非中文目标语言时 already_target 规则不生效。"""
    db = _bound_db(tmp_path, lang="english")
    rules_store.seed_builtin_rules(db)
    rules = load_rules_for_lang(db, "english")
    assert classify("你好世界", rules).skip is False
    assert classify("123", rules).skip is True

    _insert(db, "你好世界", line_no=1)
    _insert(db, "456", line_no=2)
    result = classify_items(db)
    assert result["skipped"] == 1
    assert result["by_category"] == {"number": 1}
    first = db.query_one("SELECT status FROM items WHERE line_no = 1")
    assert first is not None and first["status"] == "pending"
    second = db.query_one("SELECT status FROM items WHERE line_no = 2")
    assert second is not None and second["status"] == "skipped"


def test_already_target_enabled_for_chinese_language(tmp_path: Path) -> None:
    """中文目标语言时已是中文的文本会被跳过。"""
    db = _bound_db(tmp_path, lang="schinese")
    _insert(db, "你好世界", line_no=1)
    _insert(db, "456", line_no=2)
    result = classify_items(db)
    assert result["skipped"] == 2
    assert result["by_category"] == {"already_target": 1, "number": 1}


def test_dry_run_does_not_persist(tmp_path: Path) -> None:
    """dry_run=True 只统计不落库。"""
    db = _make_db(tmp_path)
    id_number = _insert(db, "123", line_no=1)
    id_keep = _insert(db, "Hello, this is a real sentence.", line_no=2)
    result = classify_items(db, dry_run=True)
    assert result == {
        "checked": 2,
        "skipped": 1,
        "by_category": {"number": 1},
        "dry_run": True,
    }
    for item_id in (id_number, id_keep):
        item = items_store.get_item(db, item_id)
        assert item["status"] == "pending"
        assert item["dst"] is None
        assert item["skip_reason"] is None


def test_classify_items_marks_skipped(tmp_path: Path) -> None:
    """命中条目落库后 status=skipped、dst==src、skip_reason 非空。"""
    db = _make_db(tmp_path)
    id_number = _insert(db, "123", line_no=1)
    id_keep = _insert(db, "Hello, this is a real sentence to translate.", line_no=2)
    id_tag = _insert(db, "[player_name]", line_no=3)

    result = classify_items(db)
    assert result["checked"] == 3
    assert result["skipped"] == 2
    assert result["by_category"] == {"number": 1, "tag": 1}
    assert result["dry_run"] is False

    number_item = items_store.get_item(db, id_number)
    assert number_item["status"] == "skipped"
    assert number_item["dst"] == number_item["src"] == "123"
    assert number_item["skip_reason"]

    tag_item = items_store.get_item(db, id_tag)
    assert tag_item["status"] == "skipped"
    assert tag_item["dst"] == tag_item["src"] == "[player_name]"
    assert tag_item["skip_reason"]

    keep_item = items_store.get_item(db, id_keep)
    assert keep_item["status"] == "pending"
    assert keep_item["dst"] is None
    assert keep_item["skip_reason"] is None


def test_classify_items_respects_item_ids(tmp_path: Path) -> None:
    """指定 item_ids 时只处理这些条目。"""
    db = _make_db(tmp_path)
    id_first = _insert(db, "123", line_no=1)
    id_second = _insert(db, "456", line_no=2)
    result = classify_items(db, item_ids=[id_first])
    assert result["checked"] == 1
    assert result["skipped"] == 1
    assert items_store.get_item(db, id_first)["status"] == "skipped"
    assert items_store.get_item(db, id_second)["status"] == "pending"


def test_classify_items_only_pending_when_no_ids(tmp_path: Path) -> None:
    """item_ids 为空时只处理 pending 条目，已翻译条目保持不动。"""
    db = _make_db(tmp_path)
    id_translated = _insert(db, "789", line_no=1)
    items_store.set_translation(db, id_translated, "译文", status="translated")
    id_pending = _insert(db, "123", line_no=2)
    result = classify_items(db)
    assert result["checked"] == 1
    assert result["skipped"] == 1
    assert items_store.get_item(db, id_translated)["status"] == "translated"
    assert items_store.get_item(db, id_translated)["dst"] == "译文"
    assert items_store.get_item(db, id_pending)["status"] == "skipped"


def test_classify_seeds_builtin_rules_idempotently(tmp_path: Path) -> None:
    """首次调用自动补齐内置规则，重复调用不重复写入。"""
    db = _make_db(tmp_path)
    assert rules_store.list_rules(db) == []
    _insert(db, "123", line_no=1)
    classify_items(db, dry_run=True)
    seeded = len(rules_store.list_rules(db))
    assert seeded == len(rules_store.BUILTIN_RULES)
    assert seeded > 0
    classify_items(db, dry_run=True)
    assert len(rules_store.list_rules(db)) == seeded


def test_classify_without_project_falls_back_to_all_rules(tmp_path: Path) -> None:
    """没有项目记录时退回 load_rules(db)（含 already_target）。"""
    db = _make_db(tmp_path)
    id_cn = _insert(db, "你好世界", line_no=1)
    id_num = _insert(db, "456", line_no=2)
    result = classify_items(db)
    assert result["checked"] == 2
    assert result["skipped"] == 2
    assert result["by_category"] == {"already_target": 1, "number": 1}
    assert items_store.get_item(db, id_cn)["status"] == "skipped"
    assert items_store.get_item(db, id_num)["status"] == "skipped"


def test_classify_empty_db(tmp_path: Path) -> None:
    """空库判定返回零统计。"""
    db = _make_db(tmp_path)
    result = classify_items(db)
    assert result == {
        "checked": 0,
        "skipped": 0,
        "by_category": {},
        "dry_run": False,
    }
