"""结构化日志。

- 只写 stderr 与日志文件，**绝不写 stdout**（stdio 传输下 stdout 是协议通道）
- 每条日志携带 trace_id、事件名、耗时与结构化 detail
- 写入前统一脱敏（密钥、URL 敏感参数、用户目录前缀）与截断
- 四张日志表落全局库：``tool_logs``（工具调用）、``llm_logs``（模型调用）、
  ``job_logs``（任务阶段）、``system_logs``（进程与异常）
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from . import context, paths
from .config import get_config
from .database import LOG_TABLES, Database, dumps, now_ms, open_app_db

MAX_MESSAGE_CHARS = 500
MAX_DETAIL_CHARS = 4000
MAX_TRACEBACK_CHARS = 16000
MAX_ITEMS = 200

LOG_FILE_NAME = "renpy-translate.log"
LOG_FILE_MAX_BYTES = 5 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 3

_BASE_COLUMNS = (
    "ts",
    "trace_id",
    "job_id",
    "project",
    "level",
    "event",
    "message",
    "detail",
    "duration_ms",
)
_EXTRA_COLUMNS: dict[str, tuple[str, ...]] = {
    "tool_logs": (),
    "llm_logs": (
        "model",
        "endpoint",
        "purpose",
        "prompt_tokens",
        "completion_tokens",
        "attempt",
        "status_code",
        "finish_reason",
    ),
    "job_logs": ("progress_done", "progress_total"),
    "system_logs": ("logger", "thread", "exc_text"),
}

_SECRET_RE = re.compile(
    r"(?i)\b(sk-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|hf_[A-Za-z0-9]{8,}"
    r"|xox[baprs]-[A-Za-z0-9\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{8,})"
)
_SECRET_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|authorization|credential|cookie)"
)
_URL_SENSITIVE_RE = re.compile(
    r"(?i)([?&](?:key|token|sig|secret|api_key|access_token|signature)=)[^&\s\"']+"
)
_HOME_RE = re.compile(r"(?i)([A-Z]:\\Users\\[^\\\s\"']+|/home/[^/\s\"']+|/Users/[^/\s\"']+)")


def _mask(secret: str) -> str:
    """保留前 4 后 4，中间替换为 ``***``。"""
    token = secret.strip()
    if len(token) <= 8:
        return "***"
    return f"{token[:4]}***{token[-4:]}"


def truncate(text: str, limit: int) -> str:
    """超长文本截断并标注被截掉的字符数。"""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}…（已截断 {len(text) - limit} 字符）"


def redact_text(text: str, limit: int = MAX_DETAIL_CHARS) -> str:
    """对单段文本脱敏并截断。"""
    masked = _SECRET_RE.sub(lambda m: _mask(m.group(1)), text)
    masked = _URL_SENSITIVE_RE.sub(lambda m: f"{m.group(1)}***", masked)
    masked = _HOME_RE.sub("~", masked)
    return truncate(masked, limit)


def redact_value(value: Any, *, depth: int = 0, limit: int = MAX_DETAIL_CHARS) -> Any:
    """递归脱敏结构化数据（字典按敏感键名屏蔽，字符串脱敏并截断）。"""
    if depth > 6:
        return "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value, limit)
    if isinstance(value, Path):
        return redact_text(str(value), limit)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                out["…"] = f"其余 {len(value) - MAX_ITEMS} 项已省略"
                break
            name = str(key)
            if _SECRET_KEY_RE.search(name):
                out[name] = _mask(str(item)) if isinstance(item, str) else "***"
            else:
                out[name] = redact_value(item, depth=depth + 1, limit=limit)
        return out
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        out_list = [redact_value(item, depth=depth + 1, limit=limit) for item in items[:MAX_ITEMS]]
        if len(items) > MAX_ITEMS:
            out_list.append(f"…其余 {len(items) - MAX_ITEMS} 项已省略")
        return out_list
    return redact_text(str(value), limit)


class JsonFormatter(logging.Formatter):
    """把日志记录格式化为单行 JSON。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": int(record.created * 1000),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": getattr(record, "trace_id", None) or context.get_trace_id(),
        }
        event = getattr(record, "event", None)
        if event:
            payload["event"] = event
        duration_ms = getattr(record, "duration_ms", None)
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
        detail = getattr(record, "detail", None)
        if detail is not None:
            payload["detail"] = detail
        if record.exc_info:
            payload["exc"] = truncate(self.formatException(record.exc_info), MAX_TRACEBACK_CHARS)
        return json.dumps(redact_value(payload), ensure_ascii=False, default=str)


_setup_lock = threading.RLock()
_configured = False
_db_lock = threading.RLock()
_app_db: Database | None = None


def setup_logging(*, level: str | None = None, file_enabled: bool | None = None) -> None:
    """初始化日志处理器（幂等）。

    - stderr：始终启用
    - 文件：``logs/renpy-translate.log``，5MB × 3 轮转
    """
    global _configured
    with _setup_lock:
        config = get_config()
        resolved_level = (level or config.get("logging.level", "INFO") or "INFO").upper()
        enable_file = (
            config.get("logging.file_enabled", True) if file_enabled is None else file_enabled
        )
        root = logging.getLogger("renpy_translate")
        root.setLevel(getattr(logging, resolved_level, logging.INFO))
        root.propagate = False
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()

        stderr_handler = logging.StreamHandler(stream=sys.stderr)
        stderr_handler.setFormatter(JsonFormatter())
        root.addHandler(stderr_handler)

        if enable_file:
            try:
                log_dir = paths.ensure_dir(paths.logs_dir())
                file_handler = RotatingFileHandler(
                    log_dir / LOG_FILE_NAME,
                    maxBytes=LOG_FILE_MAX_BYTES,
                    backupCount=LOG_FILE_BACKUP_COUNT,
                    encoding="utf-8",
                )
                file_handler.setFormatter(JsonFormatter())
                root.addHandler(file_handler)
            except OSError as exc:  # 文件不可写时退回仅 stderr
                root.warning("日志文件不可用，仅输出到 stderr: %s", exc)

        root.addHandler(DatabaseLogHandler())
        _configured = True


def get_logger(name: str) -> logging.Logger:
    """获取 ``renpy_translate.<name>`` 下的 logger，首次调用时完成初始化。"""
    if not _configured:
        setup_logging()
    return logging.getLogger(f"renpy_translate.{name}")


def app_db() -> Database:
    """全局库连接（懒创建、进程内复用）。"""
    global _app_db
    with _db_lock:
        if _app_db is None:
            _app_db = open_app_db()
        return _app_db


def reset_app_db() -> None:
    """关闭并丢弃全局库连接（测试用）。"""
    global _app_db
    with _db_lock:
        if _app_db is not None:
            _app_db.close()
        _app_db = None


def write_log(
    table: str,
    *,
    event: str | None = None,
    message: str = "",
    level: str = "INFO",
    detail: Any = None,
    duration_ms: float | None = None,
    job_id: str | None = None,
    project: str | None = None,
    trace_id: str | None = None,
    **columns: Any,
) -> None:
    """向指定日志表写入一行；写失败只降级告警，不影响主流程。"""
    if table not in LOG_TABLES:
        raise ValueError(f"未知日志表: {table}")
    allowed = _BASE_COLUMNS + _EXTRA_COLUMNS[table]
    row: dict[str, Any] = {
        "ts": now_ms(),
        "trace_id": trace_id or context.get_trace_id(),
        "job_id": job_id,
        "project": project,
        "level": level,
        "event": event,
        "message": redact_text(str(message), MAX_MESSAGE_CHARS),
        "detail": dumps(redact_value(detail)),
        "duration_ms": duration_ms,
    }
    for key, value in columns.items():
        if key in allowed:
            row[key] = value
    try:
        names = [name for name in allowed if name in row]
        placeholders = ", ".join("?" for _ in names)
        app_db().execute(
            f"INSERT INTO {table} ({', '.join(names)}) VALUES ({placeholders})",
            [row[name] for name in names],
        )
    except Exception as exc:  # noqa: BLE001 - 日志失败不能影响业务
        logging.getLogger("renpy_translate.core.logging").warning(
            "写入日志表失败 table=%s error=%s", table, exc
        )


def log_tool_call(
    tool: str,
    *,
    params: Any = None,
    result: Any = None,
    duration_ms: float | None = None,
    ok: bool = True,
    error: str | None = None,
    project: str | None = None,
    job_id: str | None = None,
    trace_id: str | None = None,
) -> None:
    """记录一次 MCP 工具调用（入参、返回摘要、耗时、异常）。"""
    write_log(
        "tool_logs",
        event=f"tool.{tool}",
        message="ok" if ok else f"failed: {error or ''}",
        level="INFO" if ok else "ERROR",
        detail={"tool": tool, "params": params, "result": result, "error": error},
        duration_ms=duration_ms,
        project=project,
        job_id=job_id,
        trace_id=trace_id,
    )


def log_llm_call(
    *,
    purpose: str,
    model: str,
    endpoint: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    attempt: int = 1,
    status_code: int | None = None,
    duration_ms: float | None = None,
    finish_reason: str | None = None,
    request_preview: str | None = None,
    response_preview: str | None = None,
    error: str | None = None,
    project: str | None = None,
    job_id: str | None = None,
    trace_id: str | None = None,
) -> None:
    """记录一次模型调用（子 agent 翻译由宿主执行时用于登记外部调用）。"""
    write_log(
        "llm_logs",
        event=f"llm.{purpose}",
        message="ok" if not error else f"failed: {error}",
        level="INFO" if not error else "ERROR",
        detail={"request": request_preview, "response": response_preview, "error": error},
        duration_ms=duration_ms,
        project=project,
        job_id=job_id,
        trace_id=trace_id,
        model=model,
        endpoint=redact_text(endpoint or "", 200),
        purpose=purpose,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        attempt=attempt,
        status_code=status_code,
        finish_reason=finish_reason,
    )


def log_job(
    job_id: str,
    *,
    event: str,
    message: str = "",
    level: str = "INFO",
    detail: Any = None,
    progress_done: int | None = None,
    progress_total: int | None = None,
    project: str | None = None,
    trace_id: str | None = None,
) -> None:
    """记录任务阶段与状态变更。"""
    write_log(
        "job_logs",
        event=event,
        message=message,
        level=level,
        detail=detail,
        job_id=job_id,
        project=project,
        trace_id=trace_id,
        progress_done=progress_done,
        progress_total=progress_total,
    )


class DatabaseLogHandler(logging.Handler):
    """把 logger 记录同步写入 ``system_logs``。"""

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == "renpy_translate.core.logging":
            return
        try:
            write_log(
                "system_logs",
                event=getattr(record, "event", None) or record.name,
                message=record.getMessage(),
                level=record.levelname,
                detail=getattr(record, "detail", None),
                duration_ms=getattr(record, "duration_ms", None),
                trace_id=getattr(record, "trace_id", None) or context.get_trace_id(),
                logger=record.name,
                thread=record.threadName,
                exc_text=(
                    truncate(self.format(record), MAX_TRACEBACK_CHARS) if record.exc_info else None
                ),
            )
        except Exception:  # noqa: BLE001 - 兜底：处理器内部异常不得外抛
            self.handleError(record)
