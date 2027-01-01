# 五种翻译方式

抽取前必须先 `inspect_project` + `recommend_translation_mode`，把推荐与理由讲给用户，确认后再动手。

| 方式 | 代码 | 工具 | 改源码 | 适用 |
| --- | --- | --- | --- | --- |
| RPY 抽取设置 | `ENGINE` | `extract_engine` | 否（只写 `game/tl/<lang>`） | 没有现成 TL 且本机有 Ren'Py SDK |
| 翻译抽取到 TL | `TL` | `extract_tl` | 否 | 已有 TL 骨架（最常见） |
| 直接翻译 RPY | `DIRECT_RPY` | `extract_direct_rpy` → `apply_direct_rpy` | **是** | 不想生成 TL、接受改源码的风险 |
| HOOK 翻译 | `HOOK` | `build_hook_patch` | 否 | 兜底漏译与散落 UI 文本 |
| 源码翻译 | `SOURCE` | `scan_source_strings` → `write_supplement_tl` | 否（只写补充 TL） | TL 没覆盖的 UI / 菜单 / 输入框 / 提示 |

## 决策要点

- 有 `.rpa` 未解包 → 先 `unpack_rpa`（原归档保留，可能覆盖同名文件）。
- 有 `.rpyc` 缺同名 `.rpy` → 先 `decompile_rpyc`。
- `game/tl/<lang>` 已有 `translate` 块 → `TL`。
- 没有 TL：有 SDK 用 `ENGINE`（`method=renpy`），没有 SDK 用 `ENGINE` 的降级骨架（`method=skeleton`）
  或直接 `SOURCE`。
- 存在未被 TL 覆盖的源码字符串 → 追加 `SOURCE`。
- 存在漏译风险 → 追加 `HOOK`（`build_hook_patch` 生成 `replace_text_auto.rpy`）。

## 组合建议

- 常规：`TL` + `SOURCE` + `HOOK`
- 无 TL：`ENGINE`（或骨架）→ `TL` + `SOURCE` + `HOOK`
- 极简、只要能看：`SOURCE` + `HOOK`

## 风险

- `DIRECT_RPY` 直接改 `game/**/*.rpy`，写前备份到 `.renpy-translate/backups/`，写后校验，失败回滚。
  必须 `confirm=true`，并先用 `plan_direct_rpy` 预览改动范围。
- `ENGINE` 依赖本机 Ren'Py SDK；找不到 SDK 且 `fallback_skeleton=false` 会返回 `RENPY_SDK_NOT_FOUND`。
- `HOOK` 补丁会包裹 `config.replace_text`；重复生成会先备份旧补丁。
- 字体注入会写 `game/fonts.rpy` 与 `game/tl/<lang>/base_box/`，冲突时拒绝并零写入。
  已有 TL（`tl/<lang>` 下 base_box 之外）定义过的 `old` 会跳过并记入 `skipped_tl_keys`，
  角色译名文件 `zz_renpy_translate_names.rpy` 同理跳过 TL 已有的 `old`（记入 `names_skipped`）。
