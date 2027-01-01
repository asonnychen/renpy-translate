"""语言入口与默认语言写入。

规则：
- ``ensure_language_entry`` 在 ``game/hook_add_change_language_entrance.rpy`` 写入语言入口 Hook：
  原样显示 ``preferences`` 屏幕并额外叠加语言列表屏幕，列出 Default 与 ``game/tl`` 下各语言，
  按钮调用 ``Language(...)`` 切换，切到其他界面时移除；同时设置
  ``preferences.skip_unseen = True``。旧版写在 ``game/tl/<lang>/language_entry.rpy`` 的孤立
  screen 会被清理。
- ``set_default_language`` 在 ``game/set_default_language_at_startup.rpy`` 写入
  ``init 1000 python: renpy.game.preferences.language = "<lang>"``（启动时生效，
  不受 ``persistent._set_preferences`` 限制）；若 ``game/options.rpy`` 已有
  ``define config.default_language`` 行，同步其值以免首次运行冲突；没有则不追加。
- 修改已有文件前先备份到 ``<游戏根>/.renpy-translate/backups/`` 并校验备份可读。
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from ..core import context, paths
from ..core.errors import ToolError
from ..core.logging import get_logger

logger = get_logger("renpy.language")

BACKUP_DIR_NAME = Path(paths.PROJECT_DIR_NAME) / "backups"
HOOK_FILE_NAME = "hook_add_change_language_entrance.rpy"
DEFAULT_SCRIPT_NAME = "set_default_language_at_startup.rpy"
# 旧版实现写在 tl/<lang>/ 下的孤立 screen 文件（不再是入口，仅用于清理）
LEGACY_ENTRY_NAME = "language_entry.rpy"
MARKER = "由 renpy-translate 生成"
LEGACY_MARKER = "由 renpy-translate 生成：语言选择入口"
LEGACY_TOOL_MARKERS = (MARKER, "由 renpy-agent-translate 生成")
OPTIONS_RPY_NAME = "options.rpy"

# 语言代码仅允许字母、数字、下划线与连字符（同时防止路径穿越）
_LANG_PATTERN = re.compile(r"^[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*$")

# 匹配 define config.default_language = "值"（保留缩进、引号、行尾注释）
_DEFAULT_LANG_PATTERN = re.compile(
    r"^(?P<prefix>\s*define\s+config\.default_language\s*=\s*)"
    r"(?P<quote>[\"'])(?P<value>.*?)(?P=quote)(?P<suffix>\s*(?:#.*)?)$"
)

# 匹配启动脚本里的 renpy.game.preferences.language = "值"
_PREFS_LANG_PATTERN = re.compile(
    r"renpy\.game\.preferences\.language\s*=\s*[\"'](?P<value>[^\"']*)[\"']"
)


def _validate_lang(lang: str) -> str:
    """校验语言代码合法性，非法则抛 ``ToolError``。"""
    if not isinstance(lang, str) or not _LANG_PATTERN.match(lang):
        raise ToolError("INVALID_ARGUMENT", f"非法语言代码: {lang!r}", {"lang": lang})
    return lang


def _resolve_game(game_dir: Path | str) -> tuple[Path, Path]:
    """解析项目根与 game 目录。"""
    root = Path(game_dir)
    if not root.exists():
        raise ToolError("GAME_DIR_NOT_FOUND", f"游戏目录不存在: {root}")
    if (root / "game").is_dir():
        return root, root / "game"
    if root.name.lower() == "game" and root.is_dir():
        return root.parent, root
    raise ToolError("GAME_SUBDIR_MISSING", f"未找到 game 目录: {root / 'game'}")


def _split_line_ending(line: str) -> tuple[str, str]:
    """把一行拆为正文与行尾（保留原始 CRLF/LF/CR）。"""
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _backup_file(game_root: Path, target: Path) -> Path:
    """把 ``target`` 备份到 ``<游戏根>/.renpy-translate/backups/`` 并校验备份可读。"""
    backup_dir = game_root / BACKUP_DIR_NAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / f"{target.name}.{stamp}-{time.time_ns() % 1_000_000_000:09d}.bak"
    original = target.read_bytes()
    shutil.copyfile(target, backup)
    try:
        copied = backup.read_bytes()
    except OSError as exc:
        raise ToolError(
            "LANGUAGE_ENTRY_FAILED",
            f"备份文件不可读，拒绝写入: {backup}",
            {"backup": str(backup)},
        ) from exc
    if copied != original:
        raise ToolError(
            "LANGUAGE_ENTRY_FAILED",
            f"备份文件内容不一致，拒绝写入: {backup}",
            {"backup": str(backup)},
        )
    logger.info(
        "已备份文件 source=%s backup=%s bytes=%d",
        target,
        backup,
        len(original),
        extra={
            "event": "renpy.language.backup",
            "detail": {"source": str(target), "backup": str(backup), "bytes": len(original)},
        },
    )
    return backup


def _atomic_write(path: Path, data: bytes) -> None:
    """原子写文件：先写 ``.tmp``，fsync 后 ``os.replace``。"""
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _render_language_hook() -> str:
    """渲染语言入口 Hook：在原偏好设置屏幕之上叠加语言列表按钮（不替换原屏幕）。

    注意：不能用 ``use preferences`` 包一层替代原屏幕，游戏自定义的偏好页签用
    ``default`` / ``SetScreenVariable`` 管理页签状态，被 use 包裹后会失效。
    这里改为原样显示 preferences，再额外 show 一个按钮屏幕，切到其他界面时移除。
    """
    return (
        f"# {MARKER}：在设置界面附加语言选择入口\n"
        "# 原样显示 preferences 并在其上叠加语言列表；重复注入不会产生重复入口。\n"
        "init 1000 python:\n"
        "    # 译文行会被 Ren'Py 视为未见文本，开启后按住 Ctrl 才能跳过未见译文\n"
        "    renpy.game.preferences.skip_unseen = True\n"
        "\n"
        "init python early hide:\n"
        "    if 'rat_original_show_screen' not in globals():\n"
        "        global rat_original_show_screen\n"
        "        rat_original_show_screen = renpy.show_screen\n"
        "        def rat_show_screen(name, *args, **kwargs):\n"
        "            if name == 'preferences':\n"
        "                rv = rat_original_show_screen(name, *args, **kwargs)\n"
        "                rat_original_show_screen('rat_language_buttons')\n"
        "                return rv\n"
        "            if name != 'rat_language_buttons':\n"
        "                try:\n"
        "                    renpy.hide_screen('rat_language_buttons')\n"
        "                except Exception:\n"
        "                    pass\n"
        "            return rat_original_show_screen(name, *args, **kwargs)\n"
        "        renpy.show_screen = rat_show_screen\n"
        "\n"
        "screen rat_language_buttons():\n"
        "    zorder 100\n"
        "    vbox:\n"
        "        align (0.99, 0.99)\n"
        "        spacing 4\n"
        '        label _("Language")\n'
        '        textbutton "Default" action Language(None)\n'
        "        python:\n"
        "            import os\n"
        "            rat_languages = []\n"
        "            rat_tl_dir = os.path.join(config.gamedir, 'tl')\n"
        "            if os.path.isdir(rat_tl_dir):\n"
        "                rat_languages = sorted(\n"
        "                    n for n in os.listdir(rat_tl_dir)\n"
        "                    if os.path.isdir(os.path.join(rat_tl_dir, n))\n"
        "                )\n"
        "        for rat_lang in rat_languages:\n"
        "            textbutton rat_lang action Language(rat_lang)\n"
    )


def _remove_legacy_entry(game_path: Path, lang: str) -> bool:
    """清理旧版写在 tl/<lang>/language_entry.rpy 的孤立 screen（只删带我们标记的文件）。"""
    removed = False
    legacy = game_path / "tl" / lang / LEGACY_ENTRY_NAME
    try:
        if legacy.is_file():
            text = legacy.read_text(encoding="utf-8", errors="replace")
            if (
                LEGACY_MARKER in text
                or "语言选择入口" in text
                and any(marker in text for marker in LEGACY_TOOL_MARKERS)
            ):
                legacy.unlink()
                removed = True
                compiled = legacy.with_name(legacy.name + "c")
                if compiled.is_file():
                    compiled.unlink()
                logger.info(
                    "已清理旧版语言入口 path=%s",
                    legacy,
                    extra={
                        "event": "renpy.language.legacy_cleanup",
                        "detail": {"path": str(legacy)},
                    },
                )
    except OSError:
        logger.warning("清理旧版语言入口失败 path=%s", legacy, exc_info=True)
    return removed


def ensure_language_entry(game_dir: Path | str, lang: str) -> dict[str, Any]:
    """在 ``game/hook_add_change_language_entrance.rpy`` 写入语言入口 Hook（幂等）。"""
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        try:
            lang_code = _validate_lang(lang)
            root, game_path = _resolve_game(game_dir)
            target = game_path / HOOK_FILE_NAME
            content = _render_language_hook().encode("utf-8")
            existed = target.is_file()
            changed = False
            created = False
            skipped = False
            backup: Path | None = None
            if existed:
                current = target.read_bytes()
                if current != content:
                    existing_text = current.decode("utf-8", errors="replace")
                    # 只更新本工具生成的同名 hook；其他自定义 hook 不覆盖
                    if any(marker in existing_text for marker in LEGACY_TOOL_MARKERS):
                        backup = _backup_file(root, target)
                        _atomic_write(target, content)
                        changed = True
                    else:
                        skipped = True
                        logger.info(
                            "检测到用户自定义语言入口 Hook，未覆盖 path=%s",
                            target,
                            extra={
                                "event": "renpy.language.entry_custom_kept",
                                "trace_id": trace_id,
                                "detail": {"path": str(target)},
                            },
                        )
            else:
                _atomic_write(target, content)
                created = True
                changed = True
            removed_legacy = _remove_legacy_entry(game_path, lang_code)
        except ToolError:
            logger.exception("写入语言入口失败 game_dir=%s lang=%s", game_dir, lang)
            raise
        except Exception as exc:
            logger.exception("写入语言入口失败 game_dir=%s lang=%s", game_dir, lang)
            raise ToolError(
                "LANGUAGE_ENTRY_FAILED",
                f"语言入口写入失败: {exc}",
                {"game_dir": str(game_dir), "lang": lang},
            ) from exc

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        result: dict[str, Any] = {
            "success": True,
            "path": str(target),
            "lang": lang_code,
            "created": created,
            "changed": changed,
            "skipped": skipped,
            "backup": str(backup) if backup is not None else None,
            "removed_legacy": removed_legacy,
            "duration_ms": duration_ms,
        }
        logger.info(
            "写入语言入口完成 path=%s created=%s changed=%s removed_legacy=%s 耗时=%.3fms",
            target,
            created,
            changed,
            removed_legacy,
            duration_ms,
            extra={
                "event": "renpy.language.entry_create" if changed else "renpy.language.entry_skip",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    "path": str(target),
                    "lang": lang_code,
                    "created": created,
                    "changed": changed,
                    "skipped": skipped,
                    "removed_legacy": removed_legacy,
                    "backup": str(backup) if backup is not None else None,
                },
            },
        )
        return result


def _render_default_script(lang: str) -> str:
    """渲染默认语言启动脚本：在 init 1000 设置 preferences.language。"""
    return (
        f"# {MARKER}：启动时把界面语言设为 {lang}\n"
        "init 1000 python:\n"
        f'    renpy.game.preferences.language = "{lang}"\n'
    )


def _read_previous_language(script: Path, options: Path) -> str | None:
    """从已有启动脚本（优先）或 options.rpy 的 default_language 读取旧值。"""
    if script.is_file():
        try:
            text = script.read_text(encoding="utf-8-sig")
            match = _PREFS_LANG_PATTERN.search(text)
            if match:
                return match.group("value")
        except OSError:
            pass
    if options.is_file():
        try:
            text = options.read_text(encoding="utf-8-sig")
            for line in text.splitlines():
                match = _DEFAULT_LANG_PATTERN.match(line)
                if match:
                    return match.group("value")
        except OSError:
            pass
    return None


def _sync_options_default_language(
    root: Path, options: Path, lang: str
) -> tuple[bool, Path | None]:
    """若 options.rpy 已有 define config.default_language 行，同步为 lang（改前备份）。"""
    if not options.is_file():
        return False, None
    raw = options.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        logger.warning("options.rpy 不是合法 UTF-8，跳过同步 path=%s", options)
        return False, None
    lines = text.splitlines(keepends=True)
    changed = False
    new_lines: list[str] = []
    for line in lines:
        body, line_ending = _split_line_ending(line)
        match = _DEFAULT_LANG_PATTERN.match(body)
        if match and match.group("value") != lang:
            quote = match.group("quote")
            new_lines.append(
                f"{match.group('prefix')}{quote}{lang}{quote}{match.group('suffix')}{line_ending}"
            )
            changed = True
        else:
            new_lines.append(line)
    if not changed:
        return False, None
    options_backup = _backup_file(root, options)
    new_bytes = "".join(new_lines).encode("utf-8")
    if has_bom:
        new_bytes = b"\xef\xbb\xbf" + new_bytes
    _atomic_write(options, new_bytes)
    logger.info(
        "已同步 options.rpy default_language path=%s backup=%s bytes=%d",
        options,
        options_backup,
        len(new_bytes),
        extra={
            "event": "renpy.language.options_sync",
            "detail": {
                "path": str(options),
                "backup": str(options_backup),
                "bytes": len(new_bytes),
                "lang": lang,
            },
        },
    )
    return True, options_backup


def set_default_language(game_dir: Path | str, lang: str) -> dict[str, Any]:
    """写入 ``game/set_default_language_at_startup.rpy`` 让启动时切换默认语言。

    - 每次启动执行 ``init 1000 python: renpy.game.preferences.language = "<lang>"``，
      对已有存档/持久化偏好的玩家同样生效（``config.default_language`` 只在首次运行生效）。
    - 若 ``game/options.rpy`` 已有 ``define config.default_language`` 行，同步其值；没有则不追加。
    - 修改已有文件前先备份到 ``.renpy-translate/backups/``，返回里回传旧值。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        backup: Path | None = None
        options_backup: Path | None = None
        options_synced = False
        try:
            lang_code = _validate_lang(lang)
            root, game_path = _resolve_game(game_dir)
            target = game_path / DEFAULT_SCRIPT_NAME
            options = game_path / OPTIONS_RPY_NAME
            existed = target.is_file()
            previous = _read_previous_language(target, options)
            content = _render_default_script(lang_code).encode("utf-8")
            changed = False
            if existed:
                current = target.read_bytes()
                if current != content:
                    backup = _backup_file(root, target)
                    _atomic_write(target, content)
                    changed = True
            else:
                _atomic_write(target, content)
                changed = True
            options_changed, options_backup = _sync_options_default_language(
                root, options, lang_code
            )
            if options_changed:
                options_synced = True
                changed = True
                if backup is None:
                    backup = options_backup
        except ToolError:
            logger.exception("写入默认语言失败 game_dir=%s lang=%s", game_dir, lang)
            raise
        except Exception as exc:
            logger.exception("写入默认语言失败 game_dir=%s lang=%s", game_dir, lang)
            raise ToolError(
                "LANGUAGE_ENTRY_FAILED",
                f"默认语言写入失败: {exc}",
                {"game_dir": str(game_dir), "lang": lang},
            ) from exc

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        changed_files = [str(target)]
        if options_synced:
            changed_files.append(str(options))
        result: dict[str, Any] = {
            "success": True,
            "path": str(target),
            "lang": lang_code,
            "changed": changed,
            "created": not existed,
            "previous": previous,
            "old_value": previous,
            "backup": str(backup) if backup is not None else None,
            "backups": [str(path) for path in (backup, options_backup) if path is not None],
            "options_synced": options_synced,
            "options_path": str(options) if options_synced else None,
            "options_backup": str(options_backup) if options_backup is not None else None,
            "changed_files": changed_files if changed else [],
            "duration_ms": duration_ms,
        }
        logger.info(
            "写入默认语言完成 path=%s lang=%s changed=%s previous=%s options_synced=%s 耗时=%.3fms",
            target,
            lang_code,
            changed,
            previous,
            options_synced,
            duration_ms,
            extra={
                "event": "renpy.language.default_set",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    "path": str(target),
                    "lang": lang_code,
                    "changed": changed,
                    "created": not existed,
                    "previous": previous,
                    "options_synced": options_synced,
                    "backup": str(backup) if backup is not None else None,
                },
            },
        )
        return result


__all__ = [
    "BACKUP_DIR_NAME",
    "DEFAULT_SCRIPT_NAME",
    "HOOK_FILE_NAME",
    "LEGACY_ENTRY_NAME",
    "LEGACY_MARKER",
    "MARKER",
    "OPTIONS_RPY_NAME",
    "ensure_language_entry",
    "set_default_language",
]
