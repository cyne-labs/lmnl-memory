# LMNL for Codex

Run Codex from the repo root (paths are relative to it).

- Copy `hooks.json` to `.codex/hooks.json`.
- Append `config.toml` to `~/.codex/config.toml` (or the project's `.codex/config.toml`).

Status:
- MCP server (`[mcp_servers.lmnl]`): standard Codex config; untested here.
- Stop hook: blocks a contradicted reply with `{"decision": "block", "reason": ...}`, reading `last_assistant_message`. Format from Codex docs; not run against Codex.
- SessionStart hook: prints `hookSpecificOutput.additionalContext` with the index. Assumed: this shape mirrors the Stop format and is not stated for Codex.
- Loop guard: `stop_hook_active` allows the reply.
- Timeout is 30 (seconds).
