"""确定性审校检查与自动修正（零模型调用、可解释）。

检查类别与严重级别：
- ``foreign_residue``（error，不可自动修）：译文残留源语言字符（排除保护结构内部）
- ``protect_structure``（warn）：``[插值]`` / ``{标签}`` / ``%`` 格式符缺失、重复或错序
- ``term_missing``（warn）：active 术语的 ``dst`` 未出现在译文中
- ``length_anomaly``（warn，不可自动修）：长度相似度过低或译文不足原文 20%
- ``line_mismatch``（error）：显式换行 ``\\n`` 数量不一致
- ``punct_structure``（warn）：标点全半角混用、句末标点缺失、首尾空白不一致、连续重复标点
- ``character_inconsistent``（warn）：角色显示名不一致或与角色卡译名不等

可自动修正的类别在 ``check_items(auto_fix=True)`` 下修正条目，并把问题写入
``review_issues``（``auto_fix=1``、``before_dst`` 存旧值），条目状态置 ``fixed``。
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from ..core.database import Database
from ..core.logging import get_logger
from ..renpy.protect import explicit_newlines, extract_protected, protected_equal
from ..store import characters as characters_store
from ..store import glossary as glossary_store
from ..store import items as items_store
from ..store import review as review_store

logger = get_logger("review.checks")

ISSUE_KINDS: tuple[str, ...] = (
    "foreign_residue",
    "protect_structure",
    "term_missing",
    "length_anomaly",
    "line_mismatch",
    "punct_structure",
    "character_inconsistent",
)

UNFIXABLE_KINDS: frozenset[str] = frozenset({"foreign_residue", "length_anomaly"})
_ERROR_KINDS: frozenset[str] = frozenset({"foreign_residue", "line_mismatch"})

# 保护结构：与 renpy.protect 的提取口径一致（另含 %(name)s 形式）
_PROTECTED_SPAN_RE = re.compile(
    r"\[[^\[\]]*\]|\{[^{}]*\}"
    r"|%\([^)]*\)[#0\-+]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa]"
)
# 与 renpy.protect 完全一致的保护结构正则（用于切分并回填）
_TOKEN_RE = re.compile(
    r"\[[^\[\]]*\]"
    r"|\{[^{}]*\}"
    r"|%(%|\([^)]*\)[#0\-+]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa]"
    r"|[#0\-+]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa])"
)
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_CJK_WORD_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")
_ENGLISH_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_CJK_ASCII_PUNCT_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff][,.!?;:]|[,.!?;:][\u3400-\u4dbf\u4e00-\u9fff]"
)
_REPEAT_PUNCT_RE = re.compile(r"([!?！？,，。.;；:：])\1+")
_TRAILING_CLOSERS = " \t\r\n」』”’\"')）】》"
_TRAILING_GAP_RE = re.compile(r"(?:\s|[」』”’\"')）】》]|\[[^\[\]]*\]|\{[^{}]*\})*$")
_SENTENCE_END = "。！？.!?…"
_PUNCT_PLACEHOLDER = "\ue000"

_FULLWIDTH_MAP = {
    ".": "。",
    ",": "，",
    "!": "！",
    "?": "？",
    ";": "；",
    ":": "：",
}
_SENTENCE_END_MAP = {
    ".": "。",
    "!": "！",
    "?": "？",
    "。": "。",
    "！": "！",
    "？": "？",
}


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """兼容字典与对象属性的字段读取。"""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _is_chinese(lang: str) -> bool:
    """目标语言是否中文（决定标点与残留判定口径）。"""
    return str(lang or "").lower().startswith(("schinese", "chinese", "zh"))


def _severity(kind: str) -> str:
    return "error" if kind in _ERROR_KINDS else "warn"


def _make_issue(
    item: Any,
    kind: str,
    reason: str,
    *,
    fixable: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    """构造一条审校问题记录。"""
    item_id = _field(item, "id")
    issue: dict[str, Any] = {
        "item_id": int(item_id) if item_id is not None else None,
        "kind": kind,
        "severity": _severity(kind),
        "status": "unfixable" if kind == "foreign_residue" else "open",
        "reason": reason,
        "auto_fix": 0,
        "before_dst": None,
        "fixable": bool(fixable and kind not in UNFIXABLE_KINDS),
    }
    issue.update(extra)
    return issue


# --------------------------------------------------------------------- 保护结构修复


def _split_tokens(text: str) -> tuple[list[str], list[str]]:
    """按保护结构切分文本，返回 (普通片段列表 len=k+1, 保护结构列表 len=k)。"""
    segments: list[str] = []
    tokens: list[str] = []
    last = 0
    for match in _TOKEN_RE.finditer(text):
        segments.append(text[last : match.start()])
        tokens.append(match.group(0))
        last = match.end()
    segments.append(text[last:])
    return segments, tokens


def _fix_protect(dst: str, src: str) -> str:
    """按 ``src`` 的保护结构集合与顺序回填译文。"""
    src_tokens = extract_protected(src)
    segments, dst_tokens = _split_tokens(dst)
    if not dst_tokens:
        return "".join(src_tokens) + dst
    out: list[str] = []
    for index, segment in enumerate(segments):
        out.append(segment)
        if index < len(dst_tokens) and index < len(src_tokens):
            out.append(src_tokens[index])
    if len(src_tokens) > len(dst_tokens):
        out.append("".join(src_tokens[len(dst_tokens) :]))
    return "".join(out)


# --------------------------------------------------------------------- 换行修复


def _fix_lines(dst: str, src: str) -> str:
    """按 ``src`` 的显式换行数量合并或拆分译文。"""
    target = explicit_newlines(src)
    current = explicit_newlines(dst)
    if target == current:
        return dst
    parts = dst.split("\\n")
    if current > target:
        kept = parts[:target]
        rest = "".join(parts[target:])
        if target == 0:
            return rest
        return "\\n".join([*kept, rest])
    while len(parts) - 1 < target:
        idx = max(range(len(parts)), key=lambda i: len(parts[i]))
        piece = parts[idx]
        if len(piece) >= 2:
            mid = len(piece) // 2
            parts[idx : idx + 1] = [piece[:mid], piece[mid:]]
        else:
            parts.append("")
    return "\\n".join(parts)


# --------------------------------------------------------------------- 标点检查与修复


def _tail_char(text: str) -> str:
    stripped = text.rstrip(_TRAILING_CLOSERS)
    return stripped[-1] if stripped else ""


def _edge_ws(text: str) -> tuple[str, str]:
    leading_match = re.match(r"^\s*", text)
    trailing_match = re.search(r"\s*$", text)
    leading = leading_match.group(0) if leading_match else ""
    trailing = trailing_match.group(0) if trailing_match else ""
    return leading, trailing


def _punct_reasons(src: str, dst: str, target_is_chinese: bool) -> list[str]:
    """标点结构检查，返回问题原因列表（空列表表示通过）。"""
    if not dst.strip():
        return []
    reasons: list[str] = []
    plain = _PROTECTED_SPAN_RE.sub(_PUNCT_PLACEHOLDER, dst)
    if target_is_chinese and _CJK_RE.search(plain) and _CJK_ASCII_PUNCT_RE.search(plain):
        reasons.append("中英文标点混用")
    src_tail = _tail_char(src)
    # 计算句末字符时忽略保护结构，避免以 {/b} 等标签结尾被判为缺少句末标点
    visible = _PROTECTED_SPAN_RE.sub("", dst)
    dst_tail = _tail_char(visible)
    if src_tail in "。！？.!?" and dst_tail not in _SENTENCE_END and dst_tail != "—":
        reasons.append("译文缺少句末标点")
    if _edge_ws(src) != _edge_ws(dst):
        reasons.append("首尾空白不一致")
    if _REPEAT_PUNCT_RE.search(plain):
        reasons.append("连续重复标点")
    return reasons


def _normalize_segment(segment: str, chinese: bool) -> str:
    """规范化单个非保护片段里的标点。"""
    if not segment:
        return segment

    def _collapse(match: re.Match[str]) -> str:
        char = match.group(1)
        if char in ".。":
            return "……" if chinese else "..."
        if chinese:
            return _FULLWIDTH_MAP.get(char, char) if char in _FULLWIDTH_MAP else char
        reverse = {value: key for key, value in _FULLWIDTH_MAP.items()}
        return reverse.get(char, char)

    result = _REPEAT_PUNCT_RE.sub(_collapse, segment)
    if chinese:
        for ascii_char, full_char in _FULLWIDTH_MAP.items():
            if ascii_char == ".":
                continue
            result = result.replace(ascii_char, full_char)
        # 小数点保留，其余句点转为中文句号
        result = re.sub(r"(?<!\d)\.(?!\d)", "。", result)
    return result


def _insert_sentence_end(text: str, punct: str) -> str:
    """把句末标点插入到末尾空白、闭合符号与保护结构之前。"""
    match = _TRAILING_GAP_RE.search(text)
    position = match.start() if match else len(text)
    return text[:position] + punct + text[position:]


def _fix_punct(dst: str, src: str, target_is_chinese: bool) -> str:
    """规范化译文标点：全半角统一、句末标点补齐、首尾空白一致、折叠重复标点。"""
    if not dst.strip():
        return dst
    parts = re.split(r"(\[[^\[\]]*\]|\{[^{}]*\})", dst)
    normalized_parts: list[str] = []
    for index, part in enumerate(parts):
        if index % 2 == 0:
            normalized_parts.append(_normalize_segment(part, target_is_chinese))
        else:
            normalized_parts.append(part)
    fixed = "".join(normalized_parts)
    src_leading, src_trailing = _edge_ws(src)
    fixed = src_leading + fixed.strip() + src_trailing
    src_tail = _tail_char(src)
    visible = _PROTECTED_SPAN_RE.sub("", fixed)
    dst_tail = _tail_char(visible)
    if src_tail in "。！？.!?" and dst_tail not in _SENTENCE_END and dst_tail != "—":
        punct = _SENTENCE_END_MAP.get(src_tail, src_tail) if target_is_chinese else src_tail
        fixed = _insert_sentence_end(fixed, punct)
    return fixed


# --------------------------------------------------------------------- 术语与角色


def _replace_first(dst: str, term_src: str, term_dst: str, case_sensitive: bool) -> str | None:
    """把译文中首次出现的术语原文替换为固定译名；找不到返回 ``None``。"""
    if not term_src or not term_dst or not dst:
        return None
    if term_dst in dst:
        return None
    haystack = dst if case_sensitive else dst.lower()
    needle = term_src if case_sensitive else term_src.lower()
    index = haystack.find(needle)
    if index < 0:
        return None
    return dst[:index] + term_dst + dst[index + len(term_src) :]


def _term_issues(item: Any, src: str, dst: str, rules: Sequence[Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for rule in rules or ():
        status = str(_field(rule, "status", "active") or "active")
        if status != "active":
            continue
        term_src = str(_field(rule, "src") or "").strip()
        term_dst = str(_field(rule, "dst") or "").strip()
        if not term_src or not term_dst:
            continue
        case_sensitive = bool(_field(rule, "case_sensitive", False))
        haystack = src if case_sensitive else src.lower()
        needle = term_src if case_sensitive else term_src.lower()
        if not needle or needle not in haystack:
            continue
        if term_dst in dst:
            continue
        issues.append(
            _make_issue(
                item,
                "term_missing",
                f"术语 {term_src} 应译为 {term_dst}",
                fixable=True,
                term=term_src,
                expected=term_dst,
                case_sensitive=case_sensitive,
            )
        )
    return issues


def _char_keys(char_obj: Any) -> set[str]:
    keys = {
        str(_field(char_obj, "identifier", "") or "").casefold(),
        str(_field(char_obj, "src_name", "") or "").casefold(),
    }
    for alias in _field(char_obj, "aliases", []) or []:
        keys.add(str(alias).casefold())
    keys.discard("")
    return keys


def _find_character(characters: Sequence[Any], key: str, speaker: str) -> Any | None:
    matched: list[Any] = []
    key_fold = key.casefold()
    speaker_fold = speaker.casefold()
    for char_obj in characters or ():
        keys = _char_keys(char_obj)
        if (key_fold and key_fold in keys) or (speaker_fold and speaker_fold in keys):
            matched.append(char_obj)
    for char_obj in matched:
        if str(_field(char_obj, "dst_name") or "").strip():
            return char_obj
    return matched[0] if matched else None


def _character_issues(
    item: Any, characters: Sequence[Any], baseline: dict[str, str]
) -> list[dict[str, Any]]:
    speaker = str(_field(item, "speaker", "") or "").strip()
    name_src_raw = _field(item, "name_src")
    name_src = str(name_src_raw).strip() if name_src_raw else ""
    name_dst_raw = _field(item, "name_dst")
    name_dst = "" if name_dst_raw is None else str(name_dst_raw)
    target_field = "name_dst"
    if not name_src and str(_field(item, "role", "") or "") == "NAME":
        name_src = str(_field(item, "src", "") or "").strip()
        if name_dst_raw is None:
            dst_raw = _field(item, "dst")
            name_dst = "" if dst_raw is None else str(dst_raw)
            target_field = "dst"
    key = name_src or speaker
    if not key:
        return []
    char_obj = _find_character(characters, key, speaker)
    expected: str | None = None
    if char_obj is not None:
        char_dst = str(_field(char_obj, "dst_name") or "").strip()
        if char_dst:
            expected = char_dst
    if expected is None:
        expected = baseline.get(key)
    if not name_dst.strip():
        if expected:
            baseline.setdefault(key, expected)
        return []
    if expected is None:
        baseline[key] = name_dst.strip()
        return []
    if name_dst.strip() != expected:
        return [
            _make_issue(
                item,
                "character_inconsistent",
                f"角色 {key} 显示名不一致：期望 {expected}，实际 {name_dst.strip()}",
                fixable=True,
                expected=expected,
                actual=name_dst,
                field=target_field,
            )
        ]
    baseline.setdefault(key, expected)
    return []


# --------------------------------------------------------------------- 单条检查


def _collect_issues(
    item: Any,
    rules: Sequence[Any],
    characters: Sequence[Any],
    target_lang: str,
    baseline: dict[str, str],
) -> list[dict[str, Any]]:
    src = str(_field(item, "src", "") or "")
    dst_raw = _field(item, "dst")
    dst = "" if dst_raw is None else str(dst_raw)
    chinese = _is_chinese(target_lang)
    issues: list[dict[str, Any]] = []

    # 1. 源语言残留（排除保护结构内部）
    if dst:
        plain = _PROTECTED_SPAN_RE.sub(" ", dst)
        word_re = _ENGLISH_WORD_RE if chinese else _CJK_WORD_RE
        residues: list[str] = []
        for match in word_re.findall(plain):
            if match not in residues:
                residues.append(match)
        if residues:
            issues.append(
                _make_issue(
                    item,
                    "foreign_residue",
                    f"译文残留源语言片段: {', '.join(residues[:5])}",
                )
            )

    # 2. 保护结构
    if not protected_equal(src, dst):
        issues.append(
            _make_issue(
                item,
                "protect_structure",
                f"保护结构不一致（原文 {extract_protected(src)}，译文 {extract_protected(dst)}）",
                fixable=True,
            )
        )

    # 3. 术语缺失
    issues.extend(_term_issues(item, src, dst, rules))

    # 4. 长度异常
    if src:
        if not dst.strip():
            issues.append(_make_issue(item, "length_anomaly", "译文为空", fixable=False))
        else:
            len_src = len(src)
            len_dst = len(dst)
            length_ratio = len_dst / len_src
            similarity = min(len_src, len_dst) / max(len_src, len_dst)
            if length_ratio < 0.2 or similarity < 0.25:
                issues.append(
                    _make_issue(
                        item,
                        "length_anomaly",
                        f"长度异常（相似度 {similarity:.2f}，译文长度为原文的 {length_ratio:.0%}）",
                        fixable=False,
                    )
                )

    # 5. 显式换行
    if explicit_newlines(src) != explicit_newlines(dst):
        issues.append(
            _make_issue(
                item,
                "line_mismatch",
                f"显式换行数不一致（原文 {explicit_newlines(src)}，译文 {explicit_newlines(dst)}）",
                fixable=True,
            )
        )

    # 6. 标点结构
    reasons = _punct_reasons(src, dst, chinese)
    if reasons:
        issues.append(_make_issue(item, "punct_structure", "；".join(reasons), fixable=True))

    # 7. 角色显示名一致性
    issues.extend(_character_issues(item, characters, baseline))
    return issues


def check_item(
    item: dict[str, Any],
    *,
    rules: Sequence[Any] = (),
    characters: Sequence[Any] = (),
    target_lang: str = "schinese",
) -> list[dict[str, Any]]:
    """对单条条目执行确定性检查，返回命中问题列表（不做自动修正）。"""
    issues = _collect_issues(item, rules, characters, target_lang, {})
    logger.debug(
        "确定性检查命中",
        extra={
            "event": "review.checks.item",
            "detail": {
                "item_id": _field(item, "id"),
                "kinds": [issue["kind"] for issue in issues],
            },
        },
    )
    return issues


# --------------------------------------------------------------------- 自动修正与批量检查


def _apply_issue_fix(work: dict[str, Any], issue: dict[str, Any], target_lang: str) -> bool:
    """按问题类型对工作副本施加确定性修正；有改动返回 ``True``。"""
    kind = issue["kind"]
    src = str(work.get("src") or "")
    dst_raw = work.get("dst")
    dst = "" if dst_raw is None else str(dst_raw)
    if kind == "protect_structure":
        fixed = _fix_protect(dst, src)
        if fixed != dst:
            work["dst"] = fixed
            return True
        return False
    if kind == "line_mismatch":
        fixed = _fix_lines(dst, src)
        if fixed != dst:
            work["dst"] = fixed
            return True
        return False
    if kind == "punct_structure":
        fixed = _fix_punct(dst, src, _is_chinese(target_lang))
        if fixed != dst:
            work["dst"] = fixed
            return True
        return False
    if kind == "term_missing":
        fixed = _replace_first(
            dst,
            str(issue.get("term") or ""),
            str(issue.get("expected") or ""),
            bool(issue.get("case_sensitive")),
        )
        if fixed is not None and fixed != dst:
            work["dst"] = fixed
            return True
        return False
    if kind == "character_inconsistent":
        expected = str(issue.get("expected") or "")
        field = str(issue.get("field") or "name_dst")
        current = work.get(field)
        if expected and (current is None or str(current).strip() != expected):
            work[field] = expected
            return True
        return False
    return False


def _target_lang(db: Database) -> str:
    row = db.query_one("SELECT lang FROM project WHERE id = 1")
    return str(row["lang"]) if row and row.get("lang") else "schinese"


def check_items(
    db: Database, *, item_ids: Sequence[int] | None = None, auto_fix: bool = True
) -> dict[str, Any]:
    """批量执行审校检查并按需自动修正。

    返回 ``{"checked","issues":[...],"auto_fixed","by_kind":{...}}``；
    所有问题写入 ``review_issues``，自动修正过的条目状态置 ``fixed``。
    """
    started = time.perf_counter()
    target_lang = _target_lang(db)
    rules = [
        rule
        for rule in glossary_store.list_rules(db, status="active")
        if rule.get("dst") and rule.get("src")
    ]
    characters = characters_store.list_characters(db)
    if item_ids is not None:
        items = items_store.get_items(db, [int(item_id) for item_id in item_ids])
    else:
        items = db.query(
            "SELECT * FROM items WHERE status != 'skipped' AND dst IS NOT NULL"
            " AND dst != '' ORDER BY id"
        )
    baseline: dict[str, str] = {}
    recorded: list[dict[str, Any]] = []
    by_kind: dict[str, int] = defaultdict(int)
    checked = 0
    auto_fixed = 0
    for item in items:
        if str(item.get("status") or "") == "skipped":
            continue
        work = dict(item)
        initial = _collect_issues(work, rules, characters, target_lang, baseline)
        fixed_issues: list[dict[str, Any]] = []
        if auto_fix and initial:
            for issue in initial:
                if not issue.get("fixable"):
                    continue
                old_dst = work.get("dst")
                if _apply_issue_fix(work, issue, target_lang):
                    issue["auto_fix"] = 1
                    issue["status"] = "fixed"
                    issue["before_dst"] = old_dst
                    fixed_issues.append(issue)
            remaining = _collect_issues(work, rules, characters, target_lang, baseline)
        else:
            remaining = initial
        if fixed_issues:
            old_item_dst = item.get("dst")
            new_dst = work.get("dst")
            changed_dst = new_dst != old_item_dst
            changed_name = work.get("name_dst") != item.get("name_dst")
            if changed_dst or changed_name:
                items_store.set_translation(
                    db,
                    int(item["id"]),
                    str(new_dst if new_dst is not None else (old_item_dst or "")),
                    name_dst=work.get("name_dst") if changed_name else None,
                    status="fixed",
                )
        item_issues = [*fixed_issues, *remaining]
        item_id = int(item["id"])
        for issue in item_issues:
            issue["item_id"] = item_id
        if item_issues:
            review_store.add_issues(db, item_issues)
        auto_fixed += len(fixed_issues)
        for issue in item_issues:
            by_kind[issue["kind"]] += 1
        recorded.extend(item_issues)
        checked += 1

    result = {
        "checked": checked,
        "issues": recorded,
        "auto_fixed": auto_fixed,
        "by_kind": dict(by_kind),
    }
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "审校检查完成",
        extra={
            "event": "review.checks.batch",
            "detail": {
                "checked": checked,
                "issues": len(recorded),
                "auto_fixed": auto_fixed,
                "by_kind": dict(by_kind),
                "auto_fix_enabled": auto_fix,
            },
            "duration_ms": duration_ms,
        },
    )
    return result
