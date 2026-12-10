# LMNL for Claude Code

Nothing to copy: Claude Code reads these from the repo root. Open Claude Code in the repo folder and approve them.

- `.mcp.json`: registers the `lmnl` MCP server on `data/lmnl-db` (tools, `lmnl://index`, and the rules as server instructions).
- `.claude/settings.json`, `SessionStart` hook: runs `python -m lmnl.hook_session --db data/lmnl-db`; the index is injected as `additionalContext`.
- `.claude/settings.json`, `Stop` hook: runs `python -m lmnl.hook_stop --db data/lmnl-db`; if the final reply contradicts memory it prints `{"decision": "block", "reason": ...}` and Claude must correct it. A second stop (`stop_hook_active`) is allowed.

Both hooks are wrappers over `python -m lmnl.hook --harness claude --event {start,stop}`. A hook error never breaks the session: it prints one stderr line and exits 0.

Verify: run `python -m lmnl.hook --harness claude --event stop --db data/lmnl-db` with `{"last_assistant_message": "The payments database runs on MySQL now."}` on stdin, against a seeded store; it prints a block decision.

The hooks were tested live in Claude Code.
