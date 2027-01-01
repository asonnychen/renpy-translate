"""角色译名写入测试：TL 中已存在的 old 必须跳过，避免 Ren'Py 抛 already exists。"""

from __future__ import annotations

from pathlib import Path

from renpy_translate.characters.scanner import scan_characters
from renpy_translate.pipeline.apply import NAME_FILE_NAME, apply_translations
from renpy_translate.store import characters as characters_store
from renpy_translate.store.project import bind_project, open_db

SCRIPT_RPY = (
    'define e = Character("Eileen")\n'
    'define m = Character("Mysterious Girl")\n'
    "\n"
    "label start:\n"
    '    e "Hi"\n'
    '    m "Yo"\n'
    "    return\n"
)

DST_NAMES = {"Eileen": "艾琳", "Mysterious Girl": "神秘少女"}


def _prepare(root: Path, tl_strings: str) -> Path:
    """搭一个最小工程，写入已有 TL strings，并给角色填好译名。"""
    game = root / "game"
    tl = game / "tl" / "schinese"
    tl.mkdir(parents=True)
    (game / "script.rpy").write_text(SCRIPT_RPY, encoding="utf-8")
    (tl / "script.rpy").write_text(tl_strings, encoding="utf-8")

    bind_project(root, "schinese")
    db = open_db(root)
    characters_store.upsert_characters(db, scan_characters(root))
    for character in characters_store.list_characters(db):
        dst_name = DST_NAMES.get(str(character["src_name"]))
        if dst_name:
            characters_store.update_character(db, int(character["id"]), dst_name=dst_name)
    return tl


def test_apply_names_skips_old_already_defined_in_tl(tmp_path: Path) -> None:
    tl = _prepare(
        tmp_path / "proj",
        'translate schinese strings:\n\n    old "Eileen"\n    new "艾琳"\n',
    )

    result = apply_translations(tmp_path / "proj", "schinese", snapshot=False)

    assert result["restored"] is True
    assert result["names_written"] == 1
    assert result["names_skipped"] == 1
    text = (tl / NAME_FILE_NAME).read_text(encoding="utf-8")
    assert 'old "Eileen"' not in text  # 已有 TL 定义，跳过
    assert 'old "Mysterious Girl"' in text
    assert 'new "神秘少女"' in text


def test_apply_names_writes_nothing_when_all_defined_in_tl(tmp_path: Path) -> None:
    tl = _prepare(
        tmp_path / "proj",
        'translate schinese strings:\n\n'
        '    old "Eileen"\n'
        '    new "艾琳"\n\n'
        '    old "Mysterious Girl"\n'
        '    new "神秘少女"\n',
    )

    result = apply_translations(tmp_path / "proj", "schinese", snapshot=False)

    assert result["names_written"] == 0
    assert result["names_skipped"] == 2
    assert not (tl / NAME_FILE_NAME).exists()


def test_apply_names_ignores_other_language_and_own_file(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    tl = _prepare(
        root,
        'translate english strings:\n\n    old "Eileen"\n    new "Eileen"\n',
    )
    stale = tl / NAME_FILE_NAME
    stale.write_text(
        'translate schinese strings:\n\n    old "Eileen"\n    new "旧译名"\n', encoding="utf-8"
    )

    result = apply_translations(root, "schinese", snapshot=False)

    # 其它语言的 old 不算冲突；本工具自己写的旧文件会被整体覆盖
    assert result["names_written"] == 2
    assert result["names_skipped"] == 0
    text = stale.read_text(encoding="utf-8")
    assert text.count('old "Eileen"') == 1
    assert "旧译名" not in text
