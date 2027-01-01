# 开发文档

本文件描述 renpy-translate 的设计、数据模型、模块契约与工具清单。**模块契约是并行开发的依据，
实现必须与签名一致**；与代码不一致时以本文件为准并同步修订。

---

## 1 目标与非目标

### 1.1 目标

把 Ren'Py 游戏本地化的整条链路做成 MCP 工具 + 一键流水线 + agent 技能：

| 能力 | 说明 |
| --- | --- |
| 解包 | RPA-1.0 / 2.0 / 3.0 / 3.2，只解包不打包，保留原归档 |
| 反编译 | unrpyc 优先，游戏自带 UnRen 兜底 |
| 抽取 | 五种翻译方式，AI 按项目现状推荐并给出理由 |
| 禁翻表 | 规则 + AI 判定，命中条目直接写回原文并记 `skip_reason` |
| 导出 / 导回 | json / xlsx / csv 双向 |
| 角色卡 | 扫描角色 → AI 生成角色卡 → 统一译名 |
| 多 agent 翻译 | 批次规划 + 上下文注入 + 提交校验，翻译由宿主子 agent 完成 |
| 缓存 | 项目级 SQLite，位置身份幂等、哈希复用、断点续跑 |
| 回填 | 只改字符串字面量；写前快照、写后校验、失败回滚 |
| 字体注入 | 内置字体包或指定字体文件，可选 GUI Hook |
| 语言入口 / 默认语言 | 生成语言选择入口、设置启动默认语言 |
| 日志 | 四张日志表 + 文件日志，保留天数可配，自动清理 |

### 1.2 非目标

- 不内置翻译模型调用：翻译由宿主派生的子 agent 完成（本项目只提供批次、上下文与校验）
- 不做 RPA 打包、安卓打包、模组注入、网页翻译向导
- 不做界面（无 GUI）；不提供人工编辑术语表 / 禁翻表的可视化入口（通过工具与导出文件编辑）
- 不修改游戏源码，**除非**用户显式选择「直接翻译 RPY」方式

---

## 2 用户流程与五种翻译方式

### 2.1 标准顺序

```
检测 → 解包 → 反编译 → 抽取 → 禁翻表 → 角色卡 / 术语 → 导出 → 翻译（子 agent）→ 审校 → 回填 → 字体 → 语言入口
```

每一步都可中断：任务状态落库，条目按位置幂等，重跑只处理未完成部分。

### 2.2 五种翻译方式

| 方式 | 代码 | 做什么 | 产物 |
| --- | --- | --- | --- |
| RPY 抽取设置 | `ENGINE` | 调用本机 Ren'Py SDK 的官方翻译生成，产出 `game/tl/<lang>` 骨架，标识符与引擎一致；无 SDK 时降级为自建骨架 | TL 骨架 |
| 翻译抽取到 TL | `TL` | 解析已有 `game/tl/<lang>` 的 `translate` 块与 `strings` 块，抽取条目 | 条目 |
| 直接翻译 RPY | `DIRECT_RPY` | 直接改写 `game/**/*.rpy` 源码里的台词字符串，不走 TL（高风险，必须显式确认） | 改写后的源码 |
| HOOK 翻译 | `HOOK` | 不改源码，生成 `translate <lang> python:` 运行时替换补丁（包裹 `config.replace_text`，按原文从长到短替换） | `replace_text_auto.rpy` |
| 源码翻译 | `SOURCE` | 扫描源码里未被 TL 覆盖的字符串（UI、菜单、`renpy.input`、`renpy.notify`、菜单选项），生成带 `replace-only` 标记的补充 TL 再翻译 | 补充 TL |

方式可叠加：常见组合是 `TL`（主体）+ `SOURCE`（补 UI）+ `HOOK`（兜底漏译）。

### 2.3 AI 决策规则（`renpy/inspect.py: recommend_mode`）

按顺序判断，命中即给出推荐与理由，同时列出备选：

1. `game/` 下有 `.rpa` 且未解包 → 先解包（`need_unpack`）
2. 有 `.rpyc` 但缺同名 `.rpy` → 先反编译（`need_decompile`）
3. `game/tl/<lang>` 存在且有 `translate` 块 → `TL`
4. 无 TL、有 Ren'Py SDK → `ENGINE`
5. 无 TL、无 SDK → `SOURCE`（生成补充 TL）；若源码台词是硬编码且用户不想生成 TL → `DIRECT_RPY`
6. 存在大量未被 TL 覆盖的 UI / 菜单字符串 → 追加 `SOURCE`
7. 存在漏译风险（UI 文本散落、动态拼接）→ 追加 `HOOK`

推荐结果只是建议，执行前必须由调用方（agent + 用户）确认。

---

## 3 架构

```
MCP 宿主（opencode）
  └─ stdio ── renpy-translate-mcp
        ├─ server/tools/*.py     工具注册、参数校验、结果整形（无业务逻辑）
        ├─ pipeline/             一键流水线（串起各模块，翻译阶段外交给宿主）
        ├─ batches/              批次规划、上下文注入、提交校验
        ├─ characters/ glossary/ review/ notranslate/ exporters/
        ├─ renpy/                解析、写回、RPA、RPYC、引擎抽取、源码扫描、HOOK、字体、语言
        ├─ store/                项目级 SQLite 缓存
        └─ core/                 配置、日志、数据库、任务、清理、路径、错误码
```

- 传输：stdio。**stdout 是协议通道**，日志只写 stderr 与文件。
- 每个工具调用一个 `trace_id`（`server/registry.py` 自动分配），贯穿日志与任务。
- 耗时操作走 `core.jobs`：`run_sync` 阻塞返回，`start` 后台返回 `job_id`，用 `job_status` 轮询。
- 工具失败不抛异常给宿主：返回 `{ok: false, code, message, hint, trace_id}`。

---

## 4 数据模型

 schema 定义在 `core/database.py`（`PROJECT_SCHEMA` / `APP_SCHEMA`），这里是字段语义。

### 4.1 项目库 `<游戏根>/.renpy-translate/translate.db`

**project**（单行）：`game_dir` 游戏根、`tl_dir` = `game/tl/<lang>`、`lang`、`src_lang`、
`mode`（当前采用的翻译方式，逗号分隔）、时间戳。

**items**：一条待翻译单元。

| 字段 | 说明 |
| --- | --- |
| `source_kind` | `TL` / `DIRECT_RPY` / `SOURCE` / `HOOK` |
| `file` | 相对游戏根的 POSIX 路径 |
| `line_no` | 1-based 行号 |
| `block_kind` | `LABEL` / `STRINGS` / `PYTHON` / `OTHER` / `SOURCE` |
| `role` | `DIALOGUE` / `NAME` / `STRING` |
| `speaker` | 说话人标识（代码侧 token） |
| `src` / `dst` | 原文 / 译文（空表示未译） |
| `name_src` / `name_dst` | 说话人显示名原文 / 译文 |
| `status` | `pending` / `translated` / `reviewing` / `fixed` / `failed` / `skipped` |
| `skip_reason` | 判定不翻译的原因（`status=skipped` 时必填） |
| `src_hash` | `sha256(normalize(src))` 前 32 位，用于翻译复用 |
| `context` | JSON：`{label, source_line, block, neighbors}`，供翻译参考 |

位置身份 `UNIQUE(source_kind, file, line_no, role)`，重复抽取走 UPSERT，已有译文不丢。

**notranslate_rules**：`pattern` + `kind`（`regex` / `literal` / `prefix` / `suffix`）+ `category` +
`enabled` + `note` + `source`（`builtin` / `user` / `ai`）。

**characters**：`identifier`（代码侧标识）、`src_name`、`dst_name`、`aliases`（JSON 数组）、
`kind`（`character` / `dynamic` / `say` / `alias`）、`card`（JSON 角色卡）、`status`（`draft` / `confirmed` / `rejected`）、
`evidence`（JSON 证据）。

**glossary_rules**：`src` → `dst` + `info` + `category` + `case_sensitive` +
`status`（`candidate` / `active` / `rejected` / `conflict`）+ `evidence`。

**review_issues**：`item_id`、`kind`、`severity`、`status`、`reason`、`auto_fix`、`before_dst`。

**batches**：`batch_key`（唯一）、`item_ids`（JSON 数组）、`status`（`planned` / `claimed` / `submitted` / `failed`）、
`agent` / `model` / `thinking`（谁用什么模型做的）、`result`（JSON 统计）。

**snapshots** / **exports** / **meta**：快照记录、导出记录、键值元数据。

### 4.2 全局库 `%APPDATA%/renpy-translate/app.db`

四张日志表（`tool_logs` / `llm_logs` / `job_logs` / `system_logs`）与 `jobs` 表，字段见 `core/database.py`。

---

## 5 模块契约

签名是契约：参数名、返回结构必须一致。实现内部可自由。

### 5.1 `store/`

```python
# store/models.py
@dataclass
class ItemDraft:
    source_kind: str
    file: str                 # 相对游戏根的 POSIX 路径
    line_no: int              # 1-based
    block_kind: str
    role: str
    src: str
    name_src: str | None = None
    speaker: str | None = None
    context: dict | None = None

@dataclass
class CharacterDraft:
    identifier: str
    src_name: str
    kind: str = "say"         # character | dynamic | say | alias
    aliases: list[str] = field(default_factory=list)
    evidence: dict | None = None

# store/project.py
def bind_project(game_dir: Path | str, lang: str = "schinese", *, src_lang: str = "auto", mode: str = "") -> dict
def get_project(game_dir: Path | str) -> Project          # 未绑定抛 PROJECT_NOT_SET
def project_info(game_dir: Path | str) -> dict
def open_db(game_dir: Path | str) -> Database             # 按路径缓存连接
def close_db(game_dir: Path | str | None = None) -> None

# store/items.py
def normalize_src(text: str) -> str
def compute_src_hash(src: str) -> str
def upsert_items(db: Database, drafts: Sequence[ItemDraft]) -> dict      # {"inserted","updated","unchanged"}
def list_items(db, *, status=None, source_kind=None, file=None, limit=100, offset=0) -> list[dict]
def get_items(db, item_ids: Sequence[int]) -> list[dict]
def items_stats(db) -> dict                                                # {"total","by_status":{},"by_source_kind":{},"by_role":{}}
def set_translation(db, item_id: int, dst: str, *, name_dst: str | None = None, status: str = "translated") -> dict
def mark_skipped(db, item_id: int, reason: str) -> dict
def reset_status(db, item_ids: Sequence[int], status: str = "pending") -> int
def reuse_by_hash(db) -> int
def delete_items(db, *, source_kind: str | None = None, file: str | None = None) -> int

# store/notranslate.py
BUILTIN_RULES: tuple[dict, ...]        # {"pattern","kind","category","note"}
def seed_builtin_rules(db) -> int
def list_rules(db, *, enabled_only: bool = False) -> list[dict]
def add_rule(db, pattern: str, kind: str, category: str, *, note=None, enabled=True, source="user") -> dict
def update_rule(db, rule_id: int, *, enabled=None, note=None, pattern=None) -> dict
def remove_rule(db, rule_id: int) -> bool

# store/characters.py
def upsert_characters(db, drafts: Sequence[CharacterDraft]) -> dict
def list_characters(db, *, status: str | None = None) -> list[dict]
def get_character(db, character_id: int) -> dict
def update_character(db, character_id: int, *, dst_name=None, aliases=None, card=None, status=None) -> dict

# store/glossary.py
def upsert_rules(db, candidates: Sequence[dict]) -> dict
def list_rules(db, *, status: str | None = None) -> list[dict]
def set_rule_status(db, rule_id: int, status: str, *, dst: str | None = None) -> dict

# store/review.py
def add_issues(db, issues: Sequence[dict]) -> int
def list_issues(db, *, item_id=None, status=None, limit=100) -> list[dict]
def resolve_issue(db, issue_id: int, status: str, *, before_dst: str | None = None) -> dict

# store/batches.py
def create_batch(db, batch_key: str, item_ids: Sequence[int], *, agent=None, model=None, thinking=None) -> dict
def get_batch(db, batch_key: str) -> dict                  # 不存在抛 BATCH_NOT_FOUND
def list_batches(db, *, status=None, limit=50) -> list[dict]
def update_batch(db, batch_key: str, *, status=None, result=None, agent=None, model=None, thinking=None) -> dict

# store/snapshots.py
def record_snapshot(db, kind: str, path: Path | str, *, note: str | None = None) -> dict
def list_snapshots(db, *, kind=None, limit=50) -> list[dict]
def prune_snapshots(db, keep: int = 10) -> int

# store/exports.py
def record_export(db, path: Path | str, fmt: str, item_count: int) -> dict
def list_exports(db, limit: int = 50) -> list[dict]
```

### 5.2 `renpy/`

```python
# renpy/models.py —— 移植自参考项目，字段保持一致
class ParseError(ValueError): ...
@dataclass class TlString: start, end, content_start, content_end, quote, raw, value
@dataclass class TlStatement: kind, speaker_kind, speaker, speaker_literal, dialogue, literals, skeleton
@dataclass class TlEntry: block_kind, role, line_no, template_line_no, src, dst, name_src, name_dst,
                           speaker, speaker_kind, template_skeleton, target_skeleton,
                           template_literal_count, target_literal_count, target_literal
@dataclass class TlBlock: kind, lang, name, header_line_no, start_line, end_line, entries
@dataclass class TlDocument: blocks, errors, path  (+ entries / block_count / entry_count 属性)

# renpy/escapes.py
def decode_escapes(raw: str) -> str
def encode_escapes(value: str, quote: str = '"') -> str

# renpy/parser.py
def parse_tl_text(text: str) -> TlDocument
def parse_tl_file(path: Path | str) -> TlDocument
def iter_tl_files(tl_dir: Path | str) -> Iterator[Path]

# renpy/extract.py
def extract_items(doc: TlDocument, *, rel_path: str, source_kind: str = "TL") -> list[ItemDraft]

# renpy/writeback.py
def apply_translations(path: Path | str, mapping: dict[int, str]) -> None     # 只改目标行字面量

# renpy/validate.py
def extract_protected(text: str) -> list[str]
def validate_tl_text(text: str) -> list[str]                                 # 空列表表示通过

# renpy/snapshot.py
def snapshot_dir(source: Path | str, dest: Path | str) -> Path
def restore_snapshot(snapshot: Path | str, target: Path | str) -> None

# renpy/rpa.py
def list_rpa_files(game_dir: Path | str) -> list[Path]
def unpack_rpa(game_dir: Path | str) -> dict          # {"archives","files","skipped","duration_ms"}

# renpy/decompile.py
def decompile_rpyc(game_dir: Path | str, *, overwrite: bool = False, use_unren: bool = True) -> dict
# {"decompiled_count","failed","method","duration_ms"}；无 rpyc 抛 RPYC_NOT_FOUND

# renpy/engine_extract.py
def detect_renpy_sdk(sdk_path: str | None = None) -> Path | None
def run_engine_extract(game_dir, lang, *, sdk_path=None, timeout=900) -> dict   # 无 SDK 抛 RENPY_SDK_NOT_FOUND
def build_tl_skeleton(game_dir, lang, *, overwrite: bool = False) -> dict      # 自建骨架降级
# 支持有说话人与旁白两种 Say 形式及单/三引号；规范化代码与摘要对齐官方抽取
# 多行未闭合、显式 id、无法识别的尾部子句记 warnings；菜单选项与屏幕/样式/Python 块内文本不算 Say

# renpy/source_scan.py
def scan_source_strings(game_dir, tl_dir, lang, *, mode: str = "precise") -> list[dict]
# mode: precise（text/textbutton/label/renpy.input/renpy.notify/菜单选项）| aggressive（额外扫字符串字面量）
# 返回条目含已被 TL strings 覆盖的原文（covered=True），调用方按 covered 过滤
def write_supplement_tl(game_dir, tl_dir, lang, entries: Sequence[dict], *, overwrite=False) -> dict

# renpy/direct_rpy.py
def plan_direct_rpy(game_dir, *, lang: str = "schinese") -> list[dict]
# 每项：{"file","line_no","speaker","src","skeleton"}；skeleton 用于写回时只替换字面量
def apply_direct_rpy(game_dir, mapping: dict[str, dict[int, str]], *, backup: bool = True) -> dict
# {"written_files","written_lines","backup_dir","failed"}

# renpy/replace_patch.py
def build_replace_plan(game_dir, lang, tl_dir: Path | None = None) -> dict
# {"output_path","pairs":[[old,new]],"old_new_count","supplement_count","conflict_count","total_count"}
def write_replace_script(output_path, pairs, *, lang="schinese", tl_dir=None, backup=True) -> Path

# renpy/tl_scan.py —— TL 里 translate 块的解析与扫描（字体包注入与角色译名写入共用）
@dataclass class TlEntry: path, language, kind, identity, value, line_no, end_line
def parse_entries(path: Path, text: str) -> list[TlEntry]
def read_text(path: Path) -> str
def scan_entries(root, *, exclude_dir_names=..., exclude_files=...) -> list[TlEntry]
def string_identities(entries, *, language: str | None = None) -> set[str]
# 同一语言下 old 与翻译 label 只能定义一次，重复会让 Ren'Py 启动抛 already exists

# renpy/font_pack.py
def inject_font_pack(game_dir, language="chinese", *, gui_hook=False, custom_font=None) -> dict
# base_box 合并：已有 TL（tl/<lang> 下 base_box 之外）与 game 侧只读源已定义的 key 一律跳过，
#   跳过项在返回的 skipped_tl_keys 里；base_box 受管条目与其它来源重复定义 → 冲突拒绝（零修改）

# renpy/fonts.py
def scan_fonts(game_dir) -> dict                  # {"script_refs":[...],"font_files":[...],"compiled_only":n}
def inject_font(game_dir, lang, *, font_path=None, pack: str = "builtin", gui_hook: bool = False) -> dict
def replace_font(game_dir, old_ref: str, new_font_path: Path | str) -> dict

# renpy/language.py
def ensure_language_entry(game_dir, lang: str) -> dict
def set_default_language(game_dir, lang: str) -> dict

# renpy/inspect.py
def inspect_project(game_dir, lang: str = "schinese") -> dict
def recommend_mode(inspection: dict) -> dict       # {"recommended","reasons","alternatives","need_unpack","need_decompile"}
```

`inspect_project` 返回结构（`recommend_mode` 的输入）：

```json
{
  "game_dir": "...", "game_dir_exists": true, "lang": "schinese",
  "rpa_files": ["game/archive.rpa"], "rpyc_files": 12, "rpy_files": 30,
  "rpyc_without_rpy": 12, "tl_dir_exists": false, "tl_files": 0, "tl_blocks": 0,
  "source_say_lines": 420, "source_ui_strings": 85, "uncovered_strings": 12,
  "renpy_sdk": null, "unren_scripts": [], "engine_version": null
}
```

### 5.3 `notranslate/`

```python
# notranslate/rules.py
CATEGORIES: tuple[str, ...]   # number,url,path,code,tag,placeholder,symbol,already_target,unit,ai_judged
@dataclass class Rule: id, pattern, kind, category, enabled, note, source
@dataclass class Classification: skip: bool; category: str | None; reason: str | None; rule_id: int | None
def load_rules(db) -> list[Rule]
def classify(text: str, rules: Sequence[Rule]) -> Classification
def needs_ai_judgement(text: str, rules: Sequence[Rule]) -> bool

# notranslate/service.py
def classify_items(db, *, item_ids: Sequence[int] | None = None, dry_run: bool = False) -> dict
# {"checked","skipped","by_category":{...},"dry_run"}
```

内置规则必须覆盖：纯数字与数值、URL、邮箱、IP、文件路径与资源文件名、Ren'Py 插值 `[..]` 与文本标签 `{..}`、
`%` 格式符、占位符（`{0}` / `%1` / `$(var)` / `{{..}}`）、纯符号与表情、颜色值 `#rrggbb`、版本号、分辨率、
代码标识符、已是目标语言的文本。命中即 `status=skipped` + `skip_reason`，译文直接用原文。

规则无法判定的「无意义文本」交给模型：条目进入批次时带 `ai_judge=true`，
子 agent 返回 `{"item_id":..,"skip":true,"reason":".."}` 即标记 `skipped`。

匹配语义：`regex` 用 `re.fullmatch`（整串匹配，忽略大小写），`literal` 整串相等，`prefix` / `suffix` 前后缀匹配。
`already_target` 类别只在目标语言为中文（`schinese` / `chinese` / `zh*`）时启用，
用 `store.notranslate.rules_for_lang(db, lang)` 取当前语言可用规则。
首次访问禁翻表时必须调用 `store.notranslate.seed_builtin_rules(db)` 幂等补齐内置规则。

### 5.4 `exporters/`

```python
COLUMNS: tuple[str, ...] = (
    "item_id","source_kind","file","line_no","role","speaker","src","dst",
    "name_src","name_dst","status","skip_reason","label","note",
)
def export_items(db, dest: Path | str, fmt: str, *, status=None, source_kind=None, include_skipped=True) -> dict
# {"path","format","item_count","columns"}；fmt ∈ json|xlsx|csv；csv 用 utf-8-sig
def import_translations(db, src: Path | str, fmt: str | None = None, *, dry_run: bool = False) -> dict
# {"matched","updated","rejected":[{"item_id","reason"}],"dry_run"}；按 item_id 匹配，缺 item_id 时按 file+line_no+role
```

### 5.5 `characters/` `glossary/` `review/` `batches/`

```python
# characters/scanner.py
def scan_characters(game_dir, tl_dir: Path | None = None) -> list[CharacterDraft]
def parse_say_lines(text: str) -> list[dict]           # {"line_no","speaker","speaker_kind","text"}
def parse_character_defs(text: str) -> list[CharacterDraft]
def parse_strings_names(tl_dir) -> list[tuple[str, str]]   # (old, new) 姓名条目

# characters/cards.py
CARD_FIELDS = ("identifier","src_name","dst_name","aliases","gender","role","speech_style","notes","evidence")
def build_cards(db, *, limit: int | None = None) -> list[dict]     # 生成草案，status=draft
def read_cards(db, *, status: str | None = None) -> list[dict]
def write_cards(db, cards: Sequence[dict]) -> dict                  # AI 写回 dst_name/aliases/card/status
def build_injection(db, speakers: Sequence[str]) -> str             # 注入提示词的角色块

# glossary/collect.py
def collect_evidence(db, *, budget_chars: int = 4000) -> list[dict]  # [{"text","count","files","samples"}]
# glossary/validate.py
def validate_rules(db, candidates: Sequence[dict]) -> dict            # {"active","rejected","conflict"}
# glossary/inject.py
def build_injection(db, srcs: Sequence[str], *, budget_chars: int = 1200) -> str
def check_terms(db, item: dict) -> list[dict]
# glossary/service.py
def run_glossary(db, *, candidates: Sequence[dict] | None = None) -> dict

# review/checks.py
ISSUE_KINDS = ("foreign_residue","protect_structure","term_missing","length_anomaly",
               "line_mismatch","punct_structure","character_inconsistent")
def check_item(item: dict, *, rules=(), characters=(), target_lang="schinese") -> list[dict]
def check_items(db, *, item_ids=None, auto_fix: bool = True) -> dict
# {"checked","issues":[{...}],"auto_fixed","by_kind":{...}}

# batches/planner.py
def plan_batches(db, *, source_kind=None, file=None, status="pending",
                 batch_items: int = 40, batch_chars: int = 6000) -> dict
# {"batches":[{"batch_key","item_ids","item_count","chars","file"}],"total_items","total_batches"}

# batches/context.py
def build_context(db, items: Sequence[dict]) -> dict
# {"characters":[...],"glossary":[...],"notranslate":[...],"protected_hint":"...","target_lang":"schinese"}

# batches/io.py
def read_batch(db, batch_key: str, *, mode: str = "translate") -> dict
# {"batch_key","mode","items":[{item_id,file,line_no,role,speaker,src,name_src,status,ai_judge,skip_reason}],
#  "context":{...},"instructions":"..."}
def write_batch(db, batch_key: str, translations: Sequence[dict], *, mode: str = "translate") -> dict
# {"accepted","rejected":[{"item_id","reason"}],"warnings":[{"item_id","reason"}],"batch_status"}
```

`write_batch` 校验规则（任一不通过即退回该条，`status` 保持 `pending`，并记 `TRANSLATION_REJECTED`）：

1. `item_id` 必须属于该批次
2. `dst` 非空；`skip=true` 时必须给 `reason`
3. 保护结构集合与顺序与 `src` 一致（`[var]`、`{tag}`、`%` 格式符）
4. 显式换行行数与 `src` 一致
5. 命中禁翻表且未标记 `skip` 的条目，译文不得偏离原文
6. `active` 术语的 `dst` 必须出现在译文中（缺失记 `term_missing`，只进 `warnings`，条目仍被接受）

`rejected` 只含被退回的条目（需修正后重提）；`warnings` 是已接受但带警告的条目，无需重提。

### 5.6 `pipeline/`

```python
STAGES = ("detect","unpack","decompile","extract","export","translate","apply","font","language","done")
def run_pipeline(game_dir, lang="schinese", *, stages=None, mode="auto", stop_after=None,
                 auto_apply=True, background=False) -> dict
# 逐阶段返回 {"stage","ok","detail",...}；translate 阶段不执行翻译，返回
# {"stage":"translate","awaiting_translation":true,"batches":[...]}，由宿主完成翻译后调 apply_translations
# 或再次 run_pipeline(stages=["apply","font","language"])
```

---

## 6 工具清单

工具注册在 `server/tools/`，每个模块暴露 `register(mcp)`。所有工具第一个参数是 `game_dir`（游戏根目录绝对路径）。

| 工具 | 读/写 | 说明 |
| --- | --- | --- |
| `server_info` | 读 | 服务器信息与配置摘要 |
| `project_bind` | 写 | 绑定项目并建库；`lang` 默认 `schinese` |
| `project_close` | 写 | 关闭项目数据库连接，释放文件句柄 |
| `project_info` | 读 | 项目信息与条目统计 |
| `inspect_project` | 读 | 检测 rpa / rpyc / rpy / tl / SDK 现状 |
| `recommend_translation_mode` | 读 | AI 推荐翻译方式与理由 |
| `list_rpa_files` / `unpack_rpa` | 读 / 写 | 解包 |
| `decompile_rpyc` | 写 | 反编译 |
| `extract_tl` | 写 | 翻译抽取到 TL |
| `extract_engine` | 写 | RPY 抽取设置（官方引擎，无 SDK 时 `fallback_skeleton=true` 用自建骨架） |
| `scan_source_strings` / `write_supplement_tl` | 读 / 写 | 源码翻译 |
| `plan_direct_rpy` / `apply_direct_rpy` | 读 / 写 | 直接翻译 RPY（写需 `confirm=true`） |
| `build_hook_patch` | 写 | HOOK 翻译（运行时替换补丁） |
| `notranslate_list` / `notranslate_add` / `notranslate_update` / `notranslate_remove` | 读 / 写 | 禁翻表增删改查 |
| `notranslate_classify` | 写 | 按规则判定并标记 `skipped` |
| `export_items` / `import_translations` | 写 | 导出与导回 |
| `scan_characters` / `build_character_cards` / `read_character_cards` / `write_character_cards` | 读写 | 角色卡 |
| `glossary_collect` / `glossary_validate` / `glossary_list` | 读写 | 术语 |
| `plan_batches` / `read_batch` / `write_batch` / `batch_status` | 读写 | 多 agent 翻译 |
| `review_checks` | 写 | 确定性审校检查与自动修正 |
| `apply_translations` | 写 | 回填到游戏（按 `source_kind` 分派：TL 写回、DIRECT_RPY 改源码、HOOK 重建补丁） |
| `snapshot_list` / `snapshot_restore` | 读 / 写 | 快照与回滚 |
| `inject_font` / `font_scan` / `font_replace` | 读 / 写 | 字体注入 |
| `ensure_language_entry` / `set_default_language` | 写 | 语言入口与默认语言 |
| `run_pipeline` | 写 | 一键流水线 |
| `job_status` / `job_list` / `job_cancel` | 读 / 写 | 任务轮询与取消 |
| `read_logs` / `log_retention_get` / `log_retention_set` / `cleanup_logs` | 读 / 写 | 日志 |

---

## 7 写回、快照与回滚

1. 写前：`snapshot_dir` 把目标目录整树拷到 `<游戏根>/.renpy-translate/snapshots/<kind>_<ts>/`，记入 `snapshots` 表
2. 只改字符串字面量：保留缩进、引号、行尾与其他语句
3. 写前自校验（`validate_tl_text`），不通过整体拒绝、零写入
4. 原子写：`<file>.tmp` + `fsync` + `os.replace`
5. 写后校验；失败自动回滚到快照，并在返回里如实给 `restored`
6. 缺少译文的条目跳过，不生成空行

`DIRECT_RPY` 与字体 / 语言入口的写操作额外在 `backups/` 留一份带时间戳的备份。

---

## 8 日志与清理

- 工具层自动记录入参、返回摘要、耗时、异常到 `tool_logs`
- 业务模块用 `get_logger("模块.子模块")`，通过 `extra={"event":..., "detail":{...}, "duration_ms":...}` 写结构化字段
- 外部调用（Ren'Py 引擎、子进程）用 `log_job` 或 `write_log("job_logs", ...)` 记录状态与耗时
- 子 agent 的模型调用由宿主执行，宿主可用 `log_llm_call` 登记（工具 `record_llm_call` 暴露）
- 保留天数：`config.json` 的 `logging.retention_days`，四张表各一项，默认 7 天，范围 1–365
- 清理：启动一次 + 每 6 小时一次；单表单次最多删 5000 行；结果写 `system_logs`

---

## 9 测试策略

- 单元：解析器（块识别、old/new 配对、说话人 token、转义、未闭合引号）、写回（只改字面量、缩进引号保留）、
  保护结构比较、禁翻规则、导出导入往返、批次校验、审校六类检查
- 集成：SQLite 迁移与 UPSERT 幂等、哈希复用、日志写入与清理、任务取消
- 端到端：`tests/fixtures` 最小工程跑「抽取 → 批次 → 写回 → 再次抽取复用」，全流程不联网
- 要求：纯函数优先，临时目录用 `tmp_path`；外部进程（Ren'Py SDK、UnRen）在测试里用 monkeypatch 替身

---

## 10 错误码

见 `core/errors.py` 的 `ERROR_CODES`。新增错误码必须同时补处置提示。
