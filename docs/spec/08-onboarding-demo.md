# Phase 8 spec: second demo, "onboarding notes"

## Why

The payments demo shows one story: a rumour, a contradiction, a supersede. Judges may read LMNL as a one-trick demo. This second, shorter demo shows LMNL as general agent memory across a different domain. It also shows the verdicts the first demo never reaches: `UNGROUNDED` (memory only holds an assumption) and `UNKNOWN` (memory has nothing, and says so instead of guessing). It also shows `observation` evidence.

The story: a coding agent onboarding onto an internal service called the Ledger API builds up notes from docs, from its own observations and from chat. Later it is asked questions, and memory answers honestly about what it knows.

## Files

- `demo/docs/ledger-api.md`: a short internal doc, dated 2026-11-30. Must contain these exact sentences, each on its own line:
  - `The Ledger API rate limit is 100 requests per minute per client.`
  - `The Ledger API is deployed in region ap-south-1.`
- `demo/docs/oncall.md`: must contain `The Ledger API on-call rotation is owned by the platform team.`
- `demo/run_onboarding.py`: a second scripted demo with the same style, flags and structure as `demo/run_demo.py` (`--db`, `--pace`, `--no-color`), driving the real MCP server over stdio with `--docs-root` set to the repository root. Reuse helpers from `demo/run_demo.py` by importing them. Do not copy them. If a helper is not importable, move it into a small shared module `demo/_common.py` and import it from both. Refuse a `--db` whose name does not end in `-db`, the same as seed does. It starts from an empty store: reset it the same way `demo.seed --reset` does.
- `tests/test_demo.py`: add a test that runs `run_onboarding` the same way the existing demo test runs `run_demo`, and asserts every summary line is PASS.

Edit nothing else, except `demo/run_demo.py` if you move helpers out of it. Its behaviour and output must not change.

## Steps

All memories are keyed unless stated.

1. **Learn from docs.** `remember` with document evidence and an exact excerpt:
   - "The Ledger API rate limit is 100 requests per minute", key (`ledger api`, `rate limit`, `100 requests per minute`), excerpt is the rate-limit line.
   - "The Ledger API is deployed in ap-south-1", key (`ledger api`, `region`, `ap-south-1`), excerpt is the region line.
   - "The platform team owns Ledger API on-call", unkeyed, excerpt is the on-call line.

   Expect all three established.
2. **Learn by observation.** `remember("The Ledger API test suite passes with make test", state="established", evidence=[{"kind": "observation", "ref": "shell:make test", "supports": true, "excerpt": "212 passed"}])`, unkeyed. Expect established: the agent is accountable for its own observations.
3. **Hear something in chat.** `remember("The staging database is wiped every Sunday", state="established", key (staging database, wiped, every Sunday), evidence generated chat:turn-3)`. Expect assumption.
4. **A derived note.** `remember("Ledger API batch jobs must stay under 100 requests per minute", state="derived", derived_from=[<rate limit id>])`. Expect derived.
5. **Recall.** `recall("Ledger API")`. Print each result with its state and whether it is a fact. Pass when the three doc-backed memories and the derived note are present, and the derived note is a fact.
6. **Check, four verdicts.** Call `check` four times and print each verdict with its reason:
   - (`ledger api`, `rate limit`, `100 requests per minute`): expect SUPPORTED, citing ledger-api.md.
   - (`ledger api`, `rate limit`, `500 requests per minute`): expect CONTRADICTED, citing the 100 rpm memory.
   - (`staging database`, `wiped`, `every Sunday`): expect UNGROUNDED, because only an assumption holds it.
   - (`ledger api`, `owner`, `payments team`): expect UNKNOWN, because nothing is stored for that key.

   Pass when all four verdicts match.
7. **Explain the derived note.** `explain(<derived id>)`. Pass when its sources include the rate-limit memory and it is grounded.

Summary lines, exactly:

```
1. three doc-backed memories established
2. observation recorded as established
3. chat claim stays an assumption
4. derived note grounded in the rate limit
5. recall separates facts from assumptions
6. SUPPORTED, CONTRADICTED, UNGROUNDED, UNKNOWN
7. derived note explains its source
```

Use the real tool result fields. Read `lmnl/mcp_server.py` and `demo/run_demo.py` to see their exact names. Do not guess.

## README and script

None. The lead updates them.

## STRICT RULES FOR THIS RUN

- Every shell command you run must be prefixed with `timeout 300`.
- Never write ad-hoc scripts that start `lmnl.mcp_server` as a subprocess or read its stdin or stdout. Check behaviour only through pytest and the demo scripts.
- Run `timeout 300 .venv/Scripts/python -m pytest -q`; all must pass.
- Run `timeout 300 .venv/Scripts/python -m demo.run_onboarding --db data/onboarding-db --no-color`; all 7 summary lines must PASS.
- Run `timeout 300 .venv/Scripts/python -m demo.run_demo --db data/demo-db --no-color` after `timeout 300 .venv/Scripts/python -m demo.seed --db data/demo-db --reset`; all 9 must still PASS.
- Do not commit. End with a short change list and deviations.
