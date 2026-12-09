# Phase 2 spec: `lmnl/rules.py` (pure rules, no database)

LMNL is a general memory system for agents with a verification layer on top. This module is the verification layer's core: pure functions that decide what state a memory is in and what a check returns. It has no I/O and no database. The Relate-backed store (phase 3) calls these functions; nothing here imports Relate.

Python 3.12, standard library only. Tests use pytest.

## Files to create

- `pyproject.toml`: project name `lmnl-memory`, version `0.1.0`, `requires-python = ">=3.12"`, dependencies `relate-db>=1.6,<2` and `mcp>=2.3`, optional-dependency group `dev = ["pytest"]`, package `lmnl`. Pytest config: `testpaths = ["tests"]`.
- `lmnl/__init__.py`: re-export the public names below.
- `lmnl/rules.py`
- `tests/test_rules.py`

## Vocabulary

```python
STATES = ("established", "assumption", "verifiable", "created", "derived")
EVIDENCE_KINDS = ("document", "observation", "generated")
VERDICTS = ("SUPPORTED", "CONTRADICTED", "UNGROUNDED", "UNKNOWN")

class RuleError(ValueError): ...
```

| State | Meaning |
|---|---|
| `established` | The record supports it: at least one supporting non-generated evidence and no refuting non-generated evidence. |
| `assumption` | A possibility, not a fact. |
| `verifiable` | Needs evidence, or its evidence conflicts or refutes it. |
| `created` | Generated here by a model, not found anywhere. |
| `derived` | A conclusion drawn from other memories. Its standing comes from its sources. |

## Data

```python
@dataclass(frozen=True)
class Evidence:
    kind: str          # one of EVIDENCE_KINDS
    ref: str           # non-empty, e.g. "docs/adr-007.md" or "chat:turn-12"
    supports: bool     # True supports the memory, False refutes it
    excerpt: str = ""
```

`Evidence.validate()` raises `RuleError` if `kind` is not in `EVIDENCE_KINDS` or `ref` is empty or only whitespace. Also provide `Evidence.from_dict(d)` that builds and validates from a dict with keys `kind`, `ref`, `supports`, optional `excerpt`; a missing key raises `RuleError`.

## Functions

### `normalize(text: str) -> str`
Lowercase, collapse every run of whitespace to one space, strip, drop one trailing full stop. Used for both memory text and values. `normalize("  Postgres   16. ")  == "postgres 16"`.

### `tally(evidence: list[Evidence]) -> tuple[int, int]`
Returns `(supporting, refuting)` counting ONLY evidence whose kind is not `"generated"`. Generated evidence never counts, either way.

### `initial_state(requested: str, evidence: list[Evidence], derived_from: list[str]) -> tuple[str, str]`
Decides the state a new memory is stored in. Returns `(state, reason)`; `reason` is a short human-readable sentence the agent will see. Validates every evidence item first.

Rules, in this order:
1. `requested` not in `STATES`: raise `RuleError`.
2. `derived`: `derived_from` must be non-empty, else `RuleError`. Evidence is ignored for state. Returns `("derived", ...)`.
3. `derived_from` non-empty with any other requested state: raise `RuleError` ("only derived memories have sources").
4. `created`: if any evidence is not `generated`, raise `RuleError`. Returns `("created", ...)`.
5. Otherwise compute `(s, r) = tally(evidence)`:
   - `s >= 1 and r >= 1`: `("verifiable", reason mentions conflicting evidence)`.
   - `s >= 1 and r == 0`: `("established", ...)`. This applies even if the caller asked for `assumption` or `verifiable`: evidence decides, not the caller.
   - `s == 0 and r >= 1`: `("verifiable", reason mentions refuting evidence)`.
   - `s == 0 and r == 0`: if `requested == "established"`, DOWNGRADE to `("assumption", reason)`, where reason says it was stored as an assumption because there is no supporting non-generated evidence (mention that generated evidence does not count if any was given). Otherwise return `(requested, ...)`.

The downgrade is the core guardrail: a model cannot store its own output, or anything without a real source, as established.

### `next_state(current: str, evidence: list[Evidence]) -> tuple[str, str]`
Recomputes state after evidence is attached. `evidence` is the memory's full evidence list including the new item.
- `current == "derived"`: always returns `("derived", "derived memories take their standing from their sources")`.
- Else, with `(s, r) = tally(evidence)`:
  - `s >= 1 and r >= 1`: `"verifiable"` (conflict).
  - `s >= 1 and r == 0`: `"established"`.
  - `s == 0 and r >= 1`: `"verifiable"` (refuted).
  - `s == 0 and r == 0`: `current` unchanged (generated evidence changes nothing).
- `reason` names what decided it. If the state is unchanged, the reason says so.

### `check_repeat(existing_state: str, requested: str) -> None`
Called when a memory with the same normalized text already exists. Repetition never changes state. Raises `RuleError` if `requested` differs from `existing_state`, EXCEPT that requesting `established` for an existing `assumption` is not an error: it returns normally and the state stays `assumption` (the store will increase the `seen` count only). Any other mismatch raises, with a message saying state changes happen only through evidence.

### `would_cycle(sources_of: dict[str, list[str]], new_id: str, sources: list[str]) -> bool`
`sources_of` maps each existing derived memory id to its source ids. True if adding `new_id` with `sources` would make `new_id` reachable from itself (including `new_id in sources`). Iterative DFS, no recursion limit issues.

### `grounded_map(memories: dict[str, tuple[str, list[str]]]) -> dict[str, bool]`
`memories` maps id to `(state, derived_from)`. Returns whether each memory is grounded:
- `established`: True.
- `derived`: True only if `derived_from` is non-empty and every source exists in `memories` and is grounded (recursively).
- every other state: False.
- A cycle (should not exist, but must not hang or crash) makes every memory on it False.
Must handle 10,000 memories in a chain without `RecursionError`.

### `verdict(value: str, claims: list[KeyedClaim]) -> tuple[str, list[str], str]`

```python
@dataclass(frozen=True)
class KeyedClaim:
    id: str
    value: str
    state: str
    grounded: bool
    superseded: bool
```

`claims` are the stored memories with the same `(subject, predicate)` key. Returns `(verdict, cited_ids, reason)`. Superseded claims are ignored completely. Values compare by `normalize`.
1. Any grounded claim with the same value: `SUPPORTED`, cite those ids.
2. Else any grounded claim with a different value: `CONTRADICTED`, cite those ids; reason quotes the established value, e.g. `memory says "postgres 16"`.
3. Else any ungrounded claim with the same value: `UNGROUNDED`, cite those ids; reason names their states.
4. Else: `UNKNOWN`, cite nothing.

## Tests (`tests/test_rules.py`), at least one per bullet

- normalize: case, whitespace, single trailing full stop only (`"a.."` becomes `"a."`).
- Evidence: bad kind, empty ref, whitespace ref, missing dict key all raise `RuleError`.
- tally ignores generated evidence both ways.
- initial_state: unknown state raises; derived without sources raises; sources with non-derived raises; created with document evidence raises; created with generated evidence ok.
- initial_state: established with a supporting document is established; established with only generated evidence is downgraded to assumption and the reason mentions generated evidence; established with nothing is assumption; assumption with a supporting document becomes established; supporting and refuting gives verifiable; refuting only gives verifiable.
- next_state: assumption plus supporting document becomes established; established plus refuting document becomes verifiable; generated evidence leaves state unchanged; derived never changes.
- check_repeat: same state passes; established over assumption passes; created over assumption raises; established over verifiable raises.
- would_cycle: self-source, two-step cycle, no cycle.
- grounded_map: established true; assumption false; derived over established true; derived over assumption false; derived over derived over established true; source missing false; cycle false without hanging; 10,000-long chain works.
- grounded cascade: flip the root of a 3-deep derived chain from established to verifiable and every dependent becomes false; flip back and they are true again.
- verdict: each of the four verdicts; superseded claims ignored (a superseded grounded "mysql" plus a grounded "postgres 16" checked against "mysql" is CONTRADICTED); normalization ("Postgres 16." vs "postgres 16") is SUPPORTED; cited ids are correct.

## Done means

`.venv/Scripts/python -m pytest -q` passes in the repo root, and no test is skipped.
