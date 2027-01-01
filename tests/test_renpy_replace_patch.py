"""HOOK 替换补丁测试：计划合并与冲突、两种标记、脚本生成、备份与回滚。"""

from __future__ import annotations

from pathlib import Path

import pytest

from renpy_translate.core.errors import ToolError
from renpy_translate.renpy.replace_patch import (
    build_replace_plan,
    parse_miss_rpy,
    write_replace_script,
)

TL_EXTRA = """\
translate schinese strings:

    # renpybox: replace-only
    old "Short"
    new "短"

    # renpy-translate: replace-only
    # game/script.rpy:12
    old "Longer text"
    new "更长文本"

    # renpybox: replace-only
    old "Conflict"
    new "冲突一"

    # renpy-translate: replace-only
    old "Conflict"
    new "冲突二"

    old "Unmarked"
    new "未标记"

translate japanese strings:

    # renpybox: replace-only
    old "Japanese"
    new "日文"
"""

MISS_RPY = """\
translate schinese strings:

    old "Miss A"
    new "补漏A"
    old "Longer text"
    new "补漏覆盖"
"""


def _write_tl(tl_dir: Path) -> None:
    tl_dir.mkdir(parents=True, exist_ok=True)
    (tl_dir / "extra.rpy").write_text(TL_EXTRA, encoding="utf-8")
    miss_dir = tl_dir / "miss"
    miss_dir.mkdir(parents=True, exist_ok=True)
    (miss_dir / "miss_ready_replace.rpy").write_text(MISS_RPY, encoding="utf-8")


def test_plan_merges_sources_detects_conflicts_and_sorts_by_length(tmp_path: Path) -> None:
    game = tmp_path / "project" / "game"
    tl_dir = game / "tl" / "schinese"
    _write_tl(tl_dir)

    assert parse_miss_rpy(tl_dir) == [("Miss A", "补漏A"), ("Longer text", "补漏覆盖")]

    plan = build_replace_plan(tmp_path / "project", "schinese", tl_dir)
    assert plan["output_path"] == str((tl_dir / "replace_text_auto.rpy").resolve())
    assert plan["old_new_count"] == 2, "两种 replace-only 标记都要识别，且未标记不计入"
    assert plan["supplement_count"] == 1, "独立补漏中未被补充抽取覆盖的条目数"
    assert plan["conflict_count"] == 1, "同一原文不同译文记为冲突并跳过"
    assert plan["total_count"] == 3
    assert plan["pairs"] == [
        ["Longer text", "更长文本"],
        ["Miss A", "补漏A"],
        ["Short", "短"],
    ], "补充抽取来源优先于独立补漏，且按原文长度从长到短排序"

    lengths = [len(pair[0]) for pair in plan["pairs"]]
    assert lengths == sorted(lengths, reverse=True)
    all_olds = {pair[0] for pair in plan["pairs"]}
    assert "Conflict" not in all_olds
    assert "Unmarked" not in all_olds
    assert "Japanese" not in all_olds


def test_plan_reads_legacy_miss_txt_and_default_tl_dir(tmp_path: Path) -> None:
    game = tmp_path / "project" / "game"
    tl_dir = game / "tl" / "schinese"
    tl_dir.mkdir(parents=True, exist_ok=True)
    (tl_dir / "miss_ready_replace.txt").write_text(
        'old "Legacy"\nnew "旧版"\nold "Legacy two"\nnew "旧版二"\n',
        encoding="utf-8",
    )
    plan = build_replace_plan(tmp_path / "project", "schinese")
    assert plan["output_path"] == str((tl_dir / "replace_text_auto.rpy").resolve())
    assert plan["old_new_count"] == 0
    assert plan["supplement_count"] == 2
    assert plan["conflict_count"] == 0
    assert plan["pairs"] == [["Legacy two", "旧版二"], ["Legacy", "旧版"]]


def test_write_replace_script_render_backup_and_remove_rpyc(tmp_path: Path) -> None:
    tl_dir = tmp_path / "project" / "game" / "tl" / "schinese"
    tl_dir.mkdir(parents=True)
    output = tl_dir / "replace_text_auto.rpy"
    pairs = [("Short", "短"), ("Longer text", "更长文本")]

    result = write_replace_script(output, pairs, lang="schinese", tl_dir=tl_dir)
    assert result == output
    first = output.read_text(encoding="utf-8")
    assert "translate schinese python:" in first
    assert "config.replace_text = _rat_replace_text" in first
    assert first.index(repr("Longer text")) < first.index(repr("Short"))
    assert "_rat_auto_hook" in first

    compiled = output.with_suffix(".rpyc")
    compiled.write_bytes(b"stale")
    write_replace_script(output, [("Only", "唯一")], lang="schinese", tl_dir=tl_dir)
    assert not compiled.exists(), "重写后应删除旧 .rpyc"
    backups = sorted((tl_dir / "backups").glob("replace_text_auto_before_old_new_*.rpy.txt"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == first

    reopened = output.read_text(encoding="utf-8")
    assert "translate schinese python:" in reopened
    assert repr("Only") in reopened
    assert repr("唯一") in reopened


def test_write_replace_script_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tl_dir = tmp_path / "project" / "game" / "tl" / "schinese"
    tl_dir.mkdir(parents=True)
    output = tl_dir / "replace_text_auto.rpy"
    write_replace_script(output, [("Keep", "保留")], lang="schinese", tl_dir=tl_dir)
    before = output.read_text(encoding="utf-8")

    original_replace = Path.replace

    def failing_replace(self: Path, target: Path) -> Path:
        if self.name.endswith(".tmp"):
            raise OSError("模拟磁盘写入失败")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)
    with pytest.raises(ToolError) as exc_info:
        write_replace_script(output, [("Broken", "坏")], lang="schinese", tl_dir=tl_dir)
    assert exc_info.value.code == "WRITEBACK_FAILED"
    assert output.read_text(encoding="utf-8") == before

    fresh = tl_dir / "fresh.rpy"
    with pytest.raises(ToolError):
        write_replace_script(fresh, [("Broken", "坏")], lang="schinese", tl_dir=tl_dir)
    assert not fresh.exists(), "新建文件写失败不应残留半成品"


def test_write_replace_script_empty_pairs_cleanup_or_error(tmp_path: Path) -> None:
    tl_dir = tmp_path / "project" / "game" / "tl" / "schinese"
    tl_dir.mkdir(parents=True)
    output = tl_dir / "replace_text_auto.rpy"
    output.write_text("# old hook\n", encoding="utf-8")
    output.with_suffix(".rpyc").write_bytes(b"compiled")

    write_replace_script(output, [], lang="schinese", tl_dir=tl_dir)
    assert not output.exists()
    assert not output.with_suffix(".rpyc").exists()
    backups = sorted((tl_dir / "backups").glob("replace_text_auto_before_old_new_*.rpy.txt"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "# old hook\n"

    with pytest.raises(ToolError) as exc_info:
        write_replace_script(output, [], lang="schinese", tl_dir=tl_dir)
    assert exc_info.value.code == "OLD_NEW_TRANSLATION_NOT_FOUND"
