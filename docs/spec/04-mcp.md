# Phase 4 spec: `lmnl/mcp_server.py` (the MCP server agents connect to)

Agents use LMNL through MCP. This server exposes exactly five tools over stdio and is the only writer to the memory graph. Relate's own MCP server (`relate serve --mcp`) is not used for writes, because its `write_cypher` tool would let an agent go around the verification layer.

Python 3.12, `.venv` already has `mcp` 2.3.0. Install nothing.

## mcp 2.x, not 1.x

`FastMCP` no longer exists. The server class is `MCPServer`:

```python
from mcp.server.mcpserver import MCPServer
```

Read the installed source under `.venv/Lib/site-packages/mcp/server/mcpserver/` and `.venv/Lib/site-packages/mcp/client/` for the decorator API, how tools return structured output, how to run over stdio, how to set server `instructions`, and how to connect an in-process client for tests. The migration guide is https://py.sdk.modelcontextprotocol.io/v2/migration/ . Do not write 1.x code from memory.

## Threading (important)

`Memory` (in `lmnl/memory.py`) is thread-bound: a Relate connection raises `ProgrammingError` (WrongThread) when used from another thread, and the MCP runtime may call tools from different threads or from the event loop. So the server owns one `concurrent.futures.ThreadPoolExecutor(max_workers=1)`, creates the `Memory` inside that worker thread (via the executor's `initializer` or a first submitted job), and runs every `Memory` call on it. Async tool handlers await the result with `asyncio.wrap_future(executor.submit(...))`. Never touch the `Memory` from any other thread. On shutdown, close the `Memory` on the worker thread and shut the executor down.

## Entry point

`python -m lmnl.mcp_server --db PATH` runs the server over stdio. `--db` is required; a directory store (created if missing). Also add a console script `lmnl-mcp = "lmnl.mcp_server:main"` to `pyproject.toml`. Nothing may be printed to stdout except MCP protocol messages; logs go to stderr.

Add `.mcp.json` at the repo root so Claude Code can launch it:

```json
{
  "mcpServers": {
    "lmnl": {
      "command": ".venv/Scripts/python",
      "args": ["-m", "lmnl.mcp_server", "--db", "data/lmnl-db"]
    }
  }
}
```

## Server instructions (send as the MCP server `instructions`)

> LMNL is your memory, with a burden of proof. Save anything worth remembering with `remember`. A memory only counts as established when a real source (a document or an observation, never your own generated text) supports it; otherwise it is kept as an assumption, however often it is repeated. Before you state a fact about the user's world as true, call `check` with its subject, predicate and value. If the verdict is CONTRADICTED, do not state it; say what memory holds and cite the source. If it is UNGROUNDED or UNKNOWN, present it as unverified. Use `recall` to look things up; only results with `fact: true` are facts. Use `explain` to show why a memory is in its state.

## The five tools

Each tool returns a dict (structured content) and also a short human-readable text summary as its text content, one or two lines, e.g. `CONTRADICTED: memory says "Postgres 16" (m-1, source docs/adr-007.md)`. Errors from `rules.RuleError` become a tool error result (`isError: true`) whose text is the rule message, never a crash and never a Python traceback.

Parameter descriptions are part of the product: an agent reads them. Write them clearly.

1. `remember(text, state="assumption", evidence=None, subject=None, predicate=None, value=None, derived_from=None, supersedes=None, reason=None)`
   Calls `Memory.remember`. `state` description lists the five states. `evidence` description: a list of `{kind: "document"|"observation"|"generated", ref, supports, excerpt?}`; say plainly that generated evidence (anything the model wrote) never establishes a memory. Summary text example: `stored m-3 as assumption: no supporting non-generated evidence (generated evidence does not count)`; for a repeat: `m-3 seen 5 times; still assumption`; for a supersede: `stored m-4 as established; supersedes m-1 (migration completed 2026-12-08)`.
2. `check(subject, predicate, value)`
   Calls `Memory.check`. Description tells the agent to call this before asserting a fact. Summary: verdict, reason, cited ids and evidence refs.
3. `recall(query, limit=10, include_superseded=False)`
   Calls `Memory.recall`. Summary: one line per result, `m-4 [established, fact] The payments service database is MySQL 8`.
4. `attach_evidence(memory_id, kind, ref, supports=True, excerpt="")`
   Builds the evidence dict and calls `Memory.attach_evidence`. Summary: `m-3: assumption -> established (supported by non-generated evidence)` or `m-3 unchanged (assumption)`.
5. `explain(memory_id)`
   Calls `Memory.explain`. Summary: the memory line, its sources, and its history one line per transition.

No other tools. No raw Cypher tool.

## Small change allowed in `lmnl/memory.py`

When `remember` supersedes a memory, the returned `note` must say so: append `; supersedes m-X (<reason>)`. Add a test for it in `tests/test_memory.py`. No other changes to `lmnl/memory.py`, `lmnl/rules.py`, `lmnl/store.py`, or existing tests.

## Tests: `tests/test_mcp.py`

Use an in-process client session connected to the server (see the installed `mcp` client code) with a `tmp_path` database, plus one real stdio subprocess test.

- `list_tools` returns exactly the five names: `remember`, `check`, `recall`, `attach_evidence`, `explain`; each has an input schema; none is a raw Cypher tool.
- server `instructions` are present and mention `check`.
- remember with only generated evidence: structured result state `assumption`; text mentions generated evidence.
- the demo flow end to end through MCP: established Postgres 16 with `docs/adr-007.md`; derived backup memory; rumour "MySQL 8" with generated evidence 5 times stays assumption with seen 5; `check` MySQL 8 is CONTRADICTED citing `docs/adr-007.md`; supersede with `docs/migration-2026-12.md`; derived memory no longer grounded; `check` Postgres 16 is CONTRADICTED; `check` MySQL 8 is SUPPORTED.
- attach_evidence promotes an assumption with a document.
- explain returns history and sources.
- a rule violation (e.g. created with a document) gives an error result with the rule message and the server keeps working afterwards.
- 20 concurrent tool calls (`asyncio.gather`) all succeed (proves the single worker thread).
- stdio: launch `python -m lmnl.mcp_server --db <tmp>` as a subprocess with the stdio client, initialize, list tools, call `remember`, then shut down cleanly; and after shutdown a fresh `Memory` on the same directory sees the memory (data persisted, writer lock released).

## Done means

`.venv/Scripts/python -m pytest -q` passes in the repo root with no skips (84 existing tests plus the new ones).
