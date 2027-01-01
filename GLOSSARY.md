# 术语表（GLOSSARY）

代码、文档、工具描述与日志字段统一用下表的术语。

| 术语 | 英文 / 字段 | 定义 |
| --- | --- | --- |
| 游戏根目录 | `game_dir` | 含 `game/` 子目录的 Ren'Py 工程根目录，所有工具的第一个参数 |
| 游戏目录 | `game/` | `game_dir/game`，脚本与资源所在目录 |
| TL 目录 | `tl_dir` | `game/tl/<lang>`，翻译文件所在目录 |
| 目标语言 | `lang` | Ren'Py 语言代码，如 `schinese`（默认） |
| 翻译方式 | translation mode | 五种之一：`ENGINE`（RPY 抽取设置）、`TL`（翻译抽取到 TL）、`DIRECT_RPY`（直接翻译 RPY）、`HOOK`（运行时替换）、`SOURCE`（源码翻译） |
| 条目 | item / `items` | 一条待翻译或已翻译的文本单元，位置身份 = `source_kind + file + line_no + role` |
| 槽位类型 | `role` | `DIALOGUE`（台词）、`NAME`（说话人显示名）、`STRING`（strings 条目） |
| 来源类型 | `source_kind` | 条目来自哪种翻译方式：`TL` / `DIRECT_RPY` / `SOURCE` / `HOOK` |
| 禁翻表 | no-translate rules / `notranslate_rules` | 命中即不翻译的规则集合；命中条目直接写回原文并记 `skip_reason` |
| 角色卡 | character card | 「角色标识 ↔ 原文名 ↔ 译名 ↔ 别名 ↔ 设定」的结构化记录，AI 生成后可确认 |
| 术语规则 | glossary rule / `glossary_rules` | `src -> dst` 映射，附说明与证据；只有 `active` 参与注入与审校 |
| 保护结构 | protected structure | 译文中必须原样保留的结构：`[变量]`、`{文本标签}`、`%` 格式符、显式换行 |
| 批次 | batch / `batches` | 一次交给单个子 agent 的条目集合，带上下文（角色卡、术语、禁翻表） |
| 写回 | writeback / apply | 把 `items.dst` 按位置写回目标文件，只改字符串字面量 |
| 快照 | snapshot | 写操作前对目标目录的整树拷贝，用于回滚 |
| 补充抽取 | supplement extraction | 扫描源码里未被 TL 覆盖的字符串，生成带 `replace-only` 标记的 old/new 块 |
| 运行时替换补丁 | runtime replace patch | `translate <lang> python:` 块，包裹 `config.replace_text` 按原文从长到短替换 |
| RPA | RPA archive | Ren'Py 归档格式，支持 RPA-1.0 / 2.0 / 3.0 / 3.2；只解包不打包 |
| RPYC | compiled script | Ren'Py 编译后的脚本，反编译用 unrpyc，游戏自带 UnRen 兜底 |
| 翻译复用 | translation reuse | 新条目按 `src_hash` 命中已翻译条目时直接复制译文，不请求模型 |
