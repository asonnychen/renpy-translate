"""测试公共夹具。

- 每个测试会话使用独立的 ``RENPY_TRANSLATE_HOME``，不污染真实应用数据目录
- ``sample_project`` 生成一个最小 Ren'Py 工程（含 TL、rpyc、rpa 之外的常见结构）
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

SCRIPT_LINES = [
    'define e = Character("Eileen", color="#c8ffc8")',
    'define m = Character("Mysterious Girl", color="#ffc8c8")',
    "",
    "label start:",
    "    scene bg room",
    '    e "Hello, [player_name]!"',
    '    m "I always want to know more about you."',
    '    "Eileen" "Who are you?"',
    '    e "I\'m fine. 100% sure."',
    "    return",
    "",
    "label maica_wants_location2:",
    "    m 2tsblp \"I always want to know more about you, and there's no reason "
    'not knowing where my [bf] lives!"',
    "    return",
    "",
]

SCRIPT_RPY = "\n".join(SCRIPT_LINES)

SCREENS_RPY = """\
screen main_menu():
    textbutton "Start Game" action Start()
    textbutton "Quit" action Quit()
    text "Version 1.2.3"
"""

OPTIONS_RPY = """\
define config.name = "Sample Game"
define config.version = "1.0"
"""

TL_SCRIPT_RPY = """\
translate schinese start_1a2b3c4d:

    # game/script.rpy:5
    # e "Hello, [player_name]!"
    e "你好，[player_name]！"

    # game/script.rpy:6
    # m "I always want to know more about you."
    m ""

translate schinese strings:

    # game/screens.rpy:2
    old "Start Game"
    new "开始游戏"

    old "Quit"
    new ""
"""


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """每个测试使用独立应用数据目录，并重置单例。"""
    home = tmp_path / "appdata"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("RENPY_TRANSLATE_HOME", str(home))
    monkeypatch.setenv("RENPY_TRANSLATE_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("RENPY_TRANSLATE_LOG_FILE", "0")

    from renpy_translate.core import config as config_module
    from renpy_translate.core import jobs as jobs_module
    from renpy_translate.core import logging as logging_module

    config_module.reset_config(None)
    logging_module.reset_app_db()
    jobs_module.reset_job_manager()
    yield home
    logging_module.reset_app_db()
    config_module.reset_config(None)


@pytest.fixture
def sample_project(tmp_path: Path) -> Path:
    """最小 Ren'Py 工程：``game/`` 下有源码、界面与已有 TL。"""
    root = tmp_path / "game_root"
    game = root / "game"
    tl = game / "tl" / "schinese"
    tl.mkdir(parents=True, exist_ok=True)
    (game / "script.rpy").write_text(SCRIPT_RPY, encoding="utf-8")
    (game / "screens.rpy").write_text(SCREENS_RPY, encoding="utf-8")
    (game / "options.rpy").write_text(OPTIONS_RPY, encoding="utf-8")
    (tl / "script.rpy").write_text(TL_SCRIPT_RPY, encoding="utf-8")
    return root


@pytest.fixture
def game_dir(sample_project: Path) -> Path:
    """``sample_project`` 的 ``game/`` 目录。"""
    return sample_project / "game"


def pytest_configure(config: pytest.Config) -> None:
    """确保仓库 src 在导入路径上（未安装时也能跑）。"""
    src = Path(__file__).resolve().parents[1] / "src"
    if src.is_dir() and str(src) not in os.sys.path:
        os.sys.path.insert(0, str(src))
