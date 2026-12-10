# LMNL for Antigravity CLI

Run from the repo root.

- Copy `mcp_config.json` to `.agents/mcp_config.json`.
- Copy `hooks.json` to `.agents/hooks.json`.

Status:
- MCP server (`mcpServers.lmnl`): config shape from the docs; untested here.
- Stop hook: prints `{"decision": "continue", "reason": ...}` for a contradicted reply. The payload has no reply text, so the hook reads `transcriptPath` (JSON or JSONL) and allows the reply when it cannot parse it. Assumed: the transcript's entry shape.
- SessionStart hook: prints `{"injectSteps": [{"systemMessage": INDEX}]}`. Assumed: only partly stated in the docs.
- Loop guard: `continuationActive` allows the reply.
- The `hooks.json` wrapper shape (matching Codex) is assumed.
