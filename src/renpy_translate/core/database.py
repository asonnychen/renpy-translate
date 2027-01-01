"""SQLite 封装与两套库结构。

- 全局库 ``app.db``：工具调用、模型调用、任务、系统日志四张日志表 + ``jobs`` 表
- 项目库 ``<游戏根>/.renpy-translate/translate.db``：条目、禁翻表、角色卡、术语、
  审校问题、批次、快照、导出记录

约定：时间统一 Unix 毫秒整数；布尔用 0/1；枚举用 TEXT + CHECK；
开启 WAL、``synchronous=NORMAL``、外键。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import paths

SCHEMA_VERSION = 1

LOG_TABLES: tuple[str, ...] = ("tool_logs", "llm_logs", "job_logs", "system_logs")

_LOG_BASE = """
CREATE TABLE IF NOT EXISTS {table} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    trace_id TEXT,
    job_id TEXT,
    project TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    event TEXT,
    message TEXT,
    detail TEXT,
    duration_ms REAL{extra}
);
CREATE INDEX IF NOT EXISTS idx_{table}_ts ON {table}(ts);
CREATE INDEX IF NOT EXISTS idx_{table}_trace ON {table}(trace_id);
"""

_LOG_EXTRAS: dict[str, str] = {
    "tool_logs": "",
    "llm_logs": (
        ",\n    model TEXT,\n    endpoint TEXT,\n    purpose TEXT,"
        "\n    prompt_tokens INTEGER,\n    completion_tokens INTEGER,"
        "\n    attempt INTEGER,\n    status_code INTEGER,\n    finish_reason TEXT"
    ),
    "job_logs": ",\n    progress_done INTEGER,\n    progress_total INTEGER",
    "system_logs": ",\n    logger TEXT,\n    thread TEXT,\n    exc_text TEXT",
}

APP_SCHEMA = (
    "".join(_LOG_BASE.format(table=table, extra=_LOG_EXTRAS[table]) for table in LOG_TABLES)
    + """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    project TEXT,
    trace_id TEXT,
    params TEXT,
    result TEXT,
    error TEXT,
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    started_at INTEGER,
    finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_jobs_started ON jobs(started_at DESC);
"""
)

PROJECT_SCHEMA = """
CREATE TABLE IF NOT EXISTS project (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    game_dir TEXT NOT NULL,
    tl_dir TEXT NOT NULL,
    lang TEXT NOT NULL,
    src_lang TEXT NOT NULL DEFAULT 'auto',
    mode TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('TL','DIRECT_RPY','SOURCE','HOOK')),
    file TEXT NOT NULL,
    line_no INTEGER NOT NULL,
    block_kind TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('DIALOGUE','NAME','STRING')),
    speaker TEXT,
    src TEXT NOT NULL,
    dst TEXT,
    name_src TEXT,
    name_dst TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','translated','reviewing','fixed','failed','skipped')),
    skip_reason TEXT,
    src_hash TEXT NOT NULL,
    context TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (source_kind, file, line_no, role)
);
CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_hash ON items(src_hash);
CREATE INDEX IF NOT EXISTS idx_items_file ON items(source_kind, file);

CREATE TABLE IF NOT EXISTS notranslate_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('regex','literal','prefix','suffix')),
    category TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    source TEXT NOT NULL DEFAULT 'builtin',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (pattern, kind)
);

CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identifier TEXT NOT NULL,
    src_name TEXT NOT NULL,
    dst_name TEXT,
    aliases TEXT,
    kind TEXT NOT NULL DEFAULT 'say',
    card TEXT,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','confirmed','rejected')),
    evidence TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (identifier, src_name)
);
CREATE INDEX IF NOT EXISTS idx_characters_src ON characters(src_name);

CREATE TABLE IF NOT EXISTS glossary_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    src TEXT NOT NULL,
    dst TEXT,
    info TEXT,
    category TEXT,
    case_sensitive INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate','active','rejected','conflict')),
    evidence TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (src)
);
CREATE INDEX IF NOT EXISTS idx_glossary_status ON glossary_rules(status);

CREATE TABLE IF NOT EXISTS review_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info','warn','error')),
    status TEXT NOT NULL CHECK (status IN ('open','fixed','ignored','unfixable')),
    reason TEXT,
    auto_fix INTEGER NOT NULL DEFAULT 0,
    before_dst TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_issues_item ON review_issues(item_id);
CREATE INDEX IF NOT EXISTS idx_issues_status ON review_issues(status, severity);

CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_key TEXT NOT NULL UNIQUE,
    item_ids TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned','claimed','submitted','failed')),
    agent TEXT,
    model TEXT,
    thinking TEXT,
    result TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    note TEXT,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    format TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

# 版本号 -> 升级 SQL；当前只有版本 1
MIGRATIONS: dict[int, str] = {}


def now_ms() -> int:
    """当前 Unix 毫秒时间戳。"""
    return int(time.time() * 1000)


def dumps(value: Any) -> str | None:
    """把结构化数据序列化为 JSON 文本；``None`` 原样返回。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def loads(value: Any) -> Any:
    """把 JSON 文本还原为结构；解析失败时原样返回。"""
    if not isinstance(value, str) or not value:
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


class Database:
    """线程安全的 SQLite 轻量封装（连接复用 + 行字典化）。"""

    def __init__(self, path: Path | str, *, schema: str = "") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            if schema:
                self._conn.executescript(schema)
                self._conn.commit()

    # ------------------------------------------------------------------ 基础操作

    def execute(self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()) -> sqlite3.Cursor:
        """执行单条语句并提交。"""
        with self._lock:
            cursor = self._conn.execute(sql, params)
            self._conn.commit()
            return cursor

    def executemany(self, sql: str, seq_params: Sequence[Sequence[Any]]) -> None:
        """批量执行并提交。"""
        with self._lock:
            self._conn.executemany(sql, seq_params)
            self._conn.commit()

    def executescript(self, script: str) -> None:
        """执行多语句脚本并提交。"""
        with self._lock:
            self._conn.executescript(script)
            self._conn.commit()

    def query(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> list[dict[str, Any]]:
        """查询多行，返回字典列表。"""
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def query_one(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> dict[str, Any] | None:
        """查询单行，返回字典或 ``None``。"""
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()) -> Any:
        """查询单个标量值。"""
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return row[0] if row else None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """显式事务；异常时回滚。"""
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def user_version(self) -> int:
        """读取 ``PRAGMA user_version``。"""
        return int(self.scalar("PRAGMA user_version") or 0)

    def set_user_version(self, version: int) -> None:
        """写入 ``PRAGMA user_version``。"""
        self.execute(f"PRAGMA user_version = {int(version)}")

    def table_names(self) -> list[str]:
        """列出库中所有表名。"""
        rows = self.query("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
        return [str(row["name"]) for row in rows]

    def close(self) -> None:
        """关闭连接。"""
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def open_app_db(path: Path | str | None = None) -> Database:
    """打开（或创建）全局库。"""
    return Database(path or paths.app_db_path(), schema=APP_SCHEMA)


def open_project_db(game_root: Path | str, path: Path | str | None = None) -> Database:
    """打开（或创建）项目缓存库，并按需执行迁移。"""
    db = Database(path or paths.project_db_path(game_root), schema=PROJECT_SCHEMA)
    version = db.user_version()
    if version == 0:
        db.set_user_version(SCHEMA_VERSION)
    elif version < SCHEMA_VERSION:
        for target in range(version + 1, SCHEMA_VERSION + 1):
            sql = MIGRATIONS.get(target)
            if sql:
                db.executescript(sql)
        db.set_user_version(SCHEMA_VERSION)
    return db
