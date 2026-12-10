# LMNL for pi

pi has no MCP support, so this is an extension that calls `python -m lmnl.cli`.

Install (from the repo root, with `.venv` set up):
- Try it: `pi -e integrations/pi/lmnl.ts`
- Keep it: copy `lmnl.ts` to `.pi/extensions/lmnl.ts`

Settings (env vars): `LMNL_PYTHON` (default `.venv/Scripts/python`, or `.venv/bin/python` if that exists), `LMNL_DB` (default `data/lmnl-db`), `LMNL_DOCS_ROOT` (default cwd).

What it does:
- Registers `lmnl_remember`, `lmnl_check`, `lmnl_recall`, `lmnl_fuzzy_recall`, `lmnl_attach_evidence`, `lmnl_explain`, `lmnl_index`, `lmnl_verify_reply`.
- `before_agent_start`: appends the LMNL rules (`lmnl.cli instructions`) and the memory index to the system prompt.
- `agent_end`: runs `verify_reply` on the last assistant text. If CONTRADICTED, sends a follow-up "LMNL gate: ..." message asking for a correction. Each reply is gated once; the correction is not gated again.

Verify:
- Run `pi -p -e integrations/pi/lmnl.ts "What database do payments run on?"` against a store from `demo.run_demo`; expect a MySQL 8 answer with a citation, or a blocked Postgres answer that is corrected.
- Not type-checked or run here (no tsc, and pi sessions were not started). The API use follows pi's `docs/extensions.md`.
- `pi.exec` takes no stdin, so tool arguments are passed as the JSON argument.
- Store lock: write tools (and `check`) need the writer; they fail with exit 3 while an MCP server holds the store.
