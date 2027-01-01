"""回填与快照工具。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from ...core.errors import ToolError
from ..registry import tool
from ._jobs import run_job


def register(mcp: MCPServer) -> None:
    """注册回填与快照工具。"""

    @tool(mcp, title="应用翻译到游戏", destructive=True)
    def apply_translations(
        game_dir: str,
        lang: str = "schinese",
        source_kinds: list[str] | None = None,
        snapshot: bool = True,
        rebuild_hook: bool = False,
        write_names: bool = True,
        background: bool = False,
    ) -> dict[str, Any]:
        """把缓存里的译文写回游戏。

        参数：
        - ``source_kinds``：只回填指定来源（``TL`` / ``SOURCE`` / ``DIRECT_RPY``），默认全部
        - ``snapshot``：写前是否快照 ``tl_dir``（默认 true）
        - ``rebuild_hook``：回填后是否重建运行时替换补丁
        - ``write_names``：是否写角色显示名条目（``zz_renpy_translate_names.rpy``）；
          TL 中已存在的 ``old`` 会跳过，以已有 TL 为准
        - ``background``：为 true 时后台执行并返回 ``job_id``

        只改字符串字面量；写前校验、写后校验，失败自动回滚到快照。
        返回：``{snapshot, written_files, written_lines, skipped_items, direct_rpy,
        names_written, names_skipped, hook, restored, duration_ms}``。
        """
        from ...pipeline.apply import apply_translations as _apply

        def job(ctx: Any) -> dict[str, Any]:
            ctx.check_cancelled()
            result = _apply(
                game_dir,
                lang,
                source_kinds=source_kinds,
                snapshot=snapshot,
                rebuild_hook=rebuild_hook,
                write_names=write_names,
            )
            ctx.progress(1, 1, "回填完成")
            return result

        return run_job(
            "apply",
            job,
            params={"game_dir": game_dir, "lang": lang, "source_kinds": source_kinds},
            project=game_dir,
            background=background,
        )

    @tool(mcp, title="列出快照", read_only=True)
    def snapshot_list(game_dir: str, kind: str | None = None) -> dict[str, Any]:
        """列出写操作前自动生成的快照。

        返回：``{snapshots: [{id, kind, path, note, created_at}], count}``。
        """
        from ...store import snapshots as snapshots_store
        from ...store.project import open_db

        snapshots = snapshots_store.list_snapshots(open_db(game_dir), kind=kind)
        return {"snapshots": snapshots, "count": len(snapshots)}

    @tool(mcp, title="回滚到快照", destructive=True)
    def snapshot_restore(game_dir: str, snapshot_id: int, confirm: bool = False) -> dict[str, Any]:
        """用指定快照覆盖恢复 ``game/tl/<lang>``。

        参数：
        - ``confirm``：必须为 true 才会执行（会覆盖当前 TL 目录）

        返回：``{snapshot_id, path, restored}``。
        """
        if not confirm:
            raise ToolError("INVALID_ARGUMENT", "回滚会覆盖当前 TL 目录，需要 confirm=true")
        from ...core import paths
        from ...renpy.snapshot import restore_snapshot
        from ...store import snapshots as snapshots_store
        from ...store.project import ensure_project, open_db

        project = ensure_project(game_dir)
        db = open_db(game_dir)
        rows = [
            row
            for row in snapshots_store.list_snapshots(db, limit=500)
            if int(row["id"]) == int(snapshot_id)
        ]
        if not rows:
            raise ToolError("SNAPSHOT_NOT_FOUND", f"快照不存在: {snapshot_id}")
        path = Path(str(rows[0]["path"]))
        if not path.is_dir():
            raise ToolError("SNAPSHOT_NOT_FOUND", f"快照目录缺失: {path}")
        restore_snapshot(path, project.tl_dir)
        logger_path = paths.rel_posix(path, Path(project.game_dir))
        return {"snapshot_id": int(snapshot_id), "path": logger_path, "restored": True}
