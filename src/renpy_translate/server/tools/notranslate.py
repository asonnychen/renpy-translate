"""禁翻表工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool


def register(mcp: MCPServer) -> None:
    """注册禁翻表工具。"""

    @tool(mcp, title="列出禁翻规则", read_only=True)
    def notranslate_list(game_dir: str, enabled_only: bool = False) -> dict[str, Any]:
        """列出禁翻表规则（首次调用会自动补齐内置规则）。

        返回：``{rules: [{id, pattern, kind, category, enabled, note, source}], count}``。
        """
        from ...store import notranslate as rules_store
        from ...store.project import open_db

        db = open_db(game_dir)
        rules_store.seed_builtin_rules(db)
        rules = rules_store.list_rules(db, enabled_only=enabled_only)
        return {"rules": rules, "count": len(rules)}

    @tool(mcp, title="新增禁翻规则")
    def notranslate_add(
        game_dir: str,
        pattern: str,
        kind: str = "regex",
        category: str = "user",
        note: str | None = None,
        enabled: bool = True,
    ) -> dict[str, Any]:
        """新增一条禁翻规则。

        参数：
        - ``pattern``：匹配串
        - ``kind``：``regex``（整串匹配）/ ``literal`` / ``prefix`` / ``suffix``
        - ``category``：分类，如 ``number`` / ``url`` / ``path`` / ``code`` / ``user``
        - ``note``：说明
        - ``enabled``：是否启用

        返回新增的规则行。
        """
        from ...store import notranslate as rules_store
        from ...store.project import open_db

        db = open_db(game_dir)
        rules_store.seed_builtin_rules(db)
        return rules_store.add_rule(
            db, pattern, kind, category, note=note, enabled=enabled, source="user"
        )

    @tool(mcp, title="更新禁翻规则")
    def notranslate_update(
        game_dir: str,
        rule_id: int,
        enabled: bool | None = None,
        note: str | None = None,
        pattern: str | None = None,
    ) -> dict[str, Any]:
        """更新禁翻规则的启用状态、备注或匹配串（只改传入的字段）。"""
        from ...store import notranslate as rules_store
        from ...store.project import open_db

        return rules_store.update_rule(
            open_db(game_dir), rule_id, enabled=enabled, note=note, pattern=pattern
        )

    @tool(mcp, title="删除禁翻规则", destructive=True)
    def notranslate_remove(game_dir: str, rule_id: int) -> dict[str, Any]:
        """删除一条禁翻规则。返回：``{rule_id, removed}``。"""
        from ...store import notranslate as rules_store
        from ...store.project import open_db

        removed = rules_store.remove_rule(open_db(game_dir), rule_id)
        return {"rule_id": rule_id, "removed": removed}

    @tool(mcp, title="按禁翻表判定条目")
    def notranslate_classify(
        game_dir: str, lang: str = "schinese", dry_run: bool = False
    ) -> dict[str, Any]:
        """按禁翻表判定待译条目，命中者标记为不翻译（译文直接写回原文）。

        参数：
        - ``dry_run``：为 true 时只统计不落库

        返回：``{checked, skipped, by_category, dry_run}``。
        规则无法判定的短文本不会在这里处理，它们在批次里带 ``ai_judge=true`` 交给模型判断。
        """
        from ...notranslate.service import classify_items
        from ...store.project import ensure_project, open_db

        ensure_project(game_dir, lang)
        return classify_items(open_db(game_dir), dry_run=dry_run)
