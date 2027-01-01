"""角色卡：草案生成、读取、AI 写回校验与提示词注入。"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from ..core.database import Database
from ..core.logging import get_logger
from ..store import characters as characters_store
from ..store.models import CHARACTER_STATUSES

logger = get_logger("characters.cards")

CARD_FIELDS: tuple[str, ...] = (
    "identifier",
    "src_name",
    "dst_name",
    "aliases",
    "gender",
    "role",
    "speech_style",
    "notes",
    "evidence",
)

# 角色卡里由 AI 补全的四个文本字段
_CARD_TEXT_FIELDS: tuple[str, ...] = ("gender", "role", "speech_style", "notes")


def _row_to_card(row: dict[str, Any], *, draft: bool = False) -> dict[str, Any]:
    """把 ``characters`` 行转为角色卡结构。"""
    card = row.get("card") if isinstance(row.get("card"), dict) else {}
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    dst_name = row.get("dst_name") or evidence.get("strings_dst") or ""
    data: dict[str, Any] = {
        "id": row.get("id"),
        "identifier": str(row.get("identifier") or ""),
        "src_name": str(row.get("src_name") or ""),
        "dst_name": str(dst_name or ""),
        "aliases": list(row.get("aliases") or []),
        "kind": str(row.get("kind") or "say"),
        "gender": str(card.get("gender") or ""),
        "role": str(card.get("role") or ""),
        "speech_style": str(card.get("speech_style") or ""),
        "notes": str(card.get("notes") or ""),
        "evidence": {
            "count": int(evidence.get("count", 0) or 0),
            "files": list(evidence.get("files") or []),
            "samples": list(evidence.get("samples") or []),
        },
        "status": "draft" if draft else str(row.get("status") or "draft"),
    }
    if evidence.get("strings_dst"):
        data["evidence"]["strings_dst"] = str(evidence["strings_dst"])
    return data


def build_cards(db: Database, *, limit: int | None = None) -> list[dict[str, Any]]:
    """为每个角色生成 AI 补全用的角色卡草案。

    ``gender`` / ``role`` / ``speech_style`` / ``notes`` 留空（若已有则保留），
    ``evidence`` 带出现次数、来源文件与样例台词；返回的 ``status`` 固定为 ``draft``。
    """
    started = time.perf_counter()
    rows = characters_store.list_characters(db)
    if limit is not None:
        rows = rows[: max(0, int(limit))]
    cards = [_row_to_card(row, draft=True) for row in rows]
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "生成角色卡草案",
        extra={
            "event": "characters.cards.build",
            "detail": {"cards": len(cards), "limit": limit},
            "duration_ms": duration_ms,
        },
    )
    return cards


def read_cards(db: Database, *, status: str | None = None) -> list[dict[str, Any]]:
    """读取角色卡（可按状态过滤）。"""
    rows = characters_store.list_characters(db, status=status)
    return [_row_to_card(row) for row in rows]


def _find_character(
    rows: Sequence[dict[str, Any]], identifier: str, src_name: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """按 identifier（可选 src_name）定位角色；返回 (角色行, 错误原因)。"""
    matches = [row for row in rows if str(row.get("identifier") or "") == identifier]
    if src_name:
        narrowed = [row for row in matches if str(row.get("src_name") or "") == src_name]
        if narrowed:
            matches = narrowed
    if not matches:
        return None, f"角色不存在: {identifier}"
    if len(matches) > 1:
        return None, f"identifier 匹配到多个角色，请提供 src_name: {identifier}"
    return matches[0], None


def _parse_aliases(value: Any) -> tuple[list[str] | None, str | None]:
    """校验 aliases 必须是字符串数组，返回 (规范化结果, 错误原因)。"""
    if value is None:
        return None, None
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        return None, "aliases 必须是字符串数组"
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            return None, "aliases 必须是字符串数组"
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result, None


def write_cards(db: Database, cards: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """AI 写回角色卡（``dst_name`` / ``aliases`` / ``card`` / ``status``）。

    校验：角色必须已存在；``dst_name`` 非空；``status`` ∈ ``draft|confirmed|rejected``；
    ``aliases`` 必须是字符串数组。非法条目进 ``rejected``，不中断其余条目。
    """
    started = time.perf_counter()
    rows = characters_store.list_characters(db)
    updated = 0
    rejected: list[dict[str, str]] = []
    for card in cards:
        identifier = str(card.get("identifier") or "").strip()
        if not identifier:
            rejected.append({"identifier": "", "reason": "缺少 identifier"})
            continue
        src_name_raw = card.get("src_name")
        src_name = str(src_name_raw).strip() if src_name_raw else None
        row, error = _find_character(rows, identifier, src_name)
        if row is None:
            rejected.append({"identifier": identifier, "reason": error or "角色不存在"})
            continue

        dst_name_raw = card.get("dst_name")
        dst_name = str(dst_name_raw).strip() if isinstance(dst_name_raw, str) else ""
        if not dst_name:
            rejected.append({"identifier": identifier, "reason": "dst_name 不能为空"})
            continue

        status_raw = card.get("status")
        if status_raw is None:
            status = "confirmed"
        else:
            status = str(status_raw).strip()
            if status not in CHARACTER_STATUSES:
                rejected.append(
                    {
                        "identifier": identifier,
                        "reason": f"status 非法: {status}（允许 {'/'.join(CHARACTER_STATUSES)}）",
                    }
                )
                continue

        aliases, alias_error = _parse_aliases(card.get("aliases"))
        if alias_error:
            rejected.append({"identifier": identifier, "reason": alias_error})
            continue

        # 角色卡：支持嵌套 card 字典或顶层四个字段
        nested = card.get("card")
        if nested is not None and not isinstance(nested, dict):
            rejected.append({"identifier": identifier, "reason": "card 必须是对象"})
            continue
        current_card = row.get("card") if isinstance(row.get("card"), dict) else {}
        merged_card = dict(current_card)
        if isinstance(nested, dict):
            merged_card.update({str(k): v for k, v in nested.items()})
        for field in _CARD_TEXT_FIELDS:
            if field in card and card[field] is not None:
                merged_card[field] = str(card[field])

        characters_store.update_character(
            db,
            int(row["id"]),
            dst_name=dst_name,
            aliases=aliases,
            card=merged_card,
            status=status,
        )
        # 更新内存行，支持同一批提交重复 identifier 时定位到最新数据
        row["dst_name"] = dst_name
        if aliases is not None:
            row["aliases"] = aliases
        row["card"] = merged_card
        row["status"] = status
        updated += 1

    result = {"updated": updated, "rejected": rejected}
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "写回角色卡",
        extra={
            "event": "characters.cards.write",
            "detail": {
                "total": len(cards),
                "updated": updated,
                "rejected": len(rejected),
            },
            "duration_ms": duration_ms,
        },
    )
    return result


def _format_line(row: dict[str, Any]) -> str:
    """生成单行注入文本：``identifier: src_name -> dst_name (aliases: ...)``。"""
    line = f"{row['identifier']}: {row['src_name']} -> {row['dst_name']}"
    aliases = [str(alias) for alias in (row.get("aliases") or []) if str(alias)]
    if aliases:
        line += f" (aliases: {', '.join(aliases)})"
    return line


def build_injection(db: Database, speakers: Sequence[str]) -> str:
    """为翻译提示词生成角色译名表，只注入 ``speakers`` 中出现的角色。"""
    wanted = {str(name).strip().casefold() for name in speakers if str(name).strip()}
    if not wanted:
        return ""
    lines: list[str] = []
    for row in characters_store.list_characters(db):
        if str(row.get("status") or "") == "rejected":
            continue
        dst_name = str(row.get("dst_name") or "").strip()
        if not dst_name:
            continue
        keys = {
            str(row.get("identifier") or "").casefold(),
            str(row.get("src_name") or "").casefold(),
        }
        keys.update(str(alias).casefold() for alias in (row.get("aliases") or []))
        keys.discard("")
        if not (keys & wanted):
            continue
        lines.append(
            _format_line(
                {
                    "identifier": row.get("identifier"),
                    "src_name": row.get("src_name"),
                    "dst_name": dst_name,
                    "aliases": row.get("aliases") or [],
                }
            )
        )
    logger.info(
        "生成角色注入文本",
        extra={
            "event": "characters.cards.inject",
            "detail": {"speakers": len(wanted), "injected": len(lines)},
        },
    )
    return "\n".join(lines)
