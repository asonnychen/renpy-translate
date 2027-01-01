"""字体扫描与一键替换：备份、原子写、失败回滚与仅编译脚本统计。"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from ..core import context
from ..core.errors import ToolError
from ..core.logging import get_logger
from .font_pack import (
    BACKUP_DIR_NAME,
    BUILTIN_GUI_FONT_NAME,
    FontError,
    _is_link,
    _within,
    atomic_write_bytes,
    backup_storage_rel,
    resolve_game_dirs,
    resource_root,
    unique_backup_dir,
)
from .font_refs import (
    COMPILED_SCRIPT_SUFFIXES,
    FONT_EXTENSIONS,
    SOURCE_SCRIPT_SUFFIXES,
    extract_font_refs,
    font_ref_key,
    normalize_font_ref,
    replace_font_refs,
)

logger = get_logger("renpy.fonts.replace")

MAX_BACKUPS = 3


def _iter_game_files(
    game: Path,
    suffixes: frozenset[str] | tuple[str, ...],
) -> list[Path]:
    """遍历 game 目录收集指定后缀文件：跳过 fonts_backup 与链接子树。"""
    wanted = {suffix.lower() for suffix in suffixes}
    found: list[Path] = []
    for current, dirnames, filenames in os.walk(game, followlinks=False):
        base = Path(current)
        kept: list[str] = []
        for name in dirnames:
            if name.casefold() == BACKUP_DIR_NAME.casefold():
                continue
            child = base / name
            if _is_link(child):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            if Path(name).suffix.lower() not in wanted:
                continue
            child = base / name
            if _is_link(child) or not child.is_file():
                continue
            found.append(child)
    found.sort(key=lambda p: p.relative_to(game).as_posix().lower())
    return found


def _summarize_sources(
    source_files: list[Path],
    compiled_files: list[Path],
) -> dict[str, int]:
    """按同目录同文件名配对统计源码与仅编译脚本数量。"""
    source_stems: dict[str, dict[str, set[str]]] = {".rpy": {}, ".rpym": {}}
    for path in source_files:
        suffix = path.suffix.casefold()
        parent = os.path.normcase(str(path.parent))
        source_stems.setdefault(suffix, {}).setdefault(parent, set()).add(path.stem.casefold())
    compiled_only = 0
    for path in compiled_files:
        suffix = path.suffix.casefold()
        source_suffix = ".rpy" if suffix == ".rpyc" else ".rpym"
        parent = os.path.normcase(str(path.parent))
        paired = source_stems.get(source_suffix, {}).get(parent, set())
        if path.stem.casefold() not in paired:
            compiled_only += 1
    return {
        "source_script_count": len(source_files),
        "compiled_script_count": len(compiled_files),
        "compiled_only": compiled_only,
    }


def scan_fonts(game_dir: Path | str) -> dict[str, Any]:
    """只读扫描脚本字体引用、字体文件与仅编译脚本数量。

    返回 ``{"script_refs":[...],"font_files":[...],"compiled_only":n}``。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        try:
            _project_root, game = resolve_game_dirs(game_dir)
        except ToolError:
            logger.exception("字体扫描失败 game_dir=%s", game_dir)
            raise
        source_files = _iter_game_files(game, SOURCE_SCRIPT_SUFFIXES)
        compiled_files = _iter_game_files(game, COMPILED_SCRIPT_SUFFIXES)
        font_paths = _iter_game_files(game, FONT_EXTENSIONS)
        refs: set[str] = set()
        for path in source_files:
            try:
                content = path.read_bytes().decode("utf-8-sig", errors="ignore")
            except OSError:
                logger.warning("读取脚本失败，已跳过 path=%s", path, exc_info=True)
                continue
            refs.update(extract_font_refs(content))
        script_refs = sorted(refs)
        font_files = [path.relative_to(game).as_posix() for path in font_paths]
        summary = _summarize_sources(source_files, compiled_files)
        compiled_only = summary["compiled_only"]
        result: dict[str, Any] = {
            "script_refs": script_refs,
            "font_files": font_files,
            "compiled_only": compiled_only,
        }
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        logger.info(
            "字体扫描完成 refs=%d files=%d compiled_only=%d 耗时=%.3fms",
            len(script_refs),
            len(font_files),
            compiled_only,
            duration_ms,
            extra={
                "event": "renpy.fonts.scan",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    "game_dir": str(game),
                    "script_refs": len(script_refs),
                    "font_files": len(font_files),
                    "compiled_only": compiled_only,
                },
            },
        )
        return result


def _ensure_replace_targets_safe(game: Path) -> None:
    """一键替换写前路径安全检查：拒绝 game 树内符号链接/目录联接。"""
    fonts_dir = game / "fonts"
    if _is_link(fonts_dir):
        raise FontError("game/fonts 是符号链接或目录联接，拒绝写入")
    if fonts_dir.exists() and not fonts_dir.is_dir():
        raise FontError("game/fonts 不是目录")
    backup_root = game / BACKUP_DIR_NAME
    if _is_link(backup_root):
        raise FontError("fonts_backup 是符号链接或目录联接，拒绝写入")
    if backup_root.exists():
        if not backup_root.is_dir():
            raise FontError("fonts_backup 不是目录")
        if not _within(game, backup_root):
            raise FontError("fonts_backup 越出游戏目录")
    for current, dirnames, filenames in os.walk(game, followlinks=False):
        base = Path(current)
        try:
            rel_parts = base.relative_to(game).parts
        except ValueError:
            raise FontError("游戏目录遍历越界") from None
        if rel_parts and rel_parts[0].casefold() == BACKUP_DIR_NAME.casefold():
            dirnames[:] = []
            continue
        dirnames[:] = [name for name in dirnames if name.casefold() != BACKUP_DIR_NAME.casefold()]
        for name in (*dirnames, *filenames):
            child = base / name
            if _is_link(child):
                raise FontError("游戏目录内存在符号链接或目录联接，拒绝写入")
            if not _within(game, child):
                raise FontError("游戏目录通过符号链接或目录联接越出边界")


def _resolve_new_font(new_font: Path | str | None) -> Path:
    """解析替换用的新字体：留空回落内置 SourceHanSansLite.ttf，显式路径按原校验。"""
    raw_font = str(new_font or "").strip()
    if not raw_font:
        builtin = resource_root() / "fonts" / BUILTIN_GUI_FONT_NAME
        if not builtin.is_file():
            raise FontError("未找到内置字体", code="FONT_NOT_FOUND")
        return builtin
    font_path = Path(raw_font).expanduser()
    if font_path.suffix.lower() not in FONT_EXTENSIONS:
        raise FontError("不支持的字体格式，仅支持 .ttf/.otf/.ttc/.otc", code="INVALID_ARGUMENT")
    if not font_path.is_file():
        raise FontError(f"字体文件不存在: {font_path}", code="FONT_NOT_FOUND")
    try:
        with open(font_path, "rb") as fh:
            fh.read(1)
    except OSError as exc:
        raise FontError(f"字体文件不可读: {font_path}", code="FONT_NOT_FOUND") from exc
    return font_path


def _restore_backup(game: Path, backup_name: str) -> tuple[bool, str]:
    """按备份清单恢复脚本与字体；不完整时如实返回失败与原因。"""
    backup_dir = game / BACKUP_DIR_NAME / backup_name
    if not backup_dir.is_dir():
        return False, f"备份目录不存在: {backup_name}"
    manifest_path = backup_dir / "fonts_manifest.json"
    if not manifest_path.is_file():
        return False, "备份清单不存在"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return False, f"备份清单损坏: {exc}"
    files = manifest.get("files") or []
    if not files:
        return False, "备份清单为空，无法恢复"
    restored_count = 0
    errors: list[str] = []
    manifest_incomplete = str(manifest.get("status") or "").lower() == "failed" or bool(
        manifest.get("errors")
    )
    for info in files:
        rel_path = info.get("rel_path") if isinstance(info, dict) else None
        if not rel_path:
            errors.append("清单项缺少 rel_path")
            continue
        storage_rel = info.get("storage_rel") or backup_storage_rel(Path(rel_path)).as_posix()
        backup_path = backup_dir / "original" / storage_rel
        if not backup_path.is_file():
            errors.append(f"缺失: {rel_path}")
            continue
        target = game / rel_path
        if not _within(game, target):
            errors.append(f"路径越界: {rel_path}")
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(target, backup_path.read_bytes())
            restored_count += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{rel_path}: {exc}")
    if errors or manifest_incomplete:
        reason = errors[0] if errors else "备份清单标记为不完整"
        return (
            False,
            f"部分恢复（{restored_count}/{len(files)}）：{reason}；备份路径保留: {backup_dir}",
        )
    return True, f"恢复完成，共 {restored_count} 个文件"


def _cleanup_old_backups(backup_root: Path, keep: int = MAX_BACKUPS) -> None:
    """只保留最近 keep 份成功备份（按目录名倒序）。"""
    if not backup_root.is_dir():
        return
    backup_dirs = sorted(
        [
            item
            for item in backup_root.iterdir()
            if item.is_dir() and item.name.startswith("backup_") and not _is_link(item)
        ],
        key=lambda item: item.name,
        reverse=True,
    )
    for old in backup_dirs[keep:]:
        try:
            shutil.rmtree(old)
            logger.info(
                "清理旧字体备份: %s",
                old.name,
                extra={"event": "renpy.fonts.replace.backup_cleanup", "detail": {"name": old.name}},
            )
        except OSError:
            logger.warning("清理旧字体备份失败: %s", old, exc_info=True)


def replace_font(
    game_dir: Path | str,
    old_ref: str,
    new_font_path: Path | str | None,
) -> dict[str, Any]:
    """把脚本中命中的旧字体引用替换为 ``fonts/<新字体名>``，并复制新字体。

    失败时自动从备份恢复并删除本次新建字体；恢复不完整时如实返回
    ``restored=False`` 与 ``font_residue``。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        try:
            project_root, game = resolve_game_dirs(game_dir)
            old_text = str(old_ref or "").strip()
            if not old_text:
                raise FontError("缺少要替换的原字体引用", code="INVALID_ARGUMENT")
            font_path = _resolve_new_font(new_font_path)
            _ensure_replace_targets_safe(game)
        except ToolError:
            logger.exception("字体替换写前检查失败 game_dir=%s old_ref=%s", game_dir, old_ref)
            raise

        dest_name = font_path.name
        target_ref = f"fonts/{dest_name}"
        target_key = font_ref_key(target_ref)
        old_key = font_ref_key(old_text)
        if old_key == target_key:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            result = _base_result(
                game=game,
                project_root=project_root,
                font_path=font_path,
                old_ref=old_text,
                dest_name=dest_name,
                duration_ms=duration_ms,
            )
            result.update(
                {
                    "success": True,
                    "written": False,
                    "partial": False,
                    "message": "新旧字体引用相同，无需替换",
                }
            )
            logger.info("字体替换跳过：新旧引用相同 old=%s", old_text)
            return result

        original_keys = {old_key}
        source_files = _iter_game_files(game, SOURCE_SCRIPT_SUFFIXES)
        compiled_files = _iter_game_files(game, COMPILED_SCRIPT_SUFFIXES)
        font_files = _iter_game_files(game, FONT_EXTENSIONS)
        summary = _summarize_sources(source_files, compiled_files)
        compiled_only = summary["compiled_only"]
        warnings: list[str] = []
        if compiled_only:
            warnings.append(
                f"检测到 {compiled_only} 个仅有编译脚本的文件"
                "（.rpyc/.rpymc），不会参与替换，请先反编译"
            )

        state: dict[str, Any] = {
            "backup_name": "",
            "backup_dir": None,
            "manifest_path": None,
            "replaced_files": 0,
            "replaced_count": 0,
            "failed_files": [],
            "scripts_written": False,
            "font_copied": False,
            "font_created": False,
            "font_residue": None,
            "restored": None,
        }
        font_dest = str(game / "fonts" / dest_name)

        def _make_result(
            *,
            success: bool,
            written: bool,
            partial: bool,
            message: str,
            files: list[str] | None = None,
        ) -> dict[str, Any]:
            payload = _base_result(
                game=game,
                project_root=project_root,
                font_path=font_path,
                old_ref=old_text,
                dest_name=dest_name,
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
            )
            payload.update(
                {
                    "success": success,
                    "written": written,
                    "partial": partial,
                    "message": message,
                    "backup_dir": state["backup_dir"],
                    "backup_path": state["backup_dir"],
                    "backup_name": state["backup_name"],
                    "manifest_path": state["manifest_path"],
                    "replaced_files": state["replaced_files"],
                    "replaced_count": state["replaced_count"],
                    "failed_files": list(state["failed_files"]),
                    "font_copied": state["font_copied"],
                    "font_created": state["font_created"],
                    "font_dest": font_dest,
                    "scripts_written": state["scripts_written"],
                    "font_residue": state["font_residue"],
                    "restored": state["restored"],
                    "files": files or [],
                    "compiled_only": compiled_only,
                    "warnings": warnings,
                }
            )
            return payload

        # 先只读规划每个脚本的替换结果；读失败在备份与写入前中止
        planned: list[tuple[Path, bytes, int]] = []
        for script in source_files:
            rel = script.relative_to(game).as_posix()
            try:
                raw = script.read_bytes()
            except OSError as exc:
                message = f"检查待替换脚本失败 {rel}: {exc}"
                result = _make_result(success=False, written=False, partial=False, message=message)
                logger.error(message, extra={"event": "renpy.fonts.replace.read_failed"})
                return result
            has_bom = raw.startswith(b"\xef\xbb\xbf")
            text = raw.decode("utf-8", errors="surrogateescape")
            if has_bom and text.startswith("\ufeff"):
                text = text[1:]
            new_text, count = replace_font_refs(text, original_keys, target_ref)
            if count <= 0:
                continue
            new_bytes = new_text.encode("utf-8", errors="surrogateescape")
            if has_bom:
                new_bytes = b"\xef\xbb\xbf" + new_bytes
            planned.append((script, new_bytes, count))

        # 1. 备份即将修改的脚本与已有字体
        files_to_backup: dict[str, Path] = {}
        for path in font_files:
            files_to_backup[path.relative_to(game).as_posix()] = path
        for script, _bytes, _count in planned:
            files_to_backup[script.relative_to(game).as_posix()] = script
        if files_to_backup:
            try:
                backup_root = game / BACKUP_DIR_NAME
                backup_root.mkdir(parents=True, exist_ok=True)
                backup_dir = unique_backup_dir(backup_root, "backup")
                state["backup_name"] = backup_dir.name
                state["backup_dir"] = str(backup_dir)
                backup_dir.mkdir(parents=True, exist_ok=True)
                timestamp = backup_dir.name.removeprefix("backup_")
                entries: list[dict[str, Any]] = []
                copy_errors: list[str] = []
                for rel_path, abs_path in sorted(files_to_backup.items()):
                    storage_rel = backup_storage_rel(Path(rel_path)).as_posix()
                    dest = backup_dir / "original" / storage_rel
                    try:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(abs_path, dest)
                        entries.append(
                            {
                                "rel_path": rel_path,
                                "storage_rel": storage_rel,
                                "original_path": str(abs_path),
                                "backup_path": str(dest),
                                "size": abs_path.stat().st_size,
                            }
                        )
                    except Exception as exc:  # noqa: BLE001
                        copy_errors.append(f"{rel_path}: {exc}")
                logger.info(
                    "字体替换备份完成 dir=%s files=%d errors=%d",
                    backup_dir,
                    len(entries),
                    len(copy_errors),
                    extra={
                        "event": "renpy.fonts.replace.backup",
                        "trace_id": trace_id,
                        "detail": {
                            "backup_dir": str(backup_dir),
                            "file_count": len(entries),
                            "errors": copy_errors,
                        },
                    },
                )
                manifest = {
                    "timestamp": timestamp,
                    "source_font": str(font_path),
                    "old_ref": old_text,
                    "game_dir": str(game),
                    "files": entries,
                    "status": "failed" if copy_errors else "success",
                    "errors": copy_errors,
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                manifest_path = backup_dir / "fonts_manifest.json"
                state["manifest_path"] = str(manifest_path)
                try:
                    manifest_path.write_text(
                        json.dumps(manifest, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except Exception:  # noqa: BLE001
                    message = f"备份清单写入失败，可恢复路径: {backup_dir}"
                    logger.exception(message)
                    return _make_result(
                        success=False, written=False, partial=False, message=message
                    )
                if copy_errors:
                    message = f"备份失败（{len(copy_errors)} 个文件），可恢复路径: {backup_dir}"
                    logger.error(message)
                    return _make_result(
                        success=False, written=False, partial=False, message=message
                    )
            except Exception as exc:  # noqa: BLE001
                if state["backup_dir"]:
                    message = f"{exc}；可恢复路径: {state['backup_dir']}"
                else:
                    message = f"备份失败: {exc}"
                logger.exception(message)
                return _make_result(success=False, written=False, partial=False, message=message)

        new_data: bytes | None = None

        def _remove_created_font() -> bool:
            """删除本次新建的字体；失败时记录残留路径。"""
            if not state["font_created"]:
                return True
            dest = Path(font_dest)
            if not dest.is_file():
                state["font_created"] = False
                return True
            try:
                dest.unlink()
                state["font_copied"] = False
                state["font_created"] = False
                return True
            except OSError:
                state["font_residue"] = str(dest)
                return False

        def _detect_residue() -> str | None:
            """恢复失败时判断新字体是否仍残留在目标位置。"""
            dest = Path(font_dest)
            if not dest.is_file():
                return None
            if new_data is not None:
                try:
                    if dest.read_bytes() == new_data:
                        return str(dest)
                except OSError:
                    return str(dest)
            return None

        def _failure_after_backup(message: str) -> dict[str, Any]:
            restore_ok = False
            restore_msg = ""
            if state["backup_name"]:
                restore_ok, restore_msg = _restore_backup(game, state["backup_name"])
            else:
                restore_msg = "未创建备份"
            # 无论恢复是否成功，都尝试删除本次新建的字体
            if state["font_created"]:
                if not _remove_created_font():
                    state["font_residue"] = state["font_residue"] or font_dest
            scripts_touched = bool(state["scripts_written"] or state["replaced_files"] > 0)
            font_clean = state["font_residue"] is None
            if restore_ok and font_clean:
                state["restored"] = True
                partial = bool(state["failed_files"])
                final_message = f"{message}；已从备份完整恢复：{restore_msg}"
                logger.info(
                    "字体替换失败已完整恢复: %s",
                    final_message,
                    extra={
                        "event": "renpy.fonts.replace.restored",
                        "trace_id": trace_id,
                        "detail": {
                            "backup_dir": state["backup_dir"],
                            "failed_files": state["failed_files"],
                            "message": final_message,
                        },
                    },
                )
                return _make_result(
                    success=False,
                    written=False,
                    partial=partial,
                    message=final_message,
                )
            if restore_ok and not font_clean:
                state["restored"] = False
                residue = state["font_residue"] or font_dest
                state["font_residue"] = residue
                final_message = (
                    f"{message}；脚本已从备份恢复，但新字体仍残留: {residue}；"
                    f"备份路径: fonts_backup/{state['backup_name']}"
                )
                return _make_result(
                    success=False, written=True, partial=True, message=final_message
                )
            state["restored"] = False
            residue = state["font_residue"] or _detect_residue()
            state["font_residue"] = residue
            if state["backup_name"]:
                final_message = (
                    f"{message}；自动恢复未成功（{restore_msg}），"
                    f"请手动从 fonts_backup/{state['backup_name']} 恢复"
                )
                if residue:
                    final_message += f"；新字体残留: {residue}"
                return _make_result(
                    success=False, written=True, partial=True, message=final_message
                )
            written = bool(scripts_touched or state["font_copied"])
            partial = bool(scripts_touched or state["font_copied"] or state["failed_files"])
            if residue:
                final_message = f"{message}；新字体可能残留: {residue}"
            else:
                final_message = message
            return _make_result(
                success=False,
                written=written,
                partial=partial,
                message=final_message,
            )

        # 2. 复制新字体到 game/fonts（内容一致或源已在目标则跳过）
        fonts_dir = game / "fonts"
        dest = fonts_dir / dest_name
        existed_before = dest.is_file()
        already_in_place = False
        if existed_before:
            try:
                already_in_place = font_path.resolve() == dest.resolve()
            except OSError:
                already_in_place = False
        try:
            new_data = font_path.read_bytes()
            if not already_in_place:
                fonts_dir.mkdir(parents=True, exist_ok=True)
                same_content = False
                if dest.is_file():
                    try:
                        same_content = dest.read_bytes() == new_data
                    except OSError:
                        same_content = False
                if not same_content:
                    logger.info(
                        "写入新字体 path=%s bytes=%d source=%s",
                        dest,
                        len(new_data),
                        font_path,
                        extra={
                            "event": "renpy.fonts.replace.font_write",
                            "trace_id": trace_id,
                            "detail": {
                                "path": str(dest),
                                "bytes": len(new_data),
                                "source": str(font_path),
                            },
                        },
                    )
                    atomic_write_bytes(dest, new_data)
                    state["font_copied"] = True
                    state["font_created"] = not existed_before
        except Exception as exc:  # noqa: BLE001
            message = f"复制字体文件失败: {exc}"
            logger.exception(message)
            logger.exception("字体替换失败，开始回滚")
            return _failure_after_backup(message)

        # 3. 逐文件原子写回；单文件失败记入 failed_files 并触发回滚
        for script, new_bytes, count in planned:
            rel = script.relative_to(game).as_posix()
            try:
                atomic_write_bytes(script, new_bytes)
                state["replaced_files"] += 1
                state["replaced_count"] += count
                logger.info(
                    "字体引用替换写入 path=%s count=%d bytes=%d",
                    rel,
                    count,
                    len(new_bytes),
                    extra={
                        "event": "renpy.fonts.replace.write",
                        "trace_id": trace_id,
                        "detail": {"path": rel, "count": count, "bytes": len(new_bytes)},
                    },
                )
            except Exception as exc:  # noqa: BLE001
                state["failed_files"].append(rel)
                logger.exception("替换字体失败 %s: %s", rel, exc)
        state["scripts_written"] = state["replaced_files"] > 0

        if state["failed_files"]:
            message = (
                f"部分替换失败：成功 {state['replaced_files']} 个文件/"
                f"{state['replaced_count']} 处，失败 {len(state['failed_files'])} 个"
                f"（{state['failed_files'][0]}）"
            )
            logger.error(message)
            return _failure_after_backup(message)

        # 4. 成功：只保留最近 3 份备份
        if state["backup_name"]:
            _cleanup_old_backups(game / BACKUP_DIR_NAME, MAX_BACKUPS)

        written = bool(
            state["font_copied"]
            or state["scripts_written"]
            or state["replaced_files"] > 0
            or state["replaced_count"] > 0
        )
        if written:
            message = (
                f"字体替换完成：修改 {state['replaced_files']} 个文件，"
                f"共 {state['replaced_count']} 处"
                + (f"；备份：{state['backup_name']}" if state["backup_name"] else "")
            )
        else:
            message = "没有需要替换的字体引用"
        if compiled_only:
            message += f"；另有 {compiled_only} 个仅有编译脚本的文件未修改，请先反编译"
        files = [str(script) for script, _b, _c in planned]
        if state["font_copied"]:
            files.append(font_dest)
        result = _make_result(
            success=True, written=written, partial=False, message=message, files=files
        )
        duration_ms = result["duration_ms"]
        logger.info(
            "字体替换完成 files=%d count=%d backup=%s written=%s 耗时=%.3fms",
            state["replaced_files"],
            state["replaced_count"],
            state["backup_name"] or "-",
            written,
            duration_ms,
            extra={
                "event": "renpy.fonts.replace",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    "game_dir": str(game),
                    "old_ref": old_text,
                    "new_font": str(font_path),
                    "replaced_files": state["replaced_files"],
                    "replaced_count": state["replaced_count"],
                    "backup_dir": state["backup_dir"],
                    "written": written,
                    "compiled_only": compiled_only,
                },
            },
        )
        return result


def _base_result(
    *,
    game: Path,
    project_root: Path,
    font_path: Path,
    old_ref: str,
    dest_name: str,
    duration_ms: float,
) -> dict[str, Any]:
    """组装替换结果的基础字段（所有分支共用）。"""
    return {
        "game_dir": str(game),
        "project_root": str(project_root),
        "old_ref": old_ref,
        "new_font": str(font_path),
        "font_name": dest_name,
        "font_dest": str(game / "fonts" / dest_name),
        "duration_ms": duration_ms,
    }


__all__ = ["MAX_BACKUPS", "normalize_font_ref", "replace_font", "scan_fonts"]
