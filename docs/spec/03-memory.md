# Phase 3 spec: `lmnl/store.py` and `lmnl/memory.py` (the Relate graph layer)

LMNL is a general memory system for agents with a verification layer on top. Agents store and recall any memory. The verification layer (the pure functions in `lmnl/rules.py`, already built and tested; read it, do not change it) decides each memory's state and answers checks. This phase stores everything in a Relate graph.

Python 3.12. Dependencies already installed in `.venv`: `relate-db` 1.6.0 (import `relate`), `pytest`. Do not install anything.

## Relate facts (verified on this machine by `spike/probe.py`; follow them, do not guess other APIs)

```python
import relate
conn = relate.connect(path)                    # path: a directory (created if missing) or ":memory:"
ro = relate.connect(path, read_only=True)      # read-only, allowed beside a writer on a directory store
cur = conn.execute(cypher, {"name": value})    # named parameters, $name in Cypher
cur.fetchall()                                 # list of Record; record["col"]; dict(record) for a plain dict
cur.single()                                   # one Record
conn.autocommit = False; ...; conn.commit() / conn.rollback(); conn.autocommit = True   # explicit transaction
conn.close()
```

- `CREATE CONSTRAINT memory_id IF NOT EXISTS FOR (m:Memory) REQUIRE m.id IS UNIQUE` works; a duplicate raises `relate.IntegrityError` (check the exact exception class in the package; `IntegrityError` was observed).
- Full-text: `CREATE FULLTEXT INDEX memory_text IF NOT EXISTS FOR (m:Memory) ON EACH [m.text]`, queried with `MATCH (m:Memory) SEARCH m IN (FULLTEXT INDEX memory_text FOR $q LIMIT $k) SCORE AS score RETURN ...`. If `LIMIT $k` as a parameter is refused, use an integer literal built from a validated `int`.
- Lists of strings are fine as properties. Nested lists are refused. Store maps as separate nodes, not properties.
- `datetime()` returns a `Temporal` object, so store all timestamps as ISO-8601 strings made in Python.
- Connections are thread-bound: a connection used from another thread raises `ProgrammingError` (WrongThread). `Memory` must document that it is used only from the thread that created it.
- One writer per directory store: a second writer raises `OperationalError: storage locked`.

## Graph schema

```
(:Memory {id, text, norm, state, seen, subject, predicate, value, key,
          superseded, created_at, updated_at})
    id: "m-1", "m-2", ... (sequential)
    state: one of rules.STATES
    subject/predicate/value/key: null unless the memory is keyed; key = normalize(subject) + " | " + normalize(predicate)
    superseded: boolean, default false
(:Evidence {id, kind, ref, excerpt, added_at})        id: "e-1", "e-2", ...
(:Memory)-[:SUPPORTED_BY]->(:Evidence)                 supports == True
(:Memory)-[:REFUTED_BY]->(:Evidence)                   supports == False
(:Memory)-[:DERIVED_FROM]->(:Memory)
(:Memory)-[:SUPERSEDES {reason, at}]->(:Memory)        new -> old
(:Transition {seq, from_state, to_state, reason, at})-[:OF]->(:Memory)
    from_state is "none" for the creation entry; seq increases per memory from 1
(:Check {id, subject, predicate, value, verdict, reason, at})-[:CITES]->(:Memory)   id: "c-1", ...
```

Constraints: unique `id` on `Memory`, `Evidence`, `Check`. Full-text index on `Memory.text`. Schema creation is idempotent (run on every open).

Sequential ids: keep a single `(:Counter {name, n})` node per prefix and increment it inside the same transaction as the write.

## `lmnl/store.py`

A thin wrapper. `Store(path)` opens the connection and creates the schema. Methods: `rows(cypher, params=None) -> list[dict]`, `one(cypher, params=None) -> dict | None`, `run(cypher, params=None) -> None`, a context manager `transaction()` that sets `autocommit = False`, commits on success, rolls back on any exception and re-raises, and always restores `autocommit = True`. Nested `transaction()` calls join the outer one (no savepoints exist). `next_id(prefix) -> str`. `close()`.

## `lmnl/memory.py`

`class Memory` with `__init__(self, path: str, clock=None)`. `clock` is a zero-argument callable returning an ISO-8601 string; default UTC now. Tests pass a fake clock.

All methods return plain JSON-serializable dicts or lists (str, int, bool, None, list, dict only). Rule violations raise `rules.RuleError`, with nothing written: every multi-statement write runs inside one `transaction()`. Unknown ids raise `RuleError("unknown memory: m-9")`.

### Grounding in the store
`_grounded() -> dict[id, bool]`: load every Memory's `(state, derived_from ids, superseded)` and call `rules.grounded_map`, passing the state `"superseded"` for superseded memories. A superseded memory is therefore never grounded, and anything derived from it stops being grounded. Every returned memory dict includes `grounded`.

A memory dict (used everywhere below) has: `id, text, state, grounded, superseded, seen, subject, predicate, value, created_at`.

### `remember(text, state="assumption", evidence=None, subject=None, predicate=None, value=None, derived_from=None, supersedes=None, reason=None) -> dict`

`evidence` is a list of dicts accepted by `rules.Evidence.from_dict`. Returns `{"memory": <memory dict>, "created": bool, "note": str}`. `note` is the reason from the rules (what the agent is told).

1. `text` must be non-empty after strip. `subject`, `predicate`, `value` must be all given or all absent, else `RuleError`.
2. Repetition: if a live (not superseded) memory has the same `norm`, call `rules.check_repeat(existing.state, state)`, increase its `seen` by 1, then attach each given evidence item exactly as `attach_evidence` does. Return `created: False`. The note says it was seen N times and its state (repetition never promotes it).
3. `derived_from` ids must all exist and be live; `rules.would_cycle` must be False (build `sources_of` from the graph).
4. `(state, note) = rules.initial_state(state, evidence_objs, derived_from or [])`.
5. Keyed conflict: if the memory is keyed, the computed state is `established`, `supersedes` is not given, and a live grounded memory with the same key has a different normalized value, then store it as `verifiable` with note `conflicts with established m-X ("<value>"); pass supersedes="m-X" with a reason to replace it`.
6. `supersedes`: the target must exist and be live. The new memory's computed state must be `established`, else `RuleError("only an established memory can supersede another")` and nothing is stored. `reason` is required. Mark the old one `superseded = true`, create `SUPERSEDES {reason, at}`, and add a Transition on the old memory (`to_state` unchanged, reason `superseded by m-Y: <reason>`).
7. Create the Memory node, its evidence nodes and relationships, `DERIVED_FROM` edges, and the creation Transition (`from_state: "none"`).

### `attach_evidence(memory_id, evidence: dict) -> dict`
Adds one evidence item, recomputes with `rules.next_state(current, all_evidence)`. Applies the same keyed-conflict rule (step 5) if the result would be `established`. Records a Transition only if the state changed. Returns `{"memory": <memory dict>, "old_state": str, "note": str}`. A superseded memory raises `RuleError`.

### `check(subject, predicate, value) -> dict`
Loads every memory with that key (including superseded ones; `rules.verdict` ignores them), builds `rules.KeyedClaim` items with grounding from `_grounded()`, calls `rules.verdict`. Writes a `Check` node with `CITES` to each cited memory. Returns:
```
{"check_id", "verdict", "reason",
 "cited": [<memory dict> + "evidence": [{"kind","ref","excerpt","supports"}]]}
```

### `recall(query, limit=10, include_superseded=False) -> list[dict]`
Full-text search over memory text. Clean the query first: keep letters, digits and spaces only, collapse spaces; if nothing is left, return `[]`. `limit` is an int from 1 to 50, else `RuleError`. Each result is a memory dict plus `score` and `fact` (`fact` = grounded and not superseded). Order by score descending, then id. Superseded memories are left out unless `include_superseded`.

### `explain(memory_id) -> dict`
```
{"memory": <memory dict>,
 "evidence": [{"id","kind","ref","excerpt","supports","added_at"}],   by id order
 "history": [{"seq","from_state","to_state","reason","at"}],          by seq
 "sources": [<memory dict>],          DERIVED_FROM targets
 "dependents": [<memory dict>],       memories that derive from this one, directly
 "supersedes": <memory dict or None>, "superseded_by": <memory dict or None>,
 "checks": [{"check_id","verdict","value","at"}]}                      checks that cited it
```

### `facts() -> list[dict]`
Every grounded, live memory, by id order (sort `m-2` before `m-10`: sort on the integer).

### `close()`

## Tests: `tests/test_store.py` and `tests/test_memory.py`

Use `tmp_path` for directory stores and a fake clock. At least:

- store: schema creation twice is harmless; duplicate Memory id raises; transaction rolls back on exception (no node left) and restores autocommit; next_id is sequential and survives reopen.
- persistence: write memories, close, reopen the directory, everything (states, seen, evidence, history) is the same.
- second writer on the same directory raises `OperationalError`; a `read_only=True` connection beside the writer can count memories.
- remember: established with a document is established; established with only generated evidence is stored as assumption and the note mentions generated evidence; created with a document raises and stores nothing; partial subject/predicate/value raises.
- repetition: the same text 5 times as established with generated evidence stays assumption with seen 5; created over assumption raises; repeat with a real document attached promotes it to established through evidence.
- derived: unknown source raises; a derived memory over an established one is grounded; over an assumption is not.
- cascade: established A, derived B from A, derived C from B: all grounded. Attach a refuting document to A: A verifiable, B and C not grounded. Attach another supporting document: A still verifiable (conflict). 
- supersede: A ("payments database", "is", "Postgres 16", established by `docs/adr-007.md`), B derived from A. remember the value "MySQL 8" established by `docs/migration-2026-12.md` with `supersedes=A` and a reason: A superseded, B not grounded, a check for "Postgres 16" is CONTRADICTED citing the new memory, a check for "MySQL 8" is SUPPORTED. Superseding with only generated evidence raises and changes nothing. Superseding without a reason raises.
- keyed conflict: an established "MySQL 8" without `supersedes` while "Postgres 16" is established is stored as verifiable and the note names the conflicting id.
- check: all four verdicts end to end; a Check node is written and appears in `explain(...)["checks"]` of the cited memory; cited entries include evidence refs.
- recall: finds by a word in the text; `fact` is false for assumptions; superseded excluded by default and included on request; a query of only punctuation returns `[]`; limit 0 raises.
- explain: history lists the creation then each change in order; dependents and sources are correct.
- facts: only grounded live memories, ids in numeric order (`m-2` before `m-10`).
- thread: calling a method from another thread raises (document the thread rule; this test just asserts it raises).
- every returned value survives `json.dumps`.

## Done means

`.venv/Scripts/python -m pytest -q` passes in the repo root with no skips, including the existing 52 rules tests, which must not be edited. Do not modify `lmnl/rules.py` or `tests/test_rules.py`; if you think one is wrong, say so in your final answer instead.
