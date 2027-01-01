"""角色扫描与角色卡测试：解析、扫描合并、卡片往返校验与注入。"""

from __future__ import annotations

from pathlib import Path

from renpy_translate.characters.cards import (
    CARD_FIELDS,
    build_cards,
    build_injection,
    read_cards,
    write_cards,
)
from renpy_translate.characters.scanner import (
    parse_character_defs,
    parse_say_lines,
    parse_strings_names,
    scan_characters,
)
from renpy_translate.store import characters as characters_store
from renpy_translate.store.project import bind_project, open_db


def test_parse_say_lines_identifies_speakers() -> None:
    text = """# comment e "ignored"
define e = Character("Eileen")
label start:
    e "Hello, world."
    e happy "Good morning!"
    "Eileen" "Who are you?"
    renpy.say(m, "Hi from say")
    renpy.say("Eileen", "From string say")
    play music "theme.ogg"
    "Narration only."
"""
    hits = parse_say_lines(text)
    speakers = [hit["speaker"] for hit in hits]
    assert "e" in speakers
    assert "m" in speakers
    assert "Eileen" in speakers
    assert "play" not in speakers
    assert "define" not in speakers
    assert all(hit["line_no"] > 0 for hit in hits)
    assert all("Narration" not in hit["text"] for hit in hits)

    e_hit = next(hit for hit in hits if hit["speaker"] == "e")
    assert e_hit["speaker_kind"] == "identifier"
    assert e_hit["line_no"] == 4
    assert e_hit["text"] == "Hello, world."

    string_hits = [hit for hit in hits if hit["speaker"] == "Eileen"]
    assert string_hits and all(hit["speaker_kind"] == "string" for hit in string_hits)
    assert any(hit["text"] == "Who are you?" for hit in string_hits)
    assert any(hit["text"] == "From string say" for hit in string_hits)

    renpy_hit = next(hit for hit in hits if hit["speaker"] == "m")
    assert renpy_hit["text"] == "Hi from say"


def test_parse_character_defs_variants() -> None:
    text = """define e = Character("Eileen")
define m = Character(name="Mary", color="#fff")
define d = Dynamic c haracter("Dana")
define x = Character(_("Xena"))
define s = Character('Sora')
define n = Character(None)
define alias_e = e
"""
    drafts = parse_character_defs(text)
    by_id = {draft.identifier: draft for draft in drafts}
    assert by_id["e"].src_name == "Eileen"
    assert by_id["e"].kind == "character"
    assert by_id["m"].src_name == "Mary"
    assert by_id["m"].kind == "character"
    assert by_id["d"].src_name == "Dana"
    assert by_id["d"].kind == "dynamic"
    assert by_id["x"].src_name == "Xena"
    assert by_id["s"].src_name == "Sora"
    assert "n" not in by_id
    assert by_id["alias_e"].kind == "alias"
    assert by_id["alias_e"].src_name == "Eileen"


def test_parse_strings_names_reads_non_empty_pairs(tmp_path: Path) -> None:
    tl = tmp_path / "tl" / "schinese"
    tl.mkdir(parents=True)
    (tl / "strings.rpy").write_text(
        "translate schinese strings:\n\n"
        "    # game/script.rpy:1\n"
        '    old "Eileen"\n'
        '    new "艾琳"\n\n'
        '    old "Quit"\n'
        '    new ""\n\n'
        '    old "Start Game"\n'
        '    new "开始游戏"\n',
        encoding="utf-8",
    )
    assert parse_strings_names(tl) == [("Eileen", "艾琳"), ("Start Game", "开始游戏")]
    assert parse_strings_names(tmp_path / "missing") == []


def test_scan_characters_sample_project(sample_project: Path) -> None:
    drafts = scan_characters(sample_project)
    by_id = {draft.identifier: draft for draft in drafts}
    assert by_id["e"].src_name == "Eileen"
    assert by_id["e"].kind == "character"
    assert by_id["m"].src_name == "Mysterious Girl"
    assert by_id["m"].kind == "character"
    assert by_id["Eileen"].kind == "say"
    assert by_id["Eileen"].src_name == "Eileen"

    evidence = by_id["e"].evidence or {}
    assert evidence["count"] >= 2
    assert "script.rpy" in evidence["files"]
    assert evidence["samples"]
    assert "Hello, [player_name]!" in evidence["samples"]

    # 直接传 game 目录同样可扫描
    game_only = scan_characters(sample_project / "game")
    assert {"e", "m", "Eileen"} <= {draft.identifier for draft in game_only}


def test_scan_skips_tl_backups_cache_and_reads_strings(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    game = root / "game"
    tl = game / "tl" / "schinese"
    tl.mkdir(parents=True)
    (game / "script.rpy").write_text(
        'define e = Character("Eileen")\nlabel start:\n    e "Hi"\n    "Eileen" "Yo"\n',
        encoding="utf-8",
    )
    (tl / "strings.rpy").write_text(
        'translate schinese strings:\n\n    old "Eileen"\n    new "艾琳"\n',
        encoding="utf-8",
    )
    (tl / "tl_script.rpy").write_text(
        'translate schinese start_abc:\n    # ghost "Boo"\n    ghost "嘘"\n',
        encoding="utf-8",
    )
    backups = game / "backups"
    backups.mkdir()
    (backups / "old.rpy").write_text(
        'define z = Character("Backup Only")\nlabel start:\n    z "old"\n',
        encoding="utf-8",
    )
    cache = game / ".renpy-translate"
    cache.mkdir()
    (cache / "cache.rpy").write_text('define q = Character("Cache Only")\n', encoding="utf-8")

    drafts = scan_characters(root)
    ids = {draft.identifier for draft in drafts}
    assert {"e", "Eileen"} <= ids
    assert "ghost" not in ids
    assert "z" not in ids
    assert "q" not in ids
    for draft in drafts:
        if draft.identifier in {"e", "Eileen"}:
            assert (draft.evidence or {}).get("strings_dst") == "艾琳"


def test_cards_build_write_read_and_injection(sample_project: Path) -> None:
    bind_project(sample_project, "schinese")
    db = open_db(sample_project)
    drafts = scan_characters(sample_project)
    characters_store.upsert_characters(db, drafts)

    cards = build_cards(db)
    assert len(cards) == len(drafts)
    card_e = next(card for card in cards if card["identifier"] == "e")
    assert set(CARD_FIELDS) <= set(card_e)
    assert card_e["status"] == "draft"
    assert card_e["gender"] == ""
    assert card_e["role"] == ""
    assert card_e["speech_style"] == ""
    assert card_e["notes"] == ""
    assert card_e["evidence"]["count"] >= 1
    assert card_e["evidence"]["samples"]
    assert len(build_cards(db, limit=1)) == 1

    result = write_cards(
        db,
        [
            {
                "identifier": "e",
                "dst_name": "艾琳",
                "aliases": ["艾琳酱"],
                "status": "confirmed",
                "gender": "女",
                "role": "女主角",
                "speech_style": "温柔",
                "notes": "主角",
            },
            {"identifier": "m", "dst_name": "神秘少女", "aliases": ["神秘女孩"]},
        ],
    )
    assert result == {"updated": 2, "rejected": []}

    confirmed = read_cards(db, status="confirmed")
    by_id = {card["identifier"]: card for card in confirmed}
    assert by_id["e"]["dst_name"] == "艾琳"
    assert by_id["e"]["gender"] == "女"
    assert by_id["e"]["role"] == "女主角"
    assert by_id["e"]["speech_style"] == "温柔"
    assert by_id["e"]["notes"] == "主角"
    assert by_id["m"]["status"] == "confirmed"

    rejected = write_cards(
        db,
        [
            {"identifier": "nobody", "dst_name": "无名"},
            {"identifier": "e", "dst_name": "   "},
            {"identifier": "m", "dst_name": "神秘少女", "status": "done"},
            {"identifier": "e", "dst_name": "艾琳", "aliases": "not-a-list"},
            {"identifier": "e", "dst_name": "艾琳", "aliases": ["ok", 3]},
        ],
    )
    assert rejected["updated"] == 0
    assert len(rejected["rejected"]) == 5
    assert all("identifier" in item and "reason" in item for item in rejected["rejected"])

    injection = build_injection(db, ["e"])
    assert "e: Eileen -> 艾琳 (aliases: 艾琳酱)" in injection
    assert "m:" not in injection

    injection_m = build_injection(db, ["Mysterious Girl"])
    assert "m: Mysterious Girl -> 神秘少女" in injection_m

    assert build_injection(db, []) == ""
    assert build_injection(db, ["unknown"]) == ""
