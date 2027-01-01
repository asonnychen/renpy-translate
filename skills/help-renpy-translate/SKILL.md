---
name: help-renpy-translate
description: 询问哪个技能或流程适合你当前的情况。这是一个覆盖本仓库内各技能的路由器。
disable-model-invocation: true
metadata:
  opencode/autoinvoke: false
---

# Help: renpy-translate

你记不住每个技能，所以问。

先问清情况再指路。指路前读目标技能的 SKILL.md；下面的摘要只用于定位，不要凭摘要断言某一步可以跳过。

## 怎么问

用 question 工具，一轮最多两个问题：

1. **这次要达成什么**：完整汉化 / 只翻译已有内容 / 只导出给别人翻 / 已有外部译文要导入 / 只做收尾（字体、语言入口）/ 排查错误 / 改这个仓库。
2. **游戏目录现在什么状态**：有 `.rpa` 未解包 / 有 `.rpyc` 缺同名 `.rpy` / `game/tl/<lang>` 已有 `translate` 块 / 完全没有 TL / 不确定。

用户已经把情况说清就直接路由，不要重复问。状态不确定时用 `inspect_project` 看，不要靠猜。

## 情况 → 去处

| 用户的情况 | 去处 |
| --- | --- |
| 从零把一个游戏汉化完 | `renpy-translate` 技能的标准流程；前置阶段可交给 `run_pipeline` |
| 已有 TL，只想把待翻条目翻完 | `renpy-translate` 技能，从 `plan_batches` 进入 |
| 抽好了要交给别人翻 | `renpy-translate` 技能：禁翻表 → `export_items` |
| 别人翻完拿回文件 | `renpy-translate` 技能：`import_translations` → `review_checks` → `apply_translations` |
| 只差收尾：字体、语言入口、默认语言 | `renpy-translate` 技能的收尾阶段（`inject_font`、`ensure_language_entry`、`set_default_language`） |
| 不知道该用哪种翻译方式 | `renpy-translate` 技能的 `references/translation-modes.md`，先 `inspect_project` + `recommend_translation_mode` |
| 不想生成 TL，愿意直接改源码 | `DIRECT_RPY`：先 `plan_direct_rpy` 预览，再 `apply_direct_rpy`（需 `confirm=true`） |
| 怕漏译，菜单和 UI 文本没被 TL 覆盖 | 追加 `SOURCE`（`scan_source_strings` → `write_supplement_tl`）与 `HOOK`（`build_hook_patch`） |
| 批次被退回、译文校验不过 | `renpy-translate` 技能的 `references/batch-protocol.md` 校验规则 |
| 工具报错、结果不对 | `renpy-translate` 技能的 `references/troubleshooting.md`，配合 `read_logs`、`job_status` |
| 重翻时想沿用旧译文 | `reuse_translations` |
| 工具报「未知工具」，或行为与仓库代码不符 | 服务器是旧进程，重启 opencode |
| 改服务器、加工具、修 bug | 仓库开发流程（见下） |

## 主流程：完整汉化

入口只有一个：`renpy-translate` 技能。铁律、标准流程、角色卡与多 agent 翻译的写法都在它的 SKILL.md 里，按那里的顺序走。

## 只做一段

在同一个技能里挑阶段进入。先用 `project_info` 确认已经做到哪一步，不要从头重跑。

## 改这个仓库

读 `AGENTS.md`（目录约定、硬性要求、验收门槛）与 `docs/development.md`（模块契约、工具清单）。新增或改动工具后必须重启 opencode 才会加载。

## 前置

- MCP 服务器已注册并启用；调用失败先确认 opencode 是否重启过。
- 官方抽取需要本机 Ren'Py SDK；`inspect_project` 的 `renpy_sdk` 为空时会降级为自建骨架。
- 需要用户拍板的决定（翻译方式、翻译用哪个模型与思考等级、写操作的影响范围）不要替用户决定。

## 反馈与 issue

仓库地址：<https://github.com/asonnychen/renpy-translate>

遇到 bug 或缺功能时，先问用户是否要报告 issue（把拟提交的标题与要点列给用户看），用户明确同意才创建；不要自行创建 issue。

## 完成判据

用户拿到唯一明确的下一步（哪个技能、从哪个工具或文件进入），并且没有任何需要用户拍板的决定被替用户做掉。
