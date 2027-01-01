"""Ren'Py 游戏翻译 MCP 服务器。

包内分层：

- ``core``：配置、日志、数据库、任务、清理、路径与错误码
- ``renpy``：TL 解析与写回、RPA 解包、RPYC 反编译、官方抽取、源码扫描、
  直接翻译 RPY、HOOK 运行时补丁、字体注入、语言入口与默认语言
- ``store``：项目级 SQLite 缓存（条目、禁翻表、角色卡、术语、审校、批次）
- ``notranslate``：禁翻表规则与判定
- ``exporters``：json / xlsx / csv 导出与导回
- ``characters``、``glossary``、``review``、``batches``：AI 辅助模块
- ``pipeline``：一键流水线
- ``server``：MCP 工具注册
"""

__version__ = "0.1.0"
