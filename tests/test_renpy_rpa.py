"""RPA 归档解析与解包测试：构造合成 RPA-1.0 / 2.0 / 3.0 / 3.2 归档，不联网。"""

from __future__ import annotations

import pickle
import zlib
from pathlib import Path
from typing import Any

import pytest

from renpy_translate.core.errors import ToolError
from renpy_translate.renpy.rpa import (
    iter_archive_entries,
    list_rpa_files,
    unpack_rpa,
)


def _build_archive(
    path: Path,
    version: str,
    files: dict[str, bytes],
    *,
    key: int = 0xDEADBEEF,
    with_prefix: bool = False,
) -> Path:
    """构造指定版本的最小合成 RPA 归档。"""
    header_len = {"2.0": 25, "3.0": 34, "3.2": 43}[version]
    body = bytearray()
    index: dict[str, list[tuple[Any, ...]]] = {}
    offset = header_len
    for name, content in files.items():
        if with_prefix and version != "2.0":
            prefix = b"PRE:"
            rest = content
            index[name] = [
                (
                    offset ^ key,
                    len(rest) ^ key,
                    prefix,
                )
            ]
            body.extend(rest)
            offset += len(rest)
        else:
            index[name] = [
                (
                    offset ^ key if version != "2.0" else offset,
                    len(content) ^ key if version != "2.0" else len(content),
                )
            ]
            body.extend(content)
            offset += len(content)
    index_offset = header_len + len(body)
    if version == "3.2":
        header = f"RPA-3.2 {index_offset:016x} 00000000 {key:08x}\n".encode("ascii")
    elif version == "3.0":
        header = f"RPA-3.0 {index_offset:016x} {key:08x}\n".encode("ascii")
    else:
        header = f"RPA-2.0 {index_offset:016x}\n".encode("ascii")
    assert len(header) == header_len
    payload = bytes(body) + zlib.compress(pickle.dumps(index, protocol=2))
    path.write_bytes(header + payload)
    return path


class _Evil:
    """用于验证受限 Unpickler 会拒绝任意类型。"""

    def __reduce__(self) -> tuple[Any, tuple[str]]:
        return (eval, ("1 + 1",))


def _write_raw_index_archive(path: Path, index: Any, *, key: int = 0x12345678) -> Path:
    """用给定索引对象直接构造 RPA-3.0 归档（用于安全测试）。"""
    body = b""
    # 头部长度固定 34 字节：索引偏移指向紧随头部之后的压缩 pickle
    header_len = 34
    index_offset = header_len + len(body)
    header = f"RPA-3.0 {index_offset:016x} {key:08x}\n".encode("ascii")
    assert len(header) == header_len
    path.write_bytes(header + zlib.compress(pickle.dumps(index, protocol=2)))
    return path


def test_list_rpa_files_sorted_case_insensitive(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    (game / "B.rpa").write_bytes(b"x")
    (game / "a.RPA").write_bytes(b"x")
    (game / "c.rpa").write_bytes(b"x")
    (game / "notes.txt").write_text("x", encoding="utf-8")
    nested = game / "sub"
    nested.mkdir()
    (nested / "nested.rpa").write_bytes(b"x")

    found = list_rpa_files(tmp_path)
    assert [item.name for item in found] == ["a.RPA", "B.rpa", "c.rpa"]
    assert all(item.parent == game for item in found)
    assert list_rpa_files(tmp_path / "missing") == []


@pytest.mark.parametrize("version", ["2.0", "3.0", "3.2"])
def test_unpack_rpa_supported_versions(tmp_path: Path, version: str) -> None:
    root = tmp_path / f"proj-{version}"
    game = root / "game"
    game.mkdir(parents=True)
    archive = _build_archive(
        game / f"archive-{version}.rpa",
        version,
        {
            "script.rpy": b'label start:\n    return\n"',
            "nested/data.txt": b"hello rpa",
        },
    )
    existing = game / "script.rpy"
    existing.write_text("旧内容", encoding="utf-8")

    assert list_rpa_files(root) == [archive]
    entries = list(iter_archive_entries(archive))
    assert {entry.name for entry in entries} == {"script.rpy", "nested/data.txt"}

    result = unpack_rpa(root)
    assert set(result) == {"archives", "files", "skipped", "duration_ms"}
    assert result["archives"] == [archive.name]
    assert result["files"] == ["script.rpy", "nested/data.txt"]
    assert result["skipped"] == 0
    assert isinstance(result["duration_ms"], (int, float))
    # 原归档必须保留，同名文件允许被覆盖
    assert archive.is_file()
    assert existing.read_bytes() == b'label start:\n    return\n"'
    assert (game / "nested" / "data.txt").read_bytes() == b"hello rpa"


def test_unpack_rpa_prefix_and_rpa_v1(tmp_path: Path) -> None:
    root = tmp_path / "proj-v1"
    game = root / "game"
    game.mkdir(parents=True)

    prefixed = _build_archive(
        game / "prefixed.rpa",
        "3.0",
        {"ui/theme.txt": b"theme-body"},
        with_prefix=True,
    )
    assert next(iter_archive_entries(prefixed)).prefix == b"PRE:"

    # RPA-1.0：.rpi 存放 zlib 压缩索引，.rpa 存放数据
    data = b"v1-data"
    v1_rpa = game / "legacy.rpa"
    v1_rpa.write_bytes(data)
    index = {"legacy/readme.txt": [(0, len(data))]}
    (game / "legacy.rpi").write_bytes(zlib.compress(pickle.dumps(index, protocol=2)))

    result = unpack_rpa(root)
    assert sorted(result["archives"]) == ["legacy.rpa", "prefixed.rpa"]
    assert (game / "ui" / "theme.txt").read_bytes() == b"PRE:theme-body"
    assert (game / "legacy" / "readme.txt").read_bytes() == b"v1-data"
    assert v1_rpa.is_file(), "RPA-1.0 原归档也必须保留"


@pytest.mark.parametrize(
    "bad_name",
    [
        "../escape.txt",
        "nested/../../escape.txt",
        "/etc/passwd",
        "C:/evil.txt",
        "C:\\evil.txt",
        "..\\escape.txt",
    ],
)
def test_unpack_rpa_rejects_unsafe_paths(tmp_path: Path, bad_name: str) -> None:
    root = tmp_path / "unsafe"
    game = root / "game"
    game.mkdir(parents=True)
    _build_archive(game / "bad.rpa", "2.0", {bad_name: b"x"})

    with pytest.raises(ToolError) as exc_info:
        unpack_rpa(root)
    assert exc_info.value.code == "RPA_UNPACK_FAILED"
    assert not (root / "escape.txt").exists()
    assert not (tmp_path / "escape.txt").exists()


def test_unpack_rpa_rejects_untrusted_pickle(tmp_path: Path) -> None:
    root = tmp_path / "evil"
    game = root / "game"
    game.mkdir(parents=True)
    # 索引里塞入自定义对象，受限 Unpickler 必须拒绝
    _write_raw_index_archive(game / "evil.rpa", {"a.rpy": [_Evil()]})

    with pytest.raises(ToolError) as exc_info:
        unpack_rpa(root)
    assert exc_info.value.code == "RPA_UNPACK_FAILED"


def test_unpack_rpa_errors(tmp_path: Path) -> None:
    empty_root = tmp_path / "empty"
    (empty_root / "game").mkdir(parents=True)
    with pytest.raises(ToolError) as exc_info:
        unpack_rpa(empty_root)
    assert exc_info.value.code == "RPA_NOT_FOUND"

    root = tmp_path / "game"
    game = root / "game"
    game.mkdir(parents=True)
    (game / "broken.rpa").write_bytes(b"RPA-3.0 0000000000000010 deadbeef\nnot-zlib")
    with pytest.raises(ToolError) as exc_info:
        unpack_rpa(root)
    assert exc_info.value.code == "RPA_UNPACK_FAILED"
