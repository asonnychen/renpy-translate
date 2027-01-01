"""导出与导回：json / xlsx / csv 双向。

- 导出列固定为 :data:`COLUMNS`，``label`` 取条目 ``context.label``，``note`` 导出时留空
- 导入优先按 ``item_id`` 匹配，缺 ``item_id`` 时按 ``file + line_no + role``
- 导入校验：``dst`` 非空、条目存在、保护结构与原文一致、显式换行数量一致；
  不通过的条目记入 ``rejected`` 且不落库，不中断整批
- ``note`` 列导入时写回 ``context.note``；``dry_run=True`` 只统计不落库
"""

from __future__ import annotations

import csv
import json
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ..core.database import Database, dumps, loads, now_ms
from ..core.errors import ToolError
from ..core.logging import get_logger
from ..core.paths import ensure_dir
from ..renpy.protect import lines_equal, protected_equal
from ..store import exports as exports_store
from ..store import items as items_store

logger = get_logger("exporters.exporter")

COLUMNS: tuple[str, ...] = (
    "item_id",
    "source_kind",
    "file",
    "line_no",
    "role",
    "speaker",
    "src",
    "dst",
    "name_src",
    "name_dst",
    "status",
    "skip_reason",
    "label",
    "note",
)

FORMATS: tuple[str, ...] = ("json", "xlsx", "csv")
_SUFFIX_FORMATS: dict[str, str] = {".json": "json", ".xlsx": "xlsx", ".csv": "csv"}
_POSITION_COLUMNS: tuple[str, ...] = ("file", "line_no", "role")
_MAX_COLUMN_WIDTH = 60
_MIN_COLUMN_WIDTH = 10


# ---------------------------------------------------------------------- 导出


def _query_items(
    db: Database,
    *,
    status: str | None,
    source_kind: str | None,
    include_skipped: bool,
) -> list[dict[str, Any]]:
    """按筛选条件取全部条目（不分页，按 id 升序）。"""
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if source_kind:
        clauses.append("source_kind = ?")
        params.append(source_kind)
    if not include_skipped:
        clauses.append("status != 'skipped'")
    sql = "SELECT * FROM items"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id"
    return db.query(sql, params)


def _item_row(item: Mapping[str, Any]) -> dict[str, Any]:
    """把条目转换为导出行的字典（键顺序与 :data:`COLUMNS` 一致）。"""
    context = item.get("context")
    if isinstance(context, str):
        context = loads(context)
    if not isinstance(context, dict):
        context = {}
    label = context.get("label")
    row: dict[str, Any] = {
        "item_id": int(item["id"]),
        "source_kind": str(item.get("source_kind") or ""),
        "file": str(item.get("file") or ""),
        "line_no": int(item.get("line_no") or 0),
        "role": str(item.get("role") or ""),
        "speaker": str(item.get("speaker") or ""),
        "src": str(item.get("src") or ""),
        "dst": str(item.get("dst") or ""),
        "name_src": str(item.get("name_src") or ""),
        "name_dst": str(item.get("name_dst") or ""),
        "status": str(item.get("status") or ""),
        "skip_reason": str(item.get("skip_reason") or ""),
        "label": "" if label is None else str(label),
        # 约定：note 列导出时留空，供外部填写后导入写回 context.note
        "note": "",
    }
    return {column: row[column] for column in COLUMNS}


def _write_json(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    """写 JSON 数组（键顺序同 COLUMNS）。"""
    text = json.dumps(list(rows), ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")


def _write_csv(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    """写 CSV（``utf-8-sig``，Excel 直接打开不乱码）。"""
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(COLUMNS), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in COLUMNS})


def _display_width(value: Any) -> int:
    """估算单元格显示宽度（中文等全角字符按 2 计）。"""
    text = "" if value is None else str(value)
    return sum(2 if ord(char) > 127 else 1 for char in text)


def _column_widths(rows: Sequence[dict[str, Any]]) -> list[int]:
    """按列内容估算列宽，并限制在合理范围内。"""
    widths: list[int] = []
    for column in COLUMNS:
        best = _display_width(column)
        for row in rows:
            best = max(best, _display_width(row.get(column)))
        widths.append(min(_MAX_COLUMN_WIDTH, max(_MIN_COLUMN_WIDTH, best + 2)))
    return widths


def _write_xlsx(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    """写 XLSX：首行加粗并冻结，列宽自适应（带上限）。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "items"
    sheet.append(list(COLUMNS))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append([row.get(column, "") for column in COLUMNS])
    sheet.freeze_panes = "A2"
    for index, width in enumerate(_column_widths(rows), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    workbook.save(str(path))


def export_items(
    db: Database,
    dest: Path | str,
    fmt: str,
    *,
    status: str | None = None,
    source_kind: str | None = None,
    include_skipped: bool = True,
) -> dict[str, Any]:
    """导出条目为 json / xlsx / csv。

    返回：``{"path","format","item_count","columns"}``。
    """
    started = time.perf_counter()
    normalized = str(fmt or "").strip().lower()
    if normalized not in FORMATS:
        raise ToolError(
            "UNSUPPORTED_FORMAT",
            f"不支持的导出格式: {fmt}",
            {"supported": list(FORMATS), "format": fmt},
        )
    path = Path(dest).expanduser()
    try:
        ensure_dir(path.parent)
        items = _query_items(
            db,
            status=status,
            source_kind=source_kind,
            include_skipped=include_skipped,
        )
        rows = [_item_row(item) for item in items]
        if normalized == "json":
            _write_json(path, rows)
        elif normalized == "csv":
            _write_csv(path, rows)
        else:
            _write_xlsx(path, rows)
        exports_store.record_export(db, path, normalized, len(rows))
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转为 ToolError 并留堆栈
        logger.exception(
            "导出条目失败",
            extra={
                "event": "exporters.export.failed",
                "detail": {
                    "path": str(path),
                    "format": normalized,
                    "status": status,
                    "source_kind": source_kind,
                    "include_skipped": bool(include_skipped),
                    "error": str(exc),
                },
            },
        )
        raise ToolError(
            "EXPORT_FAILED",
            f"导出失败: {exc}",
            {"path": str(path), "format": normalized},
        ) from exc
    result: dict[str, Any] = {
        "path": str(path),
        "format": normalized,
        "item_count": len(rows),
        "columns": list(COLUMNS),
    }
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    logger.info(
        "导出条目完成",
        extra={
            "event": "exporters.export",
            "detail": {
                "path": str(path),
                "format": normalized,
                "item_count": len(rows),
                "status": status,
                "source_kind": source_kind,
                "include_skipped": bool(include_skipped),
            },
            "duration_ms": duration_ms,
        },
    )
    return result


# ---------------------------------------------------------------------- 导回


def _resolve_format(path: Path, fmt: str | None) -> str:
    """解析导入格式，缺省时按扩展名推断。"""
    if fmt is not None and str(fmt).strip():
        normalized = str(fmt).strip().lower()
    else:
        normalized = _SUFFIX_FORMATS.get(path.suffix.lower(), "")
        if not normalized:
            raise ToolError(
                "UNSUPPORTED_FORMAT",
                f"无法从扩展名推断导入格式: {path.name}",
                {"supported": list(FORMATS), "path": str(path)},
            )
    if normalized not in FORMATS:
        raise ToolError(
            "UNSUPPORTED_FORMAT",
            f"不支持的导入格式: {fmt}",
            {"supported": list(FORMATS), "format": fmt},
        )
    return normalized


def _validate_columns(columns: Sequence[str], fmt: str) -> None:
    """校验必需列：``dst`` 与定位列（``item_id`` 或 ``file+line_no+role``）。"""
    available = {str(name) for name in columns}
    missing: list[str] = []
    if "dst" not in available:
        missing.append("dst")
    if "item_id" not in available and not set(_POSITION_COLUMNS) <= available:
        missing.append("item_id（或 file + line_no + role）")
    if missing:
        raise ToolError(
            "IMPORT_FAILED",
            f"导入文件缺少必要列: {', '.join(missing)}",
            {"format": fmt, "missing": missing, "columns": list(columns)},
        )


def _read_json(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """读取 JSON 导入文件，返回（列名列表, 行列表）。"""
    try:
        raw = path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ToolError(
            "IMPORT_FAILED",
            f"JSON 读取失败: {exc}",
            {"path": str(path)},
        ) from exc
    if isinstance(data, dict):
        data = data.get("items")
    if not isinstance(data, list):
        raise ToolError(
            "IMPORT_FAILED",
            "JSON 顶层必须是数组，或含 items 数组的对象",
            {"path": str(path)},
        )
    columns: list[str] = []
    rows: list[dict[str, Any]] = []
    for index, entry in enumerate(data, start=1):
        if not isinstance(entry, dict):
            raise ToolError(
                "IMPORT_FAILED",
                f"JSON 第 {index} 项不是对象",
                {"path": str(path)},
            )
        row: dict[str, Any] = {}
        for key, value in entry.items():
            name = str(key)
            if name not in columns:
                columns.append(name)
            row[name] = value
        rows.append(row)
    return columns, rows


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """读取 CSV 导入文件（``utf-8-sig``）。"""
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames
            if not fieldnames:
                raise ToolError(
                    "IMPORT_FAILED",
                    "CSV 文件为空或缺少表头",
                    {"path": str(path)},
                )
            columns = [str(name).strip() for name in fieldnames]
            rows: list[dict[str, Any]] = []
            for raw in reader:
                row: dict[str, Any] = {}
                for key, value in raw.items():
                    if key is None:
                        continue
                    row[str(key).strip()] = value
                if not any(str(value).strip() for value in row.values() if value is not None):
                    continue
                rows.append(row)
    except ToolError:
        raise
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise ToolError(
            "IMPORT_FAILED",
            f"CSV 读取失败: {exc}",
            {"path": str(path)},
        ) from exc
    return columns, rows


def _read_xlsx(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    """读取 XLSX 导入文件（首行为表头）。"""
    try:
        workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - 第三方异常类型不固定
        raise ToolError(
            "IMPORT_FAILED",
            f"XLSX 读取失败: {exc}",
            {"path": str(path)},
        ) from exc
    try:
        sheet = workbook.active or (workbook.worksheets[0] if workbook.worksheets else None)
        if sheet is None:
            raise ToolError("IMPORT_FAILED", "XLSX 中没有工作表", {"path": str(path)})
        row_iter = sheet.iter_rows(values_only=True)
        header = next(row_iter, None)
        if header is None:
            raise ToolError("IMPORT_FAILED", "XLSX 缺少表头行", {"path": str(path)})
        headers = ["" if cell is None else str(cell).strip() for cell in header]
        while headers and not headers[-1]:
            headers.pop()
        columns = [name for name in headers if name]
        rows: list[dict[str, Any]] = []
        for values in row_iter:
            if values is None:
                continue
            if not any(value is not None and str(value).strip() for value in values):
                continue
            row: dict[str, Any] = {}
            for index, name in enumerate(headers):
                if not name:
                    continue
                row[name] = values[index] if index < len(values) else None
            rows.append(row)
        return columns, rows
    finally:
        workbook.close()


def _read_rows(path: Path, fmt: str) -> list[dict[str, Any]]:
    """读取并校验导入文件。"""
    if not path.is_file():
        raise ToolError("IMPORT_FAILED", f"导入文件不存在: {path}", {"path": str(path)})
    if fmt == "json":
        columns, rows = _read_json(path)
        if not columns and not rows:
            return []
    elif fmt == "csv":
        columns, rows = _read_csv(path)
    else:
        columns, rows = _read_xlsx(path)
    _validate_columns(columns, fmt)
    return rows


def _to_int(value: Any) -> int | None:
    """把单元格值尽力解析为整数（兼容 Excel 浮点与数字字符串）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return None
        return int(number) if number.is_integer() else None


def _resolve_item(
    db: Database, row: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, int | None, str | None]:
    """按 ``item_id`` 或 ``file + line_no + role`` 定位条目。

    返回 ``(条目, item_id, 拒绝原因)``；定位失败时条目为 ``None``。
    """
    raw_id = row.get("item_id")
    if raw_id is not None and str(raw_id).strip() != "":
        item_id = _to_int(raw_id)
        if item_id is None:
            return None, None, f"item_id 非法: {raw_id!r}"
        found = items_store.get_items(db, [item_id])
        if not found:
            return None, item_id, f"条目不存在: {item_id}"
        return found[0], item_id, None

    file_value = row.get("file")
    file_name = "" if file_value is None else str(file_value).strip()
    line_no = _to_int(row.get("line_no"))
    role_value = row.get("role")
    role = "" if role_value is None else str(role_value).strip()
    if not file_name or line_no is None or not role:
        return None, None, "缺少 item_id，且 file / line_no / role 不完整"
    candidates = db.query(
        "SELECT id FROM items WHERE file = ? AND line_no = ? AND role = ? ORDER BY id",
        (file_name, line_no, role),
    )
    if not candidates:
        return None, None, f"按位置未找到条目: {file_name}:{line_no}:{role}"
    chosen_id = int(candidates[0]["id"])
    src_value = row.get("src")
    if len(candidates) > 1 and src_value is not None and str(src_value) != "":
        imported_src = str(src_value)
        for candidate in candidates:
            candidate_id = int(candidate["id"])
            found_candidate = items_store.get_items(db, [candidate_id])
            if found_candidate and found_candidate[0].get("src") == imported_src:
                chosen_id = candidate_id
                break
    found = items_store.get_items(db, [chosen_id])
    if not found:
        return None, chosen_id, f"条目不存在: {chosen_id}"
    return found[0], chosen_id, None


def import_translations(
    db: Database,
    src: Path | str,
    fmt: str | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """从 json / xlsx / csv 导回译文。

    返回：``{"matched","updated","rejected":[{"item_id","reason"}],"dry_run"}``。
    """
    started = time.perf_counter()
    path = Path(src).expanduser()
    resolved_fmt = _resolve_format(path, fmt)
    try:
        rows = _read_rows(path, resolved_fmt)
    except ToolError as exc:
        logger.error(
            "导入文件读取失败",
            extra={
                "event": "exporters.import.failed",
                "detail": {
                    "path": str(path),
                    "format": resolved_fmt,
                    "code": exc.code,
                    "error": exc.message,
                },
            },
        )
        raise
    matched = 0
    updated = 0
    rejected: list[dict[str, Any]] = []
    try:
        for row in rows:
            item, item_id, resolve_error = _resolve_item(db, row)
            if item is None or resolve_error is not None:
                rejected.append({"item_id": item_id, "reason": resolve_error or "条目不存在"})
                continue
            matched += 1
            dst_value = row.get("dst")
            dst = "" if dst_value is None else str(dst_value)
            if not dst.strip():
                rejected.append({"item_id": item_id, "reason": "译文为空（dst 为空）"})
                continue
            source_text = str(item.get("src") or "")
            if not protected_equal(source_text, dst):
                rejected.append({"item_id": item_id, "reason": "保护结构与原文不一致"})
                continue
            if not lines_equal(source_text, dst):
                rejected.append({"item_id": item_id, "reason": "显式换行数量与原文不一致"})
                continue
            name_raw = row.get("name_dst")
            name_dst = None if name_raw is None else str(name_raw)
            if name_dst is not None and not name_dst.strip():
                name_dst = None
            note_raw = row.get("note")
            note = "" if note_raw is None else str(note_raw).strip()
            if not dry_run:
                items_store.set_translation(
                    db,
                    int(item["id"]),
                    dst,
                    name_dst=name_dst,
                    status="translated",
                )
                if note:
                    context = item.get("context")
                    context_dict = dict(context) if isinstance(context, dict) else {}
                    context_dict["note"] = note
                    db.execute(
                        "UPDATE items SET context = ?, updated_at = ? WHERE id = ?",
                        (dumps(context_dict), now_ms(), int(item["id"])),
                    )
            updated += 1
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转为 ToolError 并留堆栈
        logger.exception(
            "导入译文落库失败",
            extra={
                "event": "exporters.import.failed",
                "detail": {
                    "path": str(path),
                    "format": resolved_fmt,
                    "matched": matched,
                    "updated": updated,
                    "error": str(exc),
                },
            },
        )
        raise ToolError(
            "IMPORT_FAILED",
            f"导入失败: {exc}",
            {"path": str(path), "format": resolved_fmt},
        ) from exc
    result: dict[str, Any] = {
        "matched": matched,
        "updated": updated,
        "rejected": rejected,
        "dry_run": bool(dry_run),
    }
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    logger.info(
        "导入译文完成",
        extra={
            "event": "exporters.import",
            "detail": {
                "path": str(path),
                "format": resolved_fmt,
                "rows": len(rows),
                "matched": matched,
                "updated": updated,
                "rejected": len(rejected),
                "dry_run": bool(dry_run),
            },
            "duration_ms": duration_ms,
        },
    )
    return result
