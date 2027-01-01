"""导出与导回测试：三种格式读回、匹配方式、校验拒绝、dry_run 与往返。"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from renpy_translate.core.database import PROJECT_SCHEMA, Database, dumps
from renpy_translate.core.errors import ToolError
from renpy_translate.exporters.exporter import COLUMNS, export_items, import_translations
from renpy_translate.store import exports as exports_store
from renpy_translate.store import items as items_store
from renpy_translate.store.models import ItemDraft

TL_FILE = "game/tl/schinese/script.rpy"
SOURCE_FILE = "game/screens.rpy"


def _make_db(tmp_path: Path) -> Database:
    return Database(tmp_path / "translate.db", schema=PROJECT_SCHEMA)


def _seed_items(db: Database) -> dict[int, int]:
    """插入 4 条条目，返回 ``{line_no: item_id}``。"""
    items_store.upsert_items(
        db,
        [
            ItemDraft(
                source_kind="TL",
                file=TL_FILE,
                line_no=5,
                block_kind="LABEL",
                role="DIALOGUE",
                speaker="e",
                src="Hello, [player_name]!",
                name_src="Eileen",
                context={"label": "start"},
            ),
            ItemDraft(
                source_kind="TL",
                file=TL_FILE,
                line_no=6,
                block_kind="LABEL",
                role="DIALOGUE",
                speaker="m",
                src="I always want to know more about you.",
                context={"label": "start"},
            ),
            ItemDraft(
                source_kind="TL",
                file=TL_FILE,
                line_no=7,
                block_kind="LABEL",
                role="DIALOGUE",
                speaker="e",
                src="Line one\\nLine two",
                context={"label": "start"},
            ),
            ItemDraft(
                source_kind="SOURCE",
                file=SOURCE_FILE,
                line_no=2,
                block_kind="STRINGS",
                role="STRING",
                speaker=None,
                src="Start Game",
                context={"label": None},
            ),
        ],
    )
    rows = db.query("SELECT id, line_no FROM items ORDER BY id")
    return {int(row["line_no"]): int(row["id"]) for row in rows}


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        raise AssertionError("布尔值不应出现在整数列")
    if isinstance(value, (int, float)):
        return int(value)
    return int(str(value).strip())


def _read_back(path: Path, fmt: str) -> list[dict[str, Any]]:
    """把导出文件读回成字典行列表。"""
    if fmt == "json":
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data, list)
        return data
    if fmt == "csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    workbook = load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheet = workbook.active
        rows = [list(values) for values in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    header = [str(name) for name in rows[0]]
    return [dict(zip(header, values, strict=False)) for values in rows[1:]]


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize("fmt", ["json", "xlsx", "csv"])
def test_export_formats_readable(tmp_path: Path, fmt: str) -> None:
    """三种格式导出后能读回，列名与顺序一致，条数正确。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    items_store.set_translation(db, ids[5], "你好，[player_name]！", name_dst="艾琳")
    items_store.set_translation(db, ids[6], "我一直想更了解你。")
    db.execute(
        "UPDATE items SET context = ? WHERE id = ?",
        (dumps({"label": "start", "note": "旧备注"}), ids[5]),
    )
    dest = tmp_path / "out" / f"items.{fmt}"
    result = export_items(db, dest, fmt)
    assert result["path"] == str(dest)
    assert result["format"] == fmt
    assert result["item_count"] == 4
    assert result["columns"] == list(COLUMNS)

    rows = _read_back(dest, fmt)
    assert len(rows) == 4
    assert list(rows[0].keys()) == list(COLUMNS)
    first = rows[0]
    assert _as_int(first["item_id"]) == ids[5]
    assert first["source_kind"] == "TL"
    assert first["file"] == TL_FILE
    assert _as_int(first["line_no"]) == 5
    assert first["role"] == "DIALOGUE"
    assert first["speaker"] == "e"
    assert first["src"] == "Hello, [player_name]!"
    assert first["dst"] == "你好，[player_name]！"
    assert first["name_src"] == "Eileen"
    assert first["name_dst"] == "艾琳"
    assert first["status"] == "translated"
    assert (first["skip_reason"] or "") == ""
    assert first["label"] == "start"
    assert (first["note"] or "") == ""
    assert rows[1]["dst"] == "我一直想更了解你。"
    assert rows[2]["src"] == "Line one\\nLine two"
    assert (rows[3]["label"] or "") == ""

    history = exports_store.list_exports(db)
    assert history
    assert history[0]["format"] == fmt
    assert history[0]["item_count"] == 4


def test_csv_has_bom(tmp_path: Path) -> None:
    """CSV 首字节带 BOM，表头与 COLUMNS 一致。"""
    db = _make_db(tmp_path)
    _seed_items(db)
    dest = tmp_path / "items.csv"
    export_items(db, dest, "csv")
    raw = dest.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    first_line = dest.read_text(encoding="utf-8-sig").splitlines()[0]
    assert first_line == ",".join(COLUMNS)


def test_xlsx_header_styled_and_width_bounded(tmp_path: Path) -> None:
    """XLSX 首行加粗、冻结首行、列宽有合理上限，中文译文可读回。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    items_store.set_translation(db, ids[5], "你好，[player_name]！")
    dest = tmp_path / "items.xlsx"
    export_items(db, dest, "xlsx")
    workbook = load_workbook(str(dest))
    try:
        sheet = workbook.active
        assert [cell.value for cell in sheet[1]] == list(COLUMNS)
        assert all(cell.font.bold for cell in sheet[1])
        assert sheet.freeze_panes == "A2"
        assert sheet.max_row == 5
        dst_column = list(COLUMNS).index("dst") + 1
        assert sheet.cell(row=2, column=dst_column).value == "你好，[player_name]！"
        for index in range(1, len(COLUMNS) + 1):
            width = sheet.column_dimensions[get_column_letter(index)].width
            assert width is not None
            assert 8 <= float(width) <= 60
    finally:
        workbook.close()


def test_export_filters(tmp_path: Path) -> None:
    """status / source_kind / include_skipped 过滤生效。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    items_store.mark_skipped(db, ids[2], "symbol: 纯符号文本")

    only_source = export_items(db, tmp_path / "source.json", "json", source_kind="SOURCE")
    assert only_source["item_count"] == 1

    no_skipped = export_items(db, tmp_path / "no_skipped.csv", "csv", include_skipped=False)
    assert no_skipped["item_count"] == 3

    skipped_only = export_items(db, tmp_path / "skipped.json", "json", status="skipped")
    assert skipped_only["item_count"] == 1
    rows = _read_back(tmp_path / "skipped.json", "json")
    assert rows[0]["status"] == "skipped"
    assert rows[0]["skip_reason"]


def test_roundtrip_import_by_item_id(tmp_path: Path) -> None:
    """导出 → 改译文 → 导入：按 item_id 匹配，条目变为 translated，写回 note。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    dest = tmp_path / "items.csv"
    export_items(db, dest, "csv")

    with dest.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    for row in rows:
        item_id = _as_int(row["item_id"])
        if item_id == ids[5]:
            row["dst"] = "你好，[player_name]！"
            row["name_dst"] = "艾琳"
            row["note"] = "已确认"
        elif item_id == ids[6]:
            row["dst"] = "我一直想了解你。"
        elif item_id == ids[7]:
            row["dst"] = "第一行\\n第二行"
        # ids[2] 保持空 dst，应被拒绝
    _write_csv(dest, fieldnames, rows)

    result = import_translations(db, dest)
    assert result["dry_run"] is False
    assert result["matched"] == 4
    assert result["updated"] == 3
    assert len(result["rejected"]) == 1
    assert result["rejected"][0]["item_id"] == ids[2]
    assert result["rejected"][0]["reason"]

    item1 = items_store.get_item(db, ids[5])
    assert item1["status"] == "translated"
    assert item1["dst"] == "你好，[player_name]！"
    assert item1["name_dst"] == "艾琳"
    assert isinstance(item1["context"], dict)
    assert item1["context"]["note"] == "已确认"
    assert item1["context"]["label"] == "start"

    item2 = items_store.get_item(db, ids[6])
    assert item2["status"] == "translated"
    assert item2["dst"] == "我一直想了解你。"

    item3 = items_store.get_item(db, ids[7])
    assert item3["status"] == "translated"
    assert item3["dst"] == "第一行\\n第二行"

    item4 = items_store.get_item(db, ids[2])
    assert item4["status"] == "pending"
    assert item4["dst"] is None


def test_roundtrip_import_by_item_id_json(tmp_path: Path) -> None:
    """JSON 导出后按 item_id 导回，格式按扩展名推断。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    dest = tmp_path / "items.json"
    export_items(db, dest, "json")
    data = json.loads(dest.read_text(encoding="utf-8"))
    for row in data:
        if row["item_id"] == ids[5]:
            row["dst"] = "你好，[player_name]！"
    dest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    result = import_translations(db, dest)
    assert result["matched"] == 4
    assert result["updated"] == 1
    assert items_store.get_item(db, ids[5])["status"] == "translated"
    assert items_store.get_item(db, ids[5])["dst"] == "你好，[player_name]！"


def test_roundtrip_import_xlsx(tmp_path: Path) -> None:
    """XLSX 导出后修改单元格再导回。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    dest = tmp_path / "items.xlsx"
    export_items(db, dest, "xlsx")
    workbook = load_workbook(str(dest))
    try:
        sheet = workbook.active
        header = [str(cell.value) for cell in sheet[1]]
        item_col = header.index("item_id") + 1
        dst_col = header.index("dst") + 1
        for row_index in range(2, sheet.max_row + 1):
            if _as_int(sheet.cell(row=row_index, column=item_col).value) == ids[5]:
                sheet.cell(row=row_index, column=dst_col, value="你好，[player_name]！")
        workbook.save(str(dest))
    finally:
        workbook.close()

    result = import_translations(db, dest)
    assert result["matched"] == 4
    assert result["updated"] == 1
    assert items_store.get_item(db, ids[5])["status"] == "translated"


def test_import_by_position_without_item_id(tmp_path: Path) -> None:
    """缺 item_id 时按 file + line_no + role 匹配。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    dest = tmp_path / "position.csv"
    _write_csv(
        dest,
        ["file", "line_no", "role", "src", "dst"],
        [
            {
                "file": TL_FILE,
                "line_no": 5,
                "role": "DIALOGUE",
                "src": "Hello, [player_name]!",
                "dst": "你好，[player_name]！",
            },
            {
                "file": SOURCE_FILE,
                "line_no": 2,
                "role": "STRING",
                "src": "Start Game",
                "dst": "开始游戏",
            },
            {
                "file": SOURCE_FILE,
                "line_no": 99,
                "role": "STRING",
                "src": "Missing",
                "dst": "不存在",
            },
        ],
    )
    result = import_translations(db, dest)
    assert result["matched"] == 2
    assert result["updated"] == 2
    assert len(result["rejected"]) == 1
    assert result["rejected"][0]["item_id"] is None
    assert result["rejected"][0]["reason"]
    assert items_store.get_item(db, ids[5])["status"] == "translated"
    assert items_store.get_item(db, ids[2])["status"] == "translated"


def test_import_rejects_protected_and_newline_mismatch(tmp_path: Path) -> None:
    """保护结构或换行数量不一致的译文进 rejected 且不落库。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    dest = tmp_path / "bad.csv"
    _write_csv(
        dest,
        ["item_id", "dst"],
        [
            {"item_id": ids[5], "dst": "你好，玩家！"},
            {"item_id": ids[7], "dst": "第一行 第二行"},
            {"item_id": ids[6], "dst": "合法的译文。"},
        ],
    )
    result = import_translations(db, dest)
    assert result["matched"] == 3
    assert result["updated"] == 1
    rejected_ids = {entry["item_id"] for entry in result["rejected"]}
    assert rejected_ids == {ids[5], ids[7]}
    for entry in result["rejected"]:
        assert entry["reason"]

    broken_protected = items_store.get_item(db, ids[5])
    assert broken_protected["status"] == "pending"
    assert broken_protected["dst"] is None
    broken_lines = items_store.get_item(db, ids[7])
    assert broken_lines["status"] == "pending"
    assert broken_lines["dst"] is None
    accepted = items_store.get_item(db, ids[6])
    assert accepted["status"] == "translated"
    assert accepted["dst"] == "合法的译文。"


def test_import_dry_run_does_not_persist(tmp_path: Path) -> None:
    """dry_run=True 只统计不落库。"""
    db = _make_db(tmp_path)
    ids = _seed_items(db)
    dest = tmp_path / "dry.csv"
    _write_csv(
        dest,
        ["item_id", "dst", "note"],
        [{"item_id": ids[5], "dst": "你好，[player_name]！", "note": "不应写入"}],
    )
    result = import_translations(db, dest, dry_run=True)
    assert result["matched"] == 1
    assert result["updated"] == 1
    assert result["dry_run"] is True
    assert result["rejected"] == []
    item = items_store.get_item(db, ids[5])
    assert item["status"] == "pending"
    assert item["dst"] is None
    assert "note" not in (item["context"] or {})


def test_import_unknown_item_id_is_rejected(tmp_path: Path) -> None:
    """item_id 不存在时进入 rejected。"""
    db = _make_db(tmp_path)
    _seed_items(db)
    dest = tmp_path / "unknown.csv"
    _write_csv(dest, ["item_id", "dst"], [{"item_id": 9999, "dst": "不存在"}])
    result = import_translations(db, dest)
    assert result["matched"] == 0
    assert result["updated"] == 0
    assert len(result["rejected"]) == 1
    assert result["rejected"][0]["item_id"] == 9999
    assert result["rejected"][0]["reason"]


def test_unsupported_format(tmp_path: Path) -> None:
    """未知格式抛 UNSUPPORTED_FORMAT（导出、显式导入、扩展名推断）。"""
    db = _make_db(tmp_path)
    _seed_items(db)
    with pytest.raises(ToolError) as export_error:
        export_items(db, tmp_path / "out.xml", "xml")
    assert export_error.value.code == "UNSUPPORTED_FORMAT"
    with pytest.raises(ToolError) as import_error:
        import_translations(db, tmp_path / "in.xml", "xml")
    assert import_error.value.code == "UNSUPPORTED_FORMAT"
    with pytest.raises(ToolError) as suffix_error:
        import_translations(db, tmp_path / "in.txt")
    assert suffix_error.value.code == "UNSUPPORTED_FORMAT"


def test_import_failed_cases(tmp_path: Path) -> None:
    """文件不存在、缺列、JSON / XLSX 损坏都抛 IMPORT_FAILED。"""
    db = _make_db(tmp_path)
    _seed_items(db)

    with pytest.raises(ToolError) as missing:
        import_translations(db, tmp_path / "missing.csv")
    assert missing.value.code == "IMPORT_FAILED"

    bad_columns = tmp_path / "bad_columns.csv"
    bad_columns.write_text("item_id,src\n1,hello\n", encoding="utf-8")
    with pytest.raises(ToolError) as columns:
        import_translations(db, bad_columns)
    assert columns.value.code == "IMPORT_FAILED"

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(ToolError) as json_error:
        import_translations(db, bad_json)
    assert json_error.value.code == "IMPORT_FAILED"

    bad_xlsx = tmp_path / "bad.xlsx"
    bad_xlsx.write_text("not a workbook", encoding="utf-8")
    with pytest.raises(ToolError) as xlsx_error:
        import_translations(db, bad_xlsx)
    assert xlsx_error.value.code == "IMPORT_FAILED"
