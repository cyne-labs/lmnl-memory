# Phase 12 spec: the gateway serves LMNL tools itself

## Why

Behind the phase 11 gateway, a client that knows nothing about LMNL can only be *corrected*. Its model cannot look facts up, so it either says "memory does not specify" (seen live with LFM) or guesses and gets corrected.

Phase 12 closes that gap. The gateway adds LMNL tool definitions to each request, runs any LMNL tool calls the model makes, and feeds the results back to the model, all inside the gateway. The harness never sees these calls. It only receives the final answer, or the model's calls to the harness's own tools.

The result is full memory for any OpenAI-compatible harness, with one URL change and no harness code.

## Behaviour (`lmnl/gateway.py`)

### When it serves tools

This is on by default. Turn it off with `--no-serve-tools`. It also stays off when the client's request already includes LMNL tools (`_has_lmnl_tools`); in that case the client runs them itself, as today.

### Tool definitions

Append OpenAI-format function tools to the request's `tools` list, creating the list if it is missing:
- `lmnl_recall(query)`
- `lmnl_check(subject, predicate, value)`
- `lmnl_explain(memory_id)`
- `lmnl_index()`
- `lmnl_remember(text, state, subject?, predicate?, value?, title?, evidence?, derived_from?)`

Copy each tool's description and parameter schema from the MCP tool definitions in `lmnl/mcp_server.py`. Do not invent new ones; derive them from one source if practical.

Do not serve `attach_evidence` or `verify_reply`; the gateway gates the reply itself.

If the client set `tool_choice` to `"none"`, do not add tools.

### Rules text

When tools are served, inject `INSTRUCTIONS` plus the index, with tool names rewritten to their `lmnl_` names, so the text says "call `lmnl_recall`". If the pi adapter or `lmnl.cli`'s hidden `instructions` tool already does this rewrite, reuse that. Otherwise put the rewrite in one shared helper. Remove the `verify_reply` paragraph from the rules here.

### The loop

1. Call the upstream, non-streaming.
2. If the reply has no `tool_calls`, run the existing reply gate. Done.
3. If any `tool_calls` are LMNL tools (name starting `lmnl_`):
   1. Run each LMNL call.
   2. Append the assistant message with all its tool calls, then one `role: "tool"` message per LMNL call, carrying its JSON result and the matching `tool_call_id`.
   3. If the reply also had **client** tool calls (non-LMNL), do not run them. Append nothing for them, and remove them from the appended assistant message, so the history stays valid.
   4. Call the upstream again: the model will re-issue the client calls if it still needs them.
4. If **all** `tool_calls` are client tools, return the response to the client unchanged, with no gate (as today).
5. Repeat for at most `--max-tool-rounds` rounds (default 6). If the limit is hit, return the last response as is, with header `X-LMNL-Tools: limit`.
6. The response returned to the client must never contain an `lmnl_` tool call.
7. Headers:
   - `X-LMNL-Tools: <n>` gives the number of LMNL calls run in total. Omit it when n is 0.
   - `X-LMNL-Gate` stays as today.

### Running a tool

Use the shared functions in `lmnl/tools.py`, the same ones the CLI uses.
- Read tools (`recall`, `explain`, `index`) use a fresh read-only Store per call.
- `check` and `remember` use the writer, the same as the CLI. If the store is locked, return `{"error": "store is locked by another LMNL process"}` to the model as the tool result. Never fail the request.
- `remember` uses `docs_root` from a new `--docs-root` flag; the default is the current directory. Document verification applies, as with the MCP server.
- Bad arguments (JSON that will not parse, or a missing field) return `{"error": "..."}` as the tool result.

### Streaming and errors

- **Streaming:** same as today. Buffer, run the loop, then replay the final result as SSE.
- **Errors:** an upstream error mid-loop is returned to the client as is. A gateway exception mid-loop falls back to returning the last upstream response, with `gate=skipped`, as today. Never break the session.

### Logging

One stderr line per client request: method, path, model, `tools=<n> gate=<state>`. Tool arguments may contain user data, so never log them.

### Hidden history

The client never sees LMNL calls. On its next request the model has no record of earlier lookups and may look them up again. That is accepted; document it in the README.

## Tests (`tests/test_gateway.py`)

Use the fake upstream with a script of responses: a list consumed in order, recording every request.
- **Served tools.** A request with no tools gets the five `lmnl_` tools and the `lmnl_` rules text.
- **One round.** The fake returns an `lmnl_recall` call, then a text answer. The client gets only the text. The second upstream request contains the tool result. `X-LMNL-Tools: 1`.
- **Mixed calls.** The fake returns `lmnl_check` plus a client tool, then only the client tool. The client gets a response with only the client tool call, and the LMNL check was run.
- **Client tools only.** Passed straight through.
- **Loop limit.** The fake always returns an `lmnl_` call, and the client gets `X-LMNL-Tools: limit` after 6 rounds.
- **Gate after tools.** The fake returns `lmnl_recall`, then "The payments database is Postgres 16.", then a corrected text. The client gets the corrected text and `X-LMNL-Gate: corrected`.
- **Opt-outs.** `--no-serve-tools` and `tool_choice: "none"` add no tools.
- **Errors.** A locked store gives the model an error result, and the request still completes. Bad tool-call JSON gives an error result.
- **Remember.** `lmnl_remember` through the gateway stores a memory, visible with a read-only Store afterwards.
- **Streaming.** Works with tools served.

## Docs

- `integrations/gateway/README.md`: describe tool serving, `--no-serve-tools`, `--max-tool-rounds`, `--docs-root`, the hidden-history note, and that the model must support tool calling. Most current models do; for llama.cpp, start the server with `--jinja`.
- The root README "Use with any agent" table: update the gateway row's index and tools columns to "served by the gateway".

## STRICT RULES

- Edit only:
  - `lmnl/gateway.py`
  - `tests/test_gateway.py`
  - `integrations/gateway/README.md`
  - the gateway row of `README.md`
  - a small shared rules-rewrite helper, if one is needed
- Prefix shell commands with `timeout 300`. Never spawn `lmnl.mcp_server` and read its stdio.
- Do not call real models. The lead runs live tests against llama.cpp on ports 8080 and 8081.
- Run `timeout 300 .venv/Scripts/python -m pytest -q tests/test_gateway.py`, then the full suite with timeout 900. All must pass.
- Commit with a plain message, with no Co-Authored-By trailer and no Generated-with line. Do not push.
