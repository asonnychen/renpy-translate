# renpy-translate

[English](README.md) | [简体中文](README.zh-CN.md)

![renpy-translate](docs/hero.png)

An MCP server that turns the whole Ren'Py game translation pipeline — unpack → decompile → extract → export → multi-agent translation → write back → fonts and language entry — into MCP tools, with a one-shot pipeline and agent skills on top.

Translation itself is done by sub-agents that your host agent spawns (using the model and thinking level you pick). This project handles all the deterministic heavy lifting: parsing, write-back, validation, caching, export, snapshots and rollback.

## Capabilities

| Stage | Tools | Notes |
| --- | --- | --- |
| Project | `project_bind` / `project_info` / `inspect_project` | Bind a game directory and detect the rpa / rpyc / rpy / tl state |
| Unpack | `list_rpa_files` / `unpack_rpa` | RPA-1.0 / 2.0 / 3.0 / 3.2; unpack only, original archives are kept |
| Decompile | `decompile_rpyc` | unrpyc first, the game's own UnRen as fallback |
| Extract | `extract_tl` / `extract_engine` / `scan_source_strings` / `plan_direct_rpy` / `build_hook_patch` | Five translation modes; the AI recommends one from the project state |
| Do-not-translate | `notranslate_*` | Rules plus AI judgement; skipped entries are written back as source with a reason |
| Export | `export_items` / `import_translations` | json / xlsx / csv, both directions |
| Character cards | `scan_characters` / `build_character_cards` / `write_character_cards` | The AI builds cards and unifies character names |
| Glossary | `glossary_collect` / `glossary_validate` / `glossary_list` | Evidence → candidates → rule validation → injection into batches |
| Translate | `plan_batches` / `read_batch` / `write_batch` / `review_checks` | Batch planning, context injection, submission validation |
| Write back | `apply_translations` / `snapshot_list` / `snapshot_restore` | Snapshot before writing, validate after, roll back on failure |
| Fonts | `inject_font` / `font_scan` / `font_replace` | Built-in font pack or a specific font file |
| Language | `ensure_language_entry` / `set_default_language` | Language selection entry and startup default |
| Pipeline | `run_pipeline` / `job_status` / `job_list` / `job_cancel` | Chain the stages; long jobs can be polled and cancelled |
| Logs | `read_logs` / `log_retention_get` / `log_retention_set` / `cleanup_logs` | Four log tables, configurable retention (7 days by default) |

## Install and run

```powershell
uv sync
uv run renpy-translate-mcp          # stdio transport, launched by the MCP host
uv run pytest                       # tests
uv run ruff check src tests         # lint
```

`unrpyc` is pulled from GitHub, so installing needs network access (a proxy if you are behind one). The Ren'Py SDK is optional: without it, official extraction falls back to a self-built TL skeleton whose identifiers match the official ones.

Register it in opencode (under `mcp` in `opencode.json`):

```json
{
  "renpy-translate": {
    "type": "local",
    "command": ["uv", "--directory", "D:/mcp/renpy-translate", "run", "renpy-translate-mcp"],
    "enabled": true
  }
}
```

## Layout

```
src/renpy_translate/
  core/          config, logging, database, jobs, cleanup, paths, error codes
  renpy/         TL parsing and write-back, RPA, RPYC, official extraction, source scan, direct RPY, HOOK, fonts, language
  store/         per-project SQLite cache
  notranslate/   do-not-translate rules and classification
  exporters/     json / xlsx / csv
  characters/    character scan and cards
  glossary/      glossary
  review/        deterministic review checks
  batches/       batch planning and submission validation
  pipeline/      one-shot pipeline
  server/        MCP tool registration
skills/renpy-translate/          agent skill (SKILL.md and references)
skills/help-renpy-translate/     skill router (points you to the right flow)
tests/           unit / integration / end-to-end tests
docs/            development docs and ADRs
```

## Docs

- [Repository conventions](AGENTS.md)
- [Development docs](docs/development.md)
- [Glossary](GLOSSARY.md)

## Issues

Bugs and feature requests: <https://github.com/asonnychen/renpy-translate/issues>

## License

MIT
