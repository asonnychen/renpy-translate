"""术语工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool


def register(mcp: MCPServer) -> None:
    """注册术语工具。"""

    @tool(mcp, title="收集术语证据", read_only=True)
    def glossary_collect(game_dir: str, budget_chars: int = 4000) -> dict[str, Any]:
        """从条目里收集术语候选证据（无模型调用）。

        返回：``{candidates: [{text, count, files, samples}], count}``。
        候选需要模型定译名后用 ``glossary_validate`` 落库校验。
        """
        from ...glossary.collect import collect_evidence
        from ...store.project import open_db

        candidates = collect_evidence(open_db(game_dir), budget_chars=budget_chars)
        return {"candidates": candidates, "count": len(candidates)}

    @tool(mcp, title="校验并落库术语")
    def glossary_validate(
        game_dir: str, candidates: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """把术语候选写入缓存并做确定性校验。

        参数：
        - ``candidates``：``[{src, dst, info, category, case_sensitive, evidence}]``；
          留空则只对已入库的 ``candidate`` 重新校验

        校验规则：字面命中次数、大小写碰撞、普通词误伤、既有冲突、保护结构。
        返回：``{active, rejected, conflict, inserted, updated}``。
        """
        from ...glossary.service import run_glossary
        from ...store.project import open_db

        return run_glossary(open_db(game_dir), candidates=candidates)

    @tool(mcp, title="列出术语", read_only=True)
    def glossary_list(game_dir: str, status: str | None = None) -> dict[str, Any]:
        """列出术语规则。

        参数：
        - ``status``：``candidate`` / ``active`` / ``rejected`` / ``conflict``

        返回：``{rules: [...], count}``。只有 ``active`` 参与翻译注入与审校检查。
        """
        from ...store import glossary as glossary_store
        from ...store.project import open_db

        rules = glossary_store.list_rules(open_db(game_dir), status=status)
        return {"rules": rules, "count": len(rules)}
