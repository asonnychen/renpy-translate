"""项目绑定与数据库连接管理。

- ``game_dir`` 是游戏根目录（含 ``game/`` 子目录）
- 项目库固定在 ``<game_dir>/.renpy-translate/translate.db``
- 连接按路径缓存，同一进程内复用
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core import paths
from ..core.database import Database, now_ms, open_project_db
from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("store.project")

_db_cache: dict[str, Database] = {}
_lock = threading.RLock()


@dataclass(frozen=True)
class Project:
    """项目记录（单行表 ``project``）。"""

    game_dir: Path
    tl_dir: Path
    lang: str
    src_lang: str
    mode: str
    created_at: int
    updated_at: int


def normalize_root(game_dir: Path | str) -> Path:
    """校验并规范化游戏根目录。"""
    root = Path(game_dir).expanduser()
    try:
        root = root.resolve()
    except OSError as exc:
        raise ToolError("INVALID_ARGUMENT", f"路径无法解析: {game_dir}（{exc}）") from exc
    if not root.is_dir():
        raise ToolError("GAME_DIR_NOT_FOUND", f"游戏根目录不存在: {root}")
    if not (root / "game").is_dir():
        raise ToolError("GAME_SUBDIR_MISSING", f"目录下没有 game/ 子目录: {root}")
    return root


def tl_dir_for(game_dir: Path | str, lang: str) -> Path:
    """返回 ``<game_dir>/game/tl/<lang>``。"""
    return normalize_root(game_dir) / "game" / "tl" / lang


def open_db(game_dir: Path | str) -> Database:
    """打开项目库（按路径缓存连接）。"""
    root = normalize_root(game_dir)
    key = str(paths.project_db_path(root))
    with _lock:
        db = _db_cache.get(key)
        if db is None:
            paths.ensure_dir(paths.project_dir(root))
            db = open_project_db(root)
            _db_cache[key] = db
            logger.info(
                "打开项目库",
                extra={"event": "store.db.open", "detail": {"path": key}},
            )
        return db


def close_db(game_dir: Path | str | None = None) -> None:
    """关闭项目库连接；不传则关闭全部。"""
    with _lock:
        if game_dir is None:
            for db in _db_cache.values():
                db.close()
            _db_cache.clear()
            return
        key = str(paths.project_db_path(normalize_root(game_dir)))
        db = _db_cache.pop(key, None)
        if db is not None:
            db.close()


def bind_project(
    game_dir: Path | str,
    lang: str = "schinese",
    *,
    src_lang: str = "auto",
    mode: str = "",
) -> dict[str, Any]:
    """绑定（或更新）项目并建库。

    返回：``{game_dir, tl_dir, lang, src_lang, mode, db_path, created}``。
    """
    root = normalize_root(game_dir)
    tl_dir = root / "game" / "tl" / lang
    db = open_db(root)
    now = now_ms()
    row = db.query_one("SELECT * FROM project WHERE id = 1")
    created = row is None
    if created:
        db.execute(
            "INSERT INTO project (id, game_dir, tl_dir, lang, src_lang, mode,"
            " created_at, updated_at) VALUES (1, ?, ?, ?, ?, ?, ?, ?)",
            (str(root), str(tl_dir), lang, src_lang, mode, now, now),
        )
    else:
        db.execute(
            "UPDATE project SET game_dir = ?, tl_dir = ?, lang = ?, src_lang = ?, mode = ?,"
            " updated_at = ? WHERE id = 1",
            (str(root), str(tl_dir), lang, src_lang, mode or row["mode"], now),
        )
    logger.info(
        "绑定项目",
        extra={
            "event": "store.project.bind",
            "detail": {"game_dir": str(root), "lang": lang, "created": created},
        },
    )
    return {
        "game_dir": str(root),
        "tl_dir": str(tl_dir),
        "lang": lang,
        "src_lang": src_lang,
        "mode": mode or (row["mode"] if row else ""),
        "db_path": str(paths.project_db_path(root)),
        "created": created,
    }


def get_project(game_dir: Path | str) -> Project:
    """读取项目记录；未绑定抛 ``PROJECT_NOT_SET``。"""
    root = normalize_root(game_dir)
    row = open_db(root).query_one("SELECT * FROM project WHERE id = 1")
    if row is None:
        raise ToolError("PROJECT_NOT_SET", f"项目未绑定: {root}")
    return Project(
        game_dir=Path(row["game_dir"]),
        tl_dir=Path(row["tl_dir"]),
        lang=str(row["lang"]),
        src_lang=str(row["src_lang"]),
        mode=str(row["mode"] or ""),
        created_at=int(row["created_at"]),
        updated_at=int(row["updated_at"]),
    )


def ensure_project(game_dir: Path | str, lang: str = "schinese") -> Project:
    """读取项目；未绑定时按 ``lang`` 自动绑定。"""
    try:
        return get_project(game_dir)
    except ToolError as exc:
        if exc.code != "PROJECT_NOT_SET":
            raise
    bind_project(game_dir, lang)
    return get_project(game_dir)


def project_info(game_dir: Path | str) -> dict[str, Any]:
    """项目信息 + 条目统计。"""
    from .items import items_stats

    project = get_project(game_dir)
    db = open_db(game_dir)
    return {
        "game_dir": str(project.game_dir),
        "tl_dir": str(project.tl_dir),
        "tl_dir_exists": project.tl_dir.is_dir(),
        "lang": project.lang,
        "src_lang": project.src_lang,
        "mode": project.mode,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
        "items": items_stats(db),
    }
