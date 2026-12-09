# Demo video script (2 minutes maximum)

The contest limits demo videos to 2 minutes. Timings below add up to 1:55.

## Setup before recording

```
.venv\Scripts\python -m demo.seed --db data/demo-db --reset
.venv\Scripts\python -m lmnl.viewer --db data/demo-db
```

- Open `http://127.0.0.1:8765/` in a browser on the right half of the screen. Put a terminal with a large font on the left half.
- The viewer updates live while the demo writes to the store.

## 0:00 to 0:15 — the problem

Say: "Agents with memory have a quiet failure mode. Something said in chat gets saved, repeated, and comes back later as a fact. LMNL is agent memory on Relate where evidence decides what's a fact, not the agent."

## 0:15 to 1:15 — the scripted demo, watched live in the graph

Run:

```
.venv\Scripts\python -m demo.run_demo --db data/demo-db --pace 2
```

Narrate briefly while the graph changes:

- "ADR-007 says Postgres 16. That's an established fact, with the document as evidence."
- "A chat rumour says MySQL. The agent saves it five times. It stays a pencil-dashed assumption, with five tally marks."
- "Check says contradicted, citing ADR-007."
- "The real migration document arrives. Watch the old fact get struck through, and the backup procedure derived from it fades to pencil. It's no longer grounded."
- "Now Postgres is the contradicted value and MySQL is supported, citing the migration document."
- "And the gate catches a draft reply that still says Postgres."

## 1:15 to 1:40 — live in Claude Code

Pre-record this part in a Claude Code session opened in the repo, against `data/lmnl-db` with the migration applied (`demo.run_demo --db data/lmnl-db`). Show:

- the agent calling `check`;
- the `Stop` hook block ("LMNL gate: ...");
- the corrected reply, citing the migration document.

## 1:40 to 1:55 — close

Click the struck-through Postgres memory in the viewer to open its panel: evidence, history, and what superseded it.

Say: "Every memory carries its evidence, sources and history as a graph in Relate. LMNL doesn't stop hallucination in general. It stops unsupported claims from being saved as fact, and flags replies that contradict what it knows. All local, no model in the loop."
