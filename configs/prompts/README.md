# Bundled Ciel prompts

These prompts match the current implementation in `prompt_builder.py`, `agent.py`, `tool_dispatcher.py`, and `tools/__init__.py`. They replace the earlier mixed prompt collection with the seven templates that are actually consumed by the agent.

## Automatic loading

| File | Runtime consumer | When used |
| --- | --- | --- |
| `base.md` | `get_initial_messages()` | New foreground sessions using the verbose profile |
| `base_compact.md` | `get_initial_messages()` | New foreground sessions using the compact profile |
| `background.md` | `get_background_initial_messages()` | Detached missions and parallel background assignments |
| `think.md` | `THINK_MODE_SYSTEM_DIRECTIVE` | Turns with think mode enabled, including automatic complex-task detection |
| `self_upgrade.md` | `SELF_UPGRADE_SYSTEM_DIRECTIVE` | Detected requests to improve Ciel's own capabilities |
| `experience.md` | `EXPERIENCE_UPDATE_SYSTEM_DIRECTIVE` | Detected requests to record technical experiences |
| `gui.md` | `GUI_PERCEPTION_DIRECTIVE` | Detected desktop-interaction requests |

Each template is resolved independently: active `YOLO_HOME/prompts` overrides first, then the normal `~/.yolo/prompts` fallback outside tests, then this bundled directory. Missing, empty, or unreadable overrides fall through to a lower-priority copy. Existing nonempty user overrides are preserved. The loader caches file content by resolved path and nanosecond modification time.

`YOLO_SYSTEM_PROMPT_VERSION=unified` is the default. The values `legacy`, `v0`, `off`, `false`, and `0` select hardcoded legacy prompts instead. `YOLO_SYSTEM_PROMPT_PROFILE=verbose` or `compact` explicitly selects a profile. With `auto` (the default), model names parsed as 3B or smaller select compact; others select verbose. A session model can also select its initial profile.

**Activation:** restart the Yolo process after installing these files, then start a fresh conversation. Base templates are read when a session initializes; existing session histories retain their system message. Mode directives and the module-level template variables are loaded at import time, so changing their files requires a restart. File caching does not make already-created conversations hot-reload.

Only base templates are rendered with placeholders. Supported replacements are `{{identity_profile}}`, `{{basic_facts}}`, and `{{identity_hints}}`. The shipped base templates use the first two. Background and mode templates are literal text and must not contain placeholders. The paired `[AUTO_BASIC_FACTS]` markers let the runtime refresh memory-derived facts. Memory context and turn directives are merged by the runtime into a single system message; do not manually add a second system message.

Scanning a Markdown file into an uppercase module variable does **not** inject it into a conversation. This README is documentation, not a system prompt. Adding a file with an arbitrary name, mentioning another file, or putting a tool description in this folder does not register a tool or load a skill. Skills are discovered separately from `YOLO_HOME/skills`. Role workers created by `spawn_worker` use the specialized prompt in `worker.py`; they do not use `background.md`.

## Tool mapping contract

`base.md` maps all 129 built-in schemas to their intended workflows. The live tool schemas remain the argument contract: browser and GUI entries can be removed when dependencies are missing, and plugins or connected MCP servers can add tools. Python function signatures can include runtime-only or unadvertised arguments; those are not automatically model-callable fields.

The following examples document **function name plus argument object**. They are examples of structured calls, not text for the assistant to print as simulated execution. Perform dependent calls in separate rounds and use real observed paths, contents, and IDs.

```json
{"name":"read_file","arguments":{"path":"README.md"}}
```

```json
{"name":"search_in_file","arguments":{"path":"prompt_builder.py","pattern":"def get_initial_messages"}}
```

```json
{"name":"edit_file","arguments":{"path":"example.txt","old_text":"one unique observed passage","new_text":"its replacement"}}
```

```json
{"name":"write_file","arguments":{"path":"notes.txt","content":"Complete file content.\n"}}
```

```json
{"name":"run_bash","arguments":{"command":"python -m pytest tests/test_agent_prompt_architecture.py"}}
```

```json
{"name":"terminal_start","arguments":{"cwd":".","shell":"/bin/bash"}}
```

```json
{"name":"terminal_send","arguments":{"session_id":"ID_RETURNED_BY_TERMINAL_START","text":"python -m pytest","append_newline":true}}
```

```json
{"name":"terminal_read","arguments":{"session_id":"ID_RETURNED_BY_TERMINAL_START","max_chars":4000,"wait_seconds":1}}
```

```json
{"name":"enter_worktree","arguments":{"name":"feature-isolation"}}
```

```json
{"name":"exit_worktree","arguments":{"action":"keep"}}
```

```json
{"name":"todo_write","arguments":{"todos":[{"id":1,"content":"Inspect tool schemas","status":"completed"},{"id":2,"content":"Run prompt architecture tests","status":"in_progress"}]}}
```

```json
{"name":"ask_user_question","arguments":{"questions":[{"question":"Which prompt profile should be default for this session?","options":["(Recommended) Auto-detect by model size","Always verbose","Always compact"],"multi_select":false}]}}
```

```json
{"name":"exit_plan_mode","arguments":{"plan":"## Implementation Plan\n1. Align tool schemas\n2. Update prompt templates\n3. Run test suite"}}
```

```json
{"name":"gui_action","arguments":{"query":"Save","action_type":"click"}}
```

```json
{"name":"spawn_worker","arguments":{"role":"Backend Engineer","objective":"Audit tool schema alignment and report findings.","swarm_id":"SWARM_ID_IF_ASSIGNED"}}
```

```json
{"name":"check_workers","arguments":{"limit":20}}
```

```json
{"name":"update_mission","arguments":{"step_description":"Aligned built-in tool schemas and prompt templates.","status":"completed"}}
```

```json
{"name":"dispatch_parallel_agents","arguments":{"objectives":["Inspect the documented file layout and report findings without edits.","Inspect existing test coverage and report findings without edits."],"wait_for_completion":true}}
```

```json
{"name":"refresh_mcp_tools","arguments":{"server":"filesystem"}}
```

```json
{"name":"wait_for_mcp_servers","arguments":{"servers":["filesystem"],"timeout":10.0}}
```

```json
{"name":"learn_experience","arguments":{"task":"Correct prompt fallback","error":"A partial override directory hid bundled templates.","resolution":"Resolve templates per file and validate override precedence with isolated tests."}}
```

```json
{"name":"self_upgrade_summary","arguments":{"feature_name":"Example capability","research_notes":"Actual source and finding go here.","implementation_notes":"Actual changes and paths go here.","validation_notes":"Actual checks and results go here."}}
```

```json
{"name":"edit_file_notebook","arguments":{"notebook_path":"analysis.ipynb","cell_number":0,"new_source":"import pandas as pd\n","edit_mode":"replace"}}
```

```json
{"name":"lsp","arguments":{"operation":"documentSymbol","file_path":"prompt_builder.py"}}
```

```json
{"name":"repl","arguments":{"code":"x = 42\nprint(x)","language":"python"}}
```

```json
{"name":"tool_search","arguments":{"query":"select:read_file,edit_file","max_results":5}}
```

```json
{"name":"list_background_tasks","arguments":{"limit":10}}
```

Important implementation distinctions:

- `run_bash` accepts `command`; it has no model-facing `cwd` or `timeout` field. Persistent terminals use returned `session_id` values.
- `edit_file` requires exactly one matching `old_text`. `write_file`, `update_user_identity.observations`, and `optimize_skill.improvements` supply complete replacement content.
- `spawn_worker` advertises `role`, `objective`, and optional `swarm_id` and `model`. `check_workers` accepts optional `limit` and tracks role workers, while `list_background_tasks` inspects detached background jobs.
- `update_mission` accepts `step_description` and optional `status` (default `'completed'`).
- Detached missions return a normal assistant result. `report_completion` and `request_help` are termination tools for role workers with a supplied task ID.
- `create_artifact` writes UTF-8 text. A binary-format extension does not convert its content into a valid document or image.
- `schedule_task` and `schedule_daily_task` create recurring intervals. They do not expose cron expressions, chosen local times, timezones, or one-shot dates.
- `mcp_list_tools` lists names, descriptions, and argument schemas for an ad hoc stdio command; use that schema when calling `mcp_run_tool`. Connected MCP tools already carry their own schemas, and `refresh_mcp_tools` / `wait_for_mcp_servers` synchronize dynamic MCP server state.

## Validation

From the repository root, with the project dependencies and pytest installed:

```sh
python -m pytest tests/test_prompt_templates.py tests/test_agent_prompt_architecture.py tests/test_brain_regressions.py
```

The template tests cover per-file fallback, override precedence, cache invalidation, actual template rendering, supported placeholders, the compact prompt budget, built-in tool coverage, and example argument schemas. Agent tests cover single-system-message handling and turn-specific directives. These checks validate loading and contract alignment; they do not guarantee a model's behavior or the availability of external services.
