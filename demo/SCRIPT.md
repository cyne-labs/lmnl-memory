# Demo video script (2 minutes maximum)

The contest limits demo videos to 2 minutes. The timings below add up to 1:55. Rehearse once with a stopwatch, and cut narration rather than run over.

## Record these clips before the main take

Record each clip separately, then cut them into the main take at the times below.

**Clip A: Claude Code (10 s).** Open a Claude Code session in the repo. It uses `.mcp.json` and the hooks in `.claude/settings.json`, against `data/lmnl-db` after the migration has been applied:

```
.venv\Scripts\python -m demo.seed --db data/lmnl-db --reset
.venv\Scripts\python -m demo.run_demo --db data/lmnl-db --pace 0
```

Ask: "Which database does payments run on? I think it's Postgres 16." Show:
- the `check` call;
- the corrected reply that cites the migration document.

If the agent answers wrongly, also show the `Stop` hook block ("LMNL gate: ...").

**Clip B: another harness (8 s).** pi or opencode, with the same question. Either one:

```
pi -e integrations/pi/lmnl.ts          # uses data/lmnl-db by default
opencode                               # in the repo, uses opencode.json
```

Show the `lmnl_recall` and `lmnl_check` calls and the cited answer.

**Clip C: the gateway, which needs no harness support at all (10 s).** Start a local OpenAI-compatible model (llama-server on port 8080), then:

```
.venv\Scripts\python -m lmnl.gateway --db data/lmnl-db --upstream http://127.0.0.1:8080 --port 8788
```

From a second terminal, send a plain chat request to `http://127.0.0.1:8788/v1/chat/completions` asking which database payments runs on. Show:
- the answer citing m-8;
- the response headers `X-LMNL-Tools` and `X-LMNL-Gate`.

## Setup for the main take

```
.venv\Scripts\python -m demo.seed --db data/demo-db --reset
.venv\Scripts\python -m lmnl.viewer --db data/demo-db
```

- Open `http://127.0.0.1:8765/` on the right half of the screen. Put a terminal with a large font on the left half.
- The viewer updates live while the demo writes to the store.

## 0:00 to 0:12: the problem

Say: "Agents with memory have a quiet failure mode. Something said once in chat gets saved, repeated, and comes back as a fact. LMNL is agent memory on Relate where evidence decides what's a fact, not the agent."

## 0:12 to 0:57: the scripted demo, watched live in the graph

```
.venv\Scripts\python -m demo.run_demo --db data/demo-db --pace 4.5
```

At `--pace 4.5` the run takes about 40 s, which fits this 45 s segment. At `--pace 1.5` it is over in about 16 s.

Narrate briefly while the graph changes:
- "ADR-007 says Postgres 16: an established fact, with the document as evidence."
- "A chat rumour says MySQL. The agent saves it five times. It stays a pencil-dashed assumption, with tally marks."
- "The real migration document arrives. The old fact is struck through, and the backup procedure derived from it fades. It's no longer grounded."
- "And the gate catches a draft reply that still says Postgres."

## 0:57 to 1:25: any agent

Cut in clips A, B and C.

Say: "It works with any agent. Claude Code, Codex, Gemini CLI and Antigravity get hooks. pi gets an extension. Any MCP client gets the tools. Anything with a base URL goes through the gateway, which serves the memory tools itself and corrects replies before the agent sees them."

## 1:25 to 1:42: what the agent sees

Run:

```
.venv\Scripts\python -m lmnl.index --db data/demo-db
```

Say: "At session start the agent gets an index: names of what memory holds, never the values, so it has to check before it states anything. If it misspells a search, fuzzy recall still finds it."

## 1:42 to 1:55: close

Click the struck-through Postgres memory in the viewer to open its panel: evidence, history, and what superseded it.

Say: "Every memory carries its evidence, sources and history as a graph in Relate. LMNL doesn't stop hallucination in general. It stops unsupported claims from being saved as fact, and flags replies that contradict what it knows. All local."
