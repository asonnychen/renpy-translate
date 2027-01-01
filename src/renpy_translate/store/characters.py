"""角色对照与角色卡存取。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..core.database import Database, dumps, loads, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger
from .models import CharacterDraft

logger = get_logger("store.characters")


def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["aliases"] = loads(data.get("aliases")) or []
    data["card"] = loads(data.get("card")) or {}
    data["evidence"] = loads(data.get("evidence")) or {}
    return data


def upsert_characters(db: Database, drafts: Sequence[CharacterDraft]) -> dict[str, int]:
    """按 ``identifier + src_name`` 幂等写入角色。

    已存在的角色只合并别名与证据，不覆盖已有译名与角色卡。
    返回：``{"inserted","updated"}``。
    """
    now = now_ms()
    inserted = updated = 0
    for draft in drafts:
        row = db.query_one(
            "SELECT id, aliases, evidence FROM characters WHERE identifier = ? AND src_name = ?",
            (draft.identifier, draft.src_name),
        )
        if row is None:
            db.execute(
                "INSERT INTO characters (identifier, src_name, dst_name, aliases, kind, card,"
                " status, evidence, created_at, updated_at)"
                " VALUES (?, ?, NULL, ?, ?, NULL, 'draft', ?, ?, ?)",
                (
                    draft.identifier,
                    draft.src_name,
                    dumps(list(draft.aliases)),
                    draft.kind,
                    dumps(draft.evidence),
                    now,
                    now,
                ),
            )
            inserted += 1
            continue
        merged_aliases = sorted(set(loads(row.get("aliases")) or []) | set(draft.aliases or []))
        db.execute(
            "UPDATE characters SET aliases = ?, evidence = ?, updated_at = ? WHERE id = ?",
            (dumps(merged_aliases), dumps(draft.evidence), now, row["id"]),
        )
        updated += 1
    logger.info(
        "写入角色",
        extra={
            "event": "store.characters.upsert",
            "detail": {"drafts": len(drafts), "inserted": inserted, "updated": updated},
        },
    )
    return {"inserted": inserted, "updated": updated}


def list_characters(db: Database, *, status: str | None = None) -> list[dict[str, Any]]:
    """列出角色（按标识排序）。"""
    sql = "SELECT * FROM characters"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY identifier, src_name"
    return [_row_to_dict(row) for row in db.query(sql, params)]


def get_character(db: Database, character_id: int) -> dict[str, Any]:
    """取单个角色；不存在抛 ``CHARACTER_NOT_FOUND``。"""
    row = db.query_one("SELECT * FROM characters WHERE id = ?", (int(character_id),))
    if row is None:
        raise ToolError("CHARACTER_NOT_FOUND", f"角色不存在: {character_id}")
    return _row_to_dict(row)


def update_character(
    db: Database,
    character_id: int,
    *,
    dst_name: str | None = None,
    aliases: Sequence[str] | None = None,
    card: dict | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """更新角色译名、别名、角色卡或状态（只改传入的字段）。"""
    current = get_character(db, character_id)
    db.execute(
        "UPDATE characters SET dst_name = ?, aliases = ?, card = ?, status = ?, updated_at = ?"
        " WHERE id = ?",
        (
            current["dst_name"] if dst_name is None else dst_name,
            dumps(list(aliases) if aliases is not None else current["aliases"]),
            dumps(card if card is not None else current["card"]),
            current["status"] if status is None else status,
            now_ms(),
            int(character_id),
        ),
    )
    logger.info(
        "更新角色",
        extra={
            "event": "store.characters.update",
            "detail": {"character_id": int(character_id), "status": status, "dst_name": dst_name},
        },
    )
    return get_character(db, character_id)
