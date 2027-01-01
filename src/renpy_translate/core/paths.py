"""路径约定。

- 应用数据（配置、日志、全局库）放 ``%APPDATA%/renpy-translate``（可用环境变量覆盖）
- 项目缓存放 ``<游戏根>/.renpy-translate/``，与游戏资源隔离
- 所有接受相对路径的工具都必须用 :func:`resolve_within` 限制在项目根内
"""

from __future__ import annotations

import os
from pathlib import Path

from .errors import ToolError

PROJECT_DIR_NAME = ".renpy-translate"
APP_DIR_NAME = "renpy-translate"


def app_data_dir() -> Path:
    """应用数据目录。``RENPY_TRANSLATE_HOME`` 可覆盖。"""
    override = os.environ.get("RENPY_TRANSLATE_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_DIR_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_DIR_NAME


def config_path() -> Path:
    """配置文件路径。"""
    return app_data_dir() / "config.json"


def logs_dir() -> Path:
    """日志文件目录。"""
    return app_data_dir() / "logs"


def app_db_path() -> Path:
    """全局库（工具调用、模型调用、任务、系统日志）。"""
    return app_data_dir() / "app.db"


def project_dir(game_root: Path | str) -> Path:
    """项目缓存目录 ``<游戏根>/.renpy-translate``。"""
    return Path(game_root) / PROJECT_DIR_NAME


def project_db_path(game_root: Path | str) -> Path:
    """项目缓存库路径。"""
    return project_dir(game_root) / "translate.db"


def snapshots_dir(game_root: Path | str) -> Path:
    """快照目录。"""
    return project_dir(game_root) / "snapshots"


def exports_dir(game_root: Path | str) -> Path:
    """导出文件目录。"""
    return project_dir(game_root) / "exports"


def backups_dir(game_root: Path | str) -> Path:
    """写操作前的备份目录。"""
    return project_dir(game_root) / "backups"


def is_within(path: Path | str, root: Path | str) -> bool:
    """判断 ``path`` 是否位于 ``root`` 之内（含 root 本身）。"""
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
    except (ValueError, OSError):
        return False
    return True


def resolve_within(root: Path | str, raw: str | Path) -> Path:
    """把 ``raw`` 解析为绝对路径，并拒绝越出 ``root`` 的路径。

    绝对路径也必须落在 root 内；``..`` 穿越一律拒绝。
    """
    base = Path(root).resolve()
    candidate = Path(str(raw))
    target = candidate if candidate.is_absolute() else (base / candidate)
    try:
        resolved = target.resolve()
    except OSError as exc:  # 非法路径字符等
        raise ToolError("INVALID_ARGUMENT", f"路径无法解析: {raw}（{exc}）") from exc
    if not is_within(resolved, base):
        raise ToolError(
            "PATH_OUTSIDE_PROJECT",
            f"路径超出项目根目录: {raw}",
            {"root": str(base), "path": str(resolved)},
        )
    return resolved


def rel_posix(path: Path | str, root: Path | str) -> str:
    """返回相对 ``root`` 的 POSIX 路径；不在 root 内时返回绝对 POSIX 路径。"""
    target = Path(path)
    base = Path(root)
    try:
        return target.resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        return target.as_posix()


def ensure_dir(path: Path) -> Path:
    """创建目录（含父级）并返回。"""
    path.mkdir(parents=True, exist_ok=True)
    return path
