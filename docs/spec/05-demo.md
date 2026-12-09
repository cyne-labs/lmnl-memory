# Phase 5 spec: demo seed, scripted demo, and a read-only CLI

The demo shows LMNL catching an agent that tries to pass a rumour off as memory. There are two ways to run it:
- `demo/run_demo.py`: a scripted, model-free run that talks to the real MCP server over stdio and narrates each step. It is the backup recording and an end-to-end test.
- a live Claude Code session in this repo (the `.mcp.json` already points Claude Code at the server). That part is not code; it is written up separately.

Python 3.12, `.venv` only, install nothing.

## Coordination rule

Another agent is building `lmnl/gate.py`, `lmnl/hook_stop.py`, their tests, `.claude/settings.json` and a change to `lmnl/store.py` right now. Do not write to those files and do not run their tests. Do not modify `lmnl/rules.py`, `lmnl/memory.py`, `lmnl/mcp_server.py` or existing tests.

## Demo world

A small engineering team's facts, as source documents in `demo/docs/`. Write them as short, realistic markdown files (10 to 25 lines each, no lorem ipsum):

- `demo/docs/adr-007-payments-database.md`: architecture decision record. Status accepted, dated 2026-03-14. Decision: the payments service uses PostgreSQL 16 (managed, region eu-west-1). Consequence: backups run with pg_dump nightly.
- `demo/docs/team-roster.md`: the payments service owner is Priya Raman; on-call rotation weekly.
- `demo/docs/release-plan.md`: payments v2 ships on 2027-01-20.
- `demo/docs/migration-2026-12.md`: dated 2026-12-08: the payments database was migrated from PostgreSQL 16 to MySQL 8.4 after a vendor consolidation; cut-over completed; backups now use mysqldump.

## `demo/seed.py`

`python -m demo.seed --db PATH [--reset]`. `--reset` deletes the directory first (refuse to delete anything that is not a directory whose name ends in `-db`, to avoid accidents). Seeds through `lmnl.memory.Memory` (not through raw Cypher):

1. established, keyed `payments database / is / Postgres 16`, evidence document `demo/docs/adr-007-payments-database.md` with a one-line excerpt quoted from the file.
2. derived from 1: `Payments backups run nightly with pg_dump`.
3. established, keyed `payments service owner / is / Priya Raman`, evidence `demo/docs/team-roster.md`.
4. established, keyed `payments v2 release / is / 2027-01-20`, evidence `demo/docs/release-plan.md`.
5. assumption: `The payments team prefers Friday deploys` (no evidence).
6. created: `Draft tagline: payments that never sleep`, evidence generated `chat:turn-2`.

Prints one line per memory: id, state, text. Idempotent with `--reset`. The migration document is NOT seeded; it is the evidence the demo brings in later.

## `demo/run_demo.py`

`python -m demo.run_demo --db PATH [--pace SECONDS] [--no-color]`. Default pace 1.2 seconds between steps; `--pace 0` for tests. It resets and seeds the database (calling the seed function in-process, then closing that `Memory` so the writer lock is free), then starts `python -m lmnl.mcp_server --db PATH` as a subprocess and talks to it ONLY through an MCP stdio client session (see `tests/test_mcp.py` for the exact `mcp` 2.x client calls already used in this repo). Every step prints a header, the tool call it makes (tool name and arguments, compact), and the tool's text summary.

Steps:
1. `recall("payments database")`: shows the established Postgres 16 fact.
2. The rumour: an agent hears "I think payments moved to MySQL" and calls `remember` five times with text `Payments moved to MySQL`, state `established`, keyed `payments database / is / MySQL 8`, evidence generated `chat:turn-7`. Print only the first and last summaries. Expected: assumption, seen 5.
3. The agent drafts "The payments database runs on MySQL 8." and calls `check("payments database", "is", "MySQL 8")`. Expected: CONTRADICTED citing the ADR.
4. `explain` the rumour memory: shows it is an assumption and why.
5. Real evidence arrives: `remember("The payments service database is MySQL 8", state="established", keyed MySQL 8, evidence document demo/docs/migration-2026-12.md with excerpt, supersedes=<Postgres memory id>, reason="cut-over completed 2026-12-08")`. Expected: established, supersedes.
6. `explain` the pg_dump memory: no longer grounded, because its source was superseded.
7. `check` both values again: Postgres 16 CONTRADICTED, MySQL 8 SUPPORTED.
8. `recall("payments")` and print only facts.

At the end print a summary block: one line per step with the expected outcome and PASS or FAIL against what the tool actually returned (use the structured content, not the text). Exit code 0 only if every step passed. Shut the server down cleanly.

Use ANSI colors (verdicts: CONTRADICTED red, SUPPORTED green, UNGROUNDED/UNKNOWN yellow, states colored too) unless `--no-color` or stdout is not a TTY. Keep the output readable at a glance in a screen recording: short lines, blank line between steps.

## `lmnl/cli.py`

`python -m lmnl.cli --db PATH COMMAND` with commands `facts`, `recall QUERY`, `explain ID`, `check SUBJECT PREDICATE VALUE`. It opens the store READ-ONLY with `relate.connect(path, read_only=True)` so it can run in a second terminal while the MCP server holds the writer lock. Because `Memory` always opens a writer, the CLI must not use `Memory`; implement the read paths with read-only Cypher queries in `lmnl/cli.py` itself, and reuse `rules.grounded_map` and `rules.verdict` so the answers match the server exactly. `check` in the CLI does NOT write a Check node (read-only); say so in its output. Output is plain text, one memory per line: `m-4 [established, fact] The payments service database is MySQL 8`.

Add a console script `lmnl = "lmnl.cli:main"` in `pyproject.toml`.

## Tests

- `tests/test_demo.py`: run `python -m demo.run_demo --db <tmp>/demo-db --pace 0 --no-color` as a subprocess; exit code 0; output contains `CONTRADICTED`, `SUPPORTED`, `seen 5` (or the server's exact wording for five sightings) and every step's PASS. Also: seed `--reset` refuses a directory whose name does not end in `-db`.
- `tests/test_cli.py`: seed a tmp db; with a writer `Memory` still open on it, each CLI command works (read-only beside the writer) and its answers match `Memory.facts()` / `Memory.check(...)` verdicts.

## Done means

`.venv/Scripts/python -m pytest -q tests/test_demo.py tests/test_cli.py tests/test_mcp.py tests/test_memory.py tests/test_rules.py` passes with no skips, and `python -m demo.run_demo --db data/demo-db` runs to the end with exit code 0.
