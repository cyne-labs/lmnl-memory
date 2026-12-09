# Phase 7 spec: verified document citations

## Problem

Today an agent can call `remember(..., evidence=[{"kind": "document", "ref": "demo/docs/migration-2026-12.md", "excerpt": "<anything>"}])` with a made-up excerpt, or cite a file that does not exist, and the memory becomes `established`. That launders a hallucination into a fact, which is exactly what LMNL exists to stop.

## Rule

When a Memory is opened with a `docs_root`, every `document` evidence item is verified before anything is written, in both `remember` and `attach_evidence`:

1. `ref` must be a relative path without a NUL character and without `:`. Resolve it against `docs_root` and require the resolved path to be inside `docs_root` (use `Path.resolve()` and `is_relative_to`). Any absolute path, traversal or resolution error becomes `RuleError("document evidence must be a file inside the docs root: <ref>")`.
2. The file must exist and be a regular file, otherwise `RuleError("cited document not found: <ref>")`.
3. The file must not be larger than 5,000,000 bytes, otherwise `RuleError("cited document too large: <ref>")` (checked before reading).
4. The file must be text (it may not contain a NUL byte), otherwise `RuleError("cited document is not text: <ref>")`. It is read as UTF-8 with `errors="replace"` and hashed with `sha256:` + hexdigest of the bytes.
5. `excerpt` must be at least 12 characters long after normalization (casefold, collapse whitespace runs, strip, drop `*`, `_` and `` ` ``) and carry at least 2 alphanumeric characters; otherwise `RuleError("document evidence needs an excerpt quoted from <ref>")`.
6. The normalized excerpt must be a substring of the normalized file text, otherwise `RuleError('excerpt not found in <ref>: "<first 80 chars of excerpt>"')`.
7. For a keyed memory (a `value` was given) whose supporting document evidence is checked, at least one supporting excerpt must mention the value; otherwise `RuleError('no cited excerpt mentions the value "<value>"')`. The rule for "mentions": tokenize the excerpt and the value with lowercase alphanumeric runs; the value's first token must match some excerpt token (equal, plural in either direction, or a prefix of four or more characters), and every digit run in the the value must also appear as a digit run in the excerpt.

On success, store two extra properties on the Evidence node: `verified_at` (ISO timestamp from the Memory clock) and `digest` (`"sha256:" + hexdigest` of the file bytes), and store the ref canonically as `path.relative_to(root).as_posix()` of the resolved path.

Nothing is written if any evidence item fails: the whole `remember` or `attach_evidence` call raises before any write.

Only `document` evidence is verified. `observation` and `generated` evidence are unchanged. When `docs_root` is None (the default for `Memory(path)`), there is no verification, so existing library use and existing tests keep working.

Two checks are documented limits rather than rules yet: unkeyed memories (no `value` given) are not checked against their excerpts, and refuting evidence is not checked against the value.

## Changes

- `lmnl/memory.py`: `Memory(path, clock=None, docs_root=None)`. Add a private `_verify_documents(evidence, now, value=None) -> list[tuple[Evidence, dict]]` that returns, per evidence item, the extra properties to store (empty for non-document items; document items carry the canonical `ref`, `verified_at` and `digest`). Call it at the start of `remember` and `attach_evidence`, after evidence is parsed and before any write, with one clock timestamp per call. `explain` includes `verified_at` and `digest` on evidence when present.
- `lmnl/mcp_server.py`: `create_server(db_path, docs_root=None)`, passed through to `Memory`. CLI flags `--docs-root PATH` (default the current working directory) and `--no-verify-documents` (turn verification off). Update the `remember` and `attach_evidence` tool descriptions: document evidence must cite a file path relative to the project and quote an exact excerpt from it, which the server checks; a keyed claim must be mentioned by a supporting excerpt.
- `.mcp.json`: add `"--docs-root", "."` to the args.
- `demo/run_demo.py`: start the server with `--docs-root` set to the repository root (the parent of the `demo` folder). Extend step 4: after the generated-evidence attempt, the agent tries `remember("The payments service database is MySQL 8", state="established", keyed MySQL 8, evidence document demo/docs/migration-2026-12.md with excerpt "Payments moved to MySQL in 2025")`. Expect an error whose message contains `excerpt not found`. Print it in the existing style. The step 4 summary line becomes `4. generated evidence stays an assumption, fabricated citation refused`. Step 5's real excerpt must be an exact quote from the migration document (check the file; adjust the excerpt in run_demo, not the document).
- `demo/seed.py`: if it uses document evidence, open Memory with `docs_root` set to the repository root, and make sure every excerpt it uses is an exact quote from its document (adjust the excerpts, not the documents).
- `lmnl/viewer_page.html`: in the evidence detail panel, if `verified_at` is present show "Quote checked against the file <relative time>" and the digest's first 12 hex characters. `lmnl/viewer.py` must include `verified_at` and `digest` in the evidence JSON.

Do not change `lmnl/rules.py`, `lmnl/gate.py`, `lmnl/hook_stop.py` or `lmnl/store.py`.

## Tests

`tests/test_citations.py`, using a `tmp_path` docs root with a file `docs/adr.md` containing "The payments service uses **PostgreSQL 16**, managed.":
- an exact excerpt is accepted, the memory is established, and `explain` shows `verified_at` and a `digest` starting `sha256:`;
- whitespace, case and Markdown emphasis differences are accepted ("the payments service uses postgresql 16");
- a fabricated excerpt raises `RuleError` containing `excerpt not found`, and nothing is written (`facts()` and node counts unchanged);
- a missing file raises `cited document not found`;
- `../outside.md` and an absolute path raise `inside the docs root`;
- an empty or too-short excerpt raises `needs an excerpt` (normalized excerpt must be at least 12 characters with at least 2 alphanumeric characters);
- `attach_evidence` applies the same checks;
- with `docs_root=None`, a made-up document is accepted (back-compat);
- over MCP (`create_server(db, docs_root=...)` with the in-process client), a fabricated excerpt returns `is_error=True` with the message;
- a keyed claim whose supporting excerpt does not mention the value raises `no cited excerpt mentions the value "<value>"`; plurals and prefixes ("postgres" ~ "postgresql") and digit runs are honoured.

Update `tests/test_demo.py` for the new step 4 line. All existing tests must still pass: `.venv/Scripts/python -m pytest -q`. Then run `.venv/Scripts/python -m demo.seed --db data/demo-db --reset` and `.venv/Scripts/python -m demo.run_demo --db data/demo-db --no-color`; all steps must PASS.

Do not commit. End with a short change list and deviations.
