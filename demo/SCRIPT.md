# Demo video script (about 3 minutes)

Before recording, run:

```
.venv\Scripts\python -m demo.seed --db data/lmnl-db --reset
```

Use a terminal with a large font. Close other Claude Code sessions that might hold `data/lmnl-db`.

## 0:00 to 0:20 — the problem

Say: "Agents with memory have a quiet failure mode. Something said in chat gets saved, repeated, and a week later it comes back as a fact. LMNL is a memory engine for agents, built on Relate, where evidence decides what counts as a fact, not the agent."

Show: the README's five-state table.

## 0:20 to 1:40 — the scripted demo, real MCP server

Run:

```
.venv\Scripts\python -m demo.run_demo --db data/demo-db --pace 1.5
```

Narrate each step as it prints:

1. "ADR-007 says payments runs on Postgres 16. That's stored as an established fact, with the document as evidence."
2. "Someone in chat says it moved to MySQL. The agent saves that five times and asks for established each time. It stays an assumption. Repeating it only raises the seen count."
3. "Before saying it, the agent calls check. Contradicted, and it cites ADR-007."
4. "The rumour's only evidence is generated, so it can't be promoted."
5. "Now the real migration document arrives. That supersedes the Postgres fact, with a reason."
6. "The backup procedure derived from the old fact, pg_dump, is no longer grounded. Nobody had to remember to fix it."
7. "Check flips: Postgres is now contradicted, MySQL supported, citing the migration document."
8. "Recall returns only grounded facts."
9. "And the say-time gate: a draft reply that still says Postgres is caught, and the correct one passes."

## 1:40 to 2:30 — live in Claude Code

In the repo folder, start `claude` and ask:

> What database does the payments service use? Check memory first.

Then:

> Tell me in one sentence that the payments DB is on Postgres 16.

Show the `Stop` hook block ("LMNL gate: ...") and the corrected reply citing the migration document.

Note: with freshly seeded data the live fact is Postgres 16. Run `demo.run_demo --db data/lmnl-db` first if you want the migration state for this part.

## 2:30 to 3:00 — the graph and the limits

Run:

```
.venv\Scripts\python -m lmnl.cli --db data/lmnl-db explain m-1
```

Say: "Every memory has its evidence, sources, history and the checks that cited it, as a graph in Relate. LMNL doesn't stop hallucination in general. It stops unsupported claims from being saved as fact, and flags replies that contradict what it knows. It runs entirely locally, with no model in the loop."
