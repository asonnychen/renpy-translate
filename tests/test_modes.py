"""五种翻译方式的集成验证：每种方式都能抽取 → 写译文 → 回填。"""

from __future__ import annotations

from pathlib import Path

from renpy_translate.pipeline.apply import apply_translations
from renpy_translate.pipeline.steps import (
    build_hook_patch,
    engine_extract_step,
    extract_direct_rpy_items,
    extract_source_items,
    extract_tl_items,
    write_supplement,
)
from renpy_translate.store import items as items_store
from renpy_translate.store.project import bind_project, open_db


def _translate_all(db, source_kind: str) -> int:
    """把指定来源的待译条目标成已译（译文加前缀，保留保护结构）。"""
    rows = [
        row
        for row in items_store.list_items(db, status="pending", limit=1000)
        if row["source_kind"] == source_kind
    ]
    for row in rows:
        items_store.set_translation(db, int(row["id"]), f"译{row['src']}")
    return len(rows)


def test_direct_rpy_roundtrip(sample_project: Path) -> None:
    bind_project(sample_project, "schinese")
    db = open_db(sample_project)

    extracted = extract_direct_rpy_items(sample_project, "schinese")
    assert extracted["items"] > 0
    assert _translate_all(db, "DIRECT_RPY") == extracted["items"]

    source_file = sample_project / "game" / "script.rpy"
    before = source_file.read_text(encoding="utf-8")
    applied = apply_translations(
        sample_project, "schinese", source_kinds=["DIRECT_RPY"], snapshot=False, write_names=False
    )
    after = source_file.read_text(encoding="utf-8")

    assert applied["restored"] is True
    assert applied["direct_rpy"] is not None
    assert "译" in after
    assert "label start:" in after  # 结构未被破坏
    assert after != before


def test_source_supplement_roundtrip(sample_project: Path) -> None:
    bind_project(sample_project, "schinese")

    written = write_supplement(sample_project, "schinese", mode="precise")
    assert written["scanned"] > 0
    assert written["written_files"] > 0

    db = open_db(sample_project)
    source_items = extract_source_items(sample_project, "schinese")
    assert source_items["items"] > 0
    assert _translate_all(db, "SOURCE") > 0

    applied = apply_translations(
        sample_project, "schinese", source_kinds=["SOURCE"], write_names=False
    )
    assert applied["restored"] is True
    assert applied["written_lines"] > 0

    supplement = list((sample_project / "game" / "tl" / "schinese").rglob("*.rpy"))
    assert any("译" in path.read_text(encoding="utf-8") for path in supplement)


def test_hook_patch_generation(sample_project: Path) -> None:
    bind_project(sample_project, "schinese")
    write_supplement(sample_project, "schinese", mode="precise")
    db = open_db(sample_project)
    extract_source_items(sample_project, "schinese")
    _translate_all(db, "SOURCE")
    apply_translations(sample_project, "schinese", source_kinds=["SOURCE"], write_names=False)

    hook = build_hook_patch(sample_project, "schinese")
    output = Path(hook["output_path"])
    assert output.is_file()
    text = output.read_text(encoding="utf-8")
    assert "config.replace_text" in text
    assert "译" in text


def test_engine_skeleton_then_extract(tmp_path: Path) -> None:
    """没有 SDK 时官方抽取降级为自建骨架，随后可正常抽取条目。"""
    root = tmp_path / "proj"
    game = root / "game"
    game.mkdir(parents=True)
    (game / "script.rpy").write_text(
        'define e = Character("Eileen")\n\nlabel start:\n    e "Hello there."\n    return\n',
        encoding="utf-8",
    )
    bind_project(root, "schinese")

    result = engine_extract_step(root, "schinese", sdk_path=str(tmp_path / "no_sdk"))
    assert result["method"] in {"renpy", "skeleton"}

    extracted = extract_tl_items(root, "schinese")
    assert extracted["items"] >= 1
