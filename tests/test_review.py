"""确定性审校检查与自动修正测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from renpy_translate.core.database import Database, open_project_db
from renpy_translate.review.checks import ISSUE_KINDS, check_item, check_items
from renpy_translate.store import characters as characters_store
from renpy_translate.store import glossary as glossary_store
from renpy_translate.store import items as items_store
from renpy_translate.store import review as review_store
from renpy_translate.store.models import CharacterDraft, ItemDraft


def _item(src: str, dst: str, **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"id": 1, "src": src, "dst": dst}
    data.update(extra)
    return data


def _by_kind(issues: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for issue in issues:
        grouped.setdefault(issue["kind"], []).append(issue)
    return grouped


def _make_db(tmp_path: Path) -> Database:
    root = tmp_path / "proj"
    (root / "game").mkdir(parents=True)
    return open_project_db(root)


def _add_item(
    db: Database,
    line_no: int,
    src: str,
    dst: str | None,
    *,
    speaker: str | None = None,
    name_src: str | None = None,
    name_dst: str | None = None,
    role: str = "DIALOGUE",
) -> dict[str, Any]:
    items_store.upsert_items(
        db,
        [
            ItemDraft(
                source_kind="TL",
                file="script.rpy",
                line_no=line_no,
                block_kind="LABEL",
                role=role,
                src=src,
                name_src=name_src,
                speaker=speaker,
            )
        ],
    )
    row = next(
        item
        for item in items_store.list_items(db, limit=1000)
        if item["line_no"] == line_no and item["role"] == role
    )
    if dst is not None:
        items_store.set_translation(db, row["id"], dst, status="translated")
    if name_dst is not None:
        db.execute("UPDATE items SET name_dst = ? WHERE id = ?", (name_dst, row["id"]))
    return items_store.get_item(db, row["id"])


def _activate_rule(db: Database, src: str, dst: str) -> None:
    glossary_store.upsert_rules(db, [{"src": src, "dst": dst}])
    rows = {row["src"]: row for row in glossary_store.list_rules(db)}
    glossary_store.set_rule_status(db, int(rows[src]["id"]), "active")


def _add_character(db: Database, identifier: str, src_name: str, dst_name: str) -> None:
    characters_store.upsert_characters(
        db, [CharacterDraft(identifier=identifier, src_name=src_name)]
    )
    row = next(
        item for item in characters_store.list_characters(db) if item["identifier"] == identifier
    )
    characters_store.update_character(db, int(row["id"]), dst_name=dst_name, status="confirmed")


# --------------------------------------------------------------------- check_item 纯函数


def test_issue_kinds_constant() -> None:
    assert ISSUE_KINDS == (
        "foreign_residue",
        "protect_structure",
        "term_missing",
        "length_anomaly",
        "line_mismatch",
        "punct_structure",
        "character_inconsistent",
    )


def test_check_item_foreign_residue() -> None:
    issues = check_item(_item("你好世界", "你好 Hello world"))
    found = _by_kind(issues)
    assert "foreign_residue" in found
    issue = found["foreign_residue"][0]
    assert issue["severity"] == "error"
    assert issue["status"] == "unfixable"
    assert issue["fixable"] is False
    assert "Hello" in issue["reason"]

    # 两个字母不算残留
    assert "foreign_residue" not in _by_kind(check_item(_item("你好世界", "你好，OK！")))
    # 保护结构内部不算残留
    protected = "你好，[Alice]{b}你好{/b}！"
    assert "foreign_residue" not in _by_kind(check_item(_item(protected, protected)))


def test_check_item_protect_structure() -> None:
    issues = check_item(_item("Hello, [name]! {b}Welcome{/b}", "你好！{b}欢迎{/b}"))
    found = _by_kind(issues)
    assert "protect_structure" in found
    assert found["protect_structure"][0]["severity"] == "warn"

    order = _by_kind(check_item(_item("[a] [b]", "[b] [a]")))
    assert "protect_structure" in order

    percent = _by_kind(check_item(_item("HP: %d%%", "生命：%d%")))
    assert "protect_structure" in percent

    ok = _by_kind(check_item(_item("[name]你好！", "[name]你好！")))
    assert "protect_structure" not in ok


def test_check_item_term_missing() -> None:
    rules = [
        {"src": "Alice", "dst": "爱丽丝", "status": "active", "case_sensitive": False},
        {"src": "Wonderland", "dst": "仙境", "status": "candidate", "case_sensitive": False},
    ]
    found = _by_kind(check_item(_item("Alice is here.", "她在这里。"), rules=rules))
    assert "term_missing" in found
    issue = found["term_missing"][0]
    assert issue["severity"] == "warn"
    assert issue["expected"] == "爱丽丝"
    assert "爱丽丝" in issue["reason"]

    ok = _by_kind(check_item(_item("Alice is here.", "爱丽丝在这里。"), rules=rules))
    assert "term_missing" not in ok
    non_active = _by_kind(
        check_item(_item("Welcome to Wonderland.", "欢迎来到梦乡。"), rules=rules)
    )
    assert "term_missing" not in non_active


def test_check_item_length_anomaly() -> None:
    short = _by_kind(check_item(_item("This is a long sentence for testing.", "短")))
    assert "length_anomaly" in short
    assert short["length_anomaly"][0]["severity"] == "warn"
    assert short["length_anomaly"][0]["fixable"] is False

    too_long = _by_kind(check_item(_item("Hi", "这是一段非常非常非常长的译文")))
    assert "length_anomaly" in too_long

    normal = _by_kind(check_item(_item("Hello world.", "你好，世界。")))
    assert "length_anomaly" not in normal


def test_check_item_line_mismatch() -> None:
    found = _by_kind(check_item(_item("Line one\\nLine two", "第一行")))
    assert "line_mismatch" in found
    assert found["line_mismatch"][0]["severity"] == "error"

    ok = _by_kind(check_item(_item("Line one\\nLine two", "第一行\\n第二行")))
    assert "line_mismatch" not in ok


def test_check_item_punct_structure() -> None:
    missing = _by_kind(check_item(_item("Hello.", "你好")))
    assert "punct_structure" in missing
    assert missing["punct_structure"][0]["severity"] == "warn"
    assert "句末标点" in missing["punct_structure"][0]["reason"]

    mixed = _by_kind(check_item(_item("Hello, world.", "你好,世界。")))
    assert "punct_structure" in mixed
    assert "标点混用" in mixed["punct_structure"][0]["reason"]

    period = _by_kind(check_item(_item("Hello", "你好.")))
    assert "punct_structure" in period

    whitespace = _by_kind(check_item(_item("Hello", " 你好 ")))
    assert "punct_structure" in whitespace
    assert "空白" in whitespace["punct_structure"][0]["reason"]

    repeated = _by_kind(check_item(_item("Wow!", "哇！！！")))
    assert "punct_structure" in repeated
    assert "重复标点" in repeated["punct_structure"][0]["reason"]

    assert "punct_structure" not in _by_kind(check_item(_item("Hello.", "你好。")))
    assert "punct_structure" not in _by_kind(check_item(_item("Hello", "你好")))


def test_check_item_character_inconsistent() -> None:
    characters = [{"identifier": "e", "src_name": "Eileen", "dst_name": "艾琳", "aliases": []}]
    item = _item("Hello.", "你好。", speaker="e", name_src="Eileen", name_dst="爱琳")
    found = _by_kind(check_item(item, characters=characters))
    assert "character_inconsistent" in found
    issue = found["character_inconsistent"][0]
    assert issue["severity"] == "warn"
    assert issue["expected"] == "艾琳"
    assert issue["fixable"] is True

    consistent = _item("Hello.", "你好。", speaker="e", name_src="Eileen", name_dst="艾琳")
    assert "character_inconsistent" not in _by_kind(check_item(consistent, characters=characters))


# --------------------------------------------------------------------- check_items 自动修正


def test_auto_fix_protect_structure(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "[name]，你好！", "你好！")
    result = check_items(db, item_ids=[item["id"]], auto_fix=True)
    assert result["checked"] == 1
    assert result["auto_fixed"] == 1
    assert result["by_kind"] == {"protect_structure": 1}

    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "[name]你好！"
    assert updated["status"] == "fixed"
    # 修正后复检为 0 问题
    assert check_item(updated) == []

    rows = review_store.list_issues(db, item_id=item["id"])
    assert len(rows) == 1
    assert rows[0]["kind"] == "protect_structure"
    assert rows[0]["status"] == "fixed"
    assert rows[0]["auto_fix"] == 1
    assert rows[0]["before_dst"] == "你好！"


def test_auto_fix_line_mismatch(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "第一行\\n第二行", "第一行第二行")
    result = check_items(db, item_ids=[item["id"]], auto_fix=True)
    assert result["auto_fixed"] == 1
    assert result["by_kind"] == {"line_mismatch": 1}
    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "第一行\\n第二行"
    assert updated["status"] == "fixed"
    assert check_item(updated) == []
    rows = review_store.list_issues(db, item_id=item["id"])
    assert rows[0]["before_dst"] == "第一行第二行"
    assert rows[0]["severity"] == "error"


def test_auto_fix_punct_structure(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "Hello, world.", "你好,世界")
    result = check_items(db, item_ids=[item["id"]], auto_fix=True)
    assert result["auto_fixed"] == 1
    assert result["by_kind"] == {"punct_structure": 1}
    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "你好，世界。"
    assert updated["status"] == "fixed"
    assert check_item(updated) == []
    rows = review_store.list_issues(db, item_id=item["id"])
    assert rows[0]["before_dst"] == "你好,世界"


def test_auto_fix_term_missing(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _activate_rule(db, "アリス", "爱丽丝")
    item = _add_item(db, 1, "アリスが来た。", "アリス来了。")
    result = check_items(db, item_ids=[item["id"]], auto_fix=True)
    assert result["auto_fixed"] == 1
    assert result["by_kind"] == {"term_missing": 1}
    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "爱丽丝来了。"
    assert updated["status"] == "fixed"
    assert check_item(updated) == []
    rows = review_store.list_issues(db, item_id=item["id"])
    assert rows[0]["kind"] == "term_missing"
    assert rows[0]["before_dst"] == "アリス来了。"


def test_auto_fix_character_inconsistent(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _add_character(db, "e", "Eileen", "艾琳")
    item = _add_item(db, 1, "Hello.", "你好。", speaker="e", name_src="Eileen", name_dst="爱琳")
    result = check_items(db, item_ids=[item["id"]], auto_fix=True)
    assert result["auto_fixed"] == 1
    assert result["by_kind"] == {"character_inconsistent": 1}
    updated = items_store.get_item(db, item["id"])
    assert updated["name_dst"] == "艾琳"
    assert updated["dst"] == "你好。"
    assert updated["status"] == "fixed"
    assert check_item(updated, characters=characters_store.list_characters(db)) == []
    rows = review_store.list_issues(db, item_id=item["id"])
    assert rows[0]["kind"] == "character_inconsistent"
    assert rows[0]["before_dst"] == "你好。"


def test_foreign_residue_is_unfixable_and_item_unchanged(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "你好世界", "你好 Hello world")
    result = check_items(db, item_ids=[item["id"]], auto_fix=True)
    assert result["auto_fixed"] == 0
    assert result["by_kind"] == {"foreign_residue": 1}
    issue = result["issues"][0]
    assert issue["kind"] == "foreign_residue"
    assert issue["severity"] == "error"
    assert issue["status"] == "unfixable"
    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "你好 Hello world"
    assert updated["status"] == "translated"
    rows = review_store.list_issues(db, item_id=item["id"])
    assert rows[0]["status"] == "unfixable"
    assert rows[0]["auto_fix"] == 0


def test_auto_fix_disabled_keeps_item_and_records_open(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    item = _add_item(db, 1, "[name]，你好！", "你好！")
    result = check_items(db, item_ids=[item["id"]], auto_fix=False)
    assert result["auto_fixed"] == 0
    issue = result["issues"][0]
    assert issue["kind"] == "protect_structure"
    assert issue["status"] == "open"
    assert issue["auto_fix"] == 0
    updated = items_store.get_item(db, item["id"])
    assert updated["dst"] == "你好！"
    assert updated["status"] == "translated"
    rows = review_store.list_issues(db, item_id=item["id"])
    assert rows[0]["status"] == "open"
    assert rows[0]["before_dst"] is None
