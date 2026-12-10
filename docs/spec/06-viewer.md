# Phase 6 spec: live graph viewer

A local web page that draws the real LMNL graph from a Relate store and updates while the MCP server writes to it. It is used in the demo video, on screen next to the terminal. Read-only: it never writes to the store.

Read first: `lmnl/store.py` (Store, read_only), `lmnl/memory.py` (schema, how grounding is computed), `lmnl/gate.py` (how it reads read-only beside the writer), `lmnl/cli.py`.

## Files

- `lmnl/viewer.py`: server. Standard library only (`http.server`, `json`), plus `lmnl`.
- `lmnl/viewer_page.html`: the page. One file, inline CSS and JS, no build step, no JS libraries, no CDN scripts. Loaded with `importlib.resources` or a path relative to `viewer.py`.
- `tests/test_viewer.py`.
- Add `[tool.setuptools.package-data] lmnl = ["viewer_page.html"]` to `pyproject.toml`, and console script `lmnl-viewer = "lmnl.viewer:main"`.

Edit nothing else.

## Server

`python -m lmnl.viewer --db PATH [--port 8765] [--host 127.0.0.1]`.

- `GET /` returns the page.
- `GET /api/graph` returns JSON:
  ```
  {"memories": [{"id","text","state","seen","subject","predicate","value","superseded","grounded","created_at","updated_at"}],
   "evidence": [{"id","kind","ref","excerpt"}],
   "edges": [{"type": "SUPPORTED_BY"|"REFUTED_BY"|"DERIVED_FROM"|"SUPERSEDES"|"CITES", "from", "to", "reason"?}],
   "checks": [{"id","verdict","subject","predicate","value","at"}],
   "transitions": {"m-1": [{"seq","from_state","to_state","reason","at"}], ...},
   "version": "<string that changes whenever any of the above changes>"}
  ```
  `grounded` must be computed exactly as `memory.py` computes it (reuse its function or `rules.grounded_map`; do not reimplement the rule). `version` can be a hash of the JSON body without `version`.
- Open a fresh `Store(path, read_only=True)` per request and close it after. Relate connections are thread-bound, so never share one across requests. If the store is missing or locked, return HTTP 503 with `{"error": "<message>"}`.
- Bind to 127.0.0.1 by default. Use `ThreadingHTTPServer`. No other routes; anything else is 404.

## Page design

The page must not look like a generic generated dashboard. Follow this exactly.

**Idea.** States are drawn as materials on a draftsman's sheet, not as colours. Certainty is visible from how a node is drawn.

**Palette** (CSS variables):
- `--vellum: #E7ECEF` (page)
- `--ink: #1D2B3A` (navy ink: text, established strokes)
- `--graphite: #858C94` (pencil: assumption, ungrounded)
- `--rule: #C9D1D7` (faint guide lines)
- `--redpencil: #C0262D` (only for SUPERSEDES strikes, CONTRADICTED checks and REFUTED_BY edges; nowhere else)
- `--paper: #F7F9FA` (node fill)

No gradients, no drop shadows, no rounded cards. Border radius 2px maximum.

**Type**: memory text in `"Spectral", Georgia, serif`. Interface text in `"Public Sans", system-ui, sans-serif`. Both are bundled in `lmnl/fonts/` (SIL OFL 1.1, licenses alongside) and served by the viewer at `/fonts/`, with `display=swap`; the page works fully offline. Sentence case everywhere. No all-caps labels, no letter-spaced eyebrows, no `·`-joined meta strings, no `→` in text, no emoji.

**Node drawing by state** (SVG):
- `established`: rectangle, 1.5px solid ink stroke.
- `assumption`: rectangle, 1px graphite stroke dashed `4 3`; text graphite.
- `verifiable`: rectangle, ink stroke, with a small open circle at the top-left corner.
- `created`: rectangle filled with a diagonal hatch pattern (graphite, 45 degrees, light), ink text.
- `derived`: rectangle with a double stroke (two concentric rects 3px apart), ink.
- Not grounded (any state): text and stroke switch to graphite.
- Superseded: a red-pencil line struck horizontally through the node text, slightly irregular (a path with 2 or 3 small vertical wobbles, not a straight line); node opacity 0.55 except the strike.
- `seen > 1`: small graphite tally marks under the node's bottom-right edge, one per sighting, max 10, then `+n`.
- Evidence nodes: no box, a folded-corner document glyph (small SVG path) plus `ref` in Public Sans 12px. `generated` evidence glyph is drawn dashed in graphite.
- Check nodes: a small square with the verdict initial (`S`, `C`, `U`, `?`). CONTRADICTED uses red pencil; others ink.

**Edges**: thin ink curves (cubic bezier, horizontal tangents). `SUPPORTED_BY` solid ink 1px. `REFUTED_BY` red pencil. `DERIVED_FROM` ink 1px dashed `2 2`. `SUPERSEDES` red pencil 1.5px with an arrowhead. `CITES` graphite 0.75px. Hover a node: its edges go to full ink weight, others drop to 0.25 opacity.

**Layout** (deterministic, no force simulation, no layout library). Columns left to right: evidence; memories with no `DERIVED_FROM`; checks (placed beside the memory they cite); derived memories (further columns by derivation depth). A memory in state `derived` is always in a derived column, even if its source is gone. Within a column, sort memories by `subject` then `id`, evidence by `ref`, checks by `id`. Node width 260px for memories with text wrapped to at most 3 lines (ellipsis after), 180px for evidence. A memory that supersedes another is placed directly below the one it superseded in the same column. Faint `--rule` vertical lines mark the column positions, with a quiet column caption at the top in Public Sans 12px graphite: "Evidence", "Memories", "Checks", "Derived". The SVG scrolls if larger than the viewport; it scales to fit width on load.

**Page frame**: no header bar. Top-left, one line in Spectral 22px: "LMNL memory". Next to it in Public Sans 13px graphite: the store path and "updated <relative time>". Top-right: the legend, drawn with the real node glyphs at small size (one per state plus superseded), each with its plain word. Nothing else above the graph.

**Detail panel**: clicking a memory opens a 360px panel on the right (it pushes the graph, does not overlay). It shows: full text in Spectral 18px; state and grounded in plain words ("Established, grounded" / "Assumption, not grounded: no supporting evidence"); key `subject / predicate / value` if keyed; evidence list with ref, kind, excerpt in Spectral italic; sources and dependents as links that select those nodes; the transition history as a numbered list (it is a real sequence): `from_state to to_state`, reason, time. Close with Esc or a "Close" text button. Clicking evidence shows ref, kind and excerpt. Clicking a check shows verdict, key and cited memories.

**Live updates**: poll `/api/graph` every 1500 ms. If `version` is unchanged, do nothing. If changed, re-render keeping the selected node and the scroll position. If `/api/graph` errors, show one line under the title in red pencil: "Can't read the store: <error>. Retrying." and keep the last graph.

**Motion**: only one animation, and only when it answers a change. When a memory becomes superseded between two polls, draw its strike-through with `stroke-dashoffset` over 700ms, then fade its newly ungrounded dependents from ink to graphite over 400ms. When a memory appears, it fades in over 200ms. Nothing else animates. With `prefers-reduced-motion: reduce`, no animation at all.

**Quality floor**: keyboard focus visible on every node (nodes are focusable with Tab, Enter opens the panel), sufficient contrast (graphite text is at least 4.5:1 on paper; adjust graphite darker if needed and note it), works at 1280x720 for video recording and down to 900px wide.

## Tests (`tests/test_viewer.py`)

Build a store in `tmp_path` with `Memory`: an established keyed fact with document evidence, an assumption seen 3 times with generated evidence, a derived memory from the fact, then a new fact that supersedes the first, and one `check`. Close the Memory. Then:
- `/api/graph` (start the server on port 0 in a thread) returns all memories, with `grounded` False for the superseded fact and the derived memory, True for the new fact.
- Edges include one SUPERSEDES with reason, one DERIVED_FROM, SUPPORTED_BY for both facts, and CITES for the check.
- `transitions` lists the superseded fact's history in seq order.
- `version` is stable across two requests and changes after another `remember` on the same path.
- The server reads while a writer `Memory` is open on the same path (open one, request, close it).
- A missing store path returns 503 with an `error` field.
- `GET /` returns HTML containing `LMNL memory`; `GET /nope` is 404.

Run `.venv/Scripts/python -m pytest -q`; everything must pass. Do not commit. End with a short change list and any deviations.
