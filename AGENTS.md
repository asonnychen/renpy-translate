# AGENTS.md — renpy-translate 仓库规范

本文件是本仓库所有会话的唯一规范来源，内容自包含。

## 1 项目定位

Ren'Py 游戏翻译 **MCP 服务器** + 一键流水线 + agent 技能。翻译本身由宿主 agent 派生的子 agent 完成，
本项目负责所有确定性工作：解包、反编译、解析、抽取、导出、缓存、校验、写回、快照回滚、字体与语言入口。

- 传输：MCP stdio（`uv run renpy-translate-mcp`）
- 语言：Python >= 3.11，依赖用 `uv` 管理（不要 `pip install`）
- 存储：项目级 SQLite（`<游戏根>/.renpy-translate/translate.db`）+ 全局日志库（`%APPDATA%/renpy-translate/app.db`）
- 回复、文档、代码注释一律简体中文
- Shell 命令一律用 pwsh（PowerShell 7）

## 2 目录约定

```
src/renpy_translate/
  core/          配置、日志、数据库、任务、清理、路径、错误码（不依赖业务模块）
  renpy/         TL 解析与写回、RPA、RPYC、官方抽取、源码扫描、直接翻译 RPY、HOOK、字体、语言、项目检测
  store/         项目级 SQLite 缓存：项目、条目、禁翻表、角色、术语、审校、批次、快照、导出
  notranslate/   禁翻表规则与判定
  exporters/     json / xlsx / csv 导出与导回
  characters/    角色扫描与角色卡
  glossary/      术语：证据 → 候选 → 校验 → 注入
  review/        确定性审校检查与自动修正
  batches/       翻译批次规划、上下文注入、提交校验
  pipeline/      一键流水线
  server/        MCP 工具注册（tools/ 下每个模块暴露 register(mcp)）
skills/renpy-translate/   agent 技能（SKILL.md + references/）
skills/help-renpy-translate/   技能路由器：按用户情况指路（仅 SKILL.md）
resources/      内置字体包与模板
tests/          单元 / 集成 / 端到端
docs/           开发文档与 ADR
```

分层规则：`core` 不 import 业务模块；业务模块之间只通过对方的对外函数协作，不 import 对方内部实现；
`server/tools` 只做参数校验与结果整形，业务逻辑全部在业务模块里。

## 3 硬性要求

1. **所有工具与资源都在本仓库内**，项目可独立运行，不依赖 `E:\ai-tools\renpy-agent-translate`（只作参考）。
2. **写操作安全**：改写游戏文件前必须快照或备份；写后校验；失败自动回滚并如实返回 `restored` 状态。
3. **日志**：任何后端任务缺一不可，缺项视为未完成：
   - 每次工具调用一个 `trace_id`，贯穿该次调用的所有日志与任务
   - 记录入参、返回摘要、耗时、异常堆栈（工具层已自动完成，业务模块用 `get_logger` + `extra`）
   - 外部调用（Ren'Py 引擎、子进程、模型）记录状态、耗时、重试
   - 脱敏：密钥只留前 4 后 4，URL 去掉敏感 query，用户目录前缀替换为 `~`，长文本截断
   - 四张日志表 `tool_logs` / `llm_logs` / `job_logs` / `system_logs`，各自可配置保留天数（默认 7 天，1–365）
   - 启动清理一次，之后每 6 小时一次，结果写 `system_logs`
4. **测试**：新功能必须同时有测试与日志；没有测试或日志的功能不得合并。
5. **不提交密钥**：`opencode.json`、`.env`、日志与缓存目录都在 `.gitignore` 内。
6. **issue 由用户决定**：仓库 <https://github.com/asonnychen/renpy-translate>；agent 不得自行创建 issue，
   必须先问用户是否要报告并得到明确同意（技能里同样写明）。

## 4 开发命令

| 用途 | 命令 |
| --- | --- |
| 安装依赖 | `uv sync` |
| 运行测试 | `uv run pytest` |
| 单个测试文件 | `uv run pytest tests/test_xxx.py -q` |
| 代码检查 | `uv run ruff check src tests` |
| 启动服务器 | `uv run renpy-translate-mcp` |

## 5 验收门槛

- `uv run pytest` 全绿
- `uv run ruff check src tests` 无错误
- 新增工具在 `server/tools/` 注册，并在 `docs/development.md` 工具清单登记

## 6 通用约定

- 错误一律抛 `core.errors.ToolError(code, message, data)`，错误码见 `core/errors.py`
- 时间统一 Unix 毫秒；布尔用 0/1；枚举用 TEXT + CHECK
- 路径参数一律用 `core.paths.resolve_within` 限制在项目根内
- 子 agent 统一使用 `agenttowapi/deepseek-v4.1-flash`，思考等级 `high`
  （创建时传 `agenttowapi/deepseek-v4.1-flash#high`）
- 访问 GitHub / 国外站点需要代理时，仅对当前命令设置 `HTTPS_PROXY=http://127.0.0.1:10808`
- 领域术语以 `GLOSSARY.md` 为准；设计与模块契约以 `docs/development.md` 为准
