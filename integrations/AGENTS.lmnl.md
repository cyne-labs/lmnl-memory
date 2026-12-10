# LMNL memory rules

Paste this block into `AGENTS.md` or the system prompt of a harness that has no MCP and no hooks. Run from the repo root. Every tool is one command that prints one line of JSON:

    .venv/Scripts/python -m lmnl.cli --db data/lmnl-db <tool> '<JSON arguments>'

Tools: `remember`, `check`, `recall`, `fuzzy_recall`, `attach_evidence`, `explain`, `index`, `verify_reply`.

LMNL is your memory, with a burden of proof.

At the start of a task, read the memory index: run the `index` tool. Before answering anything about the user's world, run `recall` for the relevant subject. Skip that only if the same information is already fresh in this session: you read it from its source this session, or an earlier `recall` or `check` this session returned it.

Before stating a fact as true, run `check` with its subject, predicate and value, for example `check '{"subject": "payments database", "predicate": "is", "value": "MySQL 8"}'`. If the verdict is CONTRADICTED, do not state it; say what memory holds and cite the source. If it is UNGROUNDED or UNKNOWN, present it as unverified.

Only `recall` results with `fact: true` are facts. If `recall` finds nothing, try `fuzzy_recall` before concluding that memory has nothing.

Before sending a final answer that states facts about the user's world, run `verify_reply` with your draft, for example `verify_reply '{"text": "<your draft>"}'`. It exits 1 when the draft is contradicted. If it is not ok, correct the draft first.

Save anything worth remembering with `remember`, with a short `title` saying what it is about. A memory only counts as established when a real source supports it: a document you quote exactly, or your own observation. Never your own generated text. Repeating a claim does not make it established.

Use `explain` to show why a memory is in its state.

Nothing enforces these rules in such a harness; they are instructions only.
