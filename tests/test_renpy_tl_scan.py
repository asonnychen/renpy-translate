"""TL 脚本扫描测试：解析 translate 块、目录/文件过滤与 old 集合提取。"""

from __future__ import annotations

from pathlib import Path

from renpy_translate.renpy.tl_scan import (
    decode_literal,
    parse_entries,
    scan_entries,
    string_identities,
)

SCRIPT = """\
translate schinese strings:

    # game/screens.rpy:2
    old "Back"
    new "返回上一级"

    old "Quit"
    new ""

translate schinese start_1a2b3c4d:

    # game/script.rpy:5
    e "你好"

translate schinese python:

    pass
"""


def test_parse_entries_reads_strings_labels_and_skips_python_blocks() -> None:
    entries = parse_entries(Path("tl/schinese/script.rpy"), SCRIPT)
    strings = [entry for entry in entries if entry.kind == "strings"]
    labels = [entry for entry in entries if entry.kind == "label"]

    assert [(entry.identity, entry.value) for entry in strings] == [
        ("Back", "返回上一级"),
        ("Quit", ""),
    ]
    assert all(entry.language == "schinese" for entry in entries)
    assert [entry.identity for entry in labels] == ["start_1a2b3c4d"]
    assert labels[0].line_no == 10

    back = strings[0]
    assert back.key == ("schinese", "strings", "Back")
    assert back.valid is True
    assert strings[1].valid is False  # 空译文


def test_parse_entries_decodes_escapes_and_single_quotes() -> None:
    text = 'translate schinese strings:\n    old "Say \\"hi\\"\\n"\n    new \'你好\\t世界\'\n'
    entries = parse_entries(Path("a.rpy"), text)
    assert len(entries) == 1
    assert entries[0].identity == 'Say "hi"\n'
    assert entries[0].value == "你好\t世界"
    assert decode_literal('"a\\\\b"') == "a\\b"


def test_scan_entries_filters_dirs_files_and_languages(tmp_path: Path) -> None:
    tl = tmp_path / "tl" / "schinese"
    (tl / "base_box").mkdir(parents=True)
    (tl / "sub").mkdir()
    (tl / "script.rpy").write_text(SCRIPT, encoding="utf-8")
    (tl / "sub" / "more.rpy").write_text(
        'translate schinese strings:\n    old "Skip"\n    new "快进"\n', encoding="utf-8"
    )
    (tl / "other.rpy").write_text(
        'translate english strings:\n    old "Back"\n    new "Retour"\n', encoding="utf-8"
    )
    (tl / "base_box" / "common_box.rpy").write_text(
        'translate schinese strings:\n    old "bar"\n    new "进度条"\n', encoding="utf-8"
    )

    everything = scan_entries(tl)
    assert string_identities(everything) == {"Back", "Quit", "Skip", "bar"}
    assert string_identities(everything, language="schinese") == {"Back", "Quit", "Skip", "bar"}
    assert string_identities(everything, language="english") == {"Back"}

    without_base_box = scan_entries(tl, exclude_dir_names=frozenset({"BASE_BOX"}))
    assert string_identities(without_base_box) == {"Back", "Quit", "Skip"}

    without_other = scan_entries(tl, exclude_files=frozenset({"OTHER.RPY"}))
    assert "english" not in {entry.language for entry in without_other}

    assert scan_entries(tmp_path / "missing") == []
