# LMNL for Antigravity CLI

Run from the repo root.

- Copy `mcp_config.json` to `.agents/mcp_config.json`.
- Copy `hooks.json` to `.agents/hooks.json`.

Status:
- MCP server (`mcpServers.lmnl`): config shape from the docs; untested here.
- `hooks.json`: named hook group (`lmnl`) with handlers listed directly under `SessionStart` and `Stop` (no `hooks` wrapper, no matcher). Live-tested with agy and the Gemini 4 Hydrogen model: agy loads it and runs both hooks.
- SessionStart hook: prints `{"injectSteps": [{"systemMessage": {"systemMessage": INDEX}}]}`. `systemMessage` must be an object. Live-tested.
- Stop hook: the payload has no reply text, so the hook reads `transcriptPath` (JSONL, one step per line) and gates the `content` of the last step with `source` MODEL and `type` PLANNER_RESPONSE. It prints `{"decision": "continue", "reason": ...}` for a contradicted reply, and allows the reply when it cannot parse the transcript. Live-tested.
- Loop guard: `continuationActive` allows the reply.
