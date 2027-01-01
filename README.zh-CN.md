# renpy-translate

[English](README.md) | [简体中文](README.zh-CN.md)

![renpy-translate](docs/hero.png)

Ren'Py 游戏翻译 MCP 服务器：把「解包 → 反编译 → 抽取 → 导出 → 多 agent 翻译 → 回填 → 字体与语言入口」整条链路做成 MCP 工具，配套一键流水线与 agent 技能（skill）。

翻译本身由宿主 agent 派生的子 agent 完成（用你指定的模型与思考等级），本项目负责所有确定性的重活：解析、写回、校验、缓存、导出、快照与回滚。

## 能力一览

| 阶段 | 工具 | 说明 |
| --- | --- | --- |
| 项目 | `project_bind` / `project_info` / `inspect_project` | 绑定游戏目录，检测 rpa / rpyc / rpy / tl 现状 |
| 解包 | `list_rpa_files` / `unpack_rpa` | RPA-1.0 / 2.0 / 3.0 / 3.2，只解包不打包，保留原归档 |
| 反编译 | `decompile_rpyc` | unrpyc 优先，游戏自带 UnRen 兜底 |
| 抽取 | `extract_tl` / `extract_engine` / `scan_source_strings` / `plan_direct_rpy` / `build_hook_patch` | 五种翻译方式，AI 按项目现状推荐 |
| 禁翻表 | `notranslate_*` | 规则 + AI 判定，不翻译条目直接写回原文并记原因 |
| 导出 | `export_items` / `import_translations` | json / xlsx / csv 双向 |
| 角色卡 | `scan_characters` / `build_character_cards` / `write_character_cards` | AI 生成角色卡并统一译名 |
| 术语 | `glossary_collect` / `glossary_validate` / `glossary_list` | 证据收集 → 候选 → 规则校验 → 翻译注入 |
| 翻译 | `plan_batches` / `read_batch` / `write_batch` / `review_checks` | 批次规划、上下文注入、提交校验 |
| 回填 | `apply_translations` / `snapshot_list` / `snapshot_restore` | 写前快照、写后校验、失败回滚 |
| 字体 | `inject_font` / `font_scan` / `font_replace` | 内置字体包或指定字体文件 |
| 语言 | `ensure_language_entry` / `set_default_language` | 语言选择入口与启动默认语言 |
| 流水线 | `run_pipeline` / `job_status` / `job_list` / `job_cancel` | 一键串起各阶段，长任务可轮询与取消 |
| 日志 | `read_logs` / `log_retention_get` / `log_retention_set` / `cleanup_logs` | 四张日志表，保留天数可配（默认 7 天） |

## 安装与运行

```powershell
uv sync
uv run renpy-translate-mcp          # stdio 传输，由 MCP 宿主拉起
uv run pytest                       # 测试
uv run ruff check src tests         # 代码检查
```

`unrpyc` 从 GitHub 拉取，安装需要联网（被墙时走代理）。Ren'Py SDK 可选：本机没有时，官方抽取会降级为自建 TL 骨架，标识符与官方一致。

在 opencode 中注册（`opencode.json` 的 `mcp` 下）：

```json
{
  "renpy-translate": {
    "type": "local",
    "command": ["uv", "--directory", "D:/mcp/renpy-translate", "run", "renpy-translate-mcp"],
    "enabled": true
  }
}
```

## 目录结构

```
src/renpy_translate/
  core/          配置、日志、数据库、任务、清理、路径、错误码
  renpy/         TL 解析与写回、RPA、RPYC、官方抽取、源码扫描、直接翻译 RPY、HOOK、字体、语言
  store/         项目级 SQLite 缓存
  notranslate/   禁翻表规则与判定
  exporters/     json / xlsx / csv
  characters/    角色扫描与角色卡
  glossary/      术语
  review/        确定性审校检查
  batches/       翻译批次规划与提交校验
  pipeline/      一键流水线
  server/        MCP 工具注册
skills/renpy-translate/   agent 技能（SKILL.md 与参考文档）
skills/help-renpy-translate/   技能路由器（按当前情况指路）
tests/           单元 / 集成 / 端到端测试
docs/            开发文档与 ADR
```

## 文档

- [仓库规范](AGENTS.md)
- [开发文档](docs/development.md)
- [术语表](GLOSSARY.md)

## 问题反馈

bug 与功能请求：<https://github.com/asonnychen/renpy-translate/issues>

## 许可

MIT
