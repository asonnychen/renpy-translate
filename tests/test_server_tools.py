"""工具注册与参数校验测试：确认工具齐全、错误结构稳定。"""

from __future__ import annotations

from typing import Any

from mcp import Client

from renpy_translate.server import create_server

EXPECTED_TOOLS = {
    # 系统与日志
    "server_info",
    "read_logs",
    "log_retention_get",
    "log_retention_set",
    "cleanup_logs",
    "record_llm_call",
    # 项目与检测
    "project_bind",
    "project_close",
    "project_info",
    "inspect_project",
    "recommend_translation_mode",
    # 解包与反编译
    "list_rpa_files",
    "unpack_rpa",
    "decompile_rpyc",
    # 抽取
    "extract_tl",
    "extract_engine",
    "scan_source_strings",
    "write_supplement_tl",
    "extract_direct_rpy",
    "plan_direct_rpy",
    "apply_direct_rpy",
    "build_hook_patch",
    # 禁翻表
    "notranslate_list",
    "notranslate_add",
    "notranslate_update",
    "notranslate_remove",
    "notranslate_classify",
    # 导出
    "export_items",
    "import_translations",
    # 角色卡与术语
    "scan_characters",
    "build_character_cards",
    "read_character_cards",
    "write_character_cards",
    "glossary_collect",
    "glossary_validate",
    "glossary_list",
    # 翻译批次与审校
    "plan_batches",
    "read_batch",
    "write_batch",
    "batch_status",
    "review_checks",
    "reuse_translations",
    "list_items",
    # 回填与快照
    "apply_translations",
    "snapshot_list",
    "snapshot_restore",
    # 字体与语言
    "font_scan",
    "inject_font",
    "font_replace",
    "ensure_language_entry",
    "set_default_language",
    # 流水线与任务
    "run_pipeline",
    "job_status",
    "job_list",
    "job_cancel",
}


async def call(tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """在内存客户端里调用一次工具，返回结构化结果。"""
    server = create_server()
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments or {})
        return result.structured_content or {}


async def test_all_tools_registered() -> None:
    server = create_server()
    async with Client(server) as client:
        listed = await client.list_tools()
    names = {tool.name for tool in listed.tools}
    missing = EXPECTED_TOOLS - names
    assert not missing, f"缺少工具: {sorted(missing)}"


async def test_every_tool_has_description() -> None:
    server = create_server()
    async with Client(server) as client:
        listed = await client.list_tools()
    for tool in listed.tools:
        assert tool.description and tool.description.strip(), f"{tool.name} 缺少描述"


async def test_bind_and_info(sample_project: Any) -> None:
    bound = await call("project_bind", {"game_dir": str(sample_project)})
    assert bound["ok"] is True
    assert bound["lang"] == "schinese"
    info = await call("project_info", {"game_dir": str(sample_project)})
    assert info["items"]["total"] == 0


async def test_bind_rejects_missing_dir(tmp_path: Any) -> None:
    data = await call("project_bind", {"game_dir": str(tmp_path / "nope")})
    assert data["ok"] is False
    assert data["code"] == "GAME_DIR_NOT_FOUND"
    assert data["hint"]


async def test_bind_rejects_dir_without_game(tmp_path: Any) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    data = await call("project_bind", {"game_dir": str(plain)})
    assert data["code"] == "GAME_SUBDIR_MISSING"


async def test_job_status_unknown() -> None:
    data = await call("job_status", {"job_id": "job_missing"})
    assert data["ok"] is False
    assert data["code"] == "JOB_NOT_FOUND"


async def test_direct_rpy_requires_confirm(sample_project: Any) -> None:
    await call("project_bind", {"game_dir": str(sample_project)})
    data = await call("apply_direct_rpy", {"game_dir": str(sample_project)})
    assert data["ok"] is False
    assert data["code"] == "INVALID_ARGUMENT"
    assert "confirm" in data["message"]


async def test_snapshot_restore_requires_confirm(sample_project: Any) -> None:
    await call("project_bind", {"game_dir": str(sample_project)})
    data = await call("snapshot_restore", {"game_dir": str(sample_project), "snapshot_id": 1})
    assert data["ok"] is False
    assert data["code"] == "INVALID_ARGUMENT"
