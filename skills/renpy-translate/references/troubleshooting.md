# 常见错误码与处置

| 错误码 | 含义 | 处置 |
| --- | --- | --- |
| `PROJECT_NOT_SET` | 项目未绑定 | 先 `project_bind` |
| `GAME_DIR_NOT_FOUND` / `GAME_SUBDIR_MISSING` | 目录不存在或没有 `game/` | 确认游戏根目录 |
| `PATH_OUTSIDE_PROJECT` | 路径越出项目根 | 改用项目内相对路径 |
| `RPA_NOT_FOUND` | 没有 RPA 归档 | 无需解包，继续下一步 |
| `RPA_UNPACK_FAILED` | 归档损坏或格式不支持 | 检查归档；原文件未被改动 |
| `RPYC_NOT_FOUND` | 没有 `.rpyc` | 无需反编译 |
| `DECOMPILE_FAILED` | 反编译失败 | 用 `use_unren=true` 兜底，或检查 unrpyc 版本 |
| `RENPY_SDK_NOT_FOUND` | 找不到 Ren'Py SDK | 传 `sdk_path`，或 `fallback_skeleton=true` 用自建骨架 |
| `ENGINE_EXTRACT_FAILED` | 官方抽取失败 | 看 `read_logs` 的引擎输出；改用自建骨架或 `SOURCE` |
| `TL_DIR_NOT_FOUND` | `game/tl/<lang>` 不存在 | 先 `extract_engine` 或 `write_supplement_tl` |
| `VALIDATION_FAILED` / `WRITEBACK_FAILED` | 写回校验未通过或写失败 | 未修改任何文件（或已回滚）；先修译文再重试 |
| `BATCH_NOT_FOUND` | 批次不存在 | 先 `plan_batches` |
| `BATCH_ITEM_MISMATCH` | 提交的 `item_id` 不属于该批次 | 只提交 `read_batch` 返回的条目 |
| `TRANSLATION_REJECTED` | 译文未通过校验 | 按 `rejected.reason` 修正后重提 |
| `CHARACTER_NOT_FOUND` / `CARD_NOT_READY` | 角色不存在或角色卡未生成 | 先 `scan_characters` / `build_character_cards` |
| `UNSUPPORTED_FORMAT` | 导出格式不支持 | 用 `json` / `xlsx` / `csv` |
| `IMPORT_FAILED` | 导入文件读不出来或列名缺失 | 检查文件与列名 |
| `FONT_NOT_FOUND` / `FONT_INJECT_FAILED` | 字体缺失或注入失败 | 已回滚；确认字体路径与写权限 |
| `JOB_RUNNING` | 同类任务在运行 | `job_status` 等结束，或 `job_cancel` |
| `CANCELLED` | 任务已取消 | 已落库数据保留，可续跑 |
| `INTERNAL_ERROR` | 未预期异常 | `read_logs` 按 `trace_id` 查堆栈 |

## 排查顺序

1. 记下返回里的 `trace_id`
2. `read_logs(table="tool_logs", trace_id=…)` 看入参与返回
3. `read_logs(table="system_logs", trace_id=…)` 看异常堆栈
4. 长任务用 `job_status(job_id)` 看进度与错误
5. 日志保留天数用 `log_retention_get` / `log_retention_set`，需要立刻清理用 `cleanup_logs`
