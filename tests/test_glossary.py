"""术语测试：证据收集、规则校验、注入、术语检查与服务流程。"""

from __future__ import annotations

from pathlib import Path

from renpy_translate.core.database import Database, open_project_db
from renpy_translate.glossary.collect import collect_evidence
from renpy_translate.glossary.inject import build_injection, check_terms
from renpy_translate.glossary.service import run_glossary
from renpy_translate.glossary.validate import validate_rules
from renpy_translate.store import glossary as glossary_store
from renpy_translate.store import items as items_store
from renpy_translate.store.models import ItemDraft

LORE_LINES = [
    "The Aetheria Academy stands on Mount Lumen.",
    "Aetheria is old, and the Lumen Order guards the ECT.",
    "The Silver Key opens the Star Gate.",
    "Silver Key and Star Gate are legends in Aetheria.",
    "the the the",
]


def _make_db(tmp_path: Path) -> Database:
    root = tmp_path / "proj"
    (root / "game").mkdir(parents=True)
    return open_project_db(root)


def _add_items(db: Database, lines: list[str], *, file_name: str = "lore.rpy") -> None:
    drafts = [
        ItemDraft(
            source_kind="TL",
            file=file_name,
            line_no=index,
            block_kind="LABEL",
            role="DIALOGUE",
            src=text,
            speaker="e",
        )
        for index, text in enumerate(lines, start=1)
    ]
    items_store.upsert_items(db, drafts)


def _activate(db: Database, candidates: list[dict]) -> None:
    glossary_store.upsert_rules(db, candidates)
    rows = {row["src"]: row for row in glossary_store.list_rules(db)}
    for candidate in candidates:
        glossary_store.set_rule_status(db, int(rows[candidate["src"]]["id"]), "active")


def test_collect_evidence_counts_and_budget(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _add_items(db, LORE_LINES)
    evidence = collect_evidence(db)
    by_text = {entry["text"]: entry for entry in evidence}
    assert "Aetheria" in by_text
    aetheria = by_text["Aetheria"]
    assert aetheria["count"] >= 3
    assert aetheria["files"] == ["lore.rpy"]
    assert 1 <= len(aetheria["samples"]) <= 3
    assert all("Aetheria" in sample for sample in aetheria["samples"])
    assert aetheria["positions"]
    assert "Silver Key" in by_text
    assert by_text["Silver Key"]["count"] >= 2
    # 停用词不进入证据候选
    assert "the" not in by_text
    assert "The" not in by_text

    small = collect_evidence(db, budget_chars=200)
    assert len(small) < len(evidence)
    assert collect_evidence(db, budget_chars=0) == []


def test_validate_rules_literal_ordinary_protection(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    candidates = [
        {"src": "Alice", "dst": "爱丽丝", "count": 3, "samples": ["Alice appears here"]},
        {"src": "the", "dst": "这", "count": 3, "samples": ["the cat and the dog"]},
        {"src": "Ghost", "dst": "幽灵", "count": 1, "samples": ["no such word here"]},
        {"src": "Same", "dst": "Same", "count": 3, "samples": ["Same here"]},
        {
            "src": "[Tag]",
            "dst": "标签",
            "count": 3,
            "samples": ["[Tag] appears here", "[Tag] again"],
        },
        {
            "src": "Door",
            "dst": "门",
            "count": 5,
            "samples": ["Door one", "Door two"],
            "evidence": {"line_ratio": 0.5},
        },
        {"src": "NoDst", "count": 3, "samples": ["NoDst here"]},
    ]
    result = validate_rules(db, candidates)
    assert result == {"active": 1, "rejected": 6, "conflict": 0}

    by_src = {row["src"]: row for row in glossary_store.list_rules(db)}
    assert by_src["Alice"]["status"] == "active"
    assert by_src["the"]["status"] == "rejected"
    assert "普通词" in (by_src["the"]["evidence"].get("reason") or "")
    assert by_src["Ghost"]["status"] == "rejected"
    assert by_src["Same"]["status"] == "rejected"
    assert by_src["[Tag]"]["status"] == "rejected"
    assert "保护结构" in (by_src["[Tag]"]["evidence"].get("reason") or "")
    assert by_src["Door"]["status"] == "rejected"
    assert "普通词" in (by_src["Door"]["evidence"].get("reason") or "")
    assert by_src["NoDst"]["status"] == "rejected"


def test_validate_rules_case_collision(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    candidates = [
        {
            "src": "ECT",
            "dst": "执行委员会",
            "count": 3,
            "samples": ["the ECT guards", "ECT members"],
        },
        {
            "src": "ect",
            "dst": "埃克特遗迹",
            "count": 3,
            "samples": ["ect ruins here", "ect ruins await"],
        },
    ]
    result = validate_rules(db, candidates)
    assert result == {"active": 2, "rejected": 0, "conflict": 0}
    by_src = {row["src"]: row for row in glossary_store.list_rules(db)}
    assert by_src["ECT"]["status"] == "active"
    assert by_src["ect"]["status"] == "active"
    assert by_src["ECT"]["case_sensitive"] is True
    assert by_src["ect"]["case_sensitive"] is True
    assert by_src["ECT"]["dst"] == "执行委员会"
    assert by_src["ect"]["dst"] == "埃克特遗迹"


def test_validate_rules_conflicts(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _activate(
        db,
        [
            {"src": "Alice", "dst": "爱丽丝", "info": "人名"},
            {"src": "Bob", "dst": "鲍勃"},
        ],
    )
    # 同 src 已有 active 但 dst 不同 → 新规则 conflict，既有 active 保留
    result = validate_rules(
        db,
        [
            {
                "src": "Alice",
                "dst": "艾丽斯",
                "count": 3,
                "samples": ["Alice appears here"],
            }
        ],
    )
    assert result == {"active": 0, "rejected": 0, "conflict": 1}
    by_src = {row["src"]: row for row in glossary_store.list_rules(db)}
    assert by_src["Alice"]["status"] == "active"
    assert by_src["Alice"]["dst"] == "爱丽丝"

    # 同一批候选里同 dst 指向多个 src → 全部 conflict
    result2 = validate_rules(
        db,
        [
            {"src": "Rob", "dst": "劳拉", "count": 3, "samples": ["Rob is here"]},
            {"src": "Bobby", "dst": "劳拉", "count": 3, "samples": ["Bobby is here"]},
        ],
    )
    assert result2 == {"active": 0, "rejected": 0, "conflict": 2}
    by_src2 = {row["src"]: row for row in glossary_store.list_rules(db)}
    assert by_src2["Rob"]["status"] == "conflict"
    assert by_src2["Bobby"]["status"] == "conflict"


def test_build_injection_matches_only_literal_hits(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _activate(
        db,
        [
            {"src": "Alice", "dst": "爱丽丝", "info": "人名"},
            {"src": "ECT", "dst": "执行委员会", "info": "组织", "case_sensitive": True},
            {"src": "Lumen", "dst": "流明", "info": "地名"},
        ],
    )
    glossary_store.upsert_rules(db, [{"src": "NoDst", "dst": None}])
    rows = {row["src"]: row for row in glossary_store.list_rules(db)}
    glossary_store.set_rule_status(db, int(rows["NoDst"]["id"]), "active")
    glossary_store.upsert_rules(db, [{"src": "Bob", "dst": "鲍勃"}])
    rows = {row["src"]: row for row in glossary_store.list_rules(db)}
    glossary_store.set_rule_status(db, int(rows["Bob"]["id"]), "rejected")

    output = build_injection(db, ["Alice met ECT."], budget_chars=1000)
    assert "Alice -> 爱丽丝 #人名" in output
    assert "ECT -> 执行委员会 #组织" in output
    assert "Lumen" not in output
    assert "Bob" not in output
    assert "NoDst" not in output

    # 区分大小写规则不命中全小写文本
    assert build_injection(db, ["ect only"], budget_chars=1000) == ""
    assert build_injection(db, ["Alice"], budget_chars=1) == ""
    assert build_injection(db, [], budget_chars=1000) == ""


def test_check_terms_reports_missing(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _activate(
        db,
        [
            {"src": "Alice", "dst": "爱丽丝", "info": "人名"},
            {"src": "ECT", "dst": "执行委员会", "case_sensitive": True},
        ],
    )
    glossary_store.upsert_rules(db, [{"src": "Bob", "dst": "鲍勃"}])
    rows = {row["src"]: row for row in glossary_store.list_rules(db)}
    glossary_store.set_rule_status(db, int(rows["Bob"]["id"]), "rejected")

    ok_item = {"id": 1, "src": "Alice met ECT.", "dst": "爱丽丝遇见执行委员会"}
    assert check_terms(db, ok_item) == []

    missing = {"id": 7, "src": "Alice met ECT.", "dst": "爱丽丝遇见 ect"}
    issues = check_terms(db, missing)
    assert len(issues) == 1
    issue = issues[0]
    assert issue["kind"] == "term_missing"
    assert issue["item_id"] == 7
    assert issue["term"] == "ECT"
    assert issue["expected"] == "执行委员会"
    assert "执行委员会" in issue["reason"]

    # 非 active 规则不参与检查
    non_active = {"id": 8, "src": "Bob is here.", "dst": "他在这里。"}
    assert check_terms(db, non_active) == []


def test_run_glossary_with_candidates_and_evidence(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    filler = [f"Hello there friend number {index}." for index in range(10)]
    _add_items(db, [*LORE_LINES, *filler])

    stats = run_glossary(
        db,
        candidates=[
            {
                "src": "Aetheria",
                "dst": "以太利亚",
                "count": 3,
                "samples": ["Aetheria is old", "Aetheria again"],
            }
        ],
    )
    assert stats["candidates"] == 1
    assert stats["active"] == 1
    assert stats["rejected"] == 0
    assert stats["conflict"] == 0
    assert stats["evidence"] >= 1
    rows = {row["src"]: row for row in glossary_store.list_rules(db)}
    assert rows["Aetheria"]["status"] == "active"
    assert rows["Aetheria"]["dst"] == "以太利亚"

    # 不传 candidates：只用证据收集结果写入候选（无 dst，校验后全部 rejected）
    second = run_glossary(db)
    assert second["evidence"] >= 1
    assert second["candidates"] == second["evidence"]
    assert second["rejected"] == second["candidates"]
    rows_after = {row["src"]: row for row in glossary_store.list_rules(db)}
    assert rows_after["Aetheria"]["status"] == "active"
    assert rows_after["Aetheria"]["dst"] == "以太利亚"
