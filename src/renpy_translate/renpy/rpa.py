"""RPA 归档解析与解包：支持 RPA-1.0 / 2.0 / 3.0 / 3.2。

- 只解包不打包，解包产物写入 ``game/``，**始终保留原 RPA 归档**
- 索引使用受限 Unpickler 解析，拒绝绝对路径、盘符与 ``..`` 目录穿越
- 所有失败统一抛出 :class:`core.errors.ToolError`
"""

from __future__ import annotations

import io
import pickle
import re
import time
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core import context
from ..core.errors import ToolError
from ..core.logging import get_logger
from ..core.paths import is_within

logger = get_logger("renpy.rpa")

RPA_SUFFIXES: tuple[str, ...] = (".rpa",)
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class RpaEntry:
    """归档索引中的一条文件记录（已按版本解密）。"""

    name: str
    offset: int
    length: int
    prefix: bytes = b""


class _RestrictedUnpickler(pickle.Unpickler):
    """仅允许索引需要的简单类型，避免归档内 pickle 执行任意代码。"""

    _ALLOWED = {
        ("builtins", "dict"),
        ("builtins", "list"),
        ("builtins", "tuple"),
        ("builtins", "set"),
        ("builtins", "str"),
        ("builtins", "bytes"),
        ("builtins", "int"),
        ("builtins", "float"),
        ("builtins", "bool"),
        ("collections", "OrderedDict"),
        ("_codecs", "encode"),
    }

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) not in self._ALLOWED:
            raise pickle.UnpicklingError(f"不允许的索引对象类型: {module}.{name}")
        return super().find_class(module, name)


def _fail(message: str, **data: Any) -> ToolError:
    """构造统一的 RPA 解包失败异常。"""
    return ToolError("RPA_UNPACK_FAILED", message, data)


def _resolve_paths(game_dir: Path | str) -> tuple[Path, Path]:
    """解析游戏根目录与 ``game/`` 子目录。

    约定 ``game_dir`` 为游戏根目录（其下应有 ``game/``）；若调用方直接传入
    以 ``game`` 命名的目录，则按该目录本身就是 ``game/`` 处理。
    """
    root = Path(game_dir)
    candidate = root / "game"
    if candidate.is_dir():
        return root, candidate
    if root.is_dir() and root.name.lower() == "game":
        return root.parent, root
    return root, candidate


def _unpickle_index(data: bytes) -> Any:
    """使用受限 Unpickler 解析索引，失败转为业务错误。"""
    try:
        return _RestrictedUnpickler(io.BytesIO(data), encoding="latin1").load()
    except Exception as exc:  # noqa: BLE001 - 归档损坏或非法类型统一转为业务错误
        raise _fail(f"无法解析 RPA 索引: {type(exc).__name__}: {exc}") from exc


def _normalize_name(raw: Any) -> str:
    """规范化归档条目名，并拒绝绝对路径、盘符与目录穿越。"""
    if isinstance(raw, bytes):
        name = raw.decode("latin1", errors="replace")
    else:
        name = str(raw)
    name = name.replace("\\", "/")
    if not name or name.endswith("/"):
        raise _fail(f"RPA 归档包含无效条目名: {name!r}")
    if "\x00" in name or name.startswith("/") or _DRIVE_RE.match(name):
        raise _fail(f"RPA 归档包含不安全路径: {name}")
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise _fail(f"RPA 归档包含不安全路径: {name}")
    return "/".join(parts)


def _prefix_bytes(value: Any) -> bytes:
    """把索引中的前缀字段（bytes / str / 其他）转成 bytes。"""
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("latin1", errors="replace")
    return bytes(value)


def _entries_from_index(index: Any, key: int, version: str) -> list[RpaEntry]:
    """把索引字典转换为条目列表，并按版本做 XOR 解密。"""
    if not isinstance(index, dict):
        raise _fail("RPA 索引结构不是字典")
    entries: list[RpaEntry] = []
    for raw_name, raw_chunks in index.items():
        name = _normalize_name(raw_name)
        if not isinstance(raw_chunks, (list, tuple)):
            raise _fail(f"RPA 索引条目格式无效: {name}")
        for chunk in raw_chunks:
            if not isinstance(chunk, (list, tuple)) or len(chunk) not in (2, 3):
                raise _fail(f"RPA 索引条目格式无效: {name}")
            try:
                offset = int(chunk[0])
                length = int(chunk[1])
            except (TypeError, ValueError) as exc:
                raise _fail(f"RPA 索引偏移或长度无效: {name}") from exc
            prefix = b"" if len(chunk) == 2 else _prefix_bytes(chunk[2])
            if version in ("3.0", "3.2"):
                offset ^= key
                length ^= key
            if offset < 0 or length < 0:
                raise _fail(f"RPA 索引偏移或长度无效: {name}")
            entries.append(RpaEntry(name=name, offset=offset, length=length, prefix=prefix))
    return entries


def _parse_header(raw: bytes, archive_name: str) -> tuple[str, int, int]:
    """解析 RPA 头部，返回 (版本, 索引偏移, 密钥)。"""
    first_line = raw.split(b"\n", 1)[0].decode("latin-1", errors="replace").strip()
    parts = first_line.split()
    if len(parts) >= 2 and parts[0] == "RPA-2.0":
        try:
            return "2.0", int(parts[1], 16), 0
        except ValueError as exc:
            raise _fail(f"RPA-2.0 头部无效: {archive_name}") from exc
    if len(parts) >= 3 and parts[0] == "RPA-3.0":
        try:
            offset = int(parts[1], 16)
            key = 0
            for item in parts[2:]:
                key ^= int(item, 16)
            return "3.0", offset, key
        except ValueError as exc:
            raise _fail(f"RPA-3.0 头部无效: {archive_name}") from exc
    if len(parts) >= 3 and parts[0] == "RPA-3.2":
        try:
            offset = int(parts[1], 16)
            key = 0
            # RPA-3.2 头部可有多个密钥字段，逐字段异或得到实际密钥
            for item in parts[2:]:
                key ^= int(item, 16)
            return "3.2", offset, key
        except ValueError as exc:
            raise _fail(f"RPA-3.2 头部无效: {archive_name}") from exc
    raise _fail(f"不是受支持的 RPA 归档或头部损坏: {archive_name}")


def _decompress_v1_index(raw: bytes, archive_name: str) -> bytes:
    """解压 RPA-1.0 的 zlib 索引流（兼容索引后紧跟数据的布局）。"""
    try:
        return zlib.decompress(raw)
    except zlib.error as first_exc:
        decompressor = zlib.decompressobj()
        try:
            index_bytes = decompressor.decompress(raw)
        except zlib.error as exc:
            raise _fail(f"无法解析 RPA-1.0 索引: {archive_name}") from exc
        if not index_bytes:
            raise _fail(f"无法解析 RPA-1.0 索引: {archive_name}") from first_exc
        return index_bytes


def _open_archive(path: Path) -> tuple[bytes, list[RpaEntry]]:
    """读取单个归档，返回 (归档字节串, 条目列表)。"""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _fail(f"读取 RPA 归档失败: {path.name}: {exc}") from exc
    if not raw:
        raise _fail(f"RPA 文件为空: {path.name}")

    if raw.startswith(b"RPA-"):
        version, offset, key = _parse_header(raw, path.name)
        if offset < 0 or offset >= len(raw):
            raise _fail(f"RPA 索引偏移越界: {path.name}")
        try:
            index_bytes = zlib.decompress(raw[offset:])
        except zlib.error as exc:
            raise _fail(f"RPA 索引解压失败: {path.name}") from exc
        return raw, _entries_from_index(_unpickle_index(index_bytes), key, version)

    # RPA-1.0：优先读取同名 .rpi 索引，其次把 .rpa 开头当作 zlib 索引流
    rpi_path = path.with_suffix(".rpi")
    index_source = rpi_path if rpi_path.is_file() else path
    try:
        index_raw = index_source.read_bytes()
    except OSError as exc:
        raise _fail(f"读取 RPA-1.0 索引失败: {index_source.name}: {exc}") from exc
    index_bytes = _decompress_v1_index(index_raw, index_source.name)
    return raw, _entries_from_index(_unpickle_index(index_bytes), 0, "1.0")


def _safe_target(game_subdir: Path, name: str) -> Path:
    """把归档条目名映射为 game 目录内的绝对路径，越界即拒绝。"""
    base = game_subdir.resolve()
    target = (base / Path(*name.split("/"))).resolve()
    if target == base or not is_within(target, base):
        raise _fail(f"RPA 归档包含不安全路径: {name}")
    return target


def _extract_archive(
    archive_path: Path,
    game_subdir: Path,
    *,
    overwrite: bool = True,
) -> dict[str, Any]:
    """解包单个归档到 ``game/``，返回提取结果统计。"""
    raw, entries = _open_archive(archive_path)
    extracted: list[str] = []
    skipped = 0
    for entry in entries:
        target = _safe_target(game_subdir, entry.name)
        if entry.offset + entry.length > len(raw):
            raise _fail(f"RPA 条目超出归档范围: {archive_path.name}:{entry.name}")
        if target.exists() and not overwrite:
            skipped += 1
            continue
        data = entry.prefix + raw[entry.offset : entry.offset + entry.length]
        temp = target.with_name(target.name + ".tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp.write_bytes(data)
            temp.replace(target)
        except OSError as exc:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass
            raise _fail(f"写入解包文件失败: {entry.name}: {exc}") from exc
        extracted.append(entry.name)
    return {
        "archive": archive_path.name,
        "entries": len(entries),
        "extracted": extracted,
        "skipped": skipped,
    }


def list_rpa_files(game_dir: Path | str) -> list[Path]:
    """列出 ``game/`` 下的 ``.rpa`` 归档，不区分大小写按文件名排序。"""
    _root, game = _resolve_paths(game_dir)
    if not game.is_dir():
        return []
    files = [
        path for path in game.iterdir() if path.is_file() and path.suffix.lower() in RPA_SUFFIXES
    ]
    files.sort(key=lambda item: item.name.casefold())
    return files


def unpack_rpa(game_dir: Path | str) -> dict[str, Any]:
    """把 ``game/`` 下全部 RPA 归档解包到 ``game/``，保留原归档并允许覆盖同名文件。

    - 支持 RPA-1.0 / 2.0 / 3.0 / 3.2
    - 无归档抛 ``RPA_NOT_FOUND``，解析或写入失败抛 ``RPA_UNPACK_FAILED``
    - 返回 ``{"archives", "files", "skipped", "duration_ms"}``：
      ``archives`` 为归档文件名列表，``files`` 为相对 ``game/`` 的条目路径列表，
      ``skipped`` 为未写入的条目数（覆盖模式恒为 0）
    """
    started = time.perf_counter()
    trace_id = context.get_trace_id() or context.new_trace_id()
    with context.bind(trace_id=trace_id):
        project_root, game = _resolve_paths(game_dir)
        try:
            archives = list_rpa_files(game_dir)
            if not archives:
                raise ToolError(
                    "RPA_NOT_FOUND",
                    "game/ 下没有 .rpa 归档，无需解包",
                    {"game_dir": str(project_root), "count": 0},
                )
            all_files: list[str] = []
            skipped_total = 0
            details: list[dict[str, Any]] = []
            for archive in archives:
                info = _extract_archive(archive, game, overwrite=True)
                all_files.extend(info["extracted"])
                skipped_total += int(info["skipped"])
                details.append(
                    {
                        "archive": info["archive"],
                        "entries": info["entries"],
                        "extracted": len(info["extracted"]),
                        "skipped": info["skipped"],
                    }
                )
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            result: dict[str, Any] = {
                "archives": [archive.name for archive in archives],
                "files": all_files,
                "skipped": skipped_total,
                "duration_ms": duration_ms,
            }
            logger.info(
                "RPA 解包完成 game_dir=%s archives=%d files=%d 耗时=%.3fms",
                project_root,
                len(archives),
                len(all_files),
                duration_ms,
                extra={
                    "event": "renpy.rpa.unpack",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {
                        "game_dir": str(project_root),
                        "archives": len(archives),
                        "files": len(all_files),
                        "skipped": skipped_total,
                        "per_archive": details,
                    },
                },
            )
            return result
        except ToolError as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            logger.error(
                "RPA 解包失败 code=%s message=%s 耗时=%.3fms",
                exc.code,
                exc.message,
                duration_ms,
                extra={
                    "event": "renpy.rpa.unpack.failed",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {"code": exc.code, "message": exc.message, "data": exc.data},
                },
            )
            raise
        except Exception as exc:  # noqa: BLE001 - 未预期异常统一转为业务错误
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            logger.exception(
                "RPA 解包异常 game_dir=%s 耗时=%.3fms",
                project_root,
                duration_ms,
                extra={
                    "event": "renpy.rpa.unpack.error",
                    "trace_id": trace_id,
                    "duration_ms": duration_ms,
                    "detail": {"game_dir": str(project_root)},
                },
            )
            raise _fail(f"RPA 解包失败: {type(exc).__name__}: {exc}") from exc


def iter_archive_entries(archive_path: Path | str) -> Iterator[RpaEntry]:
    """遍历单个归档的索引条目（供测试与校验使用）。"""
    _raw, entries = _open_archive(Path(archive_path))
    yield from entries


__all__ = [
    "RPA_SUFFIXES",
    "RpaEntry",
    "iter_archive_entries",
    "list_rpa_files",
    "unpack_rpa",
]
