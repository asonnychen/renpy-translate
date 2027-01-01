"""术语证据收集：从条目原文提取候选专有名词并附带出现证据。

启发式候选（无模型参与）：
- 大写开头单词与连续 2–4 个大写开头词组成的短语（如 ``Silver Key``）；
- 引号内的名称片段；
- 连续片假名（如 ``アリス``）；
- 英文与日文混合词（如 ``アリスsama``）。

只保留全文出现次数 >= 2 的候选，并附带文件、样本、位置与行占比证据。
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from ..core.database import Database
from ..core.logging import get_logger

logger = get_logger("glossary.collect")

# 常见英文停用词/普通词（小写）；用于过滤证据候选与校验普通词误伤
STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "after",
        "again",
        "ah",
        "all",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "behind",
        "but",
        "by",
        "can",
        "come",
        "could",
        "did",
        "do",
        "does",
        "dont",
        "down",
        "even",
        "fine",
        "for",
        "from",
        "get",
        "give",
        "go",
        "going",
        "good",
        "got",
        "had",
        "has",
        "have",
        "he",
        "hello",
        "her",
        "here",
        "hey",
        "hi",
        "him",
        "his",
        "how",
        "huh",
        "hmm",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "know",
        "let",
        "like",
        "look",
        "made",
        "make",
        "may",
        "me",
        "might",
        "more",
        "most",
        "must",
        "my",
        "need",
        "no",
        "nope",
        "not",
        "now",
        "of",
        "off",
        "oh",
        "ok",
        "okay",
        "on",
        "one",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "please",
        "really",
        "right",
        "said",
        "say",
        "see",
        "she",
        "should",
        "so",
        "some",
        "sorry",
        "sure",
        "take",
        "tell",
        "than",
        "thank",
        "thanks",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "think",
        "this",
        "those",
        "to",
        "told",
        "too",
        "two",
        "uh",
        "up",
        "us",
        "very",
        "wait",
        "want",
        "was",
        "we",
        "well",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "would",
        "wow",
        "yeah",
        "yes",
        "yep",
        "you",
        "your",
    }
)

_CAP_RUN_RE = re.compile(r"[A-Z][A-Za-z'\-]*(?:[ \t]+[A-Z][A-Za-z'\-]*){0,3}")
_KATAKANA_RE = re.compile(r"[\u30A1-\u30FA\u30FC]{2,}")
_QUOTED_RE = re.compile(r"[\"“「『]([A-Z][A-Za-z0-9' \-]{1,30})[\"”」』]")
_MIXED_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9]*[\u3040-\u30ff][\u30ffA-Za-z0-9]*"
    r"|[\u3040-\u30ff][\u30ffA-Za-z0-9]*[A-Za-z][A-Za-z0-9]*"
)

_MAX_PHRASE_WORDS = 4
_MAX_SAMPLES = 3
_MAX_POSITIONS = 20


class _EvidenceBuilder:
    """累计单个候选的出现次数、文件、样本与位置。"""

    def __init__(self) -> None:
        self.count = 0
        self.files: list[str] = []
        self.samples: list[str] = []
        self.positions: list[dict[str, Any]] = []

    def add(self, file_name: str, line_no: int, src: str, occurrence: int = 1) -> None:
        self.count += occurrence
        if file_name and file_name not in self.files:
            self.files.append(file_name)
        snippet = src.strip()
        if snippet and snippet not in self.samples and len(self.samples) < _MAX_SAMPLES:
            self.samples.append(snippet)
        if len(self.positions) < _MAX_POSITIONS:
            self.positions.append({"file": file_name, "line_no": line_no})

    def to_evidence(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "files": list(self.files),
            "samples": list(self.samples),
            "positions": list(self.positions),
        }


def _iter_cap_phrases(text: str) -> list[str]:
    """提取大写开头词与连续 2–4 词短语（跳过停用词）。"""
    phrases: list[str] = []
    for match in _CAP_RUN_RE.finditer(text):
        words = match.group(0).split()
        for start in range(len(words)):
            if words[start].lower() in STOPWORDS:
                continue
            phrase_words: list[str] = []
            for end in range(start, min(start + _MAX_PHRASE_WORDS, len(words))):
                word = words[end]
                if word.lower() in STOPWORDS:
                    break
                phrase_words.append(word)
                phrases.append(" ".join(phrase_words))
    return phrases


def _iter_quoted_names(text: str) -> list[str]:
    names: list[str] = []
    for match in _QUOTED_RE.finditer(text):
        name = match.group(1).strip()
        if name and name.lower() not in STOPWORDS:
            names.append(name)
    return names


def load_items(db: Database) -> list[dict[str, Any]]:
    """读取全部非 skipped 条目，按 ``file``、``line_no`` 排序。"""
    return db.query("SELECT * FROM items WHERE status != 'skipped' ORDER BY file, line_no, id")


def evidence_for_src(items: Sequence[dict[str, Any]], src: str) -> dict[str, Any]:
    """按字面（区分大小写）统计 ``src`` 在条目原文中的出现次数与样本。"""
    text = str(src or "")
    if not text:
        return {"files": [], "samples": [], "count": 0, "positions": []}
    builder = _EvidenceBuilder()
    for item in items:
        if str(item.get("status") or "") == "skipped":
            continue
        item_src = str(item.get("src") or "")
        hits = item_src.count(text)
        if hits <= 0:
            continue
        builder.add(
            str(item.get("file") or ""),
            int(item.get("line_no") or 0),
            item_src,
            occurrence=hits,
        )
    return builder.to_evidence()


def line_ratio_for_src(items: Sequence[dict[str, Any]], src: str) -> float:
    """返回包含 ``src``（忽略大小写子串）的条目行占全部非 skipped 条目的比例。"""
    text = str(src or "")
    if not text:
        return 0.0
    lines = [
        str(item.get("src") or "") for item in items if str(item.get("status") or "") != "skipped"
    ]
    if not lines:
        return 0.0
    needle = text.lower()
    hit_lines = sum(1 for line in lines if needle in line.lower())
    return hit_lines / len(lines)


def collect_evidence(db: Database, *, budget_chars: int = 4000) -> list[dict[str, Any]]:
    """从条目原文收集出现次数 >= 2 的候选与证据，按 ``budget_chars`` 截断。

    返回 ``[{"text","count","files","samples","positions","line_ratio"}]``，
    按出现次数降序、字面升序排列。
    """
    started = time.perf_counter()
    items = load_items(db)
    builders: dict[str, _EvidenceBuilder] = defaultdict(_EvidenceBuilder)
    for item in items:
        src = str(item.get("src") or "")
        if not src:
            continue
        file_name = str(item.get("file") or "")
        line_no = int(item.get("line_no") or 0)
        found: list[str] = []
        found.extend(_iter_cap_phrases(src))
        found.extend(_iter_quoted_names(src))
        found.extend(m.group(0) for m in _KATAKANA_RE.finditer(src))
        found.extend(m.group(0) for m in _MIXED_RE.finditer(src))
        for text in found:
            if len(text) < 2 or text.lower() in STOPWORDS:
                continue
            builders[text].add(file_name, line_no, src)

    all_lines = [str(item.get("src") or "") for item in items]
    candidates: list[dict[str, Any]] = []
    for text, builder in builders.items():
        if builder.count < 2:
            continue
        evidence = builder.to_evidence()
        needle = text.lower()
        hit_lines = sum(1 for line in all_lines if needle in line.lower())
        evidence["line_ratio"] = (hit_lines / len(all_lines)) if all_lines else 0.0
        candidates.append({"text": text, **evidence})
    candidates.sort(key=lambda entry: (-int(entry["count"]), str(entry["text"])))

    budget = int(budget_chars)
    if budget <= 0:
        candidates = []
    else:
        trimmed: list[dict[str, Any]] = []
        used = 0
        for entry in candidates:
            cost = len(str(entry["text"])) + sum(len(s) for s in entry["samples"]) + 16
            if used + cost > budget:
                break
            trimmed.append(entry)
            used += cost
        candidates = trimmed

    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    logger.info(
        "术语证据收集完成",
        extra={
            "event": "glossary.collect",
            "detail": {
                "items": len(items),
                "candidates": len(candidates),
                "budget_chars": budget,
            },
            "duration_ms": duration_ms,
        },
    )
    return candidates
