# Phase 9 spec: memory index at session start, and a recall rule

## Why

LMNL is pull-only today. The agent sees memory only if it decides to call `recall` or `check`. If it never does, memory is invisible and the gate only catches mistakes at the end of a turn.

This phase adds two things:
- **An index.** A compact table of contents of what memory holds, injected at session start, like Claude's `MEMORY.md`: one line per topic pointing at memory ids. The agent knows what exists and can recall or check it precisely.
- **A rule in the server instructions.** Recall before answering, unless the information is already fresh in this session.

The index deliberately contains **no values**. Values injected at session start go stale if a fact is superseded mid-session, and they would let the agent state facts without calling `check`. The index says *where* to look, never *what* is true.

## `lmnl/index.py`

`build_index(store, limit=60) -> str`. It reads only, from a read-only `Store` like `gate.py`, and returns plain text:

```
LMNL memory index (12 memories, 7 facts). Names only, no values: call check or recall before stating anything.
payments database: is (m-8 fact; m-1 superseded; m-7 assumption)
payments service: owner (m-3 fact)
payments v2: releases on (m-4 fact)
staging database: wiped (m-12 assumption)
unkeyed: m-5 assumption "The payments team prefers Friday deploys"
unkeyed: m-6 created "Draft tagline: payments that never sleep"
```

Rules:
- Group keyed memories by `subject`.
- For each subject, list each `predicate` with its memories in brackets. Each memory appears as `<id> <status>`. Status is `fact` if grounded and not superseded, `superseded` if superseded, otherwise the state name.
- Within a predicate: facts first, then the others by id.
- Never print `value` or memory text for keyed memories.
- Unkeyed memories get one line each: `unkeyed: <id> <status> "<title>"`. If the memory has no title, use its first 8 words, with an ellipsis if cut. Superseded unkeyed memories are omitted.
- Keyed memories with a title show it after the status: `payments database: is (m-8 fact "payments DB engine")`.
- Order subjects by their most recent `updated_at`, newest first.
- Cap at `limit` lines after the header. If more exist, end with `... and N more: use recall`.
- Compute grounding with the existing helper, as gate and viewer do. Do not reimplement the rule.
- An empty store gives just the header with `(0 memories, 0 facts)` and `Nothing stored yet.`
- CLI: `python -m lmnl.index --db PATH [--limit N]` prints it. Exit 0.

## Titles

A title is a one-line brief of what a memory is about, like a line in Claude's `MEMORY.md`. Example: "deploy day preference", not "The team deploys on Fridays".

- `Memory.remember` gains an optional `title: str | None = None`. Store it as a `title` property on the Memory node. Strip it, and treat an empty title as None. Refuse a title over 80 characters with a ValueError.
- If the memory is keyed, refuse a title that contains the value, compared casefolded, with the message "title must describe the memory, not state its value". This keeps values out of the index.
- MCP `remember` gains the same optional `title` argument. Describe it as "One-line brief of what this memory is about, without its value (e.g. 'deploy day preference'). Shown in the memory index."
- `recall` and `explain` results include `title`, null if unset.
- Existing stores without titles must keep working.

## SessionStart hook: `lmnl/hook_session.py`

`python -m lmnl.hook_session --db PATH`. It reads the hook JSON from stdin and ignores its content, then prints to stdout:

```json
{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "<index text>"}}
```

- If the store is missing or locked, or anything else fails, print nothing, write one line to stderr, and exit 0. Never break a session.
- Reconfigure stdout and stderr with `errors="replace"`, as `hook_stop.py` does.
- `.claude/settings.json`: add a `SessionStart` hook beside the existing `Stop` hook. Use the same command shape: `cd "$CLAUDE_PROJECT_DIR" && "$CLAUDE_PROJECT_DIR/.venv/Scripts/python" -m lmnl.hook_session --db data/lmnl-db`. Keep the Stop hook unchanged.

## MCP: an `index` tool

Add a sixth tool, `index()`, with no arguments. It returns `build_index` text for the server's own store, so clients without hooks can get the same table of contents. It reads through the existing `Memory` connection on the server's executor thread. Do not open a second store.

Tool description: "Table of contents of memory: subjects, predicates and memory ids, without values. Call at the start of a task, then recall or check what you need."

## Server instructions

Replace `INSTRUCTIONS` in `lmnl/mcp_server.py` with:

> LMNL is your memory, with a burden of proof.
>
> At the start of a task, read the memory index (given at session start, or call `index`). Before answering anything about the user's world, call `recall` for the relevant subject. Skip that only if the same information is already fresh in this session: you read it from its source this session, or an earlier `recall` or `check` this session returned it.
>
> Before stating a fact as true, call `check` with its subject, predicate and value. If the verdict is CONTRADICTED, do not state it; say what memory holds and cite the source. If it is UNGROUNDED or UNKNOWN, present it as unverified.
>
> Only `recall` results with `fact: true` are facts.
>
> Save anything worth remembering with `remember`, with a short `title` saying what it is about. A memory only counts as established when a real source supports it: a document you quote exactly, or your own observation. Never your own generated text. Repeating a claim does not make it established.
>
> Use `explain` to show why a memory is in its state.

## Tests

`tests/test_index.py`, built on a tmp store with `Memory` (no docs_root):
- **Status and grouping.** Index lists subjects and predicates with ids and the correct status. For example: fact, superseded, assumption. Facts come first within a predicate.
- **No values.** No value string and no keyed memory text appears anywhere in the output. Assert, for example, that "Postgres 16" and "MySQL 8" are absent.
- **Unkeyed memories.** They appear with their title, or the first 8 words when untitled; superseded unkeyed memories are absent.
- **Titles.** Over 80 characters is refused. A keyed title containing its value is refused. A blank title becomes None. The title round-trips through MCP `remember` and `recall`.
- **Limit.** The cap produces the `... and N more` line.
- **Empty store.** It gives the header and `Nothing stored yet.`
- **Read-only beside a writer.** Reading works while a writer `Memory` is open on the same path.
- **SessionStart hook.**
  - Valid store: prints valid JSON with `hookEventName` `SessionStart` and the index as `additionalContext`.
  - Missing store: prints nothing and exits 0.
  - Garbage stdin: exits 0.
- **MCP `index` tool.** Via the in-process client, it returns the same text as `build_index`.

## STRICT RULES FOR THIS RUN

- Prefix every shell command with `timeout 300`.
- Never write ad-hoc scripts that start `lmnl.mcp_server` as a subprocess or read its stdin or stdout. Verify only through pytest and the CLIs.
- Edit only:
  - `lmnl/index.py`
  - `lmnl/hook_session.py`
  - `lmnl/mcp_server.py`
  - `lmnl/memory.py`, only for the title
  - `.claude/settings.json`
  - `tests/test_index.py`
  - existing tests, only where the instructions text or the tool count is asserted
- Run `timeout 300 .venv/Scripts/python -m pytest -q`; all must pass.
- Then run `timeout 120 .venv/Scripts/python -m demo.seed --db data/demo-db --reset` and `timeout 60 .venv/Scripts/python -m lmnl.index --db data/demo-db` and include the output in your final message.
- Do not commit. End with a short change list and deviations.
