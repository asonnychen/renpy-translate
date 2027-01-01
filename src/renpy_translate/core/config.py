"""运行配置。

配置文件：``%APPDATA%/renpy-translate/config.json``（可用 ``RENPY_TRANSLATE_HOME`` 改目录）。
环境变量可覆盖少量项：``RENPY_TRANSLATE_LOG_LEVEL``、``RENPY_TRANSLATE_LOG_FILE``、
``RENPY_TRANSLATE_RENPY_SDK``。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from . import paths

RETENTION_MIN_DAYS = 1
RETENTION_MAX_DAYS = 365
RETENTION_DEFAULT_DAYS = 30

DEFAULT_CONFIG: dict[str, Any] = {
    "logging": {
        "level": "INFO",
        "file_enabled": True,
        "retention_days": {
            "tool_logs": RETENTION_DEFAULT_DAYS,
            "llm_logs": RETENTION_DEFAULT_DAYS,
            "job_logs": RETENTION_DEFAULT_DAYS,
            "system_logs": RETENTION_DEFAULT_DAYS,
        },
    },
    "translation": {
        "default_language": "schinese",
        "source_language": "auto",
        "batch_items": 40,
        "batch_chars": 6000,
        "concurrency": 4,
        "review_sample": 0.1,
    },
    "renpy": {
        "sdk_path": "",
        "unren_fallback": True,
        "engine_extract_timeout": 900,
    },
    "safety": {
        "snapshot_before_write": True,
        "keep_snapshots": 10,
    },
    "fonts": {
        "default_font": "SourceHanSansLite.ttf",
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归合并配置，``override`` 优先。"""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def clamp_retention(value: Any) -> int:
    """把保留天数夹到 1–365，非法值回落到默认 30。"""
    try:
        days = int(value)
    except (TypeError, ValueError):
        return RETENTION_DEFAULT_DAYS
    return max(RETENTION_MIN_DAYS, min(RETENTION_MAX_DAYS, days))


class Config:
    """配置对象，支持 ``a.b.c`` 形式的点号路径读写。"""

    def __init__(self, data: dict[str, Any] | None = None, path: Path | None = None) -> None:
        self.path = path or paths.config_path()
        self._data = _deep_merge(DEFAULT_CONFIG, data or {})
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 读写

    @classmethod
    def load(cls, path: Path | None = None) -> Config:
        """从磁盘加载配置；文件缺失或损坏时使用默认值。"""
        target = path or paths.config_path()
        data: dict[str, Any] = {}
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        config = cls(data, path=target)
        config._apply_env()
        return config

    def _apply_env(self) -> None:
        """环境变量覆盖。"""
        level = os.environ.get("RENPY_TRANSLATE_LOG_LEVEL", "").strip().upper()
        if level:
            self._data["logging"]["level"] = level
        log_file = os.environ.get("RENPY_TRANSLATE_LOG_FILE", "").strip()
        if log_file:
            self._data["logging"]["file_enabled"] = log_file not in {"0", "false", "off", "no"}
        sdk = os.environ.get("RENPY_TRANSLATE_RENPY_SDK", "").strip()
        if sdk:
            self._data["renpy"]["sdk_path"] = sdk

    def get(self, dotted: str, default: Any = None) -> Any:
        """按点号路径读取配置项。"""
        node: Any = self._data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, dotted: str, value: Any) -> None:
        """按点号路径写入配置项（中间层自动创建）。"""
        with self._lock:
            parts = dotted.split(".")
            node = self._data
            for part in parts[:-1]:
                if not isinstance(node.get(part), dict):
                    node[part] = {}
                node = node[part]
            node[parts[-1]] = value

    def as_dict(self) -> dict[str, Any]:
        """返回配置副本。"""
        return json.loads(json.dumps(self._data, ensure_ascii=False))

    def save(self) -> Path:
        """写回配置文件并返回路径。"""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            tmp.replace(self.path)
        return self.path

    # ------------------------------------------------------------------ 便捷项

    def retention_days(self) -> dict[str, int]:
        """四张日志表的保留天数（已夹到合法范围）。"""
        raw = self.get("logging.retention_days", {}) or {}
        return {
            table: clamp_retention(raw.get(table))
            for table in ("tool_logs", "llm_logs", "job_logs", "system_logs")
        }

    def set_retention_days(self, table: str, days: Any) -> int:
        """设置单张日志表的保留天数，返回落库值。"""
        value = clamp_retention(days)
        self.set(f"logging.retention_days.{table}", value)
        return value


_config: Config | None = None
_config_lock = threading.RLock()


def get_config() -> Config:
    """进程内单例配置（首次调用时加载）。"""
    global _config
    with _config_lock:
        if _config is None:
            _config = Config.load()
        return _config


def reset_config(config: Config | None = None) -> None:
    """替换单例配置（测试用）。"""
    global _config
    with _config_lock:
        _config = config
