"""官方抽取（SDK 检测、自建 TL 骨架、无 SDK 错误）测试，不联网。"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from renpy_translate.core.errors import ToolError
from renpy_translate.renpy import engine_extract
from renpy_translate.renpy.engine_extract import (
    build_tl_skeleton,
    detect_renpy_sdk,
    run_engine_extract,
)

BENCHMARK_CODE = (
    "m 2tsblp \"I always want to know more about you, and there's no reason "
    'not knowing where my [bf] lives!"'
)
BENCHMARK_DIGEST = "77fbef55"


def _isolate_sdk_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    """清空所有 SDK 检测来源，避免受真实机器环境污染。"""
    monkeypatch.delenv("RENPY_TRANSLATE_RENPY_SDK", raising=False)
    monkeypatch.setattr(engine_extract, "_common_sdk_dirs", lambda: [])
    from renpy_translate.core import config as config_module

    config_module.reset_config(None)
    config_module.get_config().set("renpy.sdk_path", "")


def _make_sdk(root: Path, launcher: str = "renpy.exe") -> Path:
    """构造含入口文件的假 SDK 目录。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / launcher).write_text("fake launcher", encoding="utf-8")
    return root


def _make_project(tmp_path: Path) -> Path:
    """构造最小游戏根（含 game/ 子目录）。"""
    project = tmp_path / "proj"
    (project / "game").mkdir(parents=True, exist_ok=True)
    return project


# ---------------------------------------------------------------------------
# detect_renpy_sdk
# ---------------------------------------------------------------------------


def test_detect_renpy_sdk_hits_explicit_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_sdk_detection(monkeypatch)
    sdk = _make_sdk(tmp_path / "RenPy-8.5-sdk")
    assert detect_renpy_sdk(str(sdk)) == sdk.resolve()
    # 传入入口文件本身也解析为其所在 SDK 目录
    assert detect_renpy_sdk(str(sdk / "renpy.exe")) == sdk.resolve()


def test_detect_renpy_sdk_hits_env_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_sdk_detection(monkeypatch)
    sdk = _make_sdk(tmp_path / "RenPy-env", "renpy.py")
    monkeypatch.setenv("RENPY_TRANSLATE_RENPY_SDK", str(sdk))
    assert detect_renpy_sdk() == sdk.resolve()

    monkeypatch.delenv("RENPY_TRANSLATE_RENPY_SDK", raising=False)
    from renpy_translate.core.config import get_config

    get_config().set("renpy.sdk_path", str(sdk))
    assert detect_renpy_sdk() == sdk.resolve()


def test_detect_renpy_sdk_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_sdk_detection(monkeypatch)
    assert detect_renpy_sdk(str(tmp_path / "does-not-exist")) is None
    assert detect_renpy_sdk() is None


# ---------------------------------------------------------------------------
# build_tl_skeleton
# ---------------------------------------------------------------------------


def test_build_tl_skeleton_benchmark_identifier(tmp_path: Path) -> None:
    expected_digest = hashlib.md5((BENCHMARK_CODE + "\r\n").encode("utf-8")).hexdigest()[:8]
    assert expected_digest == BENCHMARK_DIGEST

    project = _make_project(tmp_path)
    source = project / "game" / "script.rpy"
    source.write_text(
        'define m = Character("M")\n'
        "\n"
        "label maica_wants_location2:\n"
        f"    {BENCHMARK_CODE}\n"
        "    return\n",
        encoding="utf-8",
    )

    result = build_tl_skeleton(project, "schinese")
    assert result["lang"] == "schinese"
    assert result["method"] == "skeleton"
    assert result["generated_files"] == 1
    assert result["blocks"] == 1
    assert result["skipped"] == 0
    assert result["warnings"] == []
    assert result["duration_ms"] >= 0
    tl_dir = project / "game" / "tl" / "schinese"
    assert Path(result["tl_dir"]) == tl_dir

    output = (tl_dir / "script.rpy").read_text(encoding="utf-8")
    assert "translate schinese maica_wants_location2_77fbef55:\n" in output
    assert "    # game/script.rpy:4\n" in output
    assert f"    # {BENCHMARK_CODE}\n" in output
    assert f"    {BENCHMARK_CODE}\n" in output


def test_build_tl_skeleton_collision_and_skip_rules(tmp_path: Path) -> None:
    project = _make_project(tmp_path)
    game = project / "game"
    (game / "script.rpy").write_text(
        "label start:\n"
        '    e "Same"  # 第一条\n'
        '    e "Same"  # 第二条，注释不应影响摘要\n'
        '    e "hello" id custom_id\n'
        '    e "multi\n'
        '    line"\n'
        '    "narrator only"\n'
        '    m "ok"\n'
        "    scene bg room\n"
        "    return\n",
        encoding="utf-8",
    )

    result = build_tl_skeleton(project, "schinese")
    same_digest = hashlib.md5(b'e "Same"\r\n').hexdigest()[:8]
    ok_digest = hashlib.md5(b'm "ok"\r\n').hexdigest()[:8]
    narrator_digest = hashlib.md5(b'"narrator only"\r\n').hexdigest()[:8]
    assert result["blocks"] == 4
    assert result["generated_files"] == 1
    assert len(result["warnings"]) == 3

    output = (game / "tl" / "schinese" / "script.rpy").read_text(encoding="utf-8")
    assert f"translate schinese start_{same_digest}:\n" in output
    assert f"translate schinese start_{same_digest}_1:\n" in output
    assert f"translate schinese start_{ok_digest}:\n" in output
    assert f"translate schinese start_{narrator_digest}:\n" in output
    assert '    "narrator only"\n' in output
    assert "custom_id" not in output
    assert "multi" not in output
    assert any("id" in warning for warning in result["warnings"])
    assert any("多行" in warning or "未闭合" in warning for warning in result["warnings"])


def test_build_tl_skeleton_skips_dirs_and_respects_overwrite(tmp_path: Path) -> None:
    project = _make_project(tmp_path)
    game = project / "game"
    (game / "main.rpy").write_text(
        'label start:\n    e "main line"\n    return\n',
        encoding="utf-8",
    )
    (game / "sub").mkdir()
    (game / "sub" / "extra.rpy").write_text(
        'label extra:\n    e "extra line"\n    return\n',
        encoding="utf-8",
    )
    # 以下目录/文件都不应被扫描
    for rel, content in {
        "tl/schinese/old.rpy": "# 已有译文，不得覆盖\n",
        ".hidden/hidden.rpy": 'label h:\n    e "hidden"\n',
        "backups/backup.rpy": 'label b:\n    e "backup"\n',
        ".renpy-translate/cache.rpy": 'label c:\n    e "cache"\n',
        "empty.rpy": "label nothing:\n    return\n",
    }.items():
        path = game / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    first = build_tl_skeleton(project, "schinese")
    assert first["generated_files"] == 2
    assert first["blocks"] == 2
    assert first["skipped"] == 0
    tl_dir = game / "tl" / "schinese"
    main_out = tl_dir / "main.rpy"
    extra_out = tl_dir / "sub" / "extra.rpy"
    assert main_out.is_file()
    assert extra_out.is_file()
    assert "# game/main.rpy:" in main_out.read_text(encoding="utf-8")
    assert "# game/sub/extra.rpy:2" in extra_out.read_text(encoding="utf-8")
    assert (tl_dir / "old.rpy").read_text(encoding="utf-8") == "# 已有译文，不得覆盖\n"
    for skipped_rel in ("hidden.rpy", "backup.rpy", "cache.rpy", "empty.rpy"):
        assert not (tl_dir / skipped_rel).exists()

    # 再次运行：默认 overwrite=False，已存在的目标文件被跳过
    (game / "main.rpy").write_text(
        'label start:\n    e "main line"\n    e "added line"\n    return\n',
        encoding="utf-8",
    )
    before = main_out.read_text(encoding="utf-8")
    second = build_tl_skeleton(project, "schinese", overwrite=False)
    assert second["generated_files"] == 0
    assert second["skipped"] == 2
    assert main_out.read_text(encoding="utf-8") == before

    # overwrite=True 重新生成
    third = build_tl_skeleton(project, "schinese", overwrite=True)
    assert third["generated_files"] == 2
    assert third["skipped"] == 0
    assert third["blocks"] == 3
    assert "added line" in main_out.read_text(encoding="utf-8")


def test_build_tl_skeleton_matches_official_identifiers(tmp_path: Path) -> None:
    """规范化代码与标识符必须与 Ren'Py 官方抽取一致（黄金值取自官方 ``translate`` 输出）。"""
    project = _make_project(tmp_path)
    game = project / "game"
    (game / "script.rpy").write_text(
        "label start:\n"
        '    e "Hello there."\n'
        '    "I was alone."\n'
        "    'Single quoted.'\n"
        '    """Triple quoted."""\n'
        '    e happy "Attributes here."\n'
        '    "With [player_name] and {b}tag{/b}."\n'
        "    e 'It\\'s fine.'\n"
        '    "Two  spaces."\n'
        '    e "tail" nointeract\n'
        '    e "tail with" with fade\n'
        '    e -happy "Minus attribute."\n'
        '    e @happy "Temporary attribute."\n'
        "    return\n",
        encoding="utf-8",
    )

    result = build_tl_skeleton(project, "schinese")
    output = (game / "tl" / "schinese" / "script.rpy").read_text(encoding="utf-8")

    expected = {
        'e "Hello there."': "start_496d9b91",
        '"I was alone."': "start_2dd802b4",
        '"Single quoted."': "start_2cbea5a2",
        '"Triple quoted."': "start_b8a19fa0",
        'e happy "Attributes here."': "start_726b9b36",
        '"With [player_name] and {b}tag{/b}."': "start_5d5f7b6b",
        'e "It\'s fine."': "start_29fc1fcb",
        '"Two spaces."': "start_219f20db",
        'e "tail" nointeract': "start_fe29c9e1",
        'e "tail with" with fade': "start_3bcd7a10",
        'e -happy "Minus attribute."': "start_dd05fa6a",
        'e @ happy "Temporary attribute."': "start_7c696ccd",
    }

    assert result["blocks"] == len(expected)
    assert result["warnings"] == []
    for code, identifier in expected.items():
        assert f"translate schinese {identifier}:\n" in output, code
        assert f"    {code}\n" in output, code


def test_build_tl_skeleton_skips_menu_choices_and_screen_text(tmp_path: Path) -> None:
    """菜单选项与屏幕文本不是 Say 语句：选项走 strings，屏幕文本不进骨架。"""
    project = _make_project(tmp_path)
    game = project / "game"
    (game / "script.rpy").write_text(
        "label start:\n"
        "    menu:\n"
        '        "Choice A":\n'
        '            "Narrator after choice."\n'
        '        "Choice B" if True:\n'
        "            pass\n"
        '    "After menu."\n'
        "    return\n"
        "\n"
        "screen my_screen:\n"
        '    text "Screen text"\n'
        '    textbutton "Button" action NullAction()\n',
        encoding="utf-8",
    )

    result = build_tl_skeleton(project, "schinese")
    output = (game / "tl" / "schinese" / "script.rpy").read_text(encoding="utf-8")

    assert result["blocks"] == 2
    assert result["warnings"] == []
    assert "translate schinese start_eeca717b:\n" in output
    assert "translate schinese start_f1bc30f0:\n" in output
    assert '    "Narrator after choice."\n' in output
    assert '    "After menu."\n' in output
    for absent in ("Choice A", "Choice B", "Screen text", "Button"):
        assert absent not in output


# ---------------------------------------------------------------------------
# run_engine_extract
# ---------------------------------------------------------------------------


def test_run_engine_extract_without_sdk_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path)
    monkeypatch.setattr(engine_extract, "detect_renpy_sdk", lambda sdk_path=None: None)
    with pytest.raises(ToolError) as exc_info:
        run_engine_extract(project, "schinese")
    assert exc_info.value.code == "RENPY_SDK_NOT_FOUND"


def test_run_engine_extract_success_and_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path)
    sdk = _make_sdk(tmp_path / "RenPy-sdk")
    monkeypatch.setattr(engine_extract, "detect_renpy_sdk", lambda sdk_path=None: sdk)
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs))
        tl_dir = project / "game" / "tl" / "schinese"
        tl_dir.mkdir(parents=True, exist_ok=True)
        (tl_dir / "script.rpy").write_text("# generated\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "done", "")

    monkeypatch.setattr(engine_extract.subprocess, "run", fake_run)

    result = run_engine_extract(project, "schinese", timeout=30)
    assert result["lang"] == "schinese"
    assert result["method"] == "renpy"
    assert result["generated_files"] == 1
    assert Path(result["tl_dir"]) == project / "game" / "tl" / "schinese"
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command[0] == str(sdk / "renpy.exe")
    assert command[1:] == [str(project), "translate", "schinese"]
    assert kwargs["cwd"] == str(sdk)
    assert kwargs["timeout"] == 30


def test_run_engine_extract_failure_reports_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path)
    sdk = _make_sdk(tmp_path / "RenPy-sdk")
    monkeypatch.setattr(engine_extract, "detect_renpy_sdk", lambda sdk_path=None: sdk)

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 3, "x" * 5000, "err detail")

    monkeypatch.setattr(engine_extract.subprocess, "run", fake_run)
    with pytest.raises(ToolError) as exc_info:
        run_engine_extract(project, "schinese")
    error = exc_info.value
    assert error.code == "ENGINE_EXTRACT_FAILED"
    assert error.data["returncode"] == 3
    assert error.data["stderr"] == "err detail"
    assert "已截断" in error.data["stdout"]


def test_run_engine_extract_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _make_project(tmp_path)
    sdk = _make_sdk(tmp_path / "RenPy-sdk")
    monkeypatch.setattr(engine_extract, "detect_renpy_sdk", lambda sdk_path=None: sdk)

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 1), "partial", "timeout err")

    monkeypatch.setattr(engine_extract.subprocess, "run", fake_run)
    with pytest.raises(ToolError) as exc_info:
        run_engine_extract(project, "schinese", timeout=5)
    error = exc_info.value
    assert error.code == "ENGINE_EXTRACT_FAILED"
    assert error.data["returncode"] is None
    assert "partial" in error.data["stdout"]
    assert "timeout err" in error.data["stderr"]
