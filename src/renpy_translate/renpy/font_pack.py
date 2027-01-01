"""预置字体包注入：base_box 模板合并、字体部署、备份与可选 GUI Hook。

与 ``renpy/fonts.py`` 的单字体注入并存：
- ``inject_font_pack`` 面向翻译语言部署 ``game/tl/<lang>/base_box`` 与 ``fonts``；
- 写前完成资源、字体源、目标路径安全与冲突预检，任何冲突都零写入；
- 写入前备份已有 ``game/tl/<lang>``（开启 GUI Hook 时额外备份 ``game/fonts``），
  备份树内的脚本统一以 ``.bak`` 落盘，避免被 Ren'Py 加载；
- 写入使用事务提交（临时备份 + 同目录临时文件 + ``os.replace``），失败自动回滚。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core import context
from ..core.errors import ToolError
from ..core.logging import get_logger
from .font_refs import (
    FONT_EXTENSIONS,
    SCRIPT_SUFFIXES,
    normalize_font_ref,
    replace_inline_font_tags,
)

logger = get_logger("renpy.fonts.pack")

BACKUP_DIR_NAME = "fonts_backup"
GUI_HOOK_TEMPLATE_NAME = "font_gui_hook.rpy"
BUILTIN_GUI_FONT_NAME = "SourceHanSansLite.ttf"
MANAGED_BASE_NAMES: tuple[str, ...] = ("common_box.rpy", "screens_box.rpy", "style_box.rpy")
_REPARSE_POINT = 0x400
_LANGUAGE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER_PATTERN = re.compile(
    r"^translate\s+([A-Za-z_][A-Za-z0-9_]*)\s+(strings|[A-Za-z_][A-Za-z0-9_]*)\s*:\s*(?:#.*)?$"
)
_STRING_PAIR_PATTERN = re.compile(
    r"""^\s*(old|new)\s+("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*(?:#.*)?$"""
)
_NON_LABEL_BLOCKS = frozenset({"python", "style", "default"})
_TAG_OPEN_PATTERNS: tuple[str, ...] = ('old _p("""', "old _p('''")
# 仓库根目录：src/renpy_translate/renpy/font_pack.py 向上 3 层
_RESOURCES_ROOT = Path(__file__).resolve().parents[3] / "resources"


class FontError(ToolError):
    """字体工具业务错误：默认错误码 ``FONT_INJECT_FAILED``。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "FONT_INJECT_FAILED",
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, message, data)


class TransactionError(FontError):
    """事务提交失败：记录回滚是否完整及可恢复的临时备份路径。"""

    def __init__(
        self,
        message: str,
        *,
        rollback_failed: bool = False,
        backup_path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.rollback_failed = rollback_failed
        self.backup_path = backup_path


# --------------------------------------------------------------------------- 通用工具


def _is_link(path: Path) -> bool:
    """判断路径是否为符号链接或 Windows 目录联接。"""
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0) or 0
    return bool(attributes & _REPARSE_POINT)


def _within(root: Path, path: Path) -> bool:
    """真实路径是否仍位于 root 内。"""
    try:
        root_real = Path(os.path.normcase(os.path.abspath(root.resolve(strict=False))))
        real = Path(os.path.normcase(os.path.abspath(path.resolve(strict=False))))
    except OSError:
        return False
    return real == root_real or real.is_relative_to(root_real)


def validate_language(language: str) -> str:
    """校验翻译语言名：必须是合法标识符，防止路径穿越。"""
    text = str(language or "").strip()
    if not _LANGUAGE_PATTERN.match(text) or not text.isidentifier():
        raise FontError(f"非法语言代码: {language!r}", code="INVALID_ARGUMENT")
    return text


def resolve_game_dirs(game_dir: Path | str) -> tuple[Path, Path]:
    """解析项目根与 game 目录；支持传项目根或 game 目录本身。"""
    root = Path(game_dir)
    if not root.exists():
        raise ToolError("GAME_DIR_NOT_FOUND", f"游戏目录不存在: {root}")
    if (root / "game").is_dir():
        return root, root / "game"
    if root.name.lower() == "game" and root.is_dir():
        return root.parent, root
    raise ToolError(
        "GAME_SUBDIR_MISSING",
        f"未找到 game 目录: {root / 'game'}",
        {"game_dir": str(root)},
    )


def resource_root() -> Path:
    """本地内置资源目录（``resources/``）。"""
    return _RESOURCES_ROOT


def require_pack_resources() -> tuple[Path, Path]:
    """返回 ``(base_box 模板目录, fonts 字体目录)``；缺失时抛出中文错误。"""
    root = resource_root()
    base_src = root / "base_box"
    fonts_src = root / "fonts"
    if not base_src.is_dir():
        raise FontError("资源缺失: base_box", code="DEPENDENCY_MISSING")
    if not fonts_src.is_dir():
        raise FontError("资源缺失: fonts", code="DEPENDENCY_MISSING")
    return base_src, fonts_src


def gui_hook_template_path() -> Path:
    """GUI Hook 模板路径。"""
    path = resource_root() / "templates" / GUI_HOOK_TEMPLATE_NAME
    if not path.is_file():
        raise FontError(f"模板文件不存在: {path}", code="DEPENDENCY_MISSING")
    return path


def resolve_hook_font(custom_font: str | Path | None) -> Path:
    """解析 GUI Hook 字体源：自定义字体或内置 SourceHanSansLite。"""
    text = str(custom_font or "").strip()
    if text:
        path = Path(text).expanduser()
        if path.suffix.lower() not in FONT_EXTENSIONS:
            raise FontError(
                "自定义字体扩展名无效，仅支持 .ttf/.otf/.ttc/.otc",
                code="INVALID_ARGUMENT",
            )
        if not path.is_file():
            raise FontError("自定义字体文件不存在", code="FONT_NOT_FOUND")
        return path
    builtin = resource_root() / "fonts" / BUILTIN_GUI_FONT_NAME
    if not builtin.is_file():
        raise FontError("未找到内置字体", code="FONT_NOT_FOUND")
    return builtin


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """同目录临时文件 + fsync + os.replace 原子写入。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            try:
                shutil.copymode(path, temp)
            except OSError:
                pass
        os.replace(temp, path)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def unique_backup_dir(root: Path, prefix: str) -> Path:
    """生成唯一备份目录名（同一秒内追加序号）。"""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    candidate = root / f"{prefix}_{stamp}"
    counter = 1
    while candidate.exists() or _is_link(candidate):
        candidate = root / f"{prefix}_{stamp}_{counter}"
        counter += 1
    return candidate


def backup_storage_rel(rel: Path) -> Path:
    """备份树内脚本统一加 ``.bak`` 后缀，防止 Ren'Py 加载备份脚本。"""
    if rel.suffix.lower() in SCRIPT_SUFFIXES:
        return rel.with_name(f"{rel.name}.bak")
    return rel


def _sanitize_backup_scripts(root: Path) -> None:
    """兜底清理：把备份树里仍存活的脚本改名为 ``*.bak``。"""
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.lower() in SCRIPT_SUFFIXES:
            target = path.with_name(f"{path.name}.bak")
            counter = 1
            while target.exists():
                target = path.with_name(f"{path.name}.bak_{counter}")
                counter += 1
            try:
                path.replace(target)
            except OSError:
                pass


def _live_scripts(root: Path) -> list[Path]:
    return [
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in SCRIPT_SUFFIXES
    ]


def _ensure_backup_root(game: Path) -> Path:
    """校验或创建 game/fonts_backup 普通目录。"""
    backup_root = game / BACKUP_DIR_NAME
    if _is_link(backup_root):
        raise FontError("fonts_backup 是符号链接或目录联接，拒绝写入")
    if backup_root.exists():
        if not backup_root.is_dir():
            raise FontError("fonts_backup 不是目录")
        if not _within(game, backup_root):
            raise FontError("fonts_backup 越出游戏目录")
    return backup_root


def _walk_reject_links(game: Path, root: Path, *, label: str) -> None:
    """遍历已有目录树：出现符号链接/目录联接或越界即拒绝。"""
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(current)
        for name in (*dirnames, *filenames):
            child = base / name
            if _is_link(child):
                raise FontError(f"{label} 内存在符号链接或目录联接，拒绝写入")
            if not _within(game, child):
                raise FontError(f"{label} 通过符号链接或目录联接越出游戏目录")


def _ensure_pack_targets_safe(game: Path, language: str, *, gui_hook: bool) -> Path:
    """写前路径安全检查：tl/<lang>、base_box、fonts、gui.rpy 与 fonts_backup。"""
    tl_root = game / "tl"
    tl_dir = tl_root / language
    for path, label in ((tl_root, "tl"), (tl_dir, f"tl/{language}")):
        if _is_link(path):
            raise FontError(f"{label} 是符号链接或目录联接，拒绝写入")
        if path.exists():
            if not path.is_dir():
                raise FontError(f"{label} 不是目录")
            if not _within(game, path):
                raise FontError(f"{label} 越出游戏目录")
    if tl_dir.exists():
        _walk_reject_links(game, tl_dir, label=f"tl/{language}")
    for name in ("base_box", "fonts"):
        child = tl_dir / name
        if _is_link(child):
            raise FontError(f"{name} 是符号链接或目录联接，拒绝写入")
        if child.exists():
            if not child.is_dir():
                raise FontError(f"{name} 不是目录")
            if not _within(game, child):
                raise FontError(f"{name} 通过符号链接或目录联接越出游戏目录")
    if gui_hook:
        gui_rpy = tl_dir / "gui.rpy"
        if _is_link(gui_rpy):
            raise FontError("gui.rpy 是符号链接或目录联接，拒绝写入")
        if gui_rpy.exists() and not gui_rpy.is_file():
            raise FontError("gui.rpy 不是文件")
        fonts_dir = game / "fonts"
        if _is_link(fonts_dir):
            raise FontError("game/fonts 是符号链接或目录联接，拒绝写入")
        if fonts_dir.exists():
            if not fonts_dir.is_dir():
                raise FontError("game/fonts 不是目录")
            if not _within(game, fonts_dir):
                raise FontError("game/fonts 通过符号链接或目录联接越出游戏目录")
            _walk_reject_links(game, fonts_dir, label="game/fonts")
    _ensure_backup_root(game)
    return tl_dir


# --------------------------------------------------------------------------- TL 条目解析与合并


@dataclass(frozen=True)
class BaseBoxEntry:
    """base_box 脚本中的一条翻译条目（strings 对或 label 块）。"""

    path: Path
    language: str
    kind: str
    identity: str
    value: str
    line_no: int
    end_line: int

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.language, self.kind, self.identity)

    @property
    def valid(self) -> bool:
        return bool(self.value.strip()) and self.value != self.identity


def _decode_literal(token: str) -> str:
    """解码 Ren'Py 单/双引号字符串字面量（处理常见转义）。"""
    raw = token.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        raw = raw[1:-1]
    out: list[str] = []
    index = 0
    mapping = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
    while index < len(raw):
        char = raw[index]
        if char == "\\" and index + 1 < len(raw):
            nxt = raw[index + 1]
            out.append(mapping.get(nxt, nxt))
            index += 2
            continue
        out.append(char)
        index += 1
    return "".join(out)


def parse_base_box_entries(path: Path, text: str) -> list[BaseBoxEntry]:
    """解析 base_box 文本里的 strings 对与 label 块。"""
    lines = text.splitlines()
    entries: list[BaseBoxEntry] = []
    index = 0
    while index < len(lines):
        header = _HEADER_PATTERN.match(lines[index])
        if not header:
            index += 1
            continue
        language, target = header.group(1), header.group(2)
        end = index + 1
        while end < len(lines):
            raw = lines[end]
            if raw.strip() and not raw.lstrip().startswith("#") and not raw[0].isspace():
                break
            end += 1
        if target == "strings":
            pending: tuple[int, str] | None = None
            for line_index in range(index + 1, end):
                code = lines[line_index].strip()
                if not code or code.startswith("#") or code == "pass":
                    continue
                match = _STRING_PAIR_PATTERN.match(lines[line_index])
                if not match:
                    continue
                keyword, literal = match.group(1), _decode_literal(match.group(2))
                if keyword == "old":
                    pending = (line_index + 1, literal)
                elif pending is not None:
                    old_line, old_value = pending
                    entries.append(
                        BaseBoxEntry(
                            path=path,
                            language=language,
                            kind="strings",
                            identity=old_value,
                            value=literal,
                            line_no=old_line,
                            end_line=line_index + 1,
                        )
                    )
                    pending = None
        elif target not in _NON_LABEL_BLOCKS:
            body = "\n".join(
                line.strip()
                for line in lines[index + 1 : end]
                if line.strip() and not line.lstrip().startswith("#")
            )
            entries.append(
                BaseBoxEntry(
                    path=path,
                    language=language,
                    kind="label",
                    identity=target,
                    value=body,
                    line_no=index + 1,
                    end_line=end,
                )
            )
        index = end
    return entries


def _render_template(text: str, language: str) -> str:
    """渲染模板占位符：语言名与翻译目录前缀。"""
    return (
        text.replace("{tl_name}", language)
        .replace("tl/schinese", f"tl/{language}")
        .replace("translate schinese", f"translate {language}")
    )


def _read_text_file(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig", errors="ignore")


def _collect_readonly_entries(game: Path) -> list[BaseBoxEntry]:
    """收集 game 侧只读源（tl 之外）的翻译条目，用于冲突检测。"""
    entries: list[BaseBoxEntry] = []
    skip_top = {"tl", "fonts_backup", ".renpy-translate", ".renpybox"}
    for current, dirnames, filenames in os.walk(game, followlinks=False):
        base = Path(current)
        try:
            rel_parts = base.relative_to(game).parts
        except ValueError:
            continue
        if rel_parts and rel_parts[0].casefold() in skip_top:
            dirnames[:] = []
            continue
        dirnames[:] = [
            name
            for name in dirnames
            if not _is_link(base / name)
            and name.casefold() not in {"fonts_backup", ".renpy-translate", ".renpybox"}
        ]
        for name in filenames:
            if not name.lower().endswith(".rpy"):
                continue
            path = base / name
            if _is_link(path) or not path.is_file():
                continue
            try:
                rel = path.relative_to(game).as_posix()
            except ValueError:
                continue
            entries.extend(parse_base_box_entries(Path(rel), _read_text_file(path)))
    return entries


def _build_partial_template(
    template_text: str,
    template_entries: list[BaseBoxEntry],
    missing: list[BaseBoxEntry],
) -> str:
    """仅保留缺失条目的模板文本（用于新建文件时跳过只读源已覆盖的 key）。"""
    template_lines = template_text.splitlines()
    chunks: list[str] = []
    strings_groups: dict[str, list[BaseBoxEntry]] = defaultdict(list)
    label_entries: list[BaseBoxEntry] = []
    for entry in missing:
        if entry.kind == "strings":
            strings_groups[entry.language].append(entry)
        else:
            label_entries.append(entry)
    for language, items in strings_groups.items():
        chunks.append(f"translate {language} strings:")
        for entry in items:
            chunks.extend(template_lines[entry.line_no - 1 : entry.end_line])
    for entry in label_entries:
        chunks.extend(template_lines[entry.line_no - 1 : entry.end_line])
    return "\n".join(chunks) + "\n"


def _append_missing_entries(
    existing_text: str,
    missing: list[BaseBoxEntry],
    template_text: str,
    language: str,
) -> str:
    """在已有 base_box 文件末尾追加缺失 key，保留原有内容与人工修改。"""
    template_lines = template_text.splitlines()
    ending = "\r\n" if "\r\n" in existing_text else "\n"
    text = existing_text
    if text and not text.endswith(("\n", "\r")):
        text += ending
    strings_groups: dict[str, list[BaseBoxEntry]] = defaultdict(list)
    label_entries: list[BaseBoxEntry] = []
    for entry in missing:
        if entry.kind == "strings":
            strings_groups[entry.language].append(entry)
        else:
            label_entries.append(entry)
    for lang, items in strings_groups.items():
        text += ending
        text += f"translate {lang} strings:{ending}"
        for entry in items:
            for line in template_lines[entry.line_no - 1 : entry.end_line]:
                text += line + ending
    for entry in label_entries:
        text += ending
        for line in template_lines[entry.line_no - 1 : entry.end_line]:
            text += line + ending
    return text


def _plan_base_box(
    tl_dir: Path,
    language: str,
    base_src: Path,
) -> tuple[dict[Path, bytes | None], dict[str, Any]]:
    """计算 base_box 的写入计划（纯读取，不修改磁盘）。"""
    templates: dict[Path, str] = {}
    template_entries: dict[Path, list[BaseBoxEntry]] = {}
    for source in sorted(base_src.glob("*.rpy")):
        rel = Path("base_box") / source.name
        rendered = _render_template(source.read_bytes().decode("utf-8-sig"), language)
        templates[rel] = rendered
        template_entries[rel] = parse_base_box_entries(rel, rendered)

    existing_files: dict[Path, str] = {}
    existing_entries: list[BaseBoxEntry] = []
    if tl_dir.is_dir():
        for path in sorted(tl_dir.rglob("*.rpy")):
            if not path.is_file():
                continue
            rel = path.relative_to(tl_dir)
            if not any(part.casefold() == "base_box" for part in rel.parts[:-1]):
                continue
            text = _read_text_file(path)
            existing_files[rel] = text
            existing_entries.extend(parse_base_box_entries(rel, text))

    readonly_entries = _collect_readonly_entries(tl_dir.parent.parent)

    grouped: dict[tuple[str, str, str], list[tuple[str, BaseBoxEntry, str]]] = defaultdict(list)
    for entry in existing_entries:
        grouped[entry.key].append(
            (f"base_box/{entry.path.as_posix()}:{entry.line_no}", entry, "managed")
        )
    for entry in readonly_entries:
        grouped[entry.key].append((f"{entry.path.as_posix()}:{entry.line_no}", entry, "readonly"))

    conflicts: list[str] = []
    for key, items in grouped.items():
        if key[1] == "label":
            # 同一 label 出现多次（跨文件、同文件重复或与只读源重名）一律拒绝
            if len(items) > 1:
                detail = ", ".join(label for label, _, _ in items)
                conflicts.append(f"{key[0]}/label/{key[2]!r}: {detail}")
            continue
        values = {entry.value for _, entry, _ in items if entry.valid}
        if len(values) > 1:
            detail = ", ".join(label for label, _, _ in items)
            conflicts.append(f"{key[0]}/strings/{key[2]!r}: {detail}")

    # 模板中的 label 若与已有/只读源重名也属于冲突
    existing_label_keys = {key for key in grouped if key[1] == "label"}
    for rel, entries in template_entries.items():
        for entry in entries:
            if entry.kind == "label" and entry.key in existing_label_keys:
                detail = ", ".join(label for label, _, _ in grouped[entry.key])
                conflicts.append(
                    f"{entry.language}/label/{entry.identity!r}: {rel.as_posix()} vs {detail}"
                )

    if conflicts:
        raise FontError("base_box 冲突，已拒绝写入（零修改）: " + "; ".join(conflicts))

    have_keys = {entry.key for entry in existing_entries}
    readonly_keys = {entry.key for entry in readonly_entries}
    changes: dict[Path, bytes | None] = {}
    appended_keys: list[str] = []

    for rel, template_text in templates.items():
        target = tl_dir / rel
        if _is_link(target):
            raise FontError(f"{rel.as_posix()} 是符号链接或目录联接，拒绝写入")
        if target.exists() and not target.is_file():
            raise FontError(f"{rel.as_posix()} 是目录而不是文件")
        entries = template_entries[rel]
        if rel not in existing_files:
            if not entries:
                # 纯 python 块模板（style_box）：直接创建
                changes[target] = template_text.encode("utf-8")
                continue
            missing = [entry for entry in entries if entry.key not in readonly_keys]
            if not missing:
                continue
            if len(missing) == len(entries):
                changes[target] = template_text.encode("utf-8")
            else:
                changes[target] = _build_partial_template(template_text, entries, missing).encode(
                    "utf-8"
                )
            appended_keys.extend(entry.identity for entry in missing)
        else:
            missing = [
                entry
                for entry in entries
                if entry.key not in have_keys and entry.key not in readonly_keys
            ]
            if not missing:
                continue
            updated = _append_missing_entries(existing_files[rel], missing, template_text, language)
            changes[target] = updated.encode("utf-8")
            appended_keys.extend(entry.identity for entry in missing)

    # 清理 base_box 受管 .rpyc（以及本次改动脚本的编译产物）
    base_box_dir = tl_dir / "base_box"
    if base_box_dir.is_dir():
        for name in MANAGED_BASE_NAMES:
            compiled = base_box_dir / Path(name).with_suffix(".rpyc").name
            if compiled.is_file() and not _is_link(compiled):
                changes[compiled] = None
    for target in list(changes):
        if target.suffix.lower() == ".rpy":
            compiled = target.with_suffix(".rpyc")
            if compiled.is_file() and not _is_link(compiled):
                changes[compiled] = None

    plan_info = {
        "templates": sorted(rel.as_posix() for rel in templates),
        "appended_keys": appended_keys,
    }
    return changes, plan_info


def _plan_pack_fonts(
    tl_dir: Path,
    fonts_src: Path,
) -> tuple[dict[Path, bytes | None], list[str]]:
    """计算字体部署计划：缺失才写；已存在的同名用户字体不覆盖。"""
    changes: dict[Path, bytes | None] = {}
    preserved: list[str] = []
    for source in sorted(fonts_src.iterdir()):
        if not source.is_file() or source.suffix.lower() not in FONT_EXTENSIONS:
            continue
        target = tl_dir / "fonts" / source.name
        if _is_link(target):
            raise FontError(f"tl/{tl_dir.name}/fonts/{source.name} 是符号链接或目录联接，拒绝写入")
        if target.exists():
            if not target.is_file():
                raise FontError(f"tl/{tl_dir.name}/fonts/{source.name} 是目录而不是文件")
            try:
                existing = target.read_bytes()
            except OSError:
                existing = None
            if existing != source.read_bytes():
                preserved.append(source.name)
            continue
        changes[target] = source.read_bytes()
    return changes, preserved


# --------------------------------------------------------------------------- 事务提交


def _commit_changes(
    changes: dict[Path, bytes | None],
    *,
    allowed_root: Path,
) -> int:
    """事务提交：临时备份全部写集，逐文件临时文件 + os.replace，失败回滚。"""
    resolved: dict[Path, bytes | None] = {}
    for raw_path, value in changes.items():
        target = Path(raw_path)
        if _is_link(target):
            raise FontError(f"目标路径是符号链接或目录联接，拒绝写入: {target}")
        if not _within(allowed_root, target):
            raise FontError(f"目标路径越出允许写入的目录: {target}")
        if target.exists() and not target.is_file():
            raise FontError(f"目标路径不是文件: {target}")
        resolved[target] = value
    if not resolved:
        return 0

    tx_dir = Path(tempfile.mkdtemp(prefix="renpy-translate-font-tx-"))
    backups: dict[Path, Path | None] = {}
    applied: list[Path] = []
    temps: list[Path] = []
    made_dirs: list[Path] = []
    try:
        for index, target in enumerate(resolved):
            if target.exists():
                backup = tx_dir / f"{index}-{target.name}.bak"
                shutil.copy2(target, backup)
                backups[target] = backup
            else:
                backups[target] = None
        manifest = {
            str(target): str(backup) if backup is not None else None
            for target, backup in backups.items()
        }
        (tx_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        for target, value in resolved.items():
            if value is None:
                if target.exists():
                    target.unlink()
                    applied.append(target)
                continue
            parent = target.parent
            while not parent.exists():
                made_dirs.append(parent)
                parent = parent.parent
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
            temp = Path(name)
            temps.append(temp)
            with os.fdopen(fd, "wb") as handle:
                handle.write(value)
                handle.flush()
                os.fsync(handle.fileno())
            if target.exists():
                try:
                    shutil.copymode(target, temp)
                except OSError:
                    pass
            os.replace(temp, target)
            temps.remove(temp)
            applied.append(target)
        shutil.rmtree(tx_dir, ignore_errors=True)
        return len(applied)
    except Exception as exc:
        rollback_errors: list[str] = []
        for target in reversed(applied):
            try:
                backup = backups.get(target)
                if backup is None:
                    target.unlink(missing_ok=True)
                else:
                    fd, name = tempfile.mkstemp(
                        prefix=".rollback-", suffix=".tmp", dir=target.parent
                    )
                    os.close(fd)
                    temp = Path(name)
                    temps.append(temp)
                    shutil.copy2(backup, temp)
                    os.replace(temp, target)
                    temps.remove(temp)
            except Exception as restore_exc:  # noqa: BLE001
                rollback_errors.append(f"{target}: {restore_exc}")
        for temp in temps:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        for directory in sorted(set(made_dirs), key=lambda p: len(p.parts), reverse=True):
            try:
                directory.rmdir()
            except OSError:
                pass
        if rollback_errors:
            raise TransactionError(
                f"写入失败且回滚不完整: {exc}; 回滚错误: {'; '.join(rollback_errors)}; "
                f"可恢复路径: {tx_dir}",
                rollback_failed=True,
                backup_path=str(tx_dir),
            ) from exc
        shutil.rmtree(tx_dir, ignore_errors=True)
        raise TransactionError(f"写入失败，已回滚: {exc}", rollback_failed=False) from exc


# --------------------------------------------------------------------------- 备份已有目标


def _copy_tree_into_backup(src: Path, backup_dir: Path, game: Path) -> None:
    """把文件或目录复制进备份树，脚本统一以 ``.bak`` 落盘。"""
    if src.is_file():
        rel = src.relative_to(game)
        dest = backup_dir / backup_storage_rel(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        return
    if not src.is_dir():
        raise RuntimeError(f"无法备份目标: {src}")
    for path in src.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(game)
        dest = backup_dir / backup_storage_rel(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)


def backup_inject_targets(game: Path, language: str, *, gui_hook: bool) -> str | None:
    """备份 tl/<lang>（开启 GUI Hook 时额外备份 game/fonts）到 inject_<ts>/。"""
    backup_root = _ensure_backup_root(game)
    tl_dir = game / "tl" / language
    targets: list[Path] = []
    if tl_dir.is_dir():
        targets.append(tl_dir)
    fonts_dir = game / "fonts"
    if gui_hook and fonts_dir.is_dir():
        targets.append(fonts_dir)
    if not targets:
        return None
    backup_root.mkdir(parents=True, exist_ok=True)
    backup_dir = unique_backup_dir(backup_root, "inject")
    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        for target in targets:
            _copy_tree_into_backup(target, backup_dir, game)
    except Exception as exc:
        _sanitize_backup_scripts(backup_dir)
        raise FontError(
            f"备份失败，已拒绝修改；可恢复路径: {backup_dir}",
            data={"backup_dir": str(backup_dir)},
        ) from exc
    if _live_scripts(backup_dir):
        _sanitize_backup_scripts(backup_dir)
        raise FontError(
            f"备份含可编译脚本，已拒绝修改；可恢复路径: {backup_dir}",
            data={"backup_dir": str(backup_dir)},
        )
    return str(backup_dir)


# --------------------------------------------------------------------------- GUI Hook


def _update_gui_mapping(text: str, language: str, font_name: str) -> str | None:
    """在已有 gui.rpy 中更新或插入 tl_font_dic 映射行；失败返回 None。"""
    lines = text.splitlines(keepends=True)
    ending = "\r\n" if "\r\n" in text else "\n"
    new_line_body = f'    tl_font_dic["{language}"] = "fonts/{font_name}", False'
    same_lang = re.compile(rf"""tl_font_dic\[\s*["']{re.escape(language)}["']\s*\]""")
    updated = False
    for index, line in enumerate(lines):
        if same_lang.search(line):
            line_ending = line[len(line.rstrip("\r\n")) :] or ending
            lines[index] = new_line_body + line_ending
            updated = True
            break
    if not updated:
        for index, line in enumerate(lines):
            if "tl_font_dic[" in line:
                if not line.endswith(("\n", "\r")):
                    lines[index] = line + ending
                lines.insert(index + 1, new_line_body + ending)
                updated = True
                break
    if not updated:
        return None
    return "".join(lines)


def _copy_hook_font(game: Path, font_source: Path) -> Path:
    """复制 GUI Hook 字体到 game/fonts/<文件名>（内容相同则跳过）。"""
    fonts_dir = game / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    dest = fonts_dir / font_source.name
    data = font_source.read_bytes()
    if dest.is_file():
        try:
            if dest.read_bytes() == data:
                logger.info(
                    "GUI Hook 字体已存在且一致，跳过复制 path=%s bytes=%d",
                    dest,
                    len(data),
                    extra={
                        "event": "renpy.fonts.pack.copy_skip",
                        "detail": {"path": str(dest), "bytes": len(data)},
                    },
                )
                return dest
        except OSError:
            pass
    atomic_write_bytes(dest, data)
    logger.info(
        "GUI Hook 字体已写入 path=%s bytes=%d source=%s",
        dest,
        len(data),
        font_source,
        extra={
            "event": "renpy.fonts.pack.copy",
            "detail": {"path": str(dest), "bytes": len(data), "source": str(font_source)},
        },
    )
    return dest


def _replace_font_tags_in_file(path: Path, target_font: str) -> tuple[bool, int]:
    """替换单个 TL 脚本里的 {font=...} 标签（跳过注释、old 行与多行 old _p）。"""
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8", errors="surrogateescape")
    if has_bom:
        text = text.lstrip("\ufeff")
    lines = text.splitlines(keepends=True)
    changed = False
    total = 0
    in_multiline_old = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if in_multiline_old:
            if '"""' in stripped or "'''" in stripped:
                in_multiline_old = False
            continue
        if stripped.startswith(_TAG_OPEN_PATTERNS):
            opener = '"""' if '"""' in stripped else "'''"
            if stripped.count(opener) == 1:
                in_multiline_old = True
            continue
        if "{font" not in line:
            continue
        if stripped.startswith("#") or stripped.startswith("old "):
            continue
        new_line, count = replace_inline_font_tags(line, target_font)
        if count:
            lines[index] = new_line
            changed = True
            total += count
    if changed:
        new_text = "".join(lines)
        data = new_text.encode("utf-8", errors="surrogateescape")
        if has_bom:
            data = b"\xef\xbb\xbf" + data
        atomic_write_bytes(path, data)
        logger.info(
            "替换 TL 字体标签完成 path=%s tags=%d bytes=%d",
            path,
            total,
            len(data),
            extra={
                "event": "renpy.fonts.pack.tags_replace",
                "detail": {"path": str(path), "tags": total, "bytes": len(data)},
            },
        )
    return changed, total


def _apply_gui_hook(
    game: Path,
    language: str,
    font_source: Path,
    template_path: Path,
) -> dict[str, Any]:
    """生成/更新 tl/<lang>/gui.rpy，复制字体并替换 TL 中的 {font} 标签。"""
    tl_dir = game / "tl" / language
    tl_dir.mkdir(parents=True, exist_ok=True)
    font_name = font_source.name
    dest_font = _copy_hook_font(game, font_source)
    gui_rpy = tl_dir / "gui.rpy"
    begin_line = f"translate {language} python:"
    if gui_rpy.is_file():
        raw = gui_rpy.read_bytes()
        has_bom = raw.startswith(b"\xef\xbb\xbf")
        existing_text = raw.decode("utf-8-sig", errors="ignore")
        if begin_line in existing_text:
            updated = _update_gui_mapping(existing_text, language, font_name)
            if updated is None:
                raise FontError("未找到字体配置位置")
            data = updated.encode("utf-8")
            if has_bom:
                data = b"\xef\xbb\xbf" + data
            atomic_write_bytes(gui_rpy, data)
            logger.info(
                "GUI Hook 已更新 path=%s bytes=%d",
                gui_rpy,
                len(data),
                extra={
                    "event": "renpy.fonts.pack.hook_update",
                    "detail": {"path": str(gui_rpy), "bytes": len(data)},
                },
            )
        else:
            template = template_path.read_bytes().decode("utf-8-sig")
            rendered = template.replace("{tl_name}", language).replace("{font_name}", font_name)
            data = rendered.encode("utf-8")
            atomic_write_bytes(gui_rpy, data)
            logger.info(
                "GUI Hook 已生成 path=%s bytes=%d",
                gui_rpy,
                len(data),
                extra={
                    "event": "renpy.fonts.pack.hook_create",
                    "detail": {"path": str(gui_rpy), "bytes": len(data)},
                },
            )
    else:
        template = template_path.read_bytes().decode("utf-8-sig")
        rendered = template.replace("{tl_name}", language).replace("{font_name}", font_name)
        data = rendered.encode("utf-8")
        atomic_write_bytes(gui_rpy, data)
        logger.info(
            "GUI Hook 已生成 path=%s bytes=%d",
            gui_rpy,
            len(data),
            extra={
                "event": "renpy.fonts.pack.hook_create",
                "detail": {"path": str(gui_rpy), "bytes": len(data)},
            },
        )

    # 替换 tl/<lang> 下其它 TL 脚本的 {font=...} 标签（跳过 gui.rpy）
    target_font = f"fonts/{font_name}"
    replaced_files = 0
    replaced_tags = 0
    for path in sorted(tl_dir.rglob("*.rpy")):
        if not path.is_file() or path.name == "gui.rpy" or _is_link(path):
            continue
        changed, count = _replace_font_tags_in_file(path, target_font)
        if changed:
            replaced_files += 1
            replaced_tags += count
    return {
        "font_path": str(dest_font),
        "gui_rpy": str(gui_rpy),
        "tags_replaced_files": replaced_files,
        "tags_replaced_tags": replaced_tags,
    }


# --------------------------------------------------------------------------- 预置包注入入口


def inject_font_pack(
    game_dir: Path | str,
    language: str = "chinese",
    *,
    gui_hook: bool = False,
    custom_font: str | Path | None = None,
) -> dict[str, Any]:
    """向 ``game/tl/<language>`` 注入预置字体包（可选 GUI Hook）。

    返回包含 ``written/partial/gui_hook/backup_dir/files/font_files/duration_ms``
    等字段的结果；预检冲突抛出 :class:`FontError`（零修改）。
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    root = Path(game_dir)
    with context.bind(trace_id=trace_id):
        try:
            project_root, game = resolve_game_dirs(root)
            lang = validate_language(language)
            base_src, fonts_src = require_pack_resources()
            template_path = gui_hook_template_path() if gui_hook else None
            font_source = resolve_hook_font(custom_font) if gui_hook else None
            tl_dir = _ensure_pack_targets_safe(game, lang, gui_hook=gui_hook)
            base_changes, plan_info = _plan_base_box(tl_dir, lang, base_src)
            font_changes, preserved_fonts = _plan_pack_fonts(tl_dir, fonts_src)
            changes: dict[Path, bytes | None] = {**base_changes, **font_changes}
        except ToolError:
            logger.exception("字体包写前检查失败 game_dir=%s language=%s", root, language)
            raise
        except Exception as exc:
            logger.exception("字体包写前检查失败 game_dir=%s language=%s", root, language)
            raise FontError(str(exc)) from exc

        def _duration() -> float:
            return round((time.perf_counter() - started) * 1000, 3)

        written_paths = sorted(str(path) for path, value in changes.items() if value is not None)
        removed_paths = sorted(str(path) for path, value in changes.items() if value is None)
        font_targets = sorted(
            str(tl_dir / "fonts" / source.name)
            for source in fonts_src.iterdir()
            if source.is_file() and source.suffix.lower() in FONT_EXTENSIONS
        )
        gui_info: dict[str, Any] = {}
        backup_dir: str | None = None
        written = False
        partial = False
        gui_ok: bool | None = None
        success = True
        message = f"字体包已注入 tl/{lang}。"

        # 写前备份：失败则拒绝修改并回传可恢复路径
        try:
            backup_dir = backup_inject_targets(game, lang, gui_hook=gui_hook)
        except FontError as exc:
            recover = exc.data.get("backup_dir") if isinstance(exc.data, dict) else None
            message = str(exc)
            duration_ms = _duration()
            logger.error(
                "字体包备份失败 language=%s message=%s 耗时=%.3fms",
                lang,
                message,
                duration_ms,
                extra={
                    "event": "renpy.fonts.pack.backup_failed",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {"language": lang, "message": message, "backup_dir": recover},
                },
            )
            return {
                "success": False,
                "written": False,
                "partial": False,
                "gui_hook": None,
                "backup_dir": recover,
                "backup_path": recover,
                "language": lang,
                "files": [],
                "font_files": font_targets,
                "preserved_fonts": preserved_fonts,
                "appended_keys": plan_info.get("appended_keys", []),
                "message": message,
                "duration_ms": duration_ms,
            }

        try:
            _commit_changes(changes, allowed_root=tl_dir)
            written = True
            if gui_hook:
                try:
                    if template_path is None or font_source is None:  # pragma: no cover
                        raise FontError("GUI Hook 参数缺失")
                    gui_info = _apply_gui_hook(game, lang, font_source, template_path)
                    gui_ok = True
                except Exception as exc:  # noqa: BLE001
                    partial = True
                    gui_ok = False
                    message = "字体包已注入，但 GUI Hook 生成失败"
                    logger.exception("GUI Hook 生成失败 language=%s: %s", lang, exc)
        except Exception as exc:
            if isinstance(exc, TransactionError) and exc.rollback_failed:
                written = True
                partial = True
            else:
                written = False
                partial = False
            success = False
            message = f"字体包注入失败: {exc}"
            logger.exception("字体包写入失败 language=%s", lang)

        duration_ms = _duration()
        result: dict[str, Any] = {
            "success": success,
            "written": written,
            "partial": partial,
            "gui_hook": gui_ok,
            "backup_dir": backup_dir,
            "backup_path": backup_dir,
            "language": lang,
            "game_dir": str(game),
            "project_root": str(project_root),
            "base_box": str(tl_dir / "base_box"),
            "fonts_dir": str(tl_dir / "fonts"),
            "files": written_paths if success else [],
            "removed_files": removed_paths if success else [],
            "font_files": font_targets,
            "preserved_fonts": preserved_fonts,
            "appended_keys": plan_info.get("appended_keys", []),
            "changed": bool(changes),
            "message": message,
            "duration_ms": duration_ms,
            **gui_info,
        }
        logger.info(
            "字体包注入完成 language=%s written=%s partial=%s gui_hook=%s 耗时=%.3fms",
            lang,
            written,
            partial,
            gui_ok,
            duration_ms,
            extra={
                "event": "renpy.fonts.pack.inject",
                "trace_id": trace_id,
                "duration_ms": duration_ms,
                "detail": {
                    "language": lang,
                    "written": written,
                    "partial": partial,
                    "gui_hook": gui_ok,
                    "backup_dir": backup_dir,
                    "files": len(written_paths),
                    "font_files": len(font_targets),
                    "message": message,
                },
            },
        )
        return result


__all__ = [
    "BACKUP_DIR_NAME",
    "BUILTIN_GUI_FONT_NAME",
    "GUI_HOOK_TEMPLATE_NAME",
    "MANAGED_BASE_NAMES",
    "BaseBoxEntry",
    "FontError",
    "TransactionError",
    "atomic_write_bytes",
    "backup_inject_targets",
    "backup_storage_rel",
    "gui_hook_template_path",
    "inject_font_pack",
    "normalize_font_ref",
    "parse_base_box_entries",
    "require_pack_resources",
    "resolve_game_dirs",
    "resolve_hook_font",
    "resource_root",
    "unique_backup_dir",
    "validate_language",
]
