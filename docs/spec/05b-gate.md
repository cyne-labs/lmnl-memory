# Phase 5b spec: the say-time gate (`lmnl/gate.py`) and a Claude Code Stop hook

LMNL already enforces the write side: an unsupported claim cannot be saved as established. But `check` is voluntary: an agent that never calls it can still state something false in its reply. The gate closes that gap for the cases LMNL can judge without a model. It reads the agent's finished reply, and if a sentence names a remembered subject together with a value that memory does not hold, it flags it. A Claude Code `Stop` hook runs the gate on every reply and makes the agent correct itself.

No model is involved anywhere in the gate. It is deterministic word matching against the graph. Its limits are part of the design and must be documented in the module docstring: it only knows keyed memories (subject / predicate / value), it only catches a wrong value when that value is one memory already knows for the same key (an alternative or superseded value, or an assumption), and it does not understand paraphrase.

Python 3.12, standard library plus the installed `relate-db`. Install nothing.

## Coordination rule

Another agent is editing `lmnl/memory.py`, `lmnl/mcp_server.py` and `tests/test_mcp.py` at the same time. Do NOT open those files for writing. You may read `lmnl/memory.py`, `lmnl/rules.py` and `lmnl/store.py`. Your files: `lmnl/gate.py`, `lmnl/hook_stop.py`, `tests/test_gate.py`, `tests/test_hook_stop.py`, `.claude/settings.json`, and one additive change to `lmnl/store.py`.

## Change to `lmnl/store.py` (additive)

`Store(path, read_only=False)`. When `read_only=True`, open with `relate.connect(path, read_only=True)` and skip schema creation; any write method may simply fail as Relate decides. The default behaviour must not change. The gate always opens read-only, because the MCP server holds the writer lock on the same directory while the agent runs (a read-only connection beside a writer is allowed; verified in `spike/probe.py`).

## `lmnl/gate.py`

### Loading
`load_keys(store) -> list[Key]` reads every `Memory` that has a non-null `key` and groups them by key:

```python
@dataclass(frozen=True)
class KeyValue:
    memory_id: str
    value: str
    state: str
    grounded: bool
    superseded: bool
    refs: tuple[str, ...]      # evidence refs of SUPPORTED_BY evidence, sorted

@dataclass(frozen=True)
class Key:
    subject: str
    predicate: str
    values: tuple[KeyValue, ...]
```

Grounding must match `lmnl/memory.py` exactly: load every memory's `(state, derived_from ids, superseded)`, pass the state `"superseded"` for superseded ones, and call `rules.grounded_map`. The schema is in `docs/spec/03-memory.md`.

### Matching
- `tokens(s)`: `rules.normalize(s)`, then split on any non-alphanumeric character, keep tokens of length >= 2, drop this stopword set: `a an the is are was were be been of to in on for with and or at by from as it its this that these those our your their we you they`.
- A token from memory matches a text token if equal, or if the text token equals it plus `s` or `es`, or it equals the text token plus `s` or `es` (plain plural only).
- Split the reply into sentences on `.`, `!`, `?`, `;` and newlines. Ignore content inside fenced code blocks (lines between ``` markers).
- A sentence **mentions a subject** if every subject token matches some token in the sentence.
- A sentence **asserts a value** `v` if the first token of `tokens(v)` matches a sentence token and, when `v` has further tokens that are digits (a version such as `16`), those digits also appear in the sentence or no other number appears in the sentence. In plain words: `MySQL 8` is asserted by "runs on MySQL" and by "MySQL 8", not by "MySQL 5.7"; `Postgres 16` is asserted by "Postgres 16" and "Postgres", not by "Postgres 15".
- Digits for the version rule come from `re.findall(r"\d+", rules.normalize(s))` on both the value and the sentence, not from `tokens()`, so single-digit versions (`8`, `5.7`) count.
- Sentence split on `.` `!` `?` `;` happens only when followed by whitespace or end of text (so `5.7`, `payments.db`, `adr-007.md` stay whole). Newlines always split.
- Fences: lines starting with ``` or `~~~` open/close a fence; a line with an opening and closing fence on the same line does not toggle. An unclosed fence at the end of the reply is scanned as normal text.
- Abbreviations: before matching, text tokens are expanded with `ABBREV = {"db": "database", "dbs": "databases"}`.
- Negation: an asserted value is skipped if the sentence token immediately before its first token is one of `not no never isnt isn't nor`.

### `scan(text, keys) -> list[Finding]`

```python
@dataclass(frozen=True)
class Finding:
    verdict: str        # "CONTRADICTED" or "UNGROUNDED"
    sentence: str       # the original sentence, stripped
    subject: str
    asserted: str       # the value the sentence asserts
    holds: str | None   # the value memory holds as grounded and live, if any
    memory_id: str      # the memory behind `holds`, or the ungrounded memory for UNGROUNDED
    refs: tuple[str, ...]
    message: str        # one line, e.g. 'says "MySQL 8" for payments database, but memory holds "Postgres 16" (m-1, docs/adr-007.md)'
```

For each sentence and each key whose subject the sentence mentions:
- `live_grounded` = values that are grounded and not superseded (normally one).
- If the sentence asserts any `live_grounded` value: no finding for this key in this sentence.
- Else, for each other value of the key (superseded, or not grounded) that the sentence asserts:
  - if `live_grounded` is non-empty: `CONTRADICTED`, `holds` = the grounded value, `memory_id` and `refs` from it.
  - else: `UNGROUNDED`, `holds` = None, `memory_id` = the asserted value's memory, `refs` = ().
- A sentence that mentions a subject but asserts no known value gives no finding (the gate does not guess).
- Deduplicate identical findings. Order by position in the text.

### CLI
`python -m lmnl.gate --db PATH --text "..."` (or `--file PATH`) prints one line per finding and exits 0 if there are none, 1 if any finding is CONTRADICTED, 0 with printed warnings if only UNGROUNDED.

## `lmnl/hook_stop.py` (Claude Code Stop hook)

Run as `python -m lmnl.hook_stop --db PATH`. Claude Code sends a JSON object on stdin with at least `transcript_path` and `stop_hook_active`. The transcript is JSONL; assistant entries have `"type": "assistant"` and `message.content` as a list of blocks, text blocks are `{"type": "text", "text": ...}`. Parse defensively: skip lines that fail to parse or have another shape.

1. Collect the text of the final assistant turn: all assistant text blocks after the last entry with `"type": "user"` whose content is a real user message (a string, or a list containing a text block; tool results are not user messages).
2. If `stop_hook_active` is true, exit 0 with no output (never loop).
3. Open the store read-only, `load_keys`, `scan` the text.
4. If any finding is CONTRADICTED: print to stdout a JSON object `{"decision": "block", "reason": "<text>"}` and exit 0. The reason starts with `LMNL gate:` and lists each finding's message, then: `Correct your reply: state what memory holds and cite the source, or call check / remember with real evidence if memory is out of date.`
5. Otherwise exit 0 with no output. UNGROUNDED findings only go to stderr as a warning.
6. Any internal error (missing db, bad JSON, lock): write it to stderr and exit 0. The hook must never break the agent session.

## `.claude/settings.json`

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "cd \"$CLAUDE_PROJECT_DIR\" && \"$CLAUDE_PROJECT_DIR/.venv/Scripts/python\" -m lmnl.hook_stop --db data/lmnl-db"
          }
        ]
      }
    ]
  }
}
```

## Tests

Build the graph with `lmnl.memory.Memory` on a `tmp_path` directory store (writing with it is fine in tests), then close it or keep it open as the test needs.

`tests/test_gate.py`:
- the demo case: established `payments database / is / Postgres 16` (`docs/adr-007.md`) and an assumption `payments database / is / MySQL 8`. "The payments database runs on MySQL now." is CONTRADICTED, holds "Postgres 16", refs include `docs/adr-007.md`.
- "Payments database: Postgres 16." gives no finding. "The payments database is fast." gives no finding. A sentence that does not mention payments but says MySQL gives no finding.
- versions: with established "Postgres 16" and a superseded "Postgres 15", "payments database is on Postgres 15" is CONTRADICTED; "Postgres 16" is fine.
- after superseding Postgres 16 with MySQL 8 (real migration doc): "payments database is Postgres 16" is CONTRADICTED and holds "MySQL 8"; "payments database is MySQL 8" is fine.
- UNGROUNDED: a key with only an assumption value; asserting it gives UNGROUNDED, not CONTRADICTED.
- plural matching: subject "payment database" is mentioned by "payments databases".
- code fences are ignored.
- multiple sentences: findings come back in text order and are deduplicated.
- read-only: `load_keys` works while a writer `Memory` is open on the same directory.
- CLI exit codes: 1 for a contradiction, 0 for clean text.

`tests/test_hook_stop.py` (run the hook as a subprocess with `sys.executable -m lmnl.hook_stop`, feeding stdin JSON and a temporary transcript JSONL):
- contradicting final reply: stdout is JSON with `decision` `block` and a reason starting `LMNL gate:` that names the source ref.
- clean reply: no stdout, exit 0.
- `stop_hook_active: true`: no stdout even when the reply contradicts.
- only the final assistant turn counts: an earlier assistant turn that contradicted, followed by a user message and a clean reply, gives no block. Tool-result user entries do not end a turn.
- missing database path or garbage transcript: exit 0, no stdout, something on stderr.

## Done means

`.venv/Scripts/python -m pytest -q tests/test_gate.py tests/test_hook_stop.py tests/test_store.py tests/test_rules.py` passes with no skips. Do not run or edit the MCP tests; another agent owns them right now.
