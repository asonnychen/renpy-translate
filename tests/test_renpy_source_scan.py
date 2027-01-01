"""源码扫描与补充 TL 测试：precise / aggressive、覆盖跳过、写入与 .rpyc 清理。"""

from __future__ import annotations

from pathlib import Path

import pytest

from renpy_translate.core.errors import ToolError
from renpy_translate.renpy.source_scan import (
    REPLACE_ONLY_MARKER,
    scan_source_strings,
    write_supplement_tl,
)
from renpy_translate.renpy.validate import validate_tl_text

SCREENS_RPY = """\
screen main_menu():
    text "Start Adventure"
    textbutton "Load Save" action Start()
    label "Chapter One"
    text "Version 1.2.3"
    text "[player_name]"
    text "icon.png"
"""

SCRIPT_RPY = """\
label start:
    "Narrator" "Hello there"
    menu:
        "Go north":
            pass
    $ name = renpy.input("What is your name?")
    $ renpy.notify("Game saved!")
    $ data = {"tooltip": "Mystery Button", "icon": "icon.png", "key": "some_identifier"}
"""

EXISTING_TL = """\
translate schinese strings:

    old "Start Adventure"
    new "开始冒险"
"""


def _make_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    """创建最小工程，返回 ``(项目根, game 目录, tl 目录)``。"""
    root = tmp_path / "project"
    game = root / "game"
    tl_dir = game / "tl" / "schinese"
    tl_dir.mkdir(parents=True)
    (game / "screens.rpy").write_text(SCREENS_RPY, encoding="utf-8")
    (game / "script.rpy").write_text(SCRIPT_RPY, encoding="utf-8")
    (tl_dir / "existing.rpy").write_text(EXISTING_TL, encoding="utf-8")
    return root, game, tl_dir


def test_scan_precise_collects_ui_kinds_and_skips_noise(tmp_path: Path) -> None:
    root, _game, tl_dir = _make_project(tmp_path)
    entries = scan_source_strings(root, tl_dir, "schinese", mode="precise")
    by_src = {entry["src"]: entry for entry in entries}

    assert by_src["Start Adventure"]["covered"] is True, "已由 TL strings 覆盖的原文应标记 covered"
    assert "Hello there" not in by_src, "仅作为对话出现的文本应被跳过"
    assert "icon.png" not in by_src
    assert "[player_name]" not in by_src
    assert "Mystery Button" not in by_src, "precise 不扫描普通字符串字面量"

    assert by_src["Load Save"]["kind"] == "textbutton"
    assert by_src["Chapter One"]["kind"] == "label"
    assert by_src["Version 1.2.3"]["kind"] == "text"
    assert by_src["Go north"]["kind"] == "menu"
    assert by_src["What is your name?"]["kind"] == "input"
    assert by_src["Game saved!"]["kind"] == "notify"

    for entry in entries:
        assert set(entry) == {"file", "line_no", "kind", "src", "skeleton", "covered"}
        assert entry["file"] == "game/" + entry["file"].removeprefix("game/")
        assert entry["line_no"] >= 1
        assert isinstance(entry["covered"], bool)
        assert set(entry["skeleton"]) >= {"indent", "quote", "prefix", "suffix"}

    assert {entry["src"] for entry in entries if entry["covered"]} == {"Start Adventure"}

    assert by_src["Load Save"]["file"] == "game/screens.rpy"
    assert by_src["Load Save"]["line_no"] == 3
    assert by_src["Load Save"]["skeleton"]["quote"] == '"'
    assert by_src["Go north"]["file"] == "game/script.rpy"
    assert by_src["Go north"]["line_no"] == 4


def test_scan_aggressive_adds_literals_but_still_skips_dialogue_and_ids(
    tmp_path: Path,
) -> None:
    root, _game, tl_dir = _make_project(tmp_path)
    precise = scan_source_strings(root, tl_dir, "schinese", mode="precise")
    aggressive = scan_source_strings(root, tl_dir, "schinese", mode="aggressive")
    precise_srcs = {entry["src"] for entry in precise}
    aggressive_srcs = {entry["src"] for entry in aggressive}

    assert "Mystery Button" not in precise_srcs
    assert "Mystery Button" in aggressive_srcs
    literal = next(entry for entry in aggressive if entry["src"] == "Mystery Button")
    assert literal["kind"] == "literal"
    assert literal["file"] == "game/script.rpy"

    covered_aggressive = {entry["src"] for entry in aggressive if entry["covered"]}
    assert covered_aggressive == {"Start Adventure"}
    assert "Hello there" not in aggressive_srcs
    assert "icon.png" not in aggressive_srcs
    assert "some_identifier" not in aggressive_srcs
    assert "[player_name]" not in aggressive_srcs
    assert precise_srcs <= aggressive_srcs


def test_scan_rejects_unknown_mode(tmp_path: Path) -> None:
    root, _game, tl_dir = _make_project(tmp_path)
    with pytest.raises(ToolError) as exc_info:
        scan_source_strings(root, tl_dir, "schinese", mode="turbo")
    assert exc_info.value.code == "INVALID_ARGUMENT"


def test_write_supplement_creates_marked_tl_without_touching_source(
    tmp_path: Path,
) -> None:
    root, game, tl_dir = _make_project(tmp_path)
    entries = scan_source_strings(root, tl_dir, "schinese", mode="precise")
    uncovered = [entry for entry in entries if not entry["covered"]]
    before_sources = {
        path.name: path.read_bytes() for path in (game / "screens.rpy", game / "script.rpy")
    }
    stale_rpyc = tl_dir / "screens.rpyc"
    stale_rpyc.write_bytes(b"stale")

    result = write_supplement_tl(root, tl_dir, "schinese", entries)
    target = tl_dir / "screens.rpy"
    assert target.is_file()
    text = target.read_text(encoding="utf-8")
    assert f"# {REPLACE_ONLY_MARKER}" in text
    assert 'old "Load Save"' in text
    assert 'new "Load Save"' in text
    assert "translate schinese strings:" in text
    assert validate_tl_text(text) == []
    assert not stale_rpyc.exists(), "写入后应删除同名 .rpyc"

    assert result["written_files"] == [
        "game/tl/schinese/screens.rpy",
        "game/tl/schinese/script.rpy",
    ]
    assert result["blocks"] == len(uncovered)
    assert result["skipped"] == len(entries) - len(uncovered)
    assert isinstance(result["duration_ms"], float)

    for name, content in before_sources.items():
        assert (game / name).read_bytes() == content, "不得改写 game/*.rpy"

    # overwrite=False 时已存在文件整体跳过
    again = write_supplement_tl(root, tl_dir, "schinese", entries)
    assert again["blocks"] == 0
    assert again["skipped"] == len(entries)
    assert again["written_files"] == []
    assert target.read_text(encoding="utf-8") == text


def test_write_supplement_overwrite_keeps_unmarked_existing_translation(
    tmp_path: Path,
) -> None:
    root, _game, tl_dir = _make_project(tmp_path)
    existing = tl_dir / "screens.rpy"
    existing.write_text(
        'translate schinese strings:\n\n    old "Keep"\n    new "保留"\n',
        encoding="utf-8",
    )
    entries = scan_source_strings(root, tl_dir, "schinese", mode="precise")
    uncovered = [entry for entry in entries if not entry["covered"]]
    result = write_supplement_tl(root, tl_dir, "schinese", entries, overwrite=True)
    text = existing.read_text(encoding="utf-8")
    assert result["blocks"] == len(uncovered)
    assert 'old "Keep"' in text, "普通 TL 文件应追加而非覆盖既有译文"
    assert f"# {REPLACE_ONLY_MARKER}" in text
    assert 'old "Load Save"' in text
    assert validate_tl_text(text) == []


def test_write_supplement_skips_covered_and_empty_entries(tmp_path: Path) -> None:
    root, _game, tl_dir = _make_project(tmp_path)
    entries = [
        {"file": "game/screens.rpy", "src": "Fresh Label", "covered": False},
        {"file": "game/screens.rpy", "src": "Covered Label", "covered": True},
        {"file": "game/screens.rpy", "src": "   ", "covered": False},
        {"file": "game/screens.rpy", "src": "Start Adventure", "covered": False},
    ]
    result = write_supplement_tl(root, tl_dir, "schinese", entries)
    text = (tl_dir / "screens.rpy").read_text(encoding="utf-8")
    assert 'old "Fresh Label"' in text
    assert "Covered Label" not in text
    assert 'old "Start Adventure"' not in text
    assert result["blocks"] == 1
    assert result["skipped"] == 3
