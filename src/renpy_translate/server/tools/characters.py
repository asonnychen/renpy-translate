"""角色卡工具。"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from ..registry import tool


def register(mcp: MCPServer) -> None:
    """注册角色与角色卡工具。"""

    @tool(mcp, title="扫描角色")
    def scan_characters(game_dir: str, lang: str = "schinese") -> dict[str, Any]:
        """扫描 ``Character`` 定义、台词说话人、``renpy.say`` 与 strings 姓名条目，写入角色表。

        返回：``{inserted, updated, total}``。
        """
        from ...characters.scanner import scan_characters as _scan
        from ...store import characters as characters_store
        from ...store.project import ensure_project, open_db

        project = ensure_project(game_dir, lang)
        db = open_db(game_dir)
        drafts = _scan(project.game_dir, project.tl_dir)
        upsert = characters_store.upsert_characters(db, drafts)
        return {**upsert, "total": len(characters_store.list_characters(db))}

    @tool(mcp, title="生成角色卡草案")
    def build_character_cards(game_dir: str, limit: int | None = None) -> dict[str, Any]:
        """为每个角色生成角色卡草案（``status=draft``），留空字段供 AI 补全。

        参数：
        - ``limit``：只处理前 N 个角色

        返回：``{cards: [...], count}``。卡内 ``gender`` / ``role`` / ``speech_style`` /
        ``notes`` 为空，需要模型根据证据补全后再用 ``write_character_cards`` 写回。
        """
        from ...characters.cards import build_cards
        from ...store.project import open_db

        cards = build_cards(open_db(game_dir), limit=limit)
        return {"cards": cards, "count": len(cards)}

    @tool(mcp, title="读取角色卡", read_only=True)
    def read_character_cards(game_dir: str, status: str | None = None) -> dict[str, Any]:
        """读取角色卡。

        参数：
        - ``status``：``draft`` / ``confirmed`` / ``rejected``，留空返回全部

        返回：``{cards: [...], count}``。
        """
        from ...characters.cards import read_cards
        from ...store.project import open_db

        cards = read_cards(open_db(game_dir), status=status)
        return {"cards": cards, "count": len(cards)}

    @tool(mcp, title="写回角色卡（统一译名）")
    def write_character_cards(game_dir: str, cards: list[dict[str, Any]]) -> dict[str, Any]:
        """把 AI 补全后的角色卡写回，统一角色译名。

        每张卡可含：``identifier``、``src_name``、``dst_name``、``aliases``、
        ``card``（含 ``gender`` / ``role`` / ``speech_style`` / ``notes``）、``status``。

        返回：``{updated, rejected: [{identifier, reason}]}``。
        译名会随翻译批次注入，并在回填时写成 ``translate <lang> strings:`` 姓名条目。
        """
        from ...characters.cards import write_cards
        from ...store.project import open_db

        return write_cards(open_db(game_dir), cards)
