"""项目现状检测与翻译方式推荐。

``inspect_project`` 只做统计与探测，不改任何文件；``recommend_mode`` 按
docs/development.md §2.3 的规则给出建议与理由，最终由调用方与用户确认。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("renpy.inspect")

_SKIP_DIRS = {".renpy-translate", "backups", "fonts_backup", "__pycache__"}
_SAY_RE = re.compile(r'^(?P<who>[A-Za-z_][A-Za-z0-9_.]*)(?:\s+@?[A-Za-z0-9_]+)*\s+"')
_TRANSLATE_RE = re.compile(r"^\s*translate\s+\S+\s+([A-Za-z_][A-Za-z0-9_]*)\s*:")
_NON_SAY_HEADS = {
    "call",
    "default",
    "define",
    "elif",
    "for",
    "hide",
    "if",
    "image",
    "jump",
    "label",
    "new",
    "old",
    "play",
    "queue",
    "return",
    "scene",
    "screen",
    "show",
    "stop",
    "style",
    "transform",
    "translate",
    "voice",
    "while",
    "with",
}


def _iter_scripts(game: Path, *, include_tl: bool) -> list[Path]:
    """遍历脚本文件；``include_tl=False`` 时跳过 ``tl/``。"""
    files: list[Path] = []
    for path in game.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".rpy", ".rpym", ".rpyc", ".rpymc"}:
            continue
        parts = {part.lower() for part in path.relative_to(game).parts[:-1]}
        if parts & _SKIP_DIRS:
            continue
        if not include_tl and "tl" in parts:
            continue
        files.append(path)
    return sorted(files)


def _count_say_lines(paths: list[Path]) -> int:
    """粗略统计单行 Say 语句数量（只用于推荐启发式）。"""
    total = 0
    for path in paths:
        if path.suffix.lower() not in {".rpy", ".rpym"}:
            continue
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            match = _SAY_RE.match(line.strip())
            if match is None or match.group("who") in _NON_SAY_HEADS:
                continue
            if line.lstrip().startswith("#"):
                continue
            total += 1
    return total


def _count_translate_blocks(tl_dir: Path) -> int:
    """统计 TL 目录里的 ``translate`` 块数量。"""
    total = 0
    if not tl_dir.is_dir():
        return total
    for path in sorted(tl_dir.rglob("*.rpy")):
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        total += sum(1 for line in text.splitlines() if _TRANSLATE_RE.match(line))
    return total


def _read_engine_version(game: Path) -> str | None:
    """读取 Ren'Py 写入的 ``script_version.txt``。"""
    for candidate in (game / "script_version.txt", game.parent / "script_version.txt"):
        try:
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8", errors="replace").strip() or None
        except OSError:
            continue
    return None


def inspect_project(game_dir: str | Path, lang: str = "schinese") -> dict[str, Any]:
    """检测游戏目录现状。

    返回结构见 docs/development.md §5.2 的 ``inspect_project``。
    """
    root = Path(game_dir).expanduser()
    try:
        root = root.resolve()
    except OSError as exc:
        raise ToolError("INVALID_ARGUMENT", f"路径无法解析: {game_dir}（{exc}）") from exc
    game = root / "game"
    result: dict[str, Any] = {
        "game_dir": str(root),
        "game_dir_exists": game.is_dir(),
        "lang": lang,
        "rpa_files": [],
        "rpyc_files": 0,
        "rpy_files": 0,
        "rpyc_without_rpy": 0,
        "tl_dir_exists": False,
        "tl_files": 0,
        "tl_blocks": 0,
        "source_say_lines": 0,
        "source_ui_strings": 0,
        "uncovered_strings": 0,
        "renpy_sdk": None,
        "unren_scripts": [],
        "engine_version": None,
    }
    if not game.is_dir():
        return result

    result["rpa_files"] = sorted(
        str(path.relative_to(root).as_posix()) for path in game.glob("*.rpa")
    )
    scripts = _iter_scripts(game, include_tl=False)
    rpyc = [path for path in scripts if path.suffix.lower() in {".rpyc", ".rpymc"}]
    rpy = [path for path in scripts if path.suffix.lower() in {".rpy", ".rpym"}]
    result["rpyc_files"] = len(rpyc)
    result["rpy_files"] = len(rpy)
    result["rpyc_without_rpy"] = sum(1 for path in rpyc if not path.with_suffix(".rpy").is_file())
    result["source_say_lines"] = _count_say_lines(rpy)

    tl_dir = game / "tl" / lang
    result["tl_dir_exists"] = tl_dir.is_dir()
    if tl_dir.is_dir():
        result["tl_files"] = len(list(tl_dir.rglob("*.rpy")))
        result["tl_blocks"] = _count_translate_blocks(tl_dir)

    try:
        from .source_scan import scan_source_strings

        entries = scan_source_strings(root, tl_dir, lang, mode="precise")
        result["source_ui_strings"] = len(entries)
        result["uncovered_strings"] = sum(1 for entry in entries if not entry.get("covered"))
    except Exception as exc:  # noqa: BLE001 - 检测失败只降级为 0，不阻断流程
        logger.warning(
            "源码字符串扫描失败，降级为 0",
            extra={"event": "renpy.inspect.scan_failed", "detail": {"error": str(exc)}},
        )

    try:
        from .engine_extract import detect_renpy_sdk

        sdk = detect_renpy_sdk()
        result["renpy_sdk"] = str(sdk) if sdk else None
    except Exception as exc:  # noqa: BLE001 - 同上
        logger.warning(
            "Ren'Py SDK 探测失败",
            extra={"event": "renpy.inspect.sdk_failed", "detail": {"error": str(exc)}},
        )

    result["unren_scripts"] = sorted(
        str(path.relative_to(root).as_posix())
        for base in (root, game)
        for path in base.glob("UnRen*")
        if path.suffix.lower() in {".bat", ".cmd"}
    )
    result["engine_version"] = _read_engine_version(game)

    logger.info(
        "项目检测完成",
        extra={
            "event": "renpy.inspect",
            "detail": {k: v for k, v in result.items() if k != "rpa_files"},
        },
    )
    return result


def recommend_mode(inspection: dict[str, Any]) -> dict[str, Any]:
    """按项目现状推荐翻译方式。

    返回：``{"recommended","reasons","alternatives","need_unpack","need_decompile"}``。
    """
    reasons: list[str] = []
    alternatives: list[str] = []
    need_unpack = bool(inspection.get("rpa_files"))
    need_decompile = int(inspection.get("rpyc_without_rpy") or 0) > 0

    if not inspection.get("game_dir_exists"):
        return {
            "recommended": "",
            "reasons": ["game/ 目录不存在，先确认游戏根目录"],
            "alternatives": [],
            "need_unpack": False,
            "need_decompile": False,
        }
    if need_unpack:
        reasons.append(f"game/ 下有 {len(inspection['rpa_files'])} 个 RPA 归档未解包，先解包")
    if need_decompile:
        reasons.append(f"有 {inspection['rpyc_without_rpy']} 个 .rpyc 没有对应 .rpy，先反编译")

    tl_blocks = int(inspection.get("tl_blocks") or 0)
    uncovered = int(inspection.get("uncovered_strings") or 0)
    has_sdk = bool(inspection.get("renpy_sdk"))

    if tl_blocks > 0:
        recommended = "TL"
        reasons.append(
            f"game/tl/{inspection.get('lang')} 已有 {tl_blocks} 个 translate 块，直接抽取"
        )
    elif has_sdk:
        recommended = "ENGINE"
        reasons.append("没有现成 TL，但本机有 Ren'Py SDK，用官方抽取生成骨架")
    else:
        recommended = "SOURCE"
        reasons.append("没有现成 TL 且未找到 Ren'Py SDK，用源码翻译生成补充 TL")
        alternatives.append("DIRECT_RPY")

    if uncovered > 0:
        alternatives.append("SOURCE")
        reasons.append(f"有 {uncovered} 个源码字符串未被 TL 覆盖，建议追加源码翻译")
    if uncovered > 0 or int(inspection.get("source_ui_strings") or 0) > 0:
        alternatives.append("HOOK")
        reasons.append("存在散落的 UI 文本，建议用 HOOK 运行时替换兜底漏译")

    result = {
        "recommended": recommended,
        "reasons": reasons,
        "alternatives": sorted(set(alternatives)),
        "need_unpack": need_unpack,
        "need_decompile": need_decompile,
    }
    logger.info(
        "推荐翻译方式",
        extra={"event": "renpy.inspect.recommend", "detail": result},
    )
    return result
