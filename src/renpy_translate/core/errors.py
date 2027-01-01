"""统一错误码与异常类型。

所有对外失败都应抛 :class:`ToolError`，由 MCP 工具层转换为结构化错误返回，
保证模型能读到稳定的错误码与可操作提示。
"""

from __future__ import annotations

from typing import Any

# 错误码 -> 面向模型与用户的处置提示
ERROR_CODES: dict[str, str] = {
    # 项目与路径
    "PROJECT_NOT_SET": "先调用 project_bind 绑定游戏目录",
    "GAME_DIR_NOT_FOUND": "游戏目录不存在，检查 game_dir",
    "GAME_SUBDIR_MISSING": "目录下没有 game/ 子目录，确认这是 Ren'Py 游戏根目录",
    "PATH_OUTSIDE_PROJECT": "路径超出项目根目录，检查参数",
    "FILE_NOT_FOUND": "文件不存在",
    # 解包与反编译
    "RPA_NOT_FOUND": "game/ 下没有 .rpa 归档，无需解包",
    "RPA_UNPACK_FAILED": "RPA 解包失败，检查归档是否损坏",
    "RPYC_NOT_FOUND": "game/ 下没有 .rpyc 文件，无需反编译",
    "DECOMPILE_FAILED": "反编译失败，可改用游戏自带 UnRen 脚本或检查 unrpyc 版本",
    "RENPY_SDK_NOT_FOUND": "未找到 Ren'Py SDK，指定 sdk_path 或改用自建 TL 骨架",
    "ENGINE_EXTRACT_FAILED": "官方抽取失败，查看日志中的引擎输出",
    # 抽取与写回
    "TL_DIR_NOT_FOUND": "game/tl/<lang> 不存在，先做抽取或官方抽取",
    "EXTRACT_FAILED": "抽取失败，查看日志",
    "WRITEBACK_FAILED": "写回失败，已回滚到写前状态",
    "VALIDATION_FAILED": "写回前校验未通过，未修改任何文件",
    "SNAPSHOT_NOT_FOUND": "快照不存在，先列出快照",
    "OLD_NEW_TRANSLATION_NOT_FOUND": "没有可生成运行时补丁的补充译文，先做源码翻译或补漏译文",
    # 翻译批次
    "BATCH_NOT_FOUND": "批次不存在，先调用 plan_batches",
    "BATCH_ITEM_MISMATCH": "提交的 item_id 不属于该批次",
    "TRANSLATION_REJECTED": "译文未通过校验（保护结构、行数、禁翻表或术语），已退回待译",
    # 角色卡与术语
    "CHARACTER_NOT_FOUND": "角色不存在，先扫描角色",
    "CARD_NOT_READY": "角色卡尚未生成，先调用 build_character_cards",
    # 导出导入
    "EXPORT_FAILED": "导出失败",
    "IMPORT_FAILED": "导入失败，检查文件格式与列名",
    "UNSUPPORTED_FORMAT": "不支持的格式，支持 json / xlsx / csv",
    # 字体与语言
    "FONT_NOT_FOUND": "字体文件不存在",
    "FONT_INJECT_FAILED": "字体注入失败，已回滚",
    "LANGUAGE_ENTRY_FAILED": "语言入口写入失败，已回滚",
    # 依赖与外部
    "DEPENDENCY_MISSING": "缺少依赖，检查 pyproject 与 uv sync",
    "PERMISSION_DENIED": "文件被占用或无写权限，关闭占用程序后重试",
    "JOB_NOT_FOUND": "任务不存在",
    "JOB_RUNNING": "已有同类任务在运行，等待结束或先取消",
    "CANCELLED": "任务已取消",
    # 兜底
    "INVALID_ARGUMENT": "参数不合法，按工具说明修正",
    "INTERNAL_ERROR": "内部错误，查看 read_logs",
}


class ToolError(Exception):
    """带稳定错误码的业务异常。"""

    def __init__(self, code: str, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.data = data or {}

    @property
    def hint(self) -> str:
        """错误码对应的处置提示。"""
        return ERROR_CODES.get(self.code, "")

    def to_dict(self) -> dict[str, Any]:
        """转换为可 JSON 序列化的结构。"""
        payload: dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "message": self.message,
        }
        if self.hint:
            payload["hint"] = self.hint
        if self.data:
            payload["data"] = self.data
        return payload
