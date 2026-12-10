# LMNL for Gemini CLI

The Gemini docs say Gemini CLI was replaced by Antigravity CLI on 2026-06-18; see `../antigravity/`.

- Copy `settings.json` to `.gemini/settings.json` (merge if one exists).
- It sets `mcpServers.lmnl`, `SessionStart` and `AfterAgent` hooks, and loads `AGENTS.md` and `GEMINI.md` as context.

Status:
- MCP server: standard config; untested here.
- AfterAgent hook: denies a contradicted reply with `{"decision": "deny", "reason": ...}`, reading `prompt_response`. Format from Gemini docs; not run against Gemini.
- SessionStart hook: injects the index through `hookSpecificOutput.additionalContext`. Format from Gemini docs; not run.
- Loop guard: `stop_hook_active` allows the reply.
- Hook timeout is 30000 (milliseconds).
