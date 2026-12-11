<p align="center"><img src="docs/lmnl-logo.svg" alt="LMNL memory" width="220"></p>

# LMNL memory

A truth-first memory engine for agents, built on [Relate](https://relatedb.ai), the embedded openCypher graph database.

LMNL is a general memory system: an agent can store anything and recall it later by full-text search. On top of that sits a verification layer. Every memory carries a state that says how much it can be trusted, the evidence behind it, and its full history. An agent cannot turn something it made up into a fact by saying it more often.

Everything runs locally. There is no cloud service and no model inside the engine: the rules are deterministic code.

![The LMNL viewer after the demo: the Postgres fact is struck through, the rumour is a dashed assumption seen five times, and checks sit beside the memories they cite.](docs/viewer.png)

## For judges (60 seconds)

```
git clone https://github.com/cyne-labs/lmnl-memory
cd lmnl-memory
python -m venv .venv
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m lmnl.viewer --db store/demo-db
```

Open `http://127.0.0.1:8765/` to see the committed graph (`store/demo-db`). To rebuild it live, see [Setup and run](#setup-and-run). On macOS or Linux use `.venv/bin/`.

## Use case

Coding agents keep memory across sessions, but most agent memory treats anything said often enough as true. A guess repeated in chat becomes a "fact", and an outdated fact keeps being repeated after the system has changed. LMNL is for anyone running a coding agent (Claude Code, Antigravity, Codex, Gemini CLI, pi, or any MCP client) on a real project: it keeps a guess an assumption until a document or observation supports it, lets a newer document supersede an old fact, and catches a reply that states a stale fact before the user sees it.

## Results at a glance

| Measure | Result | Source |
|---|---|---|
| Scripted demo over the real MCP server | 9/9 steps PASS on a fresh clone | `python -m demo.run_demo` |
| Automated tests | 304 passing | `python -m pytest -q` |
| Reply gate speed | 25-sentence reply checked against 5,000 facts in under 10 ms (about 1 ms warm); the first version took 449 ms | `tests/test_gate_perf.py` |
| Fuzzy recall speed | about 45-60 ms per call at 5,000 memories, in process | `docs/spec/13-fuzzy-recall.md` |
| Repeating a rumour | saved 5 times from chat, still an `assumption` | demo step 2 |
| Superseding a fact | the old fact and everything derived from it lose grounding in one graph walk | demo steps 5-6 |
| Agents tested live | Claude Code, Antigravity, pi, opencode, mini-SWE-agent, and two local models through the gateway | [Use with any agent](#use-with-any-agent) |
| Models, keys, cloud services needed | none | [Setup and run](#setup-and-run) |

## The five states

| State | Meaning |
|---|---|
| `established` | The record supports it: at least one supporting document or observation, and nothing refuting it. |
| `assumption` | A possibility, not a fact. |
| `verifiable` | Needs evidence, or its evidence conflicts with it. |
| `created` | Generated here by a model, not found anywhere. |
| `derived` | A conclusion drawn from other memories. It is only as good as its sources. |

Evidence, not the agent, decides the state. If an agent asks for `established` but its only evidence is `generated` (its own output or chat), the memory is stored as an `assumption`. Saving the same rumour five times only raises its `seen` count.

A memory is a **fact** only when it is grounded: `established`, or `derived` from grounded sources, and not superseded. When a new document supersedes an old fact, everything derived from the old fact stops being grounded automatically.

## What it does

- **Remember and recall.** Free-text memories with full-text recall from a Relate index.
- **Check.** Memories can be keyed (`subject`, `predicate`, `value`). `check` gives a verdict with citations: `SUPPORTED`, `CONTRADICTED`, `UNGROUNDED` or `UNKNOWN`. Each check is stored in the graph as an audit record.
- **Citations are checked.** When a memory cites a document, the server opens the file and refuses the write unless the quoted excerpt is really in it, is long enough to mean something, and (for keyed memories) mentions the value being claimed. Paths must stay inside the project. A checked quote is stored with the time and a SHA-256 digest of the file.
- **Conflicts are kept, not overwritten.** A new value that conflicts with a fact is stored as `verifiable`, with a note naming the conflict. A fact is replaced only by an explicit `supersedes` with a reason. The old fact stays in the graph with a `SUPERSEDES` edge.
- **Explain.** Every memory has its evidence, sources and state transitions in the graph.
- **MCP server.** Eight tools: `remember`, `check`, `recall`, `fuzzy_recall` (typo-tolerant search), `attach_evidence`, `explain`, `index` and `verify_reply`. The agent never gets raw Cypher write access.
- **Say-time gate.** A Claude Code `Stop` hook scans the agent's final reply before the turn ends. If the reply states a value that contradicts a grounded fact, the reply is blocked and the agent must correct it.

## How it uses Relate

- **Mode:** directory. Each store is a directory on disk, opened in-process with `relate.connect(path)`.
- **Why this mode:** agent memory has to outlive the agent's session and be shared by several local processes at once: the MCP server holds the single writer connection, while the hooks, the reply gate, the viewer and read-only CLI commands open the same directory read-only. An in-memory store would be lost when the server stops. A directory is also easy to inspect, copy and commit, which is how the saved demo graph ships in this repo.
- **What the graph models:** every memory, piece of evidence, derivation, supersession, state transition and check is a node or relationship (see [Graph model](#graph-model)). A memory's trust state is decided by walking its `SUPPORTED_BY`/`REFUTED_BY` evidence edges and its `DERIVED_FROM` chain, so superseding one fact ungrounds everything derived from it. Recall uses Relate's FULLTEXT index (exact, prefix `term*` and fuzzy `term~N`).

## Graph model

```
(:Memory {id, text, state, seen, subject, predicate, value, superseded, ...})
(:Memory)-[:SUPPORTED_BY|REFUTED_BY]->(:Evidence {kind, ref, excerpt})
(:Memory)-[:DERIVED_FROM]->(:Memory)
(:Memory)-[:SUPERSEDES {reason, at}]->(:Memory)
(:Transition {seq, from_state, to_state, reason, at})-[:OF]->(:Memory)
(:Check {id, verdict, ...})-[:CITES]->(:Memory)
```

## Setup and run

Requires Python 3.12+. Windows paths are shown; on macOS or Linux use `.venv/bin/`.

No API key, LLM or cloud service is needed. The engine, demo, viewer and tests run locally. The agent integrations use whatever model your agent already has; the gateway forwards to any OpenAI-compatible endpoint you give it with `--upstream` (we tested a local llama-server).

```
git clone https://github.com/cyne-labs/lmnl-memory
cd lmnl-memory
python -m venv .venv
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m pytest -q
```

**A saved graph is included:** `store/demo-db` is the persistent Relate store as it stands after the full scripted demo (8 memories, the Postgres fact superseded by the migration, 3 checks). Open it read-only without running anything:

```
.venv\Scripts\python -m lmnl.viewer --db store/demo-db
.venv\Scripts\python -m lmnl.cli --db store/demo-db index
```

Both open the store read-only and leave the files unchanged. To build your own, run the scripted demo below; it writes to `data/demo-db`.

Run the scripted demo. It drives the real MCP server over stdio and prints a PASS/FAIL line per step:

```
.venv\Scripts\python -m demo.seed --db data/demo-db --reset
.venv\Scripts\python -m demo.run_demo --db data/demo-db
```

Inspect the graph from the CLI. Each tool takes its arguments as one JSON object; `-` reads it from stdin (these lines work in cmd and PowerShell):

```
.venv\Scripts\python -m lmnl.cli --db data/demo-db index
echo {"subject": "payments database", "predicate": "is", "value": "Postgres 16"} | .venv\Scripts\python -m lmnl.cli --db data/demo-db check -
echo {"memory_id": "m-1"} | .venv\Scripts\python -m lmnl.cli --db data/demo-db explain -
echo {"query": "paymnts databse"} | .venv\Scripts\python -m lmnl.cli --db data/demo-db fuzzy_recall -
```

Watch the graph live in a browser (read-only, updates while the demo or an agent writes):

```
.venv\Scripts\python -m lmnl.viewer --db data/demo-db
```

Then open `http://127.0.0.1:8765/`. States are drawn as materials: established facts in solid ink, assumptions as dashed pencil, created memories hatched, derived memories with a double line, and superseded facts struck through in red pencil. Click any memory to see its evidence, sources and history.

### Use it from Claude Code

`.mcp.json` registers the `lmnl` MCP server on `data/lmnl-db`, and `.claude/settings.json` registers the `Stop` hook. Open Claude Code in the repo folder and approve both. To start with the demo data:

```
.venv\Scripts\python -m demo.seed --db data/lmnl-db --reset
```

### Explore the graph with the Relate CLI

The store is a normal Relate database, so you can query it directly with the [`relate` CLI](https://relatedb.ai). `--read-only` lets you query it while the MCP server is writing.

What replaced what, and what lost its grounding because of it:

```
relate -d data/demo-db --read-only "MATCH (new:Memory)-[s:SUPERSEDES]->(old:Memory) OPTIONAL MATCH (d:Memory)-[:DERIVED_FROM]->(old) RETURN new.text AS now_true, old.text AS replaced, s.reason AS why, collect(d.text) AS lost_grounding"
```

Which evidence each memory stands on (the rumour has five pieces, all generated, so it stays an assumption):

```
relate -d data/demo-db --read-only "MATCH (m:Memory)-[:SUPPORTED_BY]->(e:Evidence) RETURN m.id AS memory, m.state AS state, e.kind AS kind, e.ref AS source ORDER BY memory LIMIT 20"
```

Every check the agent made, and what it was checked against:

```
relate -d data/demo-db --read-only "MATCH (c:Check)-[:CITES]->(m:Memory) RETURN c.id AS check, c.verdict AS verdict, c.value AS claimed, m.text AS cited ORDER BY check"
```

## Where the data lives

- **`store/demo-db/`**: the committed persistent Relate store, as it stands after the full scripted demo (8 memories, the Postgres fact superseded by the migration, 3 checks). Open it with `python -m lmnl.viewer --db store/demo-db` or query it with the `relate` CLI.
- **`store/onboarding-db/`**: the store after the second scripted demo (`demo.run_onboarding`), an agent onboarding onto an internal API.
- **`store/codebase-db/`**: a memory of this codebase, built by four Claude Haiku agents working in parallel while they read the repo, each through `lmnl.cli`: 78 memories (56 established, 12 derived, 10 assumptions), 66 evidence links whose quotes LMNL verified against the real files, 8 checks, and one real supersession: an agent found that `docs/spec/04-mcp.md` still says the server has five tools, saved the code's eight tools, and superseded the stale spec claim (`m-2` by `m-11`). Open it with `python -m lmnl.viewer --db store/codebase-db`.
- **`data/<name>-db/`**: stores you create locally (the demo writes `data/demo-db`). `data/` is gitignored.

## Use with any agent

LMNL is a Python library with an MCP server and a JSON CLI (`python -m lmnl.cli --db data/lmnl-db <tool> '<JSON>'`). Each harness gets a thin adapter in `integrations/`; adapters hold no memory logic.

| Harness | Tools via | Index | Reply gate |
|---|---|---|---|
| Claude Code | MCP (`.mcp.json`) | SessionStart hook | Stop hook, enforced (live-tested) |
| Codex | MCP (`integrations/codex`) | SessionStart hook | Stop hook, enforced (vendor docs, not live-tested) |
| Gemini CLI | MCP (`integrations/gemini`) | SessionStart hook | AfterAgent hook, enforced (vendor docs, not live-tested) |
| Antigravity | MCP (`integrations/antigravity`) | SessionStart hook | Stop hook, enforced (live-tested with agy and Gemini 4 Hydrogen) |
| opencode | MCP (`opencode.json`, `codemode: false`) | `lmnl://index` and the `index` tool; no plugin | By tool only: the model is told to call `verify_reply` (live-tested with Flint) |
| pi | Extension (`integrations/pi/lmnl.ts`) | Added to the system prompt | `agent_end` follow-up (live-tested with a local 27B model: the gate blocked a stale reply and the model corrected it) |
| Cursor | MCP (`integrations/cursor`) | `index` tool | By tool only (untested) |
| Any MCP client | MCP (`python -m lmnl.mcp_server`) | `lmnl://index` and `index` | By tool only |
| mini-SWE-agent, aider, CI, any shell | `lmnl.cli` plus `integrations/AGENTS.lmnl.md`, or the gateway with `--no-serve-tools --shell-hint` | `lmnl.cli index` | By tool only; `verify_reply` exits 1 when contradicted, so CI can gate on it (mini-SWE-agent live-tested through the gateway) |
| OpenAI-compatible clients | Gateway (`integrations/gateway`): served by the gateway | Served by the gateway | Reply gate in the proxy (live-tested with two local models) |

See each folder's README for install steps and what is assumed.

## The demo story

The team's payments database is Postgres 16, according to ADR-007. In chat, someone says it moved to MySQL. The agent saves that rumour five times, asking for `established` each time. It stays an `assumption` because its only evidence is chat. `check` returns `CONTRADICTED` and cites ADR-007. Then the real migration document arrives. It supersedes the Postgres fact, and a backup procedure derived from that fact (`pg_dump`) loses its grounding. Finally, the agent drafts a reply that still says Postgres 16, and the gate blocks it.

## Limits

These are deliberate, and worth knowing before you rely on LMNL:

- **`check` is voluntary.** The server instructions tell the agent to call it before stating facts, but an agent can skip it. The `Stop` hook is the backstop for that.
- **The gate matches words, not meaning.** It only catches keyed subjects and values that memory already knows. It handles plurals, `db` for `database`, version numbers and a `not` directly before the value. It does not understand paraphrase or other negations. It can miss a wrong claim, and it can occasionally block a correct one.
- **The gate runs at the end of a turn,** not while the reply is streaming. It is enforced only where something can hold the reply: the hooks (Claude Code and Antigravity, live-tested; Codex and Gemini CLI, built from vendor docs and not live-tested), the pi extension and the gateway. Other MCP clients get `verify_reply` as a tool the agent may skip.
- **Only document citations are checked.** Evidence of kind `observation` is recorded as the agent states it, and the agent is accountable for it. For memories without a key, a citation must be a real quote from the file, but it is not checked against the claim's meaning.
- **LMNL does not stop hallucination in general.** It stops unsupported claims from being saved as fact, and it flags replies that contradict facts it holds.
- **One writer per store.** This is a Relate rule. The MCP server is the writer; the gate opens the store read-only beside it. CLI commands that write (`remember`, `attach_evidence`, `check`) exit with code 3 while another process holds the store.

## Layout

```
lmnl/rules.py       pure state and verdict rules (no I/O)
lmnl/store.py       Relate connection and schema
lmnl/memory.py      remember, recall, check, explain on the graph
lmnl/mcp_server.py  MCP server (8 tools)
lmnl/gate.py        say-time contradiction scan
lmnl/hook_stop.py   Claude Code Stop hook
lmnl/cli.py         read-only CLI
lmnl/viewer.py      live graph viewer (local web page)
demo/               seed data, documents and the scripted demo
docs/spec/          the phase specs the code was built from
spike/probe.py      Relate capability probe
```

## License

AGPL-3.0-only. See [LICENSE](LICENSE).

The viewer bundles Public Sans and Spectral under the SIL Open Font License 1.1; see `lmnl/fonts/`.
