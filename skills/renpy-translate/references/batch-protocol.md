# 批次协议

翻译只通过批次进行：服务端负责切块、注入上下文与校验，宿主子 agent 负责翻译。

## 1 规划

`plan_batches(game_dir, source_kind=None, file=None, status="pending", batch_items=40, batch_chars=6000)`

返回 `batches: [{batch_key, item_ids, item_count, chars, file}]`。批次已落库，`batch_status` 可查。

## 2 读取

`read_batch(game_dir, batch_key, mode="translate")`

```json
{
  "batch_key": "b_20270101_120000_001",
  "mode": "translate",
  "items": [
    {
      "item_id": 12,
      "file": "game/tl/schinese/script.rpy",
      "line_no": 8,
      "role": "DIALOGUE",
      "speaker": "e",
      "src": "Hello, [player_name]!",
      "name_src": "Eileen",
      "status": "pending",
      "ai_judge": false,
      "skip_reason": null
    }
  ],
  "context": {
    "characters": [{"identifier": "e", "src_name": "Eileen", "dst_name": "艾琳", "aliases": []}],
    "glossary": [{"src": "MAICA", "dst": "MAICA", "info": "系统名"}],
    "notranslate": [{"pattern": "...", "category": "url"}],
    "protected_hint": "[变量] / {标签} / % 格式符 必须原样保留",
    "target_lang": "schinese"
  },
  "instructions": "..."
}
```

字段含义：

- `role`：`DIALOGUE`（台词）、`NAME`（说话人显示名）、`STRING`（strings 条目）
- `ai_judge=true`：规则无法判定，需要你判断是否属于无意义文本
- `skip_reason`：已被禁翻表命中，译文应保持原文

## 3 提交

`write_batch(game_dir, batch_key, translations, mode="translate", agent=None, model=None, thinking=None)`

`translations` 每项：

```json
{"item_id": 12, "dst": "你好，[player_name]！", "name_dst": "艾琳"}
{"item_id": 15, "skip": true, "reason": "纯拟声词，无语义"}
```

校验规则（任一不通过该条退回 `pending`，`rejected` 里带原因）：

1. `item_id` 属于该批次
2. `dst` 非空；`skip=true` 必须给 `reason`（条目标记为不翻译）
3. 保护结构集合与顺序与 `src` 一致
4. 显式换行数量一致
5. 命中禁翻表且未 `skip` 的条目，译文不得偏离原文
6. `active` 术语的 `dst` 未出现：记 `term_missing` 警告，译文仍接受

返回 `{accepted, rejected: [{item_id, reason}], warnings: [{item_id, reason}], batch_status}`：

- `rejected`：真正被退回的条目，必须按 `reason` 修正后重提。
- `warnings`：已接受、只是带警告的条目（如 `term_missing`），**不要重提**。

`mode="review"` 只校验不写回，用于审校阶段。

## 4 收尾

- `batch_status` 确认批次为 `submitted`
- `review_checks` 跑确定性检查（六类 + 角色名一致性），自动修正会留 `before_dst`
- `reuse_translations` 按原文哈希复用旧译文（不请求模型）
- `apply_translations` 写回游戏
