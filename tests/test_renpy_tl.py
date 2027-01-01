"""TL 解析、抽取、写回、校验与快照的单元测试（不联网，全部使用临时目录）。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from renpy_translate.core import context
from renpy_translate.core.errors import ToolError
from renpy_translate.core.logging import app_db
from renpy_translate.renpy import protect
from renpy_translate.renpy.escapes import decode_escapes, encode_escapes
from renpy_translate.renpy.extract import extract_items
from renpy_translate.renpy.models import ParseError, TlDocument
from renpy_translate.renpy.parser import (
    iter_tl_files,
    parse_statement,
    parse_tl_file,
    parse_tl_text,
)
from renpy_translate.renpy.snapshot import restore_snapshot, snapshot_dir
from renpy_translate.renpy.validate import extract_protected, validate_tl_text
from renpy_translate.renpy.writeback import apply_translations

MIXED_TL = """\
translate schinese demo_1:
    # e "Hello"
    e "你好"
    # "Eileen" "Who?"
    "艾琳" "谁？"
    # "Narration"
    "旁白"
    # narrator "Plain"
    narrator "平淡"
    # renpy.say(e, "Call")
    renpy.say(e, "调用")
    # renpy.say("Bob", "Hi")
    renpy.say("鲍勃", "嗨")

translate schinese strings:
    # game/screens.rpy:2
    old "Start Game"
    new "开始游戏"
    old "Quit"
    new ""

translate schinese python:
    x = 1

translate schinese foo-bar:
    # 任意内容
"""


# --------------------------------------------------------------------------- 解析


def test_parse_blocks_and_pairing() -> None:
    doc = parse_tl_text(MIXED_TL)
    assert doc.errors == []
    assert [block.kind for block in doc.blocks] == ["LABEL", "STRINGS", "PYTHON", "OTHER"]
    assert [block.name for block in doc.blocks] == ["demo_1", "strings", "python", "foo-bar"]
    assert doc.blocks[0].lang == "schinese"
    assert doc.block_count == 4

    label_block = doc.blocks[0]
    assert [entry.src for entry in label_block.entries] == [
        "Hello",
        "Who?",
        "Narration",
        "Plain",
        "Call",
        "Hi",
    ]
    assert [entry.dst for entry in label_block.entries] == [
        "你好",
        "谁？",
        "旁白",
        "平淡",
        "调用",
        "嗨",
    ]
    # 目标行号与模板行号一一对应
    assert label_block.entries[0].template_line_no == 2
    assert label_block.entries[0].line_no == 3
    assert label_block.entries[1].template_line_no == 4
    assert label_block.entries[1].line_no == 5

    strings_block = doc.blocks[1]
    assert [(entry.src, entry.dst) for entry in strings_block.entries] == [
        ("Start Game", "开始游戏"),
        ("Quit", ""),
    ]
    assert all(entry.role == "STRING" for entry in strings_block.entries)
    assert strings_block.entries[0].template_line_no == 17
    assert strings_block.entries[0].line_no == 18
    # PYTHON / OTHER 块不产出条目
    assert doc.blocks[2].entries == []
    assert doc.blocks[3].entries == []


def test_speaker_tokens() -> None:
    doc = parse_tl_text(MIXED_TL)
    entries = doc.blocks[0].entries
    # 标识符说话人
    assert entries[0].speaker_kind == "identifier"
    assert entries[0].speaker == "e"
    assert entries[0].name_src == "e"
    # 字符串说话人
    assert entries[1].speaker_kind == "string"
    assert entries[1].speaker == "Eileen"
    assert entries[1].name_src == "Eileen"
    assert entries[1].name_dst == "艾琳"
    # 叙述者独白
    assert entries[2].speaker_kind == "none"
    assert entries[2].speaker is None
    assert entries[2].name_src is None
    # narrator 标识符
    assert entries[3].speaker_kind == "identifier"
    assert entries[3].speaker == "narrator"
    # renpy.say 标识符 / 字符串说话人
    assert entries[4].speaker_kind == "identifier"
    assert entries[4].speaker == "e"
    assert entries[5].speaker_kind == "string"
    assert entries[5].speaker == "Bob"
    assert entries[5].name_dst == "鲍勃"


def test_speaker_with_attributes() -> None:
    text = (
        "translate schinese maica_wants_location2:\n"
        '    # m 2tsblp "I always want to know more about you."\n'
        '    m 2tsblp "我一直想更了解你。"\n'
    )
    doc = parse_tl_text(text)
    assert doc.errors == []
    entry = doc.entries[0]
    assert entry.speaker_kind == "identifier"
    assert entry.speaker == "m"
    assert entry.name_src == "m"
    assert entry.src == "I always want to know more about you."
    assert entry.dst == "我一直想更了解你。"

    stmt = parse_statement('    m -happy +smile "带属性对白"')
    assert stmt.speaker == "m"
    assert stmt.dialogue.value == "带属性对白"
    assert [lit.value for lit in stmt.literals] == ["带属性对白"]


def test_parse_statement_forms() -> None:
    stmt = parse_statement('    e "A \\"quoted\\" line\\n{b}next{/b} [name] 50%%"')
    assert stmt.speaker == "e"
    assert stmt.dialogue.value == 'A "quoted" line\n{b}next{/b} [name] 50%%'

    narrator = parse_statement('    "Plain narration with \\"quote\\""')
    assert narrator.speaker_kind == "none"
    assert narrator.speaker is None
    assert narrator.dialogue.value == 'Plain narration with "quote"'

    dynamic = parse_statement('    "Speaker" "Dialogue"')
    assert dynamic.speaker_kind == "string"
    assert dynamic.speaker == "Speaker"
    assert dynamic.dialogue.value == "Dialogue"
    # 两个字符串字面量：说话人与对白
    assert len(dynamic.literals) == 2

    with pytest.raises(ParseError):
        parse_statement('    e "unterminated')
    with pytest.raises(ParseError):
        parse_statement('    e """triple 未闭合')
    with pytest.raises(ParseError):
        parse_statement("    ")


def test_unparseable_statements_do_not_crash() -> None:
    text = "\n".join(
        [
            "translate schinese a_1:",
            '    # e "Good"',
            '    e "好"',
            '    # e "Unclosed"',
            '    e "未闭合',
            '    e "没有模板"',
            '    # e "Count"',
            '    e "甲" "乙"',
            "translate schinese strings:",
            '    old "A"',
            '    new "甲"',
            '    old "B"',
            "    new 123",
            '    new "多余"',
            "translate broken header",
            '    e "x"',
        ]
    )
    doc = parse_tl_text(text)
    assert doc.errors
    assert len(doc.blocks) == 2
    assert doc.blocks[0].entries[0].src == "Good"
    assert doc.blocks[1].entries[0].src == "A"
    assert any("引号" in error or "未闭合" in error for error in doc.errors)
    assert any("字面量数量不一致" in error for error in doc.errors)
    assert any("new" in error for error in doc.errors)
    assert any("块头" in error for error in doc.errors)
    # 有错误的文档仍可继续提取有效条目
    drafts = extract_items(doc, rel_path="bad.rpy")
    assert [draft.src for draft in drafts] == ["Good", "Count", "A"]


def test_nvl_and_non_dialogue_pairing_in_order() -> None:
    text = (
        "translate schinese nvl_block_1a2b3c4d:\n"
        "\n"
        "    # nvl clear\n"
        '    # dm "Write your measurements and weight."\n'
        "    nvl clear\n"
        '    dm "写下你的尺寸和体重。"\n'
        "\n"
        "translate schinese nvl_block_5e6f7a8b:\n"
        "\n"
        '    # ma "First line."\n'
        "    # nvl clear\n"
        '    # ma "Second line."\n'
        '    ma "第一行。"\n'
        "    nvl clear\n"
        '    ma "第二行。"\n'
        "\n"
        "translate schinese pause_block_9f8e7d6c:\n"
        "\n"
        "    # pause\n"
        '    # "A line after a pause."\n'
        "    pause\n"
        '    "停顿之后的一行。"\n'
    )
    doc = parse_tl_text(text)
    assert doc.errors == [], f"非对话语句不应产生解析错误: {doc.errors}"
    items = extract_items(doc, rel_path="script.rpy")
    assert [(item.role, item.src, item.name_src) for item in items] == [
        ("DIALOGUE", "Write your measurements and weight.", "dm"),
        ("DIALOGUE", "First line.", "ma"),
        ("DIALOGUE", "Second line.", "ma"),
        ("DIALOGUE", "A line after a pause.", None),
    ]
    assert [entry.line_no for entry in doc.blocks[1].entries] == [13, 15]
    assert [entry.dst for entry in doc.entries] == [
        "写下你的尺寸和体重。",
        "第一行。",
        "第二行。",
        "停顿之后的一行。",
    ]


def test_iter_tl_files_stable_order(tmp_path: Path) -> None:
    tl_dir = tmp_path / "tl"
    (tl_dir / "sub").mkdir(parents=True)
    (tl_dir / "b.rpy").write_text("", encoding="utf-8")
    (tl_dir / "a.rpy").write_text("", encoding="utf-8")
    (tl_dir / "sub" / "c.rpy").write_text("", encoding="utf-8")
    (tl_dir / "notes.txt").write_text("忽略", encoding="utf-8")
    (tl_dir / "x.rpy.bak").write_text("忽略", encoding="utf-8")
    found = [path.relative_to(tl_dir).as_posix() for path in iter_tl_files(tl_dir)]
    assert found == ["a.rpy", "b.rpy", "sub/c.rpy"]
    with pytest.raises(ToolError) as excinfo:
        list(iter_tl_files(tmp_path / "missing"))
    assert excinfo.value.code == "TL_DIR_NOT_FOUND"


def test_parse_tl_file_missing_and_bom(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        parse_tl_file(tmp_path / "missing.rpy")
    bom_file = tmp_path / "bom.rpy"
    content = 'translate schinese bom_1:\n    # e "Hi"\n    e "嗨"\n'
    bom_file.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))
    doc = parse_tl_file(bom_file)
    assert doc.block_count == 1
    assert doc.entries[0].src == "Hi"
    assert doc.path == str(bom_file)


# --------------------------------------------------------------------------- 转义


def test_escape_decode_encode_roundtrip() -> None:
    assert decode_escapes("line1\\nline2") == "line1\nline2"
    assert decode_escapes('say \\"hi\\"') == 'say "hi"'
    assert decode_escapes("back\\\\slash") == "back\\slash"
    assert decode_escapes("\\u4f60\\u597d") == "你好"
    assert decode_escapes("\\t\\r") == "\t\r"
    # 未知转义保留反斜杠
    assert decode_escapes("\\[name]") == "\\[name]"

    assert encode_escapes('你好"呀"', '"') == '你好\\"呀\\"'
    assert encode_escapes("第一行\n第二行") == "第一行\\n第二行"
    assert encode_escapes("a\\b") == "a\\\\b"
    assert encode_escapes("it's", "'") == "it\\'s"
    assert encode_escapes('say "hi"', "'") == 'say "hi"'

    samples = [
        "你好，[player_name]！",
        "第一行\n第二行\t制表",
        "he said \"hi\" and 'bye' and \\ backslash",
        "混合 {} [] %d %% 文本",
    ]
    for value in samples:
        for quote in ('"', "'"):
            assert decode_escapes(encode_escapes(value, quote)) == value


def test_unclosed_quote_is_rejected_in_tl_text() -> None:
    doc = parse_tl_text('translate schinese a_1:\n    # e "Hi"\n    e "你好\n')
    assert any("未闭合" in error or "引号" in error for error in doc.errors)
    assert doc.entries == []


# --------------------------------------------------------------------------- 抽取


def test_extract_items_roles_and_context() -> None:
    doc = parse_tl_text(MIXED_TL)
    drafts = extract_items(doc, rel_path="script.rpy")
    assert [(d.line_no, d.role, d.src, d.name_src, d.speaker) for d in drafts] == [
        (3, "DIALOGUE", "Hello", "e", "e"),
        (5, "NAME", "Eileen", "Eileen", "Eileen"),
        (5, "DIALOGUE", "Who?", "Eileen", "Eileen"),
        (7, "DIALOGUE", "Narration", None, None),
        (9, "DIALOGUE", "Plain", "narrator", "narrator"),
        (11, "DIALOGUE", "Call", "e", "e"),
        (13, "NAME", "Bob", "Bob", "Bob"),
        (13, "DIALOGUE", "Hi", "Bob", "Bob"),
        (18, "STRING", "Start Game", None, None),
        (20, "STRING", "Quit", None, None),
    ]
    # 默认 source_kind 与文件路径
    assert all(d.source_kind == "TL" for d in drafts)
    assert all(d.file == "script.rpy" for d in drafts)
    # PYTHON / OTHER 块不产出条目
    assert all(d.block_kind in ("LABEL", "STRINGS") for d in drafts)

    # context 带块名、块类型与模板行号
    by_role = {(d.line_no, d.role): d for d in drafts}
    assert by_role[(3, "DIALOGUE")].context == {
        "label": "demo_1",
        "block_kind": "LABEL",
        "template_line_no": 2,
    }
    assert by_role[(18, "STRING")].context == {
        "label": "strings",
        "block_kind": "STRINGS",
        "template_line_no": 17,
    }
    assert by_role[(18, "STRING")].block_kind == "STRINGS"
    assert by_role[(5, "NAME")].block_kind == "LABEL"

    # 可指定 source_kind
    scanned = extract_items(doc, rel_path="script.rpy", source_kind="SOURCE")
    assert all(d.source_kind == "SOURCE" for d in scanned)

    # 抽取是确定的
    assert extract_items(parse_tl_text(MIXED_TL), rel_path="script.rpy") == drafts


def test_extract_items_from_sample_project(sample_project: Path) -> None:
    tl_file = sample_project / "game" / "tl" / "schinese" / "script.rpy"
    doc = parse_tl_file(tl_file)
    assert doc.errors == []
    drafts = extract_items(doc, rel_path="game/tl/schinese/script.rpy")
    assert [(d.line_no, d.role, d.src) for d in drafts] == [
        (5, "DIALOGUE", "Hello, [player_name]!"),
        (9, "DIALOGUE", "I always want to know more about you."),
        (15, "STRING", "Start Game"),
        (18, "STRING", "Quit"),
    ]
    assert drafts[0].context == {
        "label": "start_1a2b3c4d",
        "block_kind": "LABEL",
        "template_line_no": 4,
    }


def test_parse_and_extract_write_system_logs_with_trace_id() -> None:
    with context.bind("tr_tl_test"):
        doc = parse_tl_text(MIXED_TL)
        extract_items(doc, rel_path="script.rpy")
    parse_rows = app_db().query("SELECT * FROM system_logs WHERE event = 'renpy.parse'")
    extract_rows = app_db().query("SELECT * FROM system_logs WHERE event = 'renpy.extract'")
    assert parse_rows and extract_rows
    assert parse_rows[-1]["trace_id"] == "tr_tl_test"
    assert extract_rows[-1]["trace_id"] == "tr_tl_test"


# --------------------------------------------------------------------------- 写回


def _copy_sample_tl(sample_project: Path, tmp_path: Path) -> Path:
    source = sample_project / "game" / "tl" / "schinese" / "script.rpy"
    target = tmp_path / "tl" / "script.rpy"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return target


def test_apply_translations_only_changes_target_literals(
    sample_project: Path, tmp_path: Path
) -> None:
    path = _copy_sample_tl(sample_project, tmp_path)
    original_bytes = path.read_bytes()
    original_lines = original_bytes.decode("utf-8").splitlines(keepends=True)

    mapping = {
        9: '我喜欢了解你，"真的"',
        15: "开始",
        18: "退出",
    }
    apply_translations(path, mapping)

    new_lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
    assert len(new_lines) == len(original_lines)
    for line_no, (old_line, new_line) in enumerate(
        zip(original_lines, new_lines, strict=True), start=1
    ):
        if line_no not in mapping:
            assert new_line == old_line, f"第 {line_no} 行不应被修改"

    # 缩进、引号与行尾（此夹具在 Windows 上写入为 CRLF）保留，转义写回
    ending = original_lines[0][-2:]
    assert ending in ("\r\n", "\n")
    assert new_lines[8] == '    m "我喜欢了解你，\\"真的\\""' + ending
    assert new_lines[14] == '    new "开始"' + ending
    assert new_lines[17] == '    new "退出"' + ending
    assert new_lines[13] == '    old "Start Game"' + ending

    doc = parse_tl_file(path)
    assert doc.errors == []
    by_line = {entry.line_no: entry for entry in doc.entries}
    assert by_line[9].dst == '我喜欢了解你，"真的"'
    assert by_line[15].dst == "开始"
    assert by_line[18].dst == "退出"
    assert validate_tl_text(path.read_text(encoding="utf-8")) == []

    # 备份原文件到同目录 .bak 文件夹，临时文件不残留
    backup = path.parent / ".bak" / "script.rpy.bak"
    assert backup.is_file()
    assert backup.read_bytes() == original_bytes
    assert not (path.parent / "script.rpy.tmp").exists()

    # 重复写回结果稳定
    first_result = path.read_bytes()
    apply_translations(path, mapping)
    assert path.read_bytes() == first_result


def test_apply_translations_preserves_crlf_and_single_quotes(tmp_path: Path) -> None:
    path = tmp_path / "crlf.rpy"
    original = "translate schinese a_1:\r\n\r\n    # e \"Hi\"\r\n    e ''\r\n"
    path.write_bytes(original.encode("utf-8"))
    apply_translations(path, {4: "你好'呀'"})
    expected = "translate schinese a_1:\r\n\r\n    # e \"Hi\"\r\n    e '你好\\'呀\\''\r\n"
    assert path.read_bytes() == expected.encode("utf-8")
    assert parse_tl_file(path).entries[0].dst == "你好'呀'"


def test_apply_translations_preserves_lf_and_bom(tmp_path: Path) -> None:
    path = tmp_path / "bom.rpy"
    content = 'translate schinese a_1:\n    # e "Hi"\n    e ""\n'
    path.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))
    apply_translations(path, {3: "你好"})
    assert path.read_bytes() == (
        b"\xef\xbb\xbf" + content.replace('e ""', 'e "你好"').encode("utf-8")
    )


def test_apply_translations_rejects_unknown_line(sample_project: Path, tmp_path: Path) -> None:
    path = _copy_sample_tl(sample_project, tmp_path)
    original = path.read_bytes()
    for mapping in ({4: "改模板行"}, {9999: "越界"}):
        with pytest.raises(ToolError) as excinfo:
            apply_translations(path, mapping)
        assert excinfo.value.code == "INVALID_ARGUMENT"
        assert path.read_bytes() == original
    assert not (path.parent / ".bak").exists()


def test_apply_translations_validation_failure_keeps_file(
    sample_project: Path, tmp_path: Path
) -> None:
    path = _copy_sample_tl(sample_project, tmp_path)
    original = path.read_bytes()
    # 删掉 [player_name] 保护结构 → 写前校验失败，零写入
    with pytest.raises(ToolError) as excinfo:
        apply_translations(path, {5: "你好！"})
    assert excinfo.value.code == "VALIDATION_FAILED"
    assert excinfo.value.data["errors"]
    assert path.read_bytes() == original
    assert not (path.parent / ".bak").exists()
    assert not (path.parent / "script.rpy.tmp").exists()


def test_apply_translations_empty_mapping_and_missing_file(
    sample_project: Path, tmp_path: Path
) -> None:
    path = _copy_sample_tl(sample_project, tmp_path)
    original = path.read_bytes()
    apply_translations(path, {})
    assert path.read_bytes() == original
    assert not (path.parent / ".bak").exists()

    with pytest.raises(ToolError) as excinfo:
        apply_translations(tmp_path / "missing.rpy", {1: "x"})
    assert excinfo.value.code == "FILE_NOT_FOUND"


def test_writeback_log_recorded(sample_project: Path, tmp_path: Path) -> None:
    path = _copy_sample_tl(sample_project, tmp_path)
    with context.bind("tr_writeback_test"):
        apply_translations(path, {18: "退出"})
    rows = app_db().query("SELECT * FROM system_logs WHERE event = 'renpy.writeback'")
    assert rows
    assert rows[-1]["trace_id"] == "tr_writeback_test"


# --------------------------------------------------------------------------- 校验


def test_extract_protected_is_reexported_from_protect() -> None:
    assert extract_protected is protect.extract_protected
    text = "Hi [name]! {b}bold{/b} {color=#f00}red{/color} 100% %d%% %(who)s"
    assert extract_protected(text) == [
        "[name]",
        "{b}",
        "{/b}",
        "{color=#f00}",
        "{/color}",
        "%d",
        "%%",
        "%(who)s",
    ]


def test_validate_tl_text_accepts_valid_documents(sample_project: Path) -> None:
    tl_file = sample_project / "game" / "tl" / "schinese" / "script.rpy"
    assert validate_tl_text(tl_file.read_text(encoding="utf-8")) == []
    assert validate_tl_text("") == []
    minimal = (
        "translate schinese demo_1:\n"
        '    # e "Hello"\n'
        '    e "你好"\n'
        "\n"
        "translate schinese strings:\n"
        '    old "Start"\n'
        '    new "开始"\n'
    )
    assert validate_tl_text(minimal) == []


def test_validate_tl_text_reports_protected_mismatch() -> None:
    removed_interpolation = 'translate schinese demo_1:\n    # e "Hello, [name]!"\n    e "你好！"\n'
    errors = validate_tl_text(removed_interpolation)
    assert any("保护结构" in error for error in errors)

    tag_broken = 'translate schinese demo_1:\n    # e "{b}Hello{/b}"\n    e "{i}你好{/i}"\n'
    assert any("保护结构" in error for error in validate_tl_text(tag_broken))

    percent_broken = 'translate schinese demo_1:\n    # e "Progress: %d%%"\n    e "进度：%s%%"\n'
    assert any("保护结构" in error for error in validate_tl_text(percent_broken))

    percent_ok = 'translate schinese demo_1:\n    # e "Progress: %d%%"\n    e "进度：%d%%"\n'
    assert validate_tl_text(percent_ok) == []


def test_validate_tl_text_reports_syntax_errors() -> None:
    unclosed_quote = 'translate schinese demo_1:\n    # e "Hi"\n    e "你好\n'
    errors = validate_tl_text(unclosed_quote)
    assert any("未闭合" in error or "引号" in error for error in errors)

    unbalanced = (
        'translate schinese demo_1:\n    # renpy.say(e, "Hello")\n    renpy.say(e, "你好"\n'
    )
    errors = validate_tl_text(unbalanced)
    assert any("括号" in error for error in errors)

    stray_close = 'translate schinese demo_1:\n    # e "Hi"\n    e "你好")\n'
    assert validate_tl_text(stray_close)


def test_validate_tl_text_reports_pairing_problems() -> None:
    missing_new = 'translate schinese strings:\n    old "Start"\n    old "Load"\n    new "读取"\n'
    assert any("old" in error and "new" in error for error in validate_tl_text(missing_new))
    missing_old = 'translate schinese strings:\n    new "开始"\n'
    assert any("new" in error and "old" in error for error in validate_tl_text(missing_old))
    template_only = 'translate schinese demo_1:\n    # e "Hello"\n'
    assert any("模板行缺少目标语句" in error for error in validate_tl_text(template_only))
    target_only = 'translate schinese demo_1:\n    e "你好"\n'
    assert any("目标语句缺少模板行" in error for error in validate_tl_text(target_only))


# --------------------------------------------------------------------------- 快照


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _make_tl_dir(root: Path) -> Path:
    tl_dir = root / "game" / "tl" / "schinese"
    (tl_dir / "sub").mkdir(parents=True)
    (tl_dir / "script.rpy").write_bytes(
        'translate schinese a_1:\r\n    # e "Hi"\r\n    e "你好"\r\n'.encode()
    )
    (tl_dir / "extra.rpy").write_text(
        'translate schinese b_1:\n    # e "Bye"\n    e ""\n', encoding="utf-8"
    )
    (tl_dir / "sub" / "nested.rpy").write_text("translate schinese c_1:\n", encoding="utf-8")
    # 非 UTF-8 字节也要按字节保存
    (tl_dir / "sub" / "raw.bin").write_bytes(b"\xff\x00\xfe\r\n binary")
    return tl_dir


def test_snapshot_and_restore_byte_identical(tmp_path: Path) -> None:
    tl_dir = _make_tl_dir(tmp_path)
    original = _tree_bytes(tl_dir)
    snapshot = snapshot_dir(tl_dir, tmp_path / "snapshots" / "s1")
    assert snapshot == tmp_path / "snapshots" / "s1"
    assert _tree_bytes(snapshot) == original

    # 修改、删除、新增文件
    (tl_dir / "script.rpy").write_text("已被改写", encoding="utf-8")
    (tl_dir / "extra.rpy").unlink()
    (tl_dir / "sub" / "raw.bin").write_bytes(b"changed")
    (tl_dir / "new_file.rpy").write_text("新增", encoding="utf-8")
    (tl_dir / "new_dir").mkdir()
    (tl_dir / "new_dir" / "x.txt").write_text("x", encoding="utf-8")
    assert _tree_bytes(tl_dir) != original

    restore_snapshot(snapshot, tl_dir)
    assert _tree_bytes(tl_dir) == original
    assert not (tl_dir / "new_file.rpy").exists()
    assert not (tl_dir / "new_dir").exists()
    # 快照本身保持原样
    assert _tree_bytes(snapshot) == original


def test_restore_snapshot_into_missing_target(tmp_path: Path) -> None:
    tl_dir = _make_tl_dir(tmp_path)
    original = _tree_bytes(tl_dir)
    snapshot = snapshot_dir(tl_dir, tmp_path / "snap")
    restored = tmp_path / "restored_tl"
    restore_snapshot(snapshot, restored)
    assert _tree_bytes(restored) == original


def test_snapshot_rejects_dest_inside_source_and_bad_targets(tmp_path: Path) -> None:
    with pytest.raises(ToolError) as excinfo:
        snapshot_dir(tmp_path / "missing", tmp_path / "snap")
    assert excinfo.value.code == "FILE_NOT_FOUND"

    with pytest.raises(ToolError) as excinfo:
        restore_snapshot(tmp_path / "missing", tmp_path / "tl")
    assert excinfo.value.code == "SNAPSHOT_NOT_FOUND"

    tl_dir = _make_tl_dir(tmp_path)
    non_empty = tmp_path / "non_empty"
    non_empty.mkdir()
    (non_empty / "existing.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ToolError) as excinfo:
        snapshot_dir(tl_dir, non_empty)
    assert excinfo.value.code == "INVALID_ARGUMENT"

    # dest 位于 source 内部必须拒绝
    with pytest.raises(ToolError) as excinfo:
        snapshot_dir(tl_dir, tl_dir / "inside")
    assert excinfo.value.code == "INVALID_ARGUMENT"
    assert not (tl_dir / "inside").exists()

    # 恢复时快照位于目标内部同样拒绝
    snapshot = snapshot_dir(tl_dir, tmp_path / "snap")
    with pytest.raises(ToolError) as excinfo:
        restore_snapshot(snapshot, snapshot)
    assert excinfo.value.code == "INVALID_ARGUMENT"


def test_snapshot_logs_are_written(tmp_path: Path) -> None:
    tl_dir = _make_tl_dir(tmp_path)
    with context.bind("tr_snapshot_test"):
        snapshot = snapshot_dir(tl_dir, tmp_path / "snap")
        restore_snapshot(snapshot, tl_dir)
    create_rows = app_db().query("SELECT * FROM system_logs WHERE event = 'renpy.snapshot.create'")
    restore_rows = app_db().query(
        "SELECT * FROM system_logs WHERE event = 'renpy.snapshot.restore'"
    )
    assert create_rows and restore_rows
    assert create_rows[-1]["trace_id"] == "tr_snapshot_test"
    assert restore_rows[-1]["trace_id"] == "tr_snapshot_test"


def test_empty_document_has_no_entries() -> None:
    doc = parse_tl_text("")
    assert isinstance(doc, TlDocument)
    assert doc.block_count == 0
    assert doc.entry_count == 0
    assert doc.errors == []
    assert extract_items(doc, rel_path="empty.rpy") == []
