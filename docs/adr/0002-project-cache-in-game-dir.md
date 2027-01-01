# ADR 0002：项目缓存库放游戏目录 + 位置幂等

- 状态：已采纳
- 日期：2027-01-01

## 背景

翻译缓存需要跟着游戏走：换机器、换会话、重装工具都不应丢进度；
同时缓存不能污染 `game/`（Ren'Py 会扫描资源）也不能被 Ren'Py 当脚本加载。

## 决策

1. 项目库固定在 `<游戏根>/.renpy-translate/translate.db`（隐藏目录，Ren'Py 不扫描）。
2. 条目位置身份 = `source_kind + file + line_no + role`，建唯一索引；重复抽取走 UPSERT。
3. 原文未变时保留已有译文；原文变了才重置为 `pending`。
4. `src_hash = sha256(normalize(src))[:32]` 用于翻译复用：命中已译条目直接复制译文。
5. 快照、导出、备份都放在 `.renpy-translate/` 下：`snapshots/`、`exports/`、`backups/`。

## 后果

- 进度天然可移植；删掉 `.renpy-translate/` 就等于重置项目。
- 位置幂等让「反复抽取」安全，工具可以随时重跑。
- 需要用户知道这个目录的存在（README 与工具返回里都给出路径）。
