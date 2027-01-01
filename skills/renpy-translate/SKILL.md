---
name: renpy-translate
description: 用 renpy-translate MCP 服务器把 Ren'Py 游戏翻译成目标语言：解包、反编译、抽取、禁翻表、角色卡、多 agent 翻译、回填、字体注入与语言入口。当用户要求汉化或翻译 Ren'Py 游戏、生成 TL 文件、导出待翻译内容、注入中文字体、添加语言入口或设置默认语言时使用。
---

# Ren'Py 游戏翻译（renpy-translate MCP）

## 铁律

1. **写操作前先确认**：改写游戏文件的工具（`unpack_rpa`、`decompile_rpyc`、`apply_translations`、
   `apply_direct_rpy`、`inject_font`、`font_replace`、`ensure_language_entry`、
   `set_default_language`、`snapshot_restore`）执行前，把影响范围告诉用户并等确认。
   `apply_direct_rpy` 与 `snapshot_restore` 额外要求 `confirm=true`。
2. **翻译方式由 AI 推荐、用户拍板**：先 `inspect_project` + `recommend_translation_mode`，
   把推荐方式、理由、备选讲清楚，用户确认后再抽取。
3. **多 agent 翻译前必须问用户**：用哪个模型、哪个思考等级。没问就动手视为违规。
4. **翻译只走批次协议**：`plan_batches` → `read_batch` → 子 agent 翻译 → `write_batch`。
   不要自己编辑 TL 文件或直接写库。
5. **禁翻条目直接输出原文**：命中禁翻表的条目不要翻译；`ai_judge=true` 的条目由你判断，
   不需要翻译就提交 `{"item_id":…, "skip": true, "reason": "…"}`。
6. **保护结构原样保留**：`[变量]`、`{文本标签}`、`%` 格式符、显式换行的数量与顺序必须与原文一致，
   否则 `write_batch` 会退回该条。

## 标准流程

| 阶段 | 工具 | 完成判据 |
| --- | --- | --- |
| 绑定 | `project_bind` | 返回 `db_path` |
| 检测 | `inspect_project`、`recommend_translation_mode` | 拿到推荐方式与理由 |
| 解包 | `list_rpa_files`、`unpack_rpa` | `rpa_files` 为空或已解包 |
| 反编译 | `decompile_rpyc` | `rpyc_without_rpy` 为 0 |
| 抽取 | `extract_tl` / `extract_engine` / `write_supplement_tl` / `extract_direct_rpy` | `project_info` 里 `items.total > 0` |
| 禁翻表 | `notranslate_list`、`notranslate_add`、`notranslate_classify` | `skipped` 数量合理 |
| 角色卡 | `scan_characters`、`build_character_cards`、`read_character_cards`、`write_character_cards` | 角色译名已确认 |
| 术语 | `glossary_collect`、`glossary_validate`、`glossary_list` | `active` 规则可用 |
| 导出 | `export_items`（可选） | 返回 `path` 与 `item_count` |
| 翻译 | `plan_batches`、`read_batch`、`write_batch`、`batch_status` | `pending` 归零 |
| 审校 | `review_checks` | `issues` 处理完或已确认 |
| 回填 | `apply_translations`、`snapshot_list` | `written_lines > 0` 且 `restored=true` |
| 收尾 | `inject_font`、`ensure_language_entry`、`set_default_language`、`build_hook_patch` | 各自 `written=true` |

想一次跑完前置阶段，用 `run_pipeline`（翻译阶段会返回 `awaiting_translation=true` 交给你）。

## 多 agent 翻译

1. 问用户：**用哪个模型、哪个思考等级**（可用 opencode 的模型列表确认可选项）。
2. `plan_batches` 拿到批次清单。
3. 每个批次派一个子 agent，任务描述里写明：
   - 调用 `read_batch`（`batch_key`、`mode=translate`）取条目与上下文
   - 逐条翻译，遵守 `context` 里的角色卡、术语、禁翻表与 `instructions`
   - 调用 `write_batch` 提交，`agent` / `model` / `thinking` 填实际使用的值
   - 被退回的条目按 `rejected.reason` 修正后重提；`warnings` 里的条目已被接受，不要重提
4. 全部批次 `submitted` 后跑 `review_checks`，再 `apply_translations`。

批次协议细节见 `references/batch-protocol.md`。

## 角色卡

`build_character_cards` 生成的草案里 `gender` / `role` / `speech_style` / `notes` 是空的，
需要你根据 `evidence`（出现次数与样例台词）补全，并给出统一译名 `dst_name`，
再用 `write_character_cards` 写回（`status` 用 `confirmed`）。译名会注入翻译批次，
并在回填时写成 `translate <lang> strings:` 姓名条目。

## 失败处理

- 工具返回 `ok=false` 时读 `code` 与 `hint`，按提示补参数或补前置步骤，不要重试同一个错误调用。
- `NEED_UNPACK` / `NEED_DECOMPILE` 类问题：先解包或反编译再重试。
- 回填失败会自动回滚到快照；确认 `restored` 为 true 后再决定是否重试。
- 需要排查时用 `read_logs`（按 `trace_id` 过滤）与 `job_status`。

常见错误码见 `references/troubleshooting.md`，五种翻译方式见 `references/translation-modes.md`。

## 反馈与 issue

仓库地址：<https://github.com/asonnychen/renpy-translate>

遇到工具 bug、行为与文档不符或缺少功能时，先用 question 工具问用户**是否要报告 issue**，并把拟提交的标题与要点列给用户看。用户明确同意后才用 `gh issue create` 提交；用户没同意或没回答就不要创建 issue，也不要替用户决定。
