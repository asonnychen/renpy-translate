"""字体注入、字体包、扫描与替换测试。

全部使用 ``tmp_path``，不联网、不依赖外部资源；字体文件使用小体积假文件或仓库内置字体。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from renpy_translate.core.errors import ToolError
from renpy_translate.renpy import font_pack as font_pack_module
from renpy_translate.renpy import font_replace as font_replace_module
from renpy_translate.renpy.font_pack import FontError
from renpy_translate.renpy.fonts import (
    BACKUP_DIR_NAME,
    FONT_DEFINE_KEYS,
    inject_font,
    replace_font,
    resources_dir,
    scan_fonts,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RESOURCE_FONTS = REPO_ROOT / "resources" / "fonts"
PACK_FONT_NAMES = (
    "KNMaiyuan-Regular.ttf",
    "MiSans-Bold.ttf",
    "MiSans-Regular.ttf",
    "SourceHanSansCN-Bold.ttf",
    "SourceHanSansLite.ttf",
    "ysbth.ttf",
)


def _make_project(tmp_path: Path, name: str = "project") -> Path:
    root = tmp_path / name
    (root / "game").mkdir(parents=True)
    return root


def _make_pack_project(tmp_path: Path, name: str = "pack_project") -> Path:
    root = tmp_path / name
    (root / "game" / "tl" / "chinese").mkdir(parents=True)
    return root


def _make_font(
    tmp_path: Path, name: str = "fake.ttf", data: bytes = b"\x00\x01\x00\x00fake"
) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


# --------------------------------------------------------------------------- 资源


def test_resources_dir_and_copied_pack_resources() -> None:
    root = resources_dir()
    assert root.is_dir()
    fonts = root / "fonts"
    for name in PACK_FONT_NAMES:
        assert (fonts / name).is_file(), name
    base_box = root / "base_box"
    for name in ("common_box.rpy", "screens_box.rpy", "style_box.rpy"):
        assert (base_box / name).is_file(), name
    template = root / "templates" / "font_gui_hook.rpy"
    text = template.read_text(encoding="utf-8")
    assert "renpy-translate" in text
    assert "renpybox" not in text.lower()
    assert "renpy-agent-translate" not in text
    for path in base_box.glob("*.rpy"):
        content = path.read_text(encoding="utf-8")
        assert "renpy-agent-translate" not in content
        assert "{tl_name}" in content


# --------------------------------------------------------------------------- 单字体注入


def test_inject_font_single_path_creates_fonts_rpy_and_is_idempotent(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    font = _make_font(tmp_path)

    result = inject_font(root, "schinese", font_path=font)
    assert result["written"] is True
    assert result["partial"] is False
    assert result["gui_hook"] is None
    assert result["backup_dir"] is None
    assert result["copied"] is True
    assert result["fonts_changed"] is True
    assert result["skipped"] is False
    assert isinstance(result["duration_ms"], (int, float))
    rpy_path = root / "game" / "fonts.rpy"
    assert result["rpy_path"] == str(rpy_path)
    assert str(root / "game" / "fonts" / "fake.ttf") in result["font_files"]
    assert str(root / "game" / "fonts" / "fake.ttf") in result["files"]
    assert str(rpy_path) in result["files"]

    copied_font = root / "game" / "fonts" / "fake.ttf"
    assert copied_font.read_bytes() == font.read_bytes()

    text = rpy_path.read_text(encoding="utf-8")
    assert text.startswith("# 由 renpy-translate 生成")
    for key in FONT_DEFINE_KEYS:
        assert f'define {key} = "fonts/fake.ttf"' in text
    assert text.count("define ") == 3

    before = rpy_path.read_bytes()
    second = inject_font(root, "schinese", font_path=font)
    assert second["copied"] is False
    assert second["fonts_changed"] is False
    assert second["written"] is False
    assert second["skipped"] is True
    assert second["files"] == []
    assert rpy_path.read_bytes() == before
    assert rpy_path.read_text(encoding="utf-8").count("define ") == 3


def test_inject_font_single_overwrites_other_font_and_backs_up(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    game = root / "game"
    rpy = game / "fonts.rpy"
    original = (
        "# 已有字体配置\n"
        'define gui.text_font = "fonts/old.ttf"\n'
        'define gui.name_text_font = "fonts/old.ttf"  # 姓名\n'
        'define config.name = "Other"\n'
    )
    rpy.write_text(original, encoding="utf-8")
    font_a = _make_font(tmp_path, "font_a.ttf", b"font-a")

    first = inject_font(root, "schinese", font_path=font_a)
    assert first["copied"] is True
    assert first["fonts_changed"] is True
    assert first["written"] is True
    backup = Path(first["backup"])
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original
    assert backup.parent == root / BACKUP_DIR_NAME
    assert first["backup_dir"] == str(backup.parent)

    text = rpy.read_text(encoding="utf-8")
    assert 'define config.name = "Other"' in text  # 其他行保留
    assert "old.ttf" not in text
    assert 'define gui.text_font = "fonts/font_a.ttf"' in text
    assert 'define gui.name_text_font = "fonts/font_a.ttf"  # 姓名' in text
    assert 'define gui.interface_text_font = "fonts/font_a.ttf"' in text
    assert text.count("define gui.") == 3

    # 换另一个字体名注入则覆盖并产生第二份备份
    font_b = _make_font(tmp_path, "font_b.otf", b"font-b")
    second = inject_font(root, "schinese", font_path=font_b)
    assert second["copied"] is True
    assert second["fonts_changed"] is True
    text_b = rpy.read_text(encoding="utf-8")
    assert "font_a.ttf" not in text_b
    assert text_b.count('define gui.text_font = "fonts/font_b.otf"') == 1
    assert text_b.count("define gui.") == 3
    backups = sorted((root / BACKUP_DIR_NAME).iterdir())
    assert len(backups) == 2


def test_inject_font_single_existing_same_name_skips_copy(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    fonts_dir = root / "game" / "fonts"
    fonts_dir.mkdir(parents=True)
    existing = fonts_dir / "same.ttf"
    existing.write_bytes(b"existing-font")
    source = _make_font(tmp_path, "same.ttf", b"new-font")

    result = inject_font(root, "schinese", font_path=source)
    assert result["copied"] is False
    assert result["fonts_changed"] is True
    assert result["written"] is True
    assert existing.read_bytes() == b"existing-font"
    assert 'define gui.text_font = "fonts/same.ttf"' in (root / "game" / "fonts.rpy").read_text(
        encoding="utf-8"
    )


def test_inject_font_single_rejects_invalid_inputs(tmp_path: Path) -> None:
    root = _make_project(tmp_path)

    with pytest.raises(ToolError) as exc_missing:
        inject_font(root, "schinese", font_path=tmp_path / "missing.ttf")
    assert exc_missing.value.code == "FONT_NOT_FOUND"

    bad_ext = _make_font(tmp_path, "font.txt", b"not a font")
    with pytest.raises(ToolError) as exc_ext:
        inject_font(root, "schinese", font_path=bad_ext)
    assert exc_ext.value.code == "INVALID_ARGUMENT"
    assert "不支持的字体格式" in exc_ext.value.message

    font = _make_font(tmp_path)
    with pytest.raises(ToolError) as exc_game:
        inject_font(tmp_path / "no_game", "schinese", font_path=font)
    assert exc_game.value.code in {"GAME_DIR_NOT_FOUND", "GAME_SUBDIR_MISSING"}

    with pytest.raises(ToolError) as exc_lang:
        inject_font(root, "../evil", font_path=font)
    assert exc_lang.value.code == "INVALID_ARGUMENT"

    with pytest.raises(ToolError) as exc_pack:
        inject_font(root, "schinese", pack="unknown")
    assert exc_pack.value.code == "INVALID_ARGUMENT"


# --------------------------------------------------------------------------- 预置字体包


def test_inject_font_pack_deploys_base_box_fonts_and_backs_up(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    tl_dir = game / "tl" / "chinese"
    existing = tl_dir / "existing.rpy"
    existing.write_text('translate chinese strings:\n    old "A"\n    new "甲"\n', encoding="utf-8")

    result = inject_font(root, "chinese")
    assert result["written"] is True
    assert result["partial"] is False
    assert result["gui_hook"] is None
    assert result["success"] is True
    assert result["backup_dir"] is not None
    backup_path = Path(result["backup_dir"])
    assert backup_path.is_dir()
    assert backup_path.parent == game / "fonts_backup"
    assert backup_path.name.startswith("inject_")
    assert isinstance(result["duration_ms"], (int, float))

    base_box = tl_dir / "base_box"
    fonts_dir = tl_dir / "fonts"
    assert sorted(p.name for p in base_box.iterdir()) == [
        "common_box.rpy",
        "screens_box.rpy",
        "style_box.rpy",
    ]
    style_text = (base_box / "style_box.rpy").read_text(encoding="utf-8")
    assert "translate chinese python:" in style_text
    for line in (
        'gui.text_font = "tl/chinese/fonts/SourceHanSansCN-Bold.ttf"',
        'gui.name_text_font = "tl/chinese/fonts/KNMaiyuan-Regular.ttf"',
        'gui.interface_text_font = "tl/chinese/fonts/MiSans-Bold.ttf"',
        "gui.button_text_font = gui.interface_text_font",
        "gui.choice_button_text_font = gui.text_font",
        'gui.system_font = "tl/chinese/fonts/MiSans-Regular.ttf"',
    ):
        assert line in style_text
    for name in ("common_box.rpy", "screens_box.rpy"):
        text = (base_box / name).read_text(encoding="utf-8")
        assert text.startswith("translate chinese strings:")
        assert "old " in text and "new " in text
    for name in PACK_FONT_NAMES:
        target = fonts_dir / name
        assert target.is_file(), name
        assert target.read_bytes() == (RESOURCE_FONTS / name).read_bytes()
    assert len(result["font_files"]) == len(PACK_FONT_NAMES)
    assert not (game / "tl" / "chinese" / "gui.rpy").exists()
    assert not (game / "fonts.rpy").exists()

    backup_script = backup_path / "tl" / "chinese" / "existing.rpy.bak"
    assert backup_script.read_text(encoding="utf-8") == (
        'translate chinese strings:\n    old "A"\n    new "甲"\n'
    )
    assert not any(
        p.suffix.lower() in {".rpy", ".rpym", ".rpyc", ".rpymc"}
        for p in backup_path.rglob("*")
        if p.is_file()
    )


def test_inject_font_pack_idempotent_and_backup_each_time(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    first = inject_font(root, "chinese")
    assert first["written"] is True
    common = game / "tl" / "chinese" / "base_box" / "common_box.rpy"
    screens = game / "tl" / "chinese" / "base_box" / "screens_box.rpy"
    before_common = common.read_bytes()
    before_screens = screens.read_bytes()

    second = inject_font(root, "chinese")
    assert second["written"] is True
    assert second["changed"] is False
    assert second["files"] == []
    assert second["backup_dir"] is not None
    assert second["backup_dir"] != first["backup_dir"]
    assert common.read_bytes() == before_common
    assert screens.read_bytes() == before_screens
    assert screens.read_text(encoding="utf-8").count('old "Back"') == 1
    backup_dirs = [p for p in (game / "fonts_backup").iterdir() if p.name.startswith("inject_")]
    assert len(backup_dirs) == 2
    backup_common = (
        Path(second["backup_dir"]) / "tl" / "chinese" / "base_box" / "common_box.rpy.bak"
    )
    assert backup_common.is_file()
    assert not (backup_common.parent / "common_box.rpy").exists()


def test_inject_font_pack_keeps_manual_edits_and_appends_missing_keys(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    base_box = game / "tl" / "chinese" / "base_box"
    base_box.mkdir(parents=True)
    screens = base_box / "screens_box.rpy"
    screens.write_text(
        'translate chinese strings:\n    old "Back"\n    new "人工返回"\n',
        encoding="utf-8",
    )
    result = inject_font(root, "chinese")
    assert result["written"] is True
    text = screens.read_text(encoding="utf-8")
    assert 'old "Back"' in text
    assert 'new "人工返回"' in text
    assert 'new "返回上一级"' not in text
    assert text.count('old "Back"') == 1
    assert 'old "Skip"' in text
    assert "Skip" in result["appended_keys"]
    assert (base_box / "common_box.rpy").is_file()
    assert (base_box / "style_box.rpy").is_file()


def test_inject_font_pack_conflicts_reject_with_zero_write(tmp_path: Path) -> None:
    # 人工值冲突：已有 base_box 人工值与 game 侧只读源默认值不同
    root = _make_pack_project(tmp_path, "conflict_manual")
    game = root / "game"
    base_box = game / "tl" / "chinese" / "base_box"
    base_box.mkdir(parents=True)
    common = base_box / "common_box.rpy"
    original = 'translate chinese strings:\n    old "Back"\n    new "人工返回"\n'
    common.write_text(original, encoding="utf-8")
    (game / "script.rpy").write_text(
        'translate chinese strings:\n    old "Back"\n    new "返回上一级"\n',
        encoding="utf-8",
    )
    with pytest.raises(ToolError, match="冲突"):
        inject_font(root, "chinese")
    assert common.read_text(encoding="utf-8") == original
    assert not (base_box / "screens_box.rpy").exists()
    assert not (game / "tl" / "chinese" / "fonts").exists()
    assert not (game / "fonts_backup").exists()

    # 与 game 侧只读源重复 label
    root2 = _make_pack_project(tmp_path, "conflict_label")
    game2 = root2 / "game"
    base_box2 = game2 / "tl" / "chinese" / "base_box"
    base_box2.mkdir(parents=True)
    (base_box2 / "common_box.rpy").write_text(
        'translate chinese dup_label:\n    "甲"\n', encoding="utf-8"
    )
    (game2 / "script.rpy").write_text('translate chinese dup_label:\n    "乙"\n', encoding="utf-8")
    with pytest.raises(ToolError, match="冲突"):
        inject_font(root2, "chinese")
    assert not (game2 / "fonts_backup").exists()


def test_inject_font_pack_skips_keys_already_in_tl(tmp_path: Path) -> None:
    """已有 TL（base_box 之外）定义过的 old 不再写入，避免 Ren'Py 抛 already exists。"""
    root = _make_pack_project(tmp_path, "tl_dup")
    tl_dir = root / "game" / "tl" / "chinese"
    common_tl = (
        'translate chinese strings:\n\n    old "Self-voicing disabled."\n    new "已关闭朗读"\n'
    )
    screens_tl = 'translate chinese strings:\n\n    old "Back"\n    new "返回"\n'
    (tl_dir / "common.rpy").write_text(common_tl, encoding="utf-8")
    (tl_dir / "screens.rpy").write_text(screens_tl, encoding="utf-8")

    result = inject_font(root, "chinese")
    assert result["success"] is True

    base_box = tl_dir / "base_box"
    common = (base_box / "common_box.rpy").read_text(encoding="utf-8")
    screens = (base_box / "screens_box.rpy").read_text(encoding="utf-8")
    assert 'old "Self-voicing disabled."' not in common
    assert 'old "Back"' not in screens
    # 未重复的条目照常写入
    assert 'old "bar"' in common
    assert 'old "Skip"' in screens
    assert "Self-voicing disabled." in result["skipped_tl_keys"]
    assert "Back" in result["skipped_tl_keys"]
    # 已有 TL 原文不被改动
    assert (tl_dir / "common.rpy").read_text(encoding="utf-8") == common_tl
    assert (tl_dir / "screens.rpy").read_text(encoding="utf-8") == screens_tl


def test_inject_font_pack_append_skips_keys_already_in_tl(tmp_path: Path) -> None:
    """已有 base_box 文件走追加分支时，同样跳过 TL 中已定义的 old。"""
    root = _make_pack_project(tmp_path, "tl_dup_append")
    tl_dir = root / "game" / "tl" / "chinese"
    base_box = tl_dir / "base_box"
    base_box.mkdir(parents=True)
    (base_box / "screens_box.rpy").write_text(
        'translate chinese strings:\n    old "Back"\n    new "人工返回"\n', encoding="utf-8"
    )
    (tl_dir / "screens.rpy").write_text(
        'translate chinese strings:\n    old "Skip"\n    new "快进"\n', encoding="utf-8"
    )

    result = inject_font(root, "chinese")
    assert result["success"] is True
    text = (base_box / "screens_box.rpy").read_text(encoding="utf-8")
    assert 'new "人工返回"' in text  # 人工修改保留
    assert text.count('old "Back"') == 1
    assert 'old "Skip"' not in text
    assert "Skip" in result["skipped_tl_keys"]
    assert "Skip" not in result["appended_keys"]


def test_inject_font_pack_rejects_base_box_duplicating_tl(tmp_path: Path) -> None:
    """base_box 已有条目与 TL 重复定义（无论译文是否相同）一律拒绝，零修改。"""
    for index, tl_value in enumerate(("返回上一级", "返回")):
        root = _make_pack_project(tmp_path, f"dup_existing_{index}")
        tl_dir = root / "game" / "tl" / "chinese"
        base_box = tl_dir / "base_box"
        base_box.mkdir(parents=True)
        original = 'translate chinese strings:\n    old "Back"\n    new "返回上一级"\n'
        (base_box / "screens_box.rpy").write_text(original, encoding="utf-8")
        (tl_dir / "screens.rpy").write_text(
            f'translate chinese strings:\n    old "Back"\n    new "{tl_value}"\n',
            encoding="utf-8",
        )

        with pytest.raises(ToolError, match="冲突"):
            inject_font(root, "chinese")
        assert (base_box / "screens_box.rpy").read_text(encoding="utf-8") == original
        assert not (base_box / "common_box.rpy").exists()
        assert not (tl_dir / "fonts").exists()
        assert not (root / "game" / "fonts_backup").exists()


def test_inject_font_pack_preserves_user_font_and_cleans_compiled(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    fonts_dir = game / "tl" / "chinese" / "fonts"
    fonts_dir.mkdir(parents=True)
    user_font = fonts_dir / "MiSans-Bold.ttf"
    user_font.write_bytes(b"user-custom-font")
    compiled = game / "tl" / "chinese" / "base_box" / "common_box.rpyc"
    compiled.parent.mkdir(parents=True)
    compiled.write_bytes(b"compiled")

    result = inject_font(root, "chinese")
    assert result["written"] is True
    assert user_font.read_bytes() == b"user-custom-font"
    assert "MiSans-Bold.ttf" in result["preserved_fonts"]
    assert not compiled.exists()
    assert (fonts_dir / "MiSans-Regular.ttf").is_file()


def test_inject_font_pack_transaction_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    existing = game / "tl" / "chinese" / "existing.rpy"
    original = 'translate chinese strings:\n    old "A"\n    new "甲"\n'
    existing.write_text(original, encoding="utf-8")
    real_replace = font_pack_module.os.replace
    calls = {"screens": 0}

    def flaky_replace(src: object, dst: object) -> None:
        if str(dst).endswith("screens_box.rpy") and calls["screens"] == 0:
            calls["screens"] += 1
            raise OSError("模拟写入失败")
        real_replace(src, dst)

    monkeypatch.setattr(font_pack_module.os, "replace", flaky_replace)
    result = inject_font(root, "chinese")
    assert result["success"] is False
    assert result["written"] is False
    assert result["partial"] is False
    assert "已回滚" in result["message"]
    base_box = game / "tl" / "chinese" / "base_box"
    assert not (base_box / "common_box.rpy").exists()
    assert not (base_box / "screens_box.rpy").exists()
    assert not (game / "tl" / "chinese" / "fonts").exists()
    assert existing.read_text(encoding="utf-8") == original
    assert result["backup_dir"] is not None
    assert Path(result["backup_dir"]).is_dir()
    assert not any(p.name.endswith(".tmp") for p in game.rglob("*"))


def test_inject_font_pack_backup_failure_refuses_modification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    recover = game / "fonts_backup" / "inject_recover"

    def broken_backup(_game: Path, _lang: str, *, gui_hook: bool) -> str | None:
        raise FontError(
            f"备份失败，已拒绝修改；可恢复路径: {recover}",
            data={"backup_dir": str(recover)},
        )

    monkeypatch.setattr(font_pack_module, "backup_inject_targets", broken_backup)
    result = inject_font(root, "chinese")
    assert result["written"] is False
    assert result["partial"] is False
    assert result["backup_dir"] == str(recover)
    assert "可恢复路径" in result["message"]
    assert not (game / "tl" / "chinese" / "base_box").exists()
    assert not (game / "tl" / "chinese" / "fonts").exists()


# --------------------------------------------------------------------------- GUI Hook


def test_inject_font_pack_gui_hook_generation_and_update(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    script = game / "tl" / "chinese" / "script.rpy"
    script.write_text(
        "translate chinese strings:\n"
        '    old "Hi {font=Arial}world{/font}"\n'
        '    new "嗨 {font=Arial}世界{/font}"\n'
        "    # 注释 {font=Arial}不变{/font}\n"
        '    new _p("""\n'
        "    {font=Arial}新段落{/font}\n"
        '    """)\n'
        "translate chinese multi_old:\n"
        '    old _p("""\n'
        "    {font=Arial}原文段落{/font}\n"
        '    """)\n'
        '    new _p("""\n'
        "    {font=Arial}译文段落{/font}\n"
        '    """)\n',
        encoding="utf-8",
    )
    custom = tmp_path / "myfont.otf"
    custom.write_bytes(b"OTTOcustom-font")
    result = inject_font(root, "chinese", gui_hook=True, custom_font=custom)
    assert result["success"] is True
    assert result["written"] is True
    assert result["partial"] is False
    assert result["gui_hook"] is True
    assert (game / "fonts" / "myfont.otf").read_bytes() == b"OTTOcustom-font"
    gui_rpy = game / "tl" / "chinese" / "gui.rpy"
    gui_text = gui_rpy.read_text(encoding="utf-8")
    assert "init python early hide:" in gui_text
    assert "renpy.text.font.load_face" in gui_text
    assert 'tl_font_dic["chinese"] = ("fonts/myfont.otf", False)' in gui_text
    assert "renpy.reload_all" in gui_text
    assert "free_memory" in gui_text
    tl_text = script.read_text(encoding="utf-8")
    assert 'new "嗨 {font=fonts/myfont.otf}世界{/font}"' in tl_text
    assert 'old "Hi {font=Arial}world{/font}"' in tl_text
    assert "# 注释 {font=Arial}不变{/font}" in tl_text
    assert "{font=fonts/myfont.otf}新段落{/font}" in tl_text
    assert "{font=Arial}原文段落{/font}" in tl_text
    assert "{font=fonts/myfont.otf}译文段落{/font}" in tl_text

    # 已有 gui.rpy 含 translate chinese python: 时原位更新映射行并保留其它内容
    gui_rpy.write_text(
        "# 人工保留注释\n"
        "translate chinese python:\n"
        "    # 其他配置\n"
        '    tl_font_dic["chinese"] = ("fonts/myfont.otf", False)\n'
        "    other_flag = True\n",
        encoding="utf-8",
    )
    custom2 = tmp_path / "second.ttf"
    custom2.write_bytes(b"\x00\x01\x00\x00second")
    second = inject_font(root, "chinese", gui_hook=True, custom_font=custom2)
    assert second["partial"] is False
    assert second["gui_hook"] is True
    updated = gui_rpy.read_text(encoding="utf-8")
    assert "# 人工保留注释" in updated
    assert "other_flag = True" in updated
    assert 'tl_font_dic["chinese"] = "fonts/second.ttf", False' in updated
    assert "myfont.otf" not in updated
    backup_dir = Path(second["backup_dir"])
    assert (backup_dir / "tl" / "chinese" / "gui.rpy.bak").is_file()
    assert (backup_dir / "fonts" / "myfont.otf").is_file()
    assert (game / "fonts" / "second.ttf").is_file()


def test_inject_font_pack_gui_hook_default_font_and_partial_failure(tmp_path: Path) -> None:
    # GUI Hook 留空 custom_font 时使用内置默认字体
    root = _make_pack_project(tmp_path, "default_hook")
    game = root / "game"
    ok = inject_font(root, "chinese", gui_hook=True)
    assert ok["gui_hook"] is True
    assert ok["partial"] is False
    assert (game / "fonts" / "SourceHanSansLite.ttf").is_file()
    gui_text = (game / "tl" / "chinese" / "gui.rpy").read_text(encoding="utf-8")
    assert 'tl_font_dic["chinese"] = ("fonts/SourceHanSansLite.ttf", False)' in gui_text

    # GUI Hook 生成失败：字体包已写入，partial=True、gui_hook=False
    root2 = _make_pack_project(tmp_path, "partial_hook")
    game2 = root2 / "game"
    gui_rpy = game2 / "tl" / "chinese" / "gui.rpy"
    gui_rpy.write_text("translate chinese python:\n    pass\n", encoding="utf-8")
    result = inject_font(root2, "chinese", gui_hook=True)
    assert result["success"] is True
    assert result["written"] is True
    assert result["partial"] is True
    assert result["gui_hook"] is False
    assert result["message"] == "字体包已注入，但 GUI Hook 生成失败"
    assert (game2 / "tl" / "chinese" / "base_box" / "style_box.rpy").is_file()


# --------------------------------------------------------------------------- 扫描


def test_scan_fonts_recognizes_references_and_skips(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    (game / "tl" / "english").mkdir(parents=True)
    (game / "script.rpy").write_text(
        'define gui.text_font = "fonts/a.ttf"\n'
        'style say_label:\n    font "fonts/b.otf"\n'
        'default my_font_name = "fonts/c.ttc"\n'
        'default group = FontGroup("fonts/d.ttf", "fonts/e.otf")\n'
        'default const_font = "fonts/f.ttf"\n'
        'default font_list = ["fonts/g.ttf"]\n'
        'default added = FontGroup().add("fonts/h.otf")\n'
        'define config.dialogue = "{font=fonts/i.ttf}Hi{/font}"\n'
        '# define gui.text_font = "fonts/comment.ttf"\n',
        encoding="utf-8",
    )
    (game / "paired.rpy").write_text(
        'define gui.name_text_font = "fonts/paired.ttf"\n', encoding="utf-8"
    )
    (game / "module.rpym").write_text(
        'define gui.text_font = "fonts/module.ttf"\n', encoding="utf-8"
    )
    (game / "paired.rpyc").write_bytes(b"paired")
    (game / "only.rpyc").write_bytes(b"only")
    (game / "sub").mkdir()
    (game / "sub" / "only2.rpymc").write_bytes(b"only2")
    (game / "fonts").mkdir()
    (game / "fonts" / "real.otc").write_bytes(b"OTTCfont")
    backup = game / "fonts_backup"
    backup.mkdir()
    (backup / "backup_old.rpy").write_text(
        'define gui.text_font = "fonts/backup.ttf"\n', encoding="utf-8"
    )

    result = scan_fonts(root)
    assert set(result) >= {"script_refs", "font_files", "compiled_only"}
    refs = set(result["script_refs"])
    for expected in (
        "fonts/a.ttf",
        "fonts/b.otf",
        "fonts/c.ttc",
        "fonts/d.ttf",
        "fonts/e.otf",
        "fonts/f.ttf",
        "fonts/g.ttf",
        "fonts/h.otf",
        "fonts/i.ttf",
        "fonts/paired.ttf",
        "fonts/module.ttf",
    ):
        assert expected in refs, expected
    assert "fonts/comment.ttf" not in refs
    assert "fonts/backup.ttf" not in refs
    assert "fonts/real.otc" in result["font_files"]
    assert "fonts/backup.ttf" not in result["font_files"]
    assert result["compiled_only"] == 2


def test_scan_fonts_skips_symlink_subtree(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    game = root / "game"
    real_dir = tmp_path / "external"
    real_dir.mkdir()
    (real_dir / "secret.rpy").write_text(
        'define gui.text_font = "fonts/secret.ttf"\n', encoding="utf-8"
    )
    link = game / "linked"
    try:
        link.symlink_to(real_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建目录符号链接")
    result = scan_fonts(root)
    assert "fonts/secret.ttf" not in result["script_refs"]


# --------------------------------------------------------------------------- 替换


def test_replace_font_success_backup_manifest_retention_and_warning(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    a = game / "a.rpy"
    b = game / "b.rpy"
    a.write_text(
        'define gui.text_font = "fonts/old.ttf"\n'
        'translate chinese strings:\n    old "A"\n    new "{font=fonts/old.ttf}甲{/font}"\n',
        encoding="utf-8",
    )
    b.write_text('style x:\n    font "fonts/old.ttf"\n', encoding="utf-8")
    (game / "only.rpyc").write_bytes(b"only")
    (game / "fonts").mkdir()
    (game / "fonts" / "old.ttf").write_bytes(b"old-font")
    new_font = tmp_path / "new.otf"
    new_font.write_bytes(b"OTTOnew-font")

    result = replace_font(root, "fonts/old.ttf", new_font)
    assert result["success"] is True
    assert result["written"] is True
    assert result["partial"] is False
    assert result["restored"] is None
    assert result["font_residue"] is None
    assert result["failed_files"] == []
    assert result["replaced_files"] == 2
    assert result["replaced_count"] == 3
    assert result["font_copied"] is True
    assert result["compiled_only"] == 1
    assert any("仅有编译脚本" in w for w in result["warnings"])
    assert "仅有编译脚本" in result["message"]
    assert (game / "fonts" / "new.otf").read_bytes() == b"OTTOnew-font"
    assert "fonts/new.otf" in a.read_text(encoding="utf-8")
    assert "fonts/old.ttf" not in a.read_text(encoding="utf-8")
    assert "fonts/new.otf" in b.read_text(encoding="utf-8")

    backup_dir = Path(result["backup_dir"])
    assert backup_dir.parent == game / "fonts_backup"
    assert backup_dir.name.startswith("backup_")
    assert (backup_dir / "original" / "a.rpy.bak").is_file()
    assert (backup_dir / "original" / "b.rpy.bak").is_file()
    assert (backup_dir / "original" / "fonts" / "old.ttf").read_bytes() == b"old-font"
    assert not (backup_dir / "original" / "a.rpy").exists()
    manifest = json.loads((backup_dir / "fonts_manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "success"
    assert manifest["source_font"] == str(new_font)
    rels = {item["rel_path"] for item in manifest["files"]}
    assert {"a.rpy", "b.rpy", "fonts/old.ttf"} <= rels

    # 连续成功替换只保留最近 3 份 backup_* 备份
    previous = "fonts/new.otf"
    for index in range(3):
        next_font = tmp_path / f"next{index}.ttf"
        next_font.write_bytes(f"font-{index}".encode())
        replaced = replace_font(root, previous, next_font)
        assert replaced["success"] is True, replaced["message"]
        previous = f"fonts/{next_font.name}"
    backups = sorted(
        p.name for p in (game / "fonts_backup").iterdir() if p.name.startswith("backup_")
    )
    assert len(backups) == 3


def test_replace_font_single_file_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    a = game / "a.rpy"
    b = game / "b.rpy"
    original_a = 'define gui.text_font = "fonts/old.ttf"\n'
    original_b = 'style x:\n    font "fonts/old.ttf"\n'
    a.write_text(original_a, encoding="utf-8")
    b.write_text(original_b, encoding="utf-8")
    new_font = tmp_path / "new.otf"
    new_font.write_bytes(b"OTTOnew-font")
    real_atomic = font_replace_module.atomic_write_bytes
    state = {"failed": False}

    def flaky_atomic(path: Path, data: bytes) -> None:
        if path.name == "b.rpy" and not state["failed"]:
            state["failed"] = True
            raise OSError("模拟写 b.rpy 失败")
        real_atomic(path, data)

    monkeypatch.setattr(font_replace_module, "atomic_write_bytes", flaky_atomic)
    result = replace_font(root, "fonts/old.ttf", new_font)
    assert result["success"] is False
    assert result["failed_files"] == ["b.rpy"]
    assert result["partial"] is True
    assert result["restored"] is True
    assert result["written"] is False
    assert result["font_residue"] is None
    assert a.read_text(encoding="utf-8") == original_a
    assert b.read_text(encoding="utf-8") == original_b
    assert not (game / "fonts" / "new.otf").exists()
    backup_dir = Path(result["backup_dir"])
    assert backup_dir.is_dir()
    assert (backup_dir / "fonts_manifest.json").is_file()
    assert "已从备份完整恢复" in result["message"]


def test_replace_font_restore_failure_reports_restored_false_and_residue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_pack_project(tmp_path)
    game = root / "game"
    (game / "a.rpy").write_text('define gui.text_font = "fonts/old.ttf"\n', encoding="utf-8")
    (game / "fonts").mkdir()
    dest = game / "fonts" / "new.otf"
    dest.write_bytes(b"old-existing-new-name")  # 同名旧文件：覆盖后回滚失败会残留
    new_font = tmp_path / "new.otf"
    new_font.write_bytes(b"OTTOnew-font")
    real_atomic = font_replace_module.atomic_write_bytes
    state = {"failed": False}

    def flaky_atomic(path: Path, data: bytes) -> None:
        if path.name == "a.rpy" and not state["failed"]:
            state["failed"] = True
            raise OSError("模拟写入失败")
        real_atomic(path, data)

    monkeypatch.setattr(font_replace_module, "atomic_write_bytes", flaky_atomic)
    monkeypatch.setattr(
        font_replace_module,
        "_restore_backup",
        lambda _game, _name: (False, "模拟恢复失败"),
    )
    result = replace_font(root, "fonts/old.ttf", new_font)
    assert result["success"] is False
    assert result["restored"] is False
    assert result["partial"] is True
    assert result["written"] is True
    assert result["failed_files"] == ["a.rpy"]
    assert result["font_residue"] is not None
    assert Path(result["font_residue"]) == dest
    assert "自动恢复未成功" in result["message"]
    assert result["backup_dir"] is not None


def test_replace_font_rejects_invalid_inputs(tmp_path: Path) -> None:
    root = _make_pack_project(tmp_path)
    font = _make_font(tmp_path, "new.ttf", b"font")
    with pytest.raises(ToolError) as exc_old:
        replace_font(root, "   ", font)
    assert exc_old.value.code == "INVALID_ARGUMENT"

    with pytest.raises(ToolError) as exc_missing:
        replace_font(root, "fonts/old.ttf", tmp_path / "nope.ttf")
    assert exc_missing.value.code == "FONT_NOT_FOUND"

    bad = _make_font(tmp_path, "bad.txt", b"x")
    with pytest.raises(ToolError) as exc_ext:
        replace_font(root, "fonts/old.ttf", bad)
    assert exc_ext.value.code == "INVALID_ARGUMENT"

    # 不存在 game 目录
    with pytest.raises(ToolError):
        replace_font(tmp_path / "none", "fonts/old.ttf", font)
