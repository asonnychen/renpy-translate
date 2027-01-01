"""字体注入入口：单字体注入 ``game/fonts.rpy`` 与预置字体包注入。

规则：
- 字体文件必须可读且扩展名属于 ``.ttf`` / ``.otf`` / ``.ttc`` / ``.otc``。
- 单字体注入：复制到 ``game/fonts/<name>``，同名文件已存在时跳过复制；
  ``game/fonts.rpy`` 写入 ``gui.text_font`` / ``gui.name_text_font`` /
  ``gui.interface_text_font``，已有相同配置时不重复追加（幂等），
  修改已有文件前先备份到 ``<游戏根>/.renpy-translate/backups/`` 并校验备份可读。
- 预置字体包注入由 :mod:`renpy.font_pack` 完成，可叠加 GUI Hook。
- 内置资源统一位于仓库 ``resources/`` 目录。
"""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any

from ..core import context, paths
from ..core.errors import ToolError
from ..core.logging import get_logger
from .font_pack import (
    FontError,
    _apply_gui_hook,
    _ensure_pack_targets_safe,
    atomic_write_bytes,
    backup_inject_targets,
    gui_hook_template_path,
    inject_font_pack,
    resolve_game_dirs,
    resolve_hook_font,
    validate_language,
)
from .font_refs import FONT_EXTENSIONS
from .font_replace import replace_font as _replace_font
from .font_replace import scan_fonts as _scan_fonts

logger = get_logger("renpy.fonts")

__all__ = [
    "BACKUP_DIR_NAME",
    "FONT_DEFINE_KEYS",
    "FONT_EXTENSIONS",
    "FONTS_DIR_NAME",
    "FONTS_RPY_NAME",
    "FontError",
    "inject_font",
    "inject_font_pack",
    "replace_font",
    "resources_dir",
    "scan_fonts",
]

FONT_DEFINE_KEYS: tuple[str, ...] = (
    "gui.text_font",
    "gui.name_text_font",
    "gui.interface_text_font",
)
BACKUP_DIR_NAME = Path(paths.PROJECT_DIR_NAME) / "backups"
FONTS_RPY_NAME = "fonts.rpy"
FONTS_DIR_NAME = "fonts"

# 匹配 define gui.xxx_font = "字体路径"（保留缩进、引号与行尾注释）
_DEFINE_PATTERN = re.compile(
    r"^(?P<prefix>\s*define\s+(?P<key>gui\.(?:text_font|name_text_font|interface_text_font))\s*=\s*)"
    r"(?P<quote>[\"'])(?P<value>.*?)(?P=quote)(?P<suffix>\s*(?:#.*)?)$"
)

_FONTS_RPY_HEADER = (
    "# 由 renpy-translate 生成：字体配置\n# 修改前会备份原文件到 .renpy-translate/backups/\n"
)


def resources_dir() -> Path:
    """返回内置 ``resources/`` 目录。

    优先用仓库根（``src/renpy_translate/renpy/`` 向上 3 层）；
    以 wheel 方式安装、资源被打进包内时回退到包内 ``resources/``。
    """
    repo = Path(__file__).resolve().parents[3] / "resources"
    if repo.is_dir():
        return repo
    return Path(__file__).resolve().parents[1] / "resources"


def _split_line_ending(line: str) -> tuple[str, str]:
    """把一行拆为正文与行尾（保留原始 CRLF/LF/CR）。"""
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _detect_line_ending(text: str) -> str:
    """检测文本使用的行尾风格，缺省为 ``\\n``。"""
    if "\r\n" in text:
        return "\r\n"
    if "\r" in text:
        return "\r"
    return "\n"


def _ends_with_newline(line: str) -> bool:
    return line.endswith(("\n", "\r"))


def _backup_file(game_root: Path, target: Path) -> Path:
    """把 ``target`` 备份到 ``<游戏根>/.renpy-translate/backups/`` 并校验备份可读且内容一致。"""
    backup_dir = paths.backups_dir(game_root)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / f"{target.name}.{stamp}-{time.time_ns() % 1_000_000_000:09d}.bak"
    original = target.read_bytes()
    shutil.copyfile(target, backup)
    try:
        copied = backup.read_bytes()
    except OSError as exc:
        raise FontError(
            f"备份文件不可读，拒绝写入: {backup}",
            data={"backup": str(backup)},
        ) from exc
    if copied != original:
        raise FontError(
            f"备份文件内容不一致，拒绝写入: {backup}",
            data={"backup": str(backup)},
        )
    logger.info(
        "已备份文件 source=%s backup=%s bytes=%d",
        target,
        backup,
        len(original),
        extra={
            "event": "renpy.fonts.backup",
            "detail": {
                "source": str(target),
                "backup": str(backup),
                "bytes": len(original),
            },
        },
    )
    return backup


def _validate_font_file(font_path: Path) -> None:
    """校验字体文件存在、可读且扩展名合法。"""
    if not font_path.is_file():
        raise ToolError(
            "FONT_NOT_FOUND",
            f"字体文件不存在: {font_path}",
            {"font_path": str(font_path)},
        )
    if font_path.suffix.lower() not in FONT_EXTENSIONS:
        raise ToolError(
            "INVALID_ARGUMENT",
            f"不支持的字体格式: {font_path.suffix or '(无扩展名)'}，仅支持 .ttf/.otf/.ttc/.otc",
        )
    try:
        with open(font_path, "rb") as fh:
            fh.read(1)
    except OSError as exc:
        raise ToolError(
            "PERMISSION_DENIED", f"字体文件不可读: {font_path}", {"font_path": str(font_path)}
        ) from exc


def _update_fonts_rpy(root: Path, game_path: Path, ref: str) -> tuple[Path, bool, Path | None]:
    """生成或更新 ``game/fonts.rpy``，返回 ``(路径, 是否有变化, 备份路径)``。"""
    rpy_path = game_path / FONTS_RPY_NAME
    existed = rpy_path.exists()
    if existed:
        raw = rpy_path.read_bytes()
        has_bom = raw.startswith(b"\xef\xbb\xbf")
        text = raw.decode("utf-8-sig")
    else:
        raw = b""
        has_bom = False
        text = _FONTS_RPY_HEADER

    lines = text.splitlines(keepends=True)
    ending = _detect_line_ending(text)
    new_lines: list[str] = []
    seen: set[str] = set()
    replaced: dict[str, str] = {}
    for line in lines:
        body, line_ending = _split_line_ending(line)
        match = _DEFINE_PATTERN.match(body)
        if match and match.group("key") in FONT_DEFINE_KEYS:
            key = match.group("key")
            seen.add(key)
            old_value = match.group("value")
            if old_value != ref:
                quote = match.group("quote")
                new_body = f"{match.group('prefix')}{quote}{ref}{quote}{match.group('suffix')}"
                new_lines.append(new_body + line_ending)
                replaced[key] = old_value
            else:
                new_lines.append(line)
        else:
            new_lines.append(line)

    missing = [key for key in FONT_DEFINE_KEYS if key not in seen]
    if missing:
        if new_lines and not _ends_with_newline(new_lines[-1]):
            new_lines[-1] = new_lines[-1] + ending
        for key in missing:
            new_lines.append(f'define {key} = "{ref}"{ending}')

    new_text = "".join(new_lines)
    changed = bool(replaced) or bool(missing) or not existed
    backup: Path | None = None
    if changed:
        if existed:
            backup = _backup_file(root, rpy_path)
        new_bytes = new_text.encode("utf-8")
        if has_bom:
            new_bytes = b"\xef\xbb\xbf" + new_bytes
        old_size = len(raw) if existed else 0
        atomic_write_bytes(rpy_path, new_bytes)
        logger.info(
            "字体配置已写入 path=%s backup=%s old_bytes=%d new_bytes=%d replaced=%s missing=%s",
            rpy_path,
            backup,
            old_size,
            len(new_bytes),
            sorted(replaced),
            missing,
            extra={
                "event": "renpy.fonts.rpy_write",
                "detail": {
                    "path": str(rpy_path),
                    "backup": str(backup) if backup is not None else None,
                    "old_bytes": old_size,
                    "new_bytes": len(new_bytes),
                    "replaced": replaced,
                    "missing": missing,
                },
            },
        )
        if replaced:
            logger.info(
                "覆盖已有字体配置 old=%s new=%s keys=%s",
                replaced,
                ref,
                sorted(replaced),
                extra={
                    "event": "renpy.fonts.override",
                    "detail": {
                        "rpy_path": str(rpy_path),
                        "new": ref,
                        "replaced": replaced,
                    },
                },
            )
    return rpy_path, changed, backup


def _inject_single_font(
    game_dir: Path | str,
    lang: str,
    font_path: Path | str,
    *,
    gui_hook: bool,
    custom_font: Path | str | None,
    started: float,
    trace_id: str,
) -> dict[str, Any]:
    """单字体注入：复制字体并写入 ``game/fonts.rpy``（可选 GUI Hook）。"""

    def _duration() -> float:
        return round((time.perf_counter() - started) * 1000, 3)

    root = Path(game_dir)
    try:
        lang_code = validate_language(lang)
        project_root, game_path = resolve_game_dirs(root)
        font = Path(font_path).expanduser()
        _validate_font_file(font)
    except ToolError:
        logger.exception("单字体注入检查失败 game_dir=%s font=%s", game_dir, font_path)
        raise

    gui_template: Path | None = None
    hook_font: Path | None = None
    hook_backup_dir: str | None = None
    if gui_hook:
        try:
            hook_font = resolve_hook_font(custom_font if custom_font is not None else font)
            gui_template = gui_hook_template_path()
            _ensure_pack_targets_safe(game_path, lang_code, gui_hook=True)
            hook_backup_dir = backup_inject_targets(game_path, lang_code, gui_hook=True)
        except FontError as exc:
            recover = exc.data.get("backup_dir") if isinstance(exc.data, dict) else None
            duration_ms = _duration()
            logger.error(
                "GUI Hook 备份失败，拒绝修改 font=%s message=%s",
                font,
                exc,
                extra={
                    "event": "renpy.fonts.inject_backup_failed",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {"message": str(exc), "backup_dir": recover},
                },
            )
            return {
                "success": False,
                "mode": "single",
                "written": False,
                "partial": False,
                "gui_hook": False,
                "backup_dir": recover,
                "files": [],
                "font_files": [],
                "font_name": font.name,
                "message": str(exc),
                "duration_ms": duration_ms,
            }

    fonts_dir = game_path / FONTS_DIR_NAME
    fonts_dir.mkdir(parents=True, exist_ok=True)
    dest_font = fonts_dir / font.name
    copied = False
    try:
        if dest_font.exists():
            logger.info(
                "字体目标文件已存在，跳过复制 dest=%s",
                dest_font,
                extra={
                    "event": "renpy.fonts.copy_skip",
                    "trace_id": trace_id,
                    "detail": {"dest": str(dest_font)},
                },
            )
        else:
            data = font.read_bytes()
            atomic_write_bytes(dest_font, data)
            copied = True
            logger.info(
                "字体已复制 source=%s dest=%s bytes=%d",
                font,
                dest_font,
                len(data),
                extra={
                    "event": "renpy.fonts.copy",
                    "trace_id": trace_id,
                    "detail": {
                        "source": str(font),
                        "dest": str(dest_font),
                        "bytes": len(data),
                    },
                },
            )
        ref = f"{FONTS_DIR_NAME}/{font.name}"
        rpy_path, fonts_changed, backup = _update_fonts_rpy(project_root, game_path, ref)
    except ToolError:
        logger.exception("单字体注入失败 game_dir=%s font=%s", root, font)
        raise
    except Exception as exc:
        logger.exception("单字体注入失败 game_dir=%s font=%s", root, font)
        raise FontError(f"字体注入失败: {exc}", data={"font_path": str(font)}) from exc

    partial = False
    gui_ok: bool | None = None
    gui_info: dict[str, Any] = {}
    message = "字体注入完成"
    files: list[str] = []
    if copied:
        files.append(str(dest_font))
    if fonts_changed:
        files.append(str(rpy_path))
    if gui_hook and gui_template is not None and hook_font is not None:
        try:
            gui_info = _apply_gui_hook(game_path, lang_code, hook_font, gui_template)
            gui_ok = True
            files.extend([gui_info["font_path"], gui_info["gui_rpy"]])
        except Exception as exc:  # noqa: BLE001
            partial = True
            gui_ok = False
            message = "字体已注入，但 GUI Hook 生成失败"
            logger.exception("单字体 GUI Hook 生成失败 lang=%s: %s", lang_code, exc)
        if gui_ok:
            message = "字体注入完成，GUI Hook 已生成"
    elif not gui_hook:
        gui_ok = None

    written = bool(copied or fonts_changed)
    skipped = not written
    duration_ms = _duration()
    backup_dir = str(backup.parent) if backup is not None else hook_backup_dir
    result: dict[str, Any] = {
        "success": True,
        "mode": "single",
        "lang": lang_code,
        "written": written,
        "partial": partial,
        "gui_hook": gui_ok,
        "backup_dir": backup_dir,
        "files": sorted(set(files)) if written or gui_ok else [],
        "font_files": [str(dest_font)],
        "duration_ms": duration_ms,
        "copied": copied,
        "fonts_changed": fonts_changed,
        "skipped": skipped,
        "skipped_copy": not copied,
        "font_name": font.name,
        "rpy_path": str(rpy_path),
        "project_root": str(project_root),
        "backup": str(backup) if backup is not None else None,
        "message": message,
        **gui_info,
    }
    logger.info(
        "字体注入完成 font=%s written=%s copied=%s changed=%s skipped=%s 耗时=%.3fms",
        f"{FONTS_DIR_NAME}/{font.name}",
        written,
        copied,
        fonts_changed,
        skipped,
        duration_ms,
        extra={
            "event": "renpy.fonts.inject",
            "trace_id": trace_id,
            "duration_ms": duration_ms,
            "detail": {
                "game_dir": str(game_path),
                "font": f"{FONTS_DIR_NAME}/{font.name}",
                "written": written,
                "partial": partial,
                "gui_hook": gui_ok,
                "copied": copied,
                "fonts_changed": fonts_changed,
                "skipped": skipped,
                "rpy_path": str(rpy_path),
                "backup": str(backup) if backup is not None else None,
                "files": result["files"],
            },
        },
    )
    return result


def inject_font(
    game_dir: Path | str,
    lang: str = "schinese",
    *,
    font_path: Path | str | None = None,
    pack: str = "builtin",
    gui_hook: bool = False,
    custom_font: Path | str | None = None,
) -> dict[str, Any]:
    """注入字体：给定 ``font_path`` 走单字体注入，否则部署 ``pack`` 预置字体包。

    - ``font_path``：复制到 ``game/fonts/<name>`` 并写入/更新 ``game/fonts.rpy``。
    - ``pack="builtin"``：向 ``game/tl/<lang>/base_box`` 与 ``fonts`` 部署预置字体包。
    - ``gui_hook``：生成/更新 ``game/tl/<lang>/gui.rpy`` 并替换 TL 中 ``{font=...}`` 标签。
    - ``custom_font``：GUI Hook 使用的自定义字体，留空使用内置默认字体。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        if font_path is not None:
            return _inject_single_font(
                game_dir,
                lang,
                font_path,
                gui_hook=gui_hook,
                custom_font=custom_font,
                started=started,
                trace_id=trace_id,
            )
        if pack != "builtin":
            raise ToolError(
                "INVALID_ARGUMENT",
                f"不支持的字体包: {pack}",
                {"supported": ["builtin"]},
            )
        result = inject_font_pack(game_dir, lang, gui_hook=gui_hook, custom_font=custom_font)
        # 补齐契约要求的公共字段
        result.setdefault("mode", "pack")
        result.setdefault("duration_ms", round((time.perf_counter() - started) * 1000, 3))
        result.setdefault("files", [])
        result.setdefault("font_files", [])
        result.setdefault("backup_dir", None)
        return result


def scan_fonts(game_dir: Path | str) -> dict[str, Any]:
    """扫描脚本字体引用、字体文件与仅编译脚本数量（委托 ``font_replace``）。"""
    return _scan_fonts(game_dir)


def replace_font(game_dir: Path | str, old_ref: str, new_font_path: Path | str) -> dict[str, Any]:
    """替换脚本中的旧字体引用并复制新字体（委托 ``font_replace``）。"""
    return _replace_font(game_dir, old_ref, new_font_path)
