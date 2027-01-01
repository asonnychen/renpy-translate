"""禁翻表规则存取。

内置规则覆盖：数字、URL / 邮箱 / IP、文件路径与资源名、Ren'Py 插值与文本标签、
``%`` 格式符、占位符、纯符号与表情、颜色值、版本号、分辨率、代码标识符、
数值+单位、已是目标语言的文本。``kind`` 语义：

- ``regex``：整串匹配（``re.fullmatch``，忽略大小写）
- ``literal``：整串相等
- ``prefix`` / ``suffix``：前 / 后缀匹配
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..core.database import Database, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("store.notranslate")

RULE_KINDS: tuple[str, ...] = ("regex", "literal", "prefix", "suffix")

#: 内置规则：``{"pattern","kind","category","note"}``
BUILTIN_RULES: tuple[dict[str, str], ...] = (
    # 数字与数值
    {
        "pattern": r"[+-]?\d+([.,]\d+)*\s*%?",
        "kind": "regex",
        "category": "number",
        "note": "纯数字、百分比",
    },
    {
        "pattern": r"[$€£¥￥]\s?\d+([.,]\d+)*",
        "kind": "regex",
        "category": "number",
        "note": "货币金额",
    },
    {
        "pattern": (
            r"\d+(\.\d+)?\s?(kg|km/h|m/s|cm|mm|m|ft|oz|lb|ml|l|°C|°F"
            r"|Hz|kHz|MHz|GB|MB|KB|ms|s|min|h)"
        ),
        "kind": "regex",
        "category": "unit",
        "note": "数值 + 单位",
    },
    # 网络
    {"pattern": r"(https?|ftp)://\S+", "kind": "regex", "category": "url", "note": "URL"},
    {"pattern": r"\S+@\S+\.\S+", "kind": "regex", "category": "url", "note": "邮箱"},
    {
        "pattern": r"\d{1,3}(\.\d{1,3}){3}(:\d+)?",
        "kind": "regex",
        "category": "url",
        "note": "IP 地址",
    },
    # 路径与资源
    {
        "pattern": (
            r"[\w./\\-]+\.(png|jpg|jpeg|gif|webp|bmp|svg|ogg|mp3|wav|flac|opus"
            r"|ttf|otf|ttc|otc|rpa|rpi|rpy|rpyc|rpym|rpymc|json|txt|csv|xlsx|webm|mp4|mkv|avi)"
        ),
        "kind": "regex",
        "category": "path",
        "note": "资源文件名",
    },
    {
        "pattern": r"(game|images|audio|fonts|tl|library)/[\w./-]+",
        "kind": "regex",
        "category": "path",
        "note": "游戏内路径",
    },
    {
        "pattern": r"[\w-]+(/[\w.-]+)+",
        "kind": "regex",
        "category": "path",
        "note": "含分隔符的路径",
    },
    # Ren'Py 结构
    {"pattern": r"\[[^\[\]]*\]", "kind": "regex", "category": "tag", "note": "纯插值"},
    {"pattern": r"(\{[^{}]*\})+", "kind": "regex", "category": "tag", "note": "纯文本标签"},
    {
        "pattern": r"(%(\([^)]*\))?[#0\-+]*\d*(\.\d+)?[diouxXeEfFgGcrsa])+",
        "kind": "regex",
        "category": "placeholder",
        "note": "纯格式符",
    },
    {
        "pattern": r"(\{\d+\}|%\d+|\$\([\w.]+\)|\{\{.*\}\})",
        "kind": "regex",
        "category": "placeholder",
        "note": "占位符",
    },
    # 符号与表情
    {"pattern": r"[\s\W_]+", "kind": "regex", "category": "symbol", "note": "纯符号或空白"},
    {
        "pattern": r"(\.{2,}|!{2,}|\?{2,}|…+|-{2,}|~+)",
        "kind": "regex",
        "category": "symbol",
        "note": "重复标点",
    },
    {
        "pattern": r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]+",
        "kind": "regex",
        "category": "symbol",
        "note": "表情符号",
    },
    # 代码与标识
    {
        "pattern": r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+",
        "kind": "regex",
        "category": "code",
        "note": "点分标识符",
    },
    {
        "pattern": r"[A-Za-z_][A-Za-z0-9_]*\s*\(.*\)",
        "kind": "regex",
        "category": "code",
        "note": "函数调用",
    },
    {"pattern": r"#[0-9a-fA-F]{3,8}", "kind": "regex", "category": "code", "note": "颜色值"},
    {
        "pattern": r"v\d+(\.\d+){1,3}",
        "kind": "regex",
        "category": "code",
        "note": "带 v 前缀的版本号",
    },
    {
        "pattern": r"\d+\.\d+(\.\d+)?",
        "kind": "regex",
        "category": "code",
        "note": "2–3 段版本号（4 段留给 IP 规则）",
    },
    {
        "pattern": r"\d{2,5}\s?[x×]\s?\d{2,5}",
        "kind": "regex",
        "category": "code",
        "note": "分辨率",
    },
    # 已是目标语言
    {
        "pattern": r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+",
        "kind": "regex",
        "category": "already_target",
        "note": "原文已是中文（仅目标语言为中文时启用）",
    },
)


def seed_builtin_rules(db: Database) -> int:
    """幂等写入内置规则，返回新增条数。"""
    now = now_ms()
    added = 0
    for rule in BUILTIN_RULES:
        existing = db.query_one(
            "SELECT id FROM notranslate_rules WHERE pattern = ? AND kind = ?",
            (rule["pattern"], rule["kind"]),
        )
        if existing is not None:
            continue
        db.execute(
            "INSERT INTO notranslate_rules (pattern, kind, category, enabled, note, source,"
            " created_at, updated_at) VALUES (?, ?, ?, 1, ?, 'builtin', ?, ?)",
            (rule["pattern"], rule["kind"], rule["category"], rule.get("note"), now, now),
        )
        added += 1
    if added:
        logger.info(
            "写入内置禁翻规则",
            extra={"event": "store.notranslate.seed", "detail": {"added": added}},
        )
    return added


def list_rules(db: Database, *, enabled_only: bool = False) -> list[dict[str, Any]]:
    """列出禁翻规则。"""
    sql = "SELECT * FROM notranslate_rules"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY category, id"
    return [dict(row) for row in db.query(sql)]


def add_rule(
    db: Database,
    pattern: str,
    kind: str,
    category: str,
    *,
    note: str | None = None,
    enabled: bool = True,
    source: str = "user",
) -> dict[str, Any]:
    """新增规则；重复（``pattern + kind``）时报 ``INVALID_ARGUMENT``。"""
    if kind not in RULE_KINDS:
        raise ToolError("INVALID_ARGUMENT", f"未知规则类型: {kind}", {"kinds": list(RULE_KINDS)})
    if not pattern:
        raise ToolError("INVALID_ARGUMENT", "pattern 不能为空")
    existing = db.query_one(
        "SELECT id FROM notranslate_rules WHERE pattern = ? AND kind = ?", (pattern, kind)
    )
    if existing is not None:
        raise ToolError("INVALID_ARGUMENT", f"规则已存在: {pattern}", {"rule_id": existing["id"]})
    now = now_ms()
    cursor = db.execute(
        "INSERT INTO notranslate_rules (pattern, kind, category, enabled, note, source,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (pattern, kind, category, 1 if enabled else 0, note, source, now, now),
    )
    rule_id = int(cursor.lastrowid or 0)
    logger.info(
        "新增禁翻规则",
        extra={
            "event": "store.notranslate.add",
            "detail": {"rule_id": rule_id, "pattern": pattern, "kind": kind, "category": category},
        },
    )
    row = db.query_one("SELECT * FROM notranslate_rules WHERE id = ?", (rule_id,))
    return dict(row) if row else {"id": rule_id}


def update_rule(
    db: Database,
    rule_id: int,
    *,
    enabled: bool | None = None,
    note: str | None = None,
    pattern: str | None = None,
) -> dict[str, Any]:
    """更新规则的启用状态、备注或匹配串。"""
    row = db.query_one("SELECT * FROM notranslate_rules WHERE id = ?", (int(rule_id),))
    if row is None:
        raise ToolError("INVALID_ARGUMENT", f"规则不存在: {rule_id}")
    db.execute(
        "UPDATE notranslate_rules SET enabled = ?, note = ?, pattern = ?, updated_at = ?"
        " WHERE id = ?",
        (
            int(row["enabled"]) if enabled is None else (1 if enabled else 0),
            row["note"] if note is None else note,
            row["pattern"] if pattern is None else pattern,
            now_ms(),
            int(rule_id),
        ),
    )
    updated = db.query_one("SELECT * FROM notranslate_rules WHERE id = ?", (int(rule_id),))
    return dict(updated) if updated else {}


def remove_rule(db: Database, rule_id: int) -> bool:
    """删除规则；不存在返回 ``False``。"""
    cursor = db.execute("DELETE FROM notranslate_rules WHERE id = ?", (int(rule_id),))
    return int(cursor.rowcount or 0) > 0


def rules_for_lang(db: Database, lang: str) -> Sequence[dict[str, Any]]:
    """按目标语言过滤可用规则（``already_target`` 仅在中文目标时启用）。"""
    rules = list_rules(db, enabled_only=True)
    if not lang.lower().startswith(("schinese", "chinese", "zh")):
        rules = [rule for rule in rules if rule["category"] != "already_target"]
    return rules
