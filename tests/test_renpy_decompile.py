"""RPYC 反编译测试：全部使用 monkeypatch 替身，不对真实 rpyc 运行 unrpyc。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from renpy_translate.core.errors import ToolError
from renpy_translate.renpy import decompile as decompile_module
from renpy_translate.renpy.decompile import decompile_rpyc, list_rpyc_files


def _make_fake_rpyc(path: Path) -> Path:
    """创建占位 .rpyc 文件（测试中不会真的调用 unrpyc 解析内容）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RENPY RPC2 fake")
    return path


def test_list_rpyc_files_recursive_sorted(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    _make_fake_rpyc(game / "b.rpyc")
    _make_fake_rpyc(game / "a.rpyc")
    _make_fake_rpyc(game / "sub" / "c.rpyc")
    (game / "not_rpyc.txt").write_text("x", encoding="utf-8")

    found = [path.relative_to(game).as_posix() for path in list_rpyc_files(tmp_path)]
    assert found == ["a.rpyc", "b.rpyc", "sub/c.rpyc"]
    assert list_rpyc_files(tmp_path / "missing") == []


def test_decompile_rpyc_not_found(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    with pytest.raises(ToolError) as exc_info:
        decompile_rpyc(tmp_path)
    assert exc_info.value.code == "RPYC_NOT_FOUND"


def test_overwrite_false_skips_existing_rpy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game = tmp_path / "game"
    game.mkdir()
    rpyc = _make_fake_rpyc(game / "script.rpyc")
    existing = game / "script.rpy"
    existing.write_text("# 用户已有脚本\n", encoding="utf-8")
    calls: list[tuple[str, bool]] = []

    def fake_unrpyc(path: Path, *, overwrite: bool) -> tuple[str, str]:
        calls.append((path.name, overwrite))
        rpyc.with_suffix(".rpy").write_text("# decompiled\n", encoding="utf-8")
        return "ok", ""

    monkeypatch.setattr(decompile_module, "_unrpyc_one", fake_unrpyc)

    result = decompile_rpyc(tmp_path, overwrite=False)
    assert set(result) == {"decompiled_count", "failed", "method", "duration_ms"}
    assert result["decompiled_count"] == 0
    assert result["failed"] == 0
    assert result["method"] == "unrpyc"
    assert calls == []
    assert existing.read_text(encoding="utf-8") == "# 用户已有脚本\n"

    # overwrite=True 时才真正反编译并覆盖
    (game / "script.rpy").unlink()
    result = decompile_rpyc(tmp_path, overwrite=True)
    assert result["decompiled_count"] == 1
    assert result["failed"] == 0
    assert calls == [("script.rpyc", True)]
    assert (game / "script.rpy").read_text(encoding="utf-8") == "# decompiled\n"
    assert rpyc.is_file()


def test_partial_failure_is_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game = tmp_path / "game"
    game.mkdir()
    _make_fake_rpyc(game / "good.rpyc")
    _make_fake_rpyc(game / "bad.rpyc")

    def fake_unrpyc(path: Path, *, overwrite: bool) -> tuple[str, str]:
        if path.name == "bad.rpyc":
            raise RuntimeError("unrpyc 不兼容")
        path.with_suffix(".rpy").write_text("# ok\n", encoding="utf-8")
        return "ok", ""

    monkeypatch.setattr(decompile_module, "_unrpyc_one", fake_unrpyc)

    result = decompile_rpyc(tmp_path, use_unren=False)
    assert result["decompiled_count"] == 1
    assert result["failed"] == 1
    assert result["method"] == "unrpyc"


def test_all_failed_raises_decompile_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game = tmp_path / "game"
    game.mkdir()
    _make_fake_rpyc(game / "bad.rpyc")

    def fake_unrpyc(path: Path, *, overwrite: bool) -> tuple[str, str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(decompile_module, "_unrpyc_one", fake_unrpyc)

    # use_unren=False 时不做兜底，全部失败直接抛错
    with pytest.raises(ToolError) as exc_info:
        decompile_rpyc(tmp_path, use_unren=False)
    assert exc_info.value.code == "DECOMPILE_FAILED"
    assert exc_info.value.data["method"] == "failed"
    assert exc_info.value.data["failed"] == 1


def test_unren_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project_root = tmp_path / "project"
    game = project_root / "game"
    game.mkdir(parents=True)
    _make_fake_rpyc(game / "script.rpyc")
    script = project_root / "UnRen-current.bat"
    script.write_text("@echo off\n", encoding="utf-8")

    def fail_unrpyc(path: Path, *, overwrite: bool) -> tuple[str, str]:
        raise RuntimeError("unrpyc 不兼容")

    def fake_run(root: Path, unren_script: Path) -> subprocess.CompletedProcess[str]:
        assert root == project_root
        assert unren_script == script
        (game / "script.rpy").write_text("# decompiled by unren\n", encoding="utf-8")
        return subprocess.CompletedProcess(["cmd"], 0, "ok", "")

    monkeypatch.setattr(decompile_module, "_unrpyc_one", fail_unrpyc)
    monkeypatch.setattr(decompile_module, "_run_unren_script", fake_run)

    result = decompile_rpyc(project_root)
    assert result["method"] == "unren"
    assert result["decompiled_count"] == 1
    assert result["failed"] == 0
    assert (game / "script.rpy").read_text(encoding="utf-8").startswith("# decompiled by unren")

    # use_unren=False 时不执行兜底
    (game / "script.rpy").unlink()
    with pytest.raises(ToolError) as exc_info:
        decompile_rpyc(project_root, use_unren=False)
    assert exc_info.value.code == "DECOMPILE_FAILED"


def test_unren_fallback_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project_root = tmp_path / "project"
    game = project_root / "game"
    game.mkdir(parents=True)
    _make_fake_rpyc(game / "script.rpyc")

    def fail_unrpyc(path: Path, *, overwrite: bool) -> tuple[str, str]:
        raise RuntimeError("unrpyc 不兼容")

    monkeypatch.setattr(decompile_module, "_unrpyc_one", fail_unrpyc)

    with pytest.raises(ToolError) as exc_info:
        decompile_rpyc(project_root, use_unren=True)
    assert exc_info.value.code == "DECOMPILE_FAILED"
    assert "没有 UnRen" in exc_info.value.data["unren_error"]
