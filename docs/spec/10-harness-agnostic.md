# Phase 10 spec: harness-agnostic engine, with thin adapters

## Why

LMNL must work with any agent harness, like other memory engines.

The engine is already harness-neutral: a Python library and an MCP server. Two features, however, currently exist only as Claude Code hooks:
- the reply gate, which blocks a final answer that memory contradicts;
- the session-start index from phase 9.

This phase moves both into the engine, behind neutral interfaces. Each harness then gets a thin adapter:
1. **MCP**, for any MCP client.
2. **A JSON CLI**, for any harness that can run a command.
3. **Adapters** for Claude Code, opencode and pi that wire those interfaces into each harness's own hooks.

Adapters contain no memory logic. They only call the engine.

## Part A: engine (Python)

### A1. `lmnl/cli.py`: JSON CLI mirroring the MCP tools

`python -m lmnl.cli --db PATH [--docs-root DIR] [--no-verify-documents] <tool> [JSON]`

- `<tool>` is one of: `remember`, `check`, `recall`, `attach_evidence`, `explain`, `index`, `verify_reply`.
- `JSON` is the tool's arguments as one JSON object. Omitted means `{}`. Use `-` to read the JSON from stdin.
- The CLI prints exactly what the MCP tool returns, as JSON on one line, on stdout.
- Share the tool implementations with `mcp_server.py`. Move each tool's body into plain functions in a new module `lmnl/tools.py`, taking a `Memory` (and docs settings) plus the arguments and returning a dict. Then both `mcp_server.py` and `cli.py` call them. The MCP server's behaviour and outputs must not change, and the existing tests must pass unchanged.
- Read-only tools (`check`, `recall`, `explain`, `index`, `verify_reply`) open the store read-only, so they work while an MCP server holds the writer. Write tools open the writer. If the store is locked, print `{"error": "store is locked by another LMNL process; use that process (for example its MCP server) instead"}` and exit 3.
- On bad input, print `{"error": "<message>"}` and exit 2. On success, exit 0. Exception: `verify_reply` exits 1 when a finding is CONTRADICTED, so shells and CI can gate on it.
- `--docs-root` defaults to the current directory, as the MCP server does.

### A2. `verify_reply`: the reply gate as a tool

Add the MCP tool `verify_reply(text: str)`, which is also available in the CLI. It runs the existing gate (`load_keys` and `scan` from `lmnl/gate.py`; do not reimplement them) over `text` and returns:

```json
{"ok": false, "findings": [{"verdict": "CONTRADICTED", "message": "...", "memory_id": "m-8", "subject": "...", "asserted": "...", "holds": "..."}]}
```

- `ok` is false only if a finding is CONTRADICTED.
- Use `Finding`'s real field names. Read `gate.py` first.
- Tool description: "Check a draft reply before sending it. Returns the claims in it that memory contradicts or cannot ground. If ok is false, fix the reply: state what memory holds and cite its source."
- Fix in `lmnl/hook_stop.py`: its `except BaseException` catches `SystemExit(0)` and prints `lmnl hook: internal error: 0` on every successful run. Re-raise `SystemExit` the way `lmnl/hook_session.py` does.
- `lmnl/hook_stop.py` must call the same shared function, so Claude Code and every other adapter make the same decision. Its output format must not change.

### A3. The index as an MCP resource

Also expose `build_index` (phase 9) as the MCP resource `lmnl://index`, with mime type `text/plain`. The `index` tool stays.

### A4. Instructions

In `INSTRUCTIONS`, add this paragraph after the `check` paragraph:

> Before you send a final answer that states facts about the user's world, call `verify_reply` with your draft. If it is not ok, correct the draft first.

### A5. Tests: `tests/test_cli.py` and `tests/test_verify_reply.py`

- **CLI round trip.** `remember`, then `recall`, then `check` on a tmp store, via `subprocess` with `timeout=60`. Assert the JSON outputs.
- **CLI exit codes.** `verify_reply` exits 1 on a contradicted text and 0 on a clean one. Bad JSON exits 2.
- **CLI beside a writer.** A read-only CLI call works while a writer `Memory` is open.
- **`verify_reply` over MCP.** Using the in-process client, it gives the same verdicts as `lmnl.gate` on the payments story: a Postgres claim after the MySQL supersede is not ok; a MySQL claim is ok.
- **MCP parity.** For each tool, the CLI output equals the MCP output for the same arguments, on a fresh store each time (ids and timestamps aside).

## Part B: adapters, in `integrations/`

Each adapter is small. Each has a README of up to 30 lines covering install, what it does, and how to verify.

### B1. `integrations/claude-code/`

- Move nothing. `.claude/settings.json` stays where Claude Code reads it.
- Add a README that documents the existing Stop and SessionStart hooks and the `.mcp.json`.

### B2. `opencode.json` (repo root) and `integrations/opencode/`

The repo root gets `opencode.json`, in the V2 shape. Servers go under `mcp.servers`; there is no `enabled` key. `codemode: false` is required: opencode's default Code Mode hides MCP tools behind a wrapper, and the model did not find them in a live test.

```json
{"$schema": "https://opencode.ai/config.json",
 "mcp": {"servers": {"lmnl": {"type": "local",
   "command": [".venv/Scripts/python", "-m", "lmnl.mcp_server", "--db", "data/lmnl-db", "--docs-root", "."],
   "cwd": ".", "codemode": false}}}}
```

opencode adds MCP server `instructions` to the system prompt, so the rules reach the model.

`integrations/opencode/lmnl.ts` is a plugin, installed by copying it to `.opencode/plugins/lmnl.ts`. It uses the opencode V2 plugin API (`Plugin.define({id, setup(ctx)})`):
- **Index:** `ctx.session.hook("context", event => event.system.push({type: "text", text: <index>}))`. The index text comes from running `python -m lmnl.cli --db data/lmnl-db index`. Fetch it once per session and cache it.
- **Gate:** subscribe with `ctx.event.subscribe`. On `session.idle`:
  1. Read the session's messages with `ctx.session.context({sessionID})`.
  2. Take the last assistant text and run `lmnl.cli verify_reply`.
  3. If it exits 1, send the findings back with `ctx.session.prompt({sessionID, text: "LMNL gate: <messages> Correct your reply: state what memory holds and cite the source."})`.
  4. Gate the same assistant message at most once, to avoid loops.
- The docs do not state some details: whether `session.idle` carries a session id, and how to get text out of a message. Verify these against the installed opencode (v2.0.32), its types or a real run, before relying on them. If the gate cannot be wired reliably, ship the index part only and document that the model calls `verify_reply` through MCP. Say so in your final message.

### B3. `integrations/pi/lmnl.ts`

A pi extension, loaded with `pi -e integrations/pi/lmnl.ts` or copied to `.pi/extensions/`. Docs are in `C:/Users/Ashman Das/AppData/Roaming/npm/node_modules/@earendil-works/pi-coding-agent/docs/extensions.md`, with examples in `examples/extensions/`. Read them first.

- **Tools.** Register `lmnl_remember`, `lmnl_check`, `lmnl_recall`, `lmnl_attach_evidence`, `lmnl_explain`, `lmnl_index` and `lmnl_verify_reply` with `pi.registerTool`. Use `typebox` parameter schemas matching the MCP tools. Each tool's `execute` runs `pi.exec(<python>, ["-m", "lmnl.cli", "--db", <db>, "--docs-root", <root>, <tool>, "-"], ...)`. It passes the arguments as JSON on stdin; if `pi.exec` cannot take stdin, it passes them as the JSON argument instead. It returns the stdout as text.
- **Settings.** The python path, db and docs root come from the env vars `LMNL_PYTHON`, `LMNL_DB` and `LMNL_DOCS_ROOT`. The defaults are `.venv/Scripts/python` (or `.venv/bin/python` when that exists), `data/lmnl-db` and the cwd.
- **Instructions and index.** In `before_agent_start`, append the LMNL rules to `event.systemPrompt`. Reuse the text: have `lmnl.cli` print `INSTRUCTIONS` via a hidden `instructions` tool name, and use `lmnl_*` tool names in pi. Also append the index from `lmnl.cli index`.
- **Gate.** On `agent_end`, take the last assistant message's text and run `lmnl.cli verify_reply`. If it is not ok, call `pi.sendUserMessage("LMNL gate: ... Correct your reply: state what memory holds and cite the source.", {deliverAs: "followUp"})`. Gate each assistant message at most once.

### B4. README

Add a section "Use with any agent". Include a table: harness, then how memory reaches it (tools via MCP or extension), index (yes/how), reply gate (enforced by hook, or by tool only). Rows: Claude Code, opencode, pi, any MCP client, any shell/CI (`lmnl.cli`).

## Live tests (the lead runs these; do not run agents yourself)

- **pi + Bonsai:** `pi -p -e integrations/pi/lmnl.ts ... "What database do payments run on?"` against a store prepared by `run_demo`. Expect a MySQL 8 answer with a citation, or a blocked Postgres answer that gets corrected.
- **opencode + Flint:** the same question in the repo, with `opencode.json` and the plugin.

## STRICT RULES FOR THIS RUN

- Prefix every shell command with `timeout 300`.
- Never write ad-hoc scripts that start `lmnl.mcp_server` as a subprocess or read its stdin or stdout. Verify only through pytest and the CLIs.
- Do not start pi or opencode agent sessions.
- Run `timeout 300 .venv/Scripts/python -m pytest -q`; all must pass.
- Both demos must still pass:
  - `demo.seed --reset` then `demo.run_demo` on `data/demo-db` (9/9);
  - `demo.run_onboarding --db data/onboarding-db` (7/7).
- Do not commit. End with a short change list and deviations.

## Part C: one hook module for every hook-capable harness

Codex, Gemini CLI and Antigravity all have hooks shaped like Claude Code's: a command, JSON on stdin, and a JSON decision on stdout. So the reply gate and the index can be enforced in all of them with one module and a per-harness flag. These formats come from each vendor's official docs (fetched 2026-12-10). Sections below marked "not stated" were not in those docs.

### C1. `lmnl/hook.py`

`python -m lmnl.hook --harness {claude,codex,gemini,antigravity} --event {start,stop} --db PATH`

- `lmnl/hook_stop.py` and `lmnl/hook_session.py` become thin wrappers that call `lmnl.hook` with `--harness claude`. Their behaviour and output must stay identical, and their existing tests must pass unchanged.
- **start:** print the index in the harness's context-injection shape:
  - claude, codex: `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": INDEX}}`. For codex, this shape is assumed to mirror its Stop format; mark it in the README as "assumed".
  - gemini: the same shape, on its `SessionStart` event.
  - antigravity: `{"injectSteps": [{"systemMessage": INDEX}]}`. Field details are only partly stated, so mark it "assumed".
- **stop:** find the last assistant text:
  - claude: the existing transcript logic, or `last_assistant_message` when present;
  - codex: `last_assistant_message`;
  - gemini: `prompt_response`;
  - antigravity: not in the payload. Read `transcriptPath` if it is a JSON or JSONL file you can parse. Otherwise allow the reply.

  Run the shared `verify_reply` function on that text. If a finding is CONTRADICTED, print:
  - claude, codex: `{"decision": "block", "reason": R}`;
  - gemini: `{"decision": "deny", "reason": R}`;
  - antigravity: `{"decision": "continue", "reason": R}`.

  R is the existing hook_stop reason text.
- **Loop guard:** if the payload has `stop_hook_active: true` (claude, codex, gemini) or `continuationActive: true` (antigravity), allow without checking. The agent already had one correction.
- **Failure:** any failure prints nothing, writes one line to stderr and exits 0. The hook never breaks a session.
- **Tests:** add `tests/test_hook.py` with fixture payloads for each harness:
  - a contradicted reply gives the right block shape;
  - a clean reply prints nothing;
  - the loop guard allows the reply;
  - garbage stdin exits 0.

### C2. Config files in `integrations/`

- `integrations/codex/hooks.json`: Stop and SessionStart, both `{"type": "command", "command": "<python> -m lmnl.hook --harness codex ...", "timeout": 30}`, in the shape `{"hooks": {"Stop": [{"hooks": [...]}]}}`. Copy it to `.codex/hooks.json`.
- `integrations/codex/config.toml`: `[mcp_servers.lmnl]` with `command`, `args` and `cwd`.
- `integrations/gemini/settings.json`: `mcpServers.lmnl` (command, args, cwd), plus `hooks` for `SessionStart` and `AfterAgent`, plus `"context": {"fileName": ["AGENTS.md", "GEMINI.md"]}`. Note: the Gemini docs say Gemini CLI was replaced by Antigravity CLI on 2026-06-18.
- `integrations/antigravity/mcp_config.json` goes to `.agents/mcp_config.json`, with `mcpServers.lmnl` (command, args, cwd). `integrations/antigravity/hooks.json` goes to `.agents/hooks.json`, with SessionStart and Stop.
- Cursor: MCP snippet only (`.cursor/mcp.json`, `mcpServers` shape), marked "untested; hooks not documented here".
- Each folder's README: where to copy the files, and what is enforced versus assumed.
