"""语言入口与默认语言测试：Hook 写入、旧版清理、启动脚本、幂等、备份与旧值回传。"""

from __future__ import annotations

from pathlib import Path

import pytest

from renpy_translate.core.errors import ToolError
from renpy_translate.renpy.language import (
    BACKUP_DIR_NAME,
    DEFAULT_SCRIPT_NAME,
    HOOK_FILE_NAME,
    ensure_language_entry,
    set_default_language,
)


def _make_project(tmp_path: Path, name: str = "project") -> Path:
    root = tmp_path / name
    (root / "game").mkdir(parents=True)
    return root


def test_ensure_language_entry_creates_hook_and_is_idempotent(tmp_path: Path) -> None:
    root = _make_project(tmp_path)

    result = ensure_language_entry(root, "schinese")
    assert isinstance(result, dict)
    assert result["created"] is True
    assert result["changed"] is True
    assert result["skipped"] is False
    assert result["backup"] is None
    assert result["removed_legacy"] is False
    assert isinstance(result["duration_ms"], (int, float))
    target = root / "game" / HOOK_FILE_NAME
    assert result["path"] == str(target)
    assert target.is_file()

    text = target.read_text(encoding="utf-8")
    assert "由 renpy-translate 生成" in text
    assert "rat_language_buttons" in text
    assert "renpy.show_screen" in text
    assert "Language(rat_lang)" in text
    assert "Language(None)" in text
    assert "renpy.game.preferences.skip_unseen = True" in text
    assert "config.gamedir" in text

    before = target.read_bytes()
    second = ensure_language_entry(root, "schinese")
    assert second["created"] is False
    assert second["changed"] is False
    assert second["skipped"] is False
    assert target.read_bytes() == before
    assert not (root / BACKUP_DIR_NAME).exists()
    # 重复注入不会产生重复入口
    assert target.read_text(encoding="utf-8").count("screen rat_language_buttons") == 1


def test_ensure_language_entry_updates_managed_hook_with_backup(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    target = root / "game" / HOOK_FILE_NAME
    old = "# 由 renpy-translate 生成：旧版本\ninit 1000 python:\n    pass\n"
    target.write_text(old, encoding="utf-8")

    result = ensure_language_entry(root, "schinese")
    assert result["created"] is False
    assert result["changed"] is True
    backup = Path(result["backup"])
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == old
    assert backup.parent == root / BACKUP_DIR_NAME
    assert "rat_language_buttons" in target.read_text(encoding="utf-8")


def test_ensure_language_entry_does_not_overwrite_custom_hook(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    target = root / "game" / HOOK_FILE_NAME
    custom = b"# custom hook\ninit python:\n    pass\n"
    target.write_bytes(custom)

    result = ensure_language_entry(root, "schinese")
    assert result["created"] is False
    assert result["changed"] is False
    assert result["skipped"] is True
    assert result["backup"] is None
    assert target.read_bytes() == custom
    assert not (root / BACKUP_DIR_NAME).exists()


def test_ensure_language_entry_removes_legacy_orphan_screen(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    legacy = root / "game" / "tl" / "schinese" / "language_entry.rpy"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(
        "# 由 renpy-translate 生成：语言选择入口\nscreen language_entry():\n    pass\n",
        encoding="utf-8",
    )
    compiled = legacy.with_name(legacy.name + "c")
    compiled.write_bytes(b"compiled")

    result = ensure_language_entry(root, "schinese")
    assert result["removed_legacy"] is True
    assert not legacy.exists()
    assert not compiled.exists()
    assert (root / "game" / HOOK_FILE_NAME).is_file()


def test_ensure_language_entry_rejects_invalid_lang_and_missing_game(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    for bad in ("../evil", "", "a/b", "schinese;"):
        with pytest.raises(ToolError) as exc:
            ensure_language_entry(root, bad)
        assert exc.value.code == "INVALID_ARGUMENT"
        assert "非法语言代码" in exc.value.message

    with pytest.raises(ToolError) as exc_missing:
        ensure_language_entry(tmp_path / "no_game", "schinese")
    assert exc_missing.value.code in {"GAME_DIR_NOT_FOUND", "GAME_SUBDIR_MISSING"}


def test_set_default_language_creates_startup_script(tmp_path: Path) -> None:
    root = _make_project(tmp_path)

    result = set_default_language(root, "schinese")
    assert isinstance(result, dict)
    assert result["created"] is True
    assert result["changed"] is True
    assert result["previous"] is None
    assert result["old_value"] is None
    assert result["backup"] is None
    assert result["options_synced"] is False
    target = root / "game" / DEFAULT_SCRIPT_NAME
    assert result["path"] == str(target)
    content = target.read_text(encoding="utf-8")
    assert "init 1000 python:" in content
    assert 'renpy.game.preferences.language = "schinese"' in content
    assert "由 renpy-translate 生成" in content
    # 没有 options.rpy 时不创建它，也不写 config.default_language
    assert not (root / "game" / "options.rpy").exists()


def test_set_default_language_is_idempotent_and_backs_up_on_change(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    target = root / "game" / DEFAULT_SCRIPT_NAME

    set_default_language(root, "schinese")
    first = target.read_bytes()
    again = set_default_language(root, "schinese")
    assert again["changed"] is False
    assert again["previous"] == "schinese"
    assert again["old_value"] == "schinese"
    assert again["backup"] is None
    assert target.read_bytes() == first

    changed = set_default_language(root, "english")
    assert changed["changed"] is True
    assert changed["previous"] == "schinese"
    assert changed["old_value"] == "schinese"
    backup = Path(changed["backup"])
    assert backup.is_file()
    assert backup.parent == root / BACKUP_DIR_NAME
    assert backup.read_bytes() == first
    assert 'renpy.game.preferences.language = "english"' in target.read_text(encoding="utf-8")


def test_set_default_language_syncs_existing_options_define_and_returns_old(
    tmp_path: Path,
) -> None:
    root = _make_project(tmp_path)
    options = root / "game" / "options.rpy"
    original = (
        b'define config.name = "Test"\r\n'
        b'define config.default_language = "english"\r\n'
        b'define config.version = "1.0"\r\n'
    )
    options.write_bytes(original)

    result = set_default_language(root, "schinese")
    assert result["changed"] is True
    assert result["options_synced"] is True
    assert result["previous"] == "english"
    assert result["old_value"] == "english"
    expected = (
        b'define config.name = "Test"\r\n'
        b'define config.default_language = "schinese"\r\n'
        b'define config.version = "1.0"\r\n'
    )
    assert options.read_bytes() == expected
    backup = Path(result["backup"])
    assert backup.is_file()
    assert backup.read_bytes() == original
    assert result["options_backup"] == str(backup)
    assert result["options_path"] == str(options)
    assert result["changed_files"] == [result["path"], str(options)]


def test_set_default_language_does_not_append_missing_options_define(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    options = root / "game" / "options.rpy"
    original = b'define config.name = "Test"\n'
    options.write_bytes(original)

    result = set_default_language(root, "schinese")
    assert result["options_synced"] is False
    assert result["backup"] is None
    assert options.read_bytes() == original


def test_set_default_language_rejects_invalid_lang(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    with pytest.raises(ToolError) as exc:
        set_default_language(root, "../evil")
    assert exc.value.code == "INVALID_ARGUMENT"
    assert not (root / "game" / DEFAULT_SCRIPT_NAME).exists()
