"""翻译批次与审校工具（多 agent 翻译的入口）。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool


def register(mcp: MCPServer) -> None:
    """注册批次与审校工具。"""

    @tool(mcp, title="规划翻译批次")
    def plan_batches(
        game_dir: str,
        source_kind: str | None = None,
        file: str | None = None,
        status: str = "pending",
        batch_items: int = 40,
        batch_chars: int = 6000,
    ) -> dict[str, Any]:
        """把待译条目切成批次，供宿主派生子 agent 并行翻译。

        参数：
        - ``source_kind`` / ``file`` / ``status``：过滤条件
        - ``batch_items`` / ``batch_chars``：单批条数与字符上限

        返回：``{batches: [{batch_key, item_ids, item_count, chars, file}], total_items,
        total_batches}``。每个 ``batch_key`` 用 ``read_batch`` 读取、用 ``write_batch`` 提交。
        """
        from ...batches.planner import plan_batches as _plan
        from ...store.project import open_db

        return _plan(
            open_db(game_dir),
            source_kind=source_kind,
            file=file,
            status=status,
            batch_items=batch_items,
            batch_chars=batch_chars,
        )

    @tool(mcp, title="读取批次", read_only=True)
    def read_batch(game_dir: str, batch_key: str, mode: str = "translate") -> dict[str, Any]:
        """读取一个批次的条目与上下文。

        参数：
        - ``mode``：``translate``（待译）或 ``review``（审校已译）

        返回：``{batch_key, mode, items, context, instructions}``。
        ``items`` 每项含 ``item_id / file / line_no / role / speaker / src / name_src /
        status / ai_judge / skip_reason``；``context`` 含角色卡、术语、禁翻表与保护结构提示。
        ``ai_judge=true`` 的条目需要模型判断是否属于无意义文本。
        """
        from ...batches.io import read_batch as _read
        from ...store.project import open_db

        return _read(open_db(game_dir), batch_key, mode=mode)

    @tool(mcp, title="提交批次译文")
    def write_batch(
        game_dir: str,
        batch_key: str,
        translations: list[dict[str, Any]],
        mode: str = "translate",
        agent: str | None = None,
        model: str | None = None,
        thinking: str | None = None,
    ) -> dict[str, Any]:
        """提交一个批次的译文（逐条校验，不通过的单条退回待译）。

        每项：``{item_id, dst, name_dst?, skip?, reason?}``。
        校验：属于该批次、译文非空、保护结构一致、换行数量一致、禁翻条目不得偏离原文、
        术语落地（缺失只记警告）。``skip=true`` 必须给 ``reason``，条目会标记为不翻译。

        参数 ``agent`` / ``model`` / ``thinking`` 用于登记是哪个子 agent、哪个模型与思考等级。
        返回：``{accepted, rejected: [{item_id, reason}], warnings: [{item_id, reason}],
        batch_status}``。``rejected`` 是被退回的条目，需要按 ``reason`` 修正后重提；
        ``warnings`` 是已接受但带警告的条目（如 ``term_missing``），无需重提。
        """
        from ...batches.io import write_batch as _write
        from ...store import batches as batches_store
        from ...store.project import open_db

        db = open_db(game_dir)
        result = _write(db, batch_key, translations, mode=mode)
        if agent or model or thinking:
            batches_store.update_batch(db, batch_key, agent=agent, model=model, thinking=thinking)
        return result

    @tool(mcp, title="批次状态", read_only=True)
    def batch_status(game_dir: str, batch_key: str | None = None) -> dict[str, Any]:
        """查询批次状态。

        参数：
        - ``batch_key``：留空则列出全部批次

        返回：``{batch}`` 或 ``{batches, count}``。
        """
        from ...store import batches as batches_store
        from ...store.project import open_db

        db = open_db(game_dir)
        if batch_key:
            return {"batch": batches_store.get_batch(db, batch_key)}
        batches = batches_store.list_batches(db)
        return {"batches": batches, "count": len(batches)}

    @tool(mcp, title="确定性审校检查")
    def review_checks(
        game_dir: str, item_ids: list[int] | None = None, auto_fix: bool = True
    ) -> dict[str, Any]:
        """对已译条目做确定性审校检查并可选自动修正。

        检查类别：外文残留、保护结构、术语未落实、长度异常、行数不一致、标点结构、
        角色名不一致。自动修正会写 ``review_issues``（含修正前译文）。

        返回：``{checked, issues, auto_fixed, by_kind}``。
        """
        from ...review.checks import check_items
        from ...store.project import open_db

        return check_items(open_db(game_dir), item_ids=item_ids, auto_fix=auto_fix)

    @tool(mcp, title="翻译复用")
    def reuse_translations(game_dir: str) -> dict[str, Any]:
        """按原文哈希复用已翻译条目的译文（不请求模型）。

        返回：``{reused}``。
        """
        from ...store import items as items_store
        from ...store.project import open_db

        return {"reused": items_store.reuse_by_hash(open_db(game_dir))}

    @tool(mcp, title="列出条目", read_only=True)
    def list_items(
        game_dir: str,
        status: str | None = None,
        source_kind: str | None = None,
        file: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """按条件列出条目。

        返回：``{items, count, stats}``，``stats`` 为全局条目统计。
        """
        from ...store import items as items_store
        from ...store.project import open_db

        db = open_db(game_dir)
        items = items_store.list_items(
            db, status=status, source_kind=source_kind, file=file, limit=limit, offset=offset
        )
        return {"items": items, "count": len(items), "stats": items_store.items_stats(db)}
