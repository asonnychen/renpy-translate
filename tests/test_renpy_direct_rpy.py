"""直接翻译 RPY 测试：规划过滤、只改字面量写回、备份与失败回滚。"""

from __future__ import annotations

from pathlib import Path

import pytest

from renpy_translate.renpy import direct_rpy
from renpy_translate.renpy.direct_rpy import apply_direct_rpy, plan_direct_rpy

SCRIPT_LINES = [
    'define e = Character("Eileen")',
    "",
    "label start:",
    '    e "Hello, [player_name]!"',
    "    e happy 'Single quoted.'",
    '    "Eileen" "Who are you?"',
    '    "Just narration."',
    '    e "Skipped id" id custom_id',
    '    e """Multi',
    '    line dialogue"""',
    '    $ x = "not say"',
    '    text "UI text"',
    "    menu:",
    '        "Go north":',
    "            pass",
    '    e "Tail text" with dissolve',
    "    return",
]
SCRIPT_TEXT = "\n".join(SCRIPT_LINES) + "\n"


def _make_project(tmp_path: Path, *, newline: str = "\n") -> tuple[Path, Path]:
    """创建工程根目录与 game/script.rpy，返回 ``(项目根, 脚本路径)``。"""
    root = tmp_path / "project"
    game = root / "game"
    game.mkdir(parents=True)
    script = game / "script.rpy"
    text = SCRIPT_TEXT.replace("\n", newline)
    script.write_bytes(text.encode("utf-8"))
    return root, script


def test_plan_only_collects_single_line_say(tmp_path: Path) -> None:
    root, _script = _make_project(tmp_path)
    entries = plan_direct_rpy(root, lang="schinese")
    by_line = {entry["line_no"]: entry for entry in entries}

    assert set(by_line) == {4, 5, 6, 7, 16}, "只收集单行 Say，跳过 id / 多行 / 非 Say"
    assert all(entry["file"] == "game/script.rpy" for entry in entries)

    assert by_line[4]["speaker"] == "e"
    assert by_line[4]["src"] == "Hello, [player_name]!"
    assert by_line[5]["speaker"] == "e"
    assert by_line[5]["src"] == "Single quoted."
    assert by_line[5]["skeleton"]["quote"] == "'"
    assert by_line[6]["speaker"] == "Eileen"
    assert by_line[6]["src"] == "Who are you?"
    assert by_line[7]["speaker"] is None
    assert by_line[7]["src"] == "Just narration."
    assert by_line[16]["src"] == "Tail text"
    assert by_line[16]["skeleton"]["suffix"] == " with dissolve"

    for entry in entries:
        assert set(entry) == {"file", "line_no", "speaker", "src", "skeleton"}
        assert set(entry["skeleton"]) >= {"indent", "quote", "prefix", "suffix"}
        assert entry["skeleton"]["indent"] == "    "

    sources = {entry["src"] for entry in entries}
    assert "Skipped id" not in sources
    assert "Multi" not in sources
    assert "not say" not in sources
    assert "UI text" not in sources
    assert "Go north" not in sources


def test_plan_skips_tl_and_hidden_directories(tmp_path: Path) -> None:
    root, _script = _make_project(tmp_path)
    game = root / "game"
    for sub in ("tl/schinese", ".renpy-translate/backups", ".hidden", "backups"):
        folder = game / sub
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "skip.rpy").write_text('label x:\n    e "Should skip"\n', encoding="utf-8")
    entries = plan_direct_rpy(root)
    assert "Should skip" not in {entry["src"] for entry in entries}


def test_apply_replaces_only_literals_and_keeps_formatting(tmp_path: Path) -> None:
    root, script = _make_project(tmp_path, newline="\r\n")
    original_bytes = script.read_bytes()
    mapping = {
        "game/script.rpy": {
            4: "你好，[player_name]！",
            5: "It's fine.",
            6: "你是谁？",
            7: "只是旁白。",
            16: "带尾部文本",
        }
    }
    result = apply_direct_rpy(root, mapping, backup=True)

    assert result["written_files"] == ["game/script.rpy"]
    assert result["written_lines"] == 5
    assert result["failed"] == []
    assert result["restored"] is False
    backup_dir = Path(result["backup_dir"])
    assert backup_dir.is_dir()
    assert backup_dir.parent == root / ".renpy-translate" / "backups"
    assert backup_dir.name.startswith("direct_rpy_")
    backup_file = backup_dir / "script.rpy"
    assert backup_file.is_file()
    assert backup_file.read_bytes() == original_bytes, "备份应为写前原始内容"

    new_bytes = script.read_bytes()
    new_text = new_bytes.decode("utf-8")
    new_lines = new_text.split("\r\n")
    assert new_bytes.count(b"\r\n") == original_bytes.count(b"\r\n"), "行尾 CRLF 应保留"
    assert new_lines[3] == '    e "你好，[player_name]！"'
    assert new_lines[4] == "    e happy 'It\\'s fine.'", "单引号应保留并正确转义"
    assert new_lines[5] == '    "Eileen" "你是谁？"', "说话人字面量不应被改写"
    assert new_lines[6] == '    "只是旁白。"'
    assert new_lines[15] == '    e "带尾部文本" with dissolve'
    # 未在 mapping 中的行原样保留
    for index in (0, 1, 2, 7, 8, 9, 10, 11, 12, 13, 14, 16):
        assert new_lines[index] == SCRIPT_LINES[index]


def test_apply_rolls_back_when_post_validation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, script = _make_project(tmp_path)
    original = script.read_bytes()

    def broken_validator(
        original_text: str, new_text: str, changed_lines: dict[int, str]
    ) -> list[str]:
        return ["模拟写后校验失败"]

    monkeypatch.setattr(direct_rpy, "_validate_written_source", broken_validator)
    result = apply_direct_rpy(root, {"game/script.rpy": {4: "新译文"}}, backup=True)

    assert script.read_bytes() == original, "校验失败应回滚原文件"
    assert result["restored"] is True
    assert result["written_files"] == []
    assert result["written_lines"] == 0
    assert result["failed"], "失败原因应记录在 failed"
    assert "校验失败" in result["failed"][0]["reason"]
    assert result["backup_dir"] is not None


def test_apply_backup_false_and_invalid_targets(tmp_path: Path) -> None:
    root, script = _make_project(tmp_path)
    result = apply_direct_rpy(
        root,
        {
            "game/script.rpy": {
                4: "无备份译文",
                3: "标签行不是 Say",
                999: "越界行",
            },
            "game/missing.rpy": {1: "无此文件"},
        },
        backup=False,
    )
    text = script.read_text(encoding="utf-8")
    assert result["written_files"] == ["game/script.rpy"]
    assert result["written_lines"] == 1
    assert result["backup_dir"] is None
    assert not (root / ".renpy-translate" / "backups").exists()
    assert result["restored"] is False
    reasons = {item["reason"] for item in result["failed"]}
    assert len(result["failed"]) >= 3
    assert any("Say" in reason for reason in reasons)
    assert any("范围" in reason for reason in reasons)
    assert any("不存在" in reason or "不可用" in reason for reason in reasons)
    assert 'e "无备份译文"' in text
    assert "标签行不是 Say" not in text
