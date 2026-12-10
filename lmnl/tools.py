"""The LMNL tools as plain functions, shared by the MCP server and the CLI.

The write tools (``remember``, ``attach_evidence``) take a
:class:`lmnl.memory.Memory`, which carries the docs root used to verify
document evidence. The read-only tools (``check``, ``recall``,
``explain``, ``index``, ``verify_reply``) take a :class:`lmnl.store.Store`
and never write, so they can run while the MCP server (or any other
writer) holds the store.
"""

from __future__ import annotations

import functools
import re
from typing import TYPE_CHECKING

from . import rules
from .store import Store

if TYPE_CHECKING:
    from .memory import Memory

_MEMORY_RETURN = (
    "m.id AS id, m.text AS text, m.state AS state, m.superseded AS superseded, "
    "m.seen AS seen, m.subject AS subject, m.predicate AS predicate, "
    "m.value AS value, m.created_at AS created_at, m.key AS key, "
    "m.title AS title"
)


def _num_id(identifier: str) -> tuple[str, int]:
    """Sort key for ids like ``m-2`` so ``m-2`` sorts before ``m-10``."""
    prefix, _, number = str(identifier).partition("-")
    try:
        return (prefix, int(number))
    except ValueError:
        return (str(identifier), 0)


def _grounded(store: Store) -> dict[str, bool]:
    """Grounding of every memory: ``(state, derived_from ids)`` per id,
    decided by :func:`lmnl.rules.grounded_map`."""
    memories: dict[str, tuple[str, list[str]]] = {}
    for row in store.rows(
        "MATCH (m:Memory) OPTIONAL MATCH (m)-[:DERIVED_FROM]->(s:Memory) "
        "RETURN m.id AS id, m.state AS state, m.superseded AS superseded, "
        "collect(s.id) AS sources"
    ):
        state = "superseded" if row["superseded"] else row["state"]
        memories[row["id"]] = (state, list(row["sources"] or ()))
    return rules.grounded_map(memories)


def _load_row(store: Store, memory_id: str) -> dict:
    row = store.one(
        f"MATCH (m:Memory {{id: $id}}) RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    if row is None:
        raise rules.RuleError(f"unknown memory: {memory_id}")
    return row


def _memory_dict(row: dict, grounded: dict[str, bool]) -> dict:
    return {
        "id": row["id"],
        "text": row["text"],
        "state": row["state"],
        "grounded": bool(grounded.get(row["id"], False)),
        "superseded": bool(row["superseded"]),
        "seen": int(row["seen"]),
        "subject": row["subject"],
        "predicate": row["predicate"],
        "value": row["value"],
        "created_at": row["created_at"],
        "title": row["title"],
    }


def _evidence_rows(store: Store, memory_id: str) -> list[dict]:
    rows = store.rows(
        "MATCH (:Memory {id: $id})-[r:SUPPORTED_BY|REFUTED_BY]->(e:Evidence) "
        "RETURN e.id AS id, e.kind AS kind, e.ref AS ref, "
        "e.excerpt AS excerpt, e.added_at AS added_at, "
        "e.verified_at AS verified_at, e.digest AS digest, "
        "type(r) AS rel",
        {"id": memory_id},
    )
    for row in rows:
        row["supports"] = row.pop("rel") == "SUPPORTED_BY"
    rows.sort(key=lambda row: _num_id(row["id"]))
    return rows


# ------------------------------------------------------------------- tools


def remember(
    memory: "Memory",
    text: str,
    state: str = "assumption",
    evidence: list[dict] | None = None,
    subject: str | None = None,
    predicate: str | None = None,
    value: str | None = None,
    derived_from: list[str] | None = None,
    supersedes: str | None = None,
    reason: str | None = None,
    title: str | None = None,
) -> dict:
    """The ``remember`` tool: store a memory or count a repetition."""
    return memory.remember(
        text=text,
        state=state,
        evidence=evidence,
        subject=subject,
        predicate=predicate,
        value=value,
        derived_from=derived_from,
        supersedes=supersedes,
        reason=reason,
        title=title,
    )


def check(store: Store, subject: str, predicate: str, value: str) -> dict:
    """The ``check`` tool: the verdict for a keyed claim (read-only, no
    Check node is written)."""
    key = rules.normalize(subject) + " | " + rules.normalize(predicate)
    grounded = _grounded(store)
    rows = store.rows(
        "MATCH (m:Memory {key: $key}) RETURN m.id AS id, "
        "m.value AS value, m.state AS state, m.superseded AS superseded",
        {"key": key},
    )
    rows.sort(key=lambda row: _num_id(row["id"]))
    claims = [
        rules.KeyedClaim(
            id=row["id"],
            value=row["value"],
            state=row["state"],
            grounded=grounded.get(row["id"], False),
            superseded=bool(row["superseded"]),
        )
        for row in rows
    ]
    verdict, cited_ids, reason = rules.verdict(value, claims)
    cited = []
    for cited_id in cited_ids:
        entry = _memory_dict(_load_row(store, cited_id), grounded)
        entry["evidence"] = [
            {
                "kind": item["kind"],
                "ref": item["ref"],
                "excerpt": item["excerpt"],
                "supports": item["supports"],
            }
            for item in _evidence_rows(store, cited_id)
        ]
        cited.append(entry)
    return {"verdict": verdict, "reason": reason, "cited": cited}


def _recall(
    store: Store,
    query: str,
    limit: int = 10,
    include_superseded: bool = False,
) -> list[dict]:
    """Full-text search over memory text, as a list of memory dicts."""
    cleaned = re.sub(
        r"\s+",
        " ",
        "".join(
            ch if ch.isalnum() or ch.isspace() else " " for ch in query
        ),
    ).strip()
    if not cleaned:
        return []
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= 50
    ):
        raise rules.RuleError("limit must be an integer from 1 to 50")

    where = "" if include_superseded else "WHERE m.superseded = false "
    rows = store.rows(
        "MATCH (m:Memory) "
        "SEARCH m IN (FULLTEXT INDEX memory_text FOR $q LIMIT $k) "
        f"SCORE AS score {where}"
        f"RETURN {_MEMORY_RETURN}, score",
        {"q": cleaned, "k": limit},
    )
    rows.sort(key=lambda row: (-float(row["score"]), _num_id(row["id"])))
    grounded = _grounded(store)
    results = []
    for row in rows:
        entry = _memory_dict(row, grounded)
        entry["score"] = float(row["score"])
        entry["fact"] = entry["grounded"] and not entry["superseded"]
        results.append(entry)
    return results


def recall(
    store: Store,
    query: str,
    limit: int = 10,
    include_superseded: bool = False,
) -> dict:
    """The ``recall`` tool: full-text search over memory text."""
    return {"results": _recall(store, query, limit=limit, include_superseded=include_superseded)}


# Fuzzy recall: Relate's FULLTEXT index supports ``term*`` (prefix) and
# ``term~N`` (edit distance N), OR-ed across terms. Native search picks
# candidates; a Python re-rank gives each one a 0..1 score.
_FUZZY_CANDIDATES = 1000
_FUZZY_MIN_SCORE = 0.5


def _fuzzy_budget(length: int) -> int:
    """Allowed edit distance for a token of this length."""
    if length >= 8:
        return 2
    if length >= 4:
        return 1
    return 0


def _edit_distance(a: str, b: str, cap: int) -> int:
    """Damerau (optimal string alignment) distance, ``cap + 1`` if over."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2 = None
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if (
                prev2 is not None
                and i > 1
                and j > 1
                and a[i - 1] == b[j - 2]
                and a[i - 2] == b[j - 1]
            ):
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


@functools.lru_cache(maxsize=65536)
def _token_similarity(q: str, t: str) -> float:
    """0..1: exact 1, prefix (q >= 3 chars) 0.7-1, two-letter abbreviation
    0.6, close edit 0.5-1, else 0."""
    if q == t:
        return 1.0
    if len(q) >= 3 and t.startswith(q):
        return 0.7 + 0.3 * len(q) / len(t)
    if len(q) == 2 and len(t) >= 4 and t[0] == q[0] and q[1] in t[1:]:
        return 0.6  # abbreviation such as "db" for "database"
    cap = _fuzzy_budget(len(q))
    if cap and abs(len(q) - len(t)) <= cap:
        d = _edit_distance(q, t, cap)
        if d <= cap:
            return 1.0 - 0.5 * d / (cap + 1)
    return 0.0


def _fuzzy_score(q_tokens: list[str], text: str) -> float:
    m_tokens = set(re.findall(r"[a-z0-9]+", rules.normalize(text)))
    total = 0.0
    for q in q_tokens:
        total += max((_token_similarity(q, t) for t in m_tokens), default=0.0)
    return total / len(q_tokens)


def _grounded_for(store: Store, ids: list[str]) -> dict[str, bool]:
    """Like :func:`_grounded`, but only loads ``ids`` and the memories
    they derive from (transitively), instead of the whole graph."""
    memories: dict[str, tuple[str, list[str]]] = {}
    todo = list(ids)
    while todo:
        rows = store.rows(
            "MATCH (m:Memory) WHERE m.id IN $ids "
            "OPTIONAL MATCH (m)-[:DERIVED_FROM]->(s:Memory) "
            "RETURN m.id AS id, m.state AS state, m.superseded AS superseded, "
            "collect(s.id) AS sources",
            {"ids": todo},
        )
        todo = []
        for row in rows:
            state = "superseded" if row["superseded"] else row["state"]
            sources = list(row["sources"] or ())
            memories[row["id"]] = (state, sources)
            todo.extend(src for src in sources if src not in memories)
        todo = list(dict.fromkeys(t for t in todo if t not in memories))
    return rules.grounded_map(memories)


def _fuzzy_native_query(q_tokens: list[str]) -> str:
    parts: list[str] = []
    for q in q_tokens:
        parts.append(q)
        if len(q) >= 3:
            parts.append(q + "*")
        if len(q) >= 4:
            parts.append(f"{q}~{2 if len(q) >= 5 else 1}")
    return " ".join(dict.fromkeys(parts))


def _fuzzy_recall(
    store: Store,
    query: str,
    limit: int = 10,
    include_superseded: bool = False,
) -> list[dict]:
    """Typo- and partial-word-tolerant search, same dicts as ``_recall``."""
    q_tokens = list(
        dict.fromkeys(re.findall(r"[a-z0-9]+", rules.normalize(
            "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in query)
        )))
    )
    if not q_tokens:
        return []
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= 50
    ):
        raise rules.RuleError("limit must be an integer from 1 to 50")

    cands = store.rows(
        "MATCH (m:Memory) "
        "SEARCH m IN (FULLTEXT INDEX memory_text FOR $q LIMIT $k) "
        "SCORE AS score RETURN m.id AS id, m.text AS text, "
        "m.superseded AS superseded",
        {"q": _fuzzy_native_query(q_tokens), "k": _FUZZY_CANDIDATES},
    )
    scored = []
    for row in cands:
        if row["superseded"] and not include_superseded:
            continue
        score = _fuzzy_score(q_tokens, row["text"])
        if score >= _FUZZY_MIN_SCORE:
            scored.append((score, row["id"]))
    scored.sort(key=lambda sr: (-sr[0], _num_id(sr[1])))
    scored = scored[:limit]
    if not scored:
        return []
    by_id = {
        row["id"]: row
        for row in store.rows(
            f"MATCH (m:Memory) WHERE m.id IN $ids RETURN {_MEMORY_RETURN}",
            {"ids": [mid for _, mid in scored]},
        )
    }
    scored = [(score, by_id[mid]) for score, mid in scored]
    grounded = _grounded_for(store, [row['id'] for _, row in scored])
    results = []
    for score, row in scored:
        entry = _memory_dict(row, grounded)
        entry["score"] = float(score)
        entry["fact"] = entry["grounded"] and not entry["superseded"]
        results.append(entry)
    return results


def fuzzy_recall(
    store: Store,
    query: str,
    limit: int = 10,
    include_superseded: bool = False,
) -> dict:
    """The ``fuzzy_recall`` tool: typo-tolerant search over memory text."""
    return {
        "results": _fuzzy_recall(
            store, query, limit=limit, include_superseded=include_superseded
        )
    }


def attach_evidence(
    memory: "Memory",
    memory_id: str,
    kind: str,
    ref: str,
    supports: bool = True,
    excerpt: str = "",
) -> dict:
    """The ``attach_evidence`` tool: attach one piece of evidence to an
    existing memory."""
    return memory.attach_evidence(
        memory_id,
        {"kind": kind, "ref": ref, "supports": supports, "excerpt": excerpt},
    )


def explain(store: Store, memory_id: str) -> dict:
    """The ``explain`` tool: everything stored about one memory."""
    row = _load_row(store, memory_id)
    grounded = _grounded(store)

    evidence = [
        {
            "id": item["id"],
            "kind": item["kind"],
            "ref": item["ref"],
            "excerpt": item["excerpt"],
            "supports": item["supports"],
            "added_at": item["added_at"],
            "verified_at": item["verified_at"],
            "digest": item["digest"],
        }
        for item in _evidence_rows(store, memory_id)
    ]
    history = store.rows(
        "MATCH (t:Transition)-[:OF]->(:Memory {id: $id}) "
        "RETURN t.seq AS seq, t.from_state AS from_state, "
        "t.to_state AS to_state, t.reason AS reason, t.at AS at "
        "ORDER BY t.seq",
        {"id": memory_id},
    )
    sources = store.rows(
        f"MATCH (:Memory {{id: $id}})-[:DERIVED_FROM]->(m:Memory) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    dependents = store.rows(
        f"MATCH (m:Memory)-[:DERIVED_FROM]->(:Memory {{id: $id}}) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    supersedes = store.one(
        f"MATCH (:Memory {{id: $id}})-[:SUPERSEDES]->(m:Memory) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    superseded_by = store.one(
        f"MATCH (m:Memory)-[:SUPERSEDES]->(:Memory {{id: $id}}) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    checks = store.rows(
        "MATCH (c:Check)-[:CITES]->(:Memory {id: $id}) "
        "RETURN c.id AS check_id, c.verdict AS verdict, "
        "c.value AS value, c.at AS at",
        {"id": memory_id},
    )
    checks.sort(key=lambda item: _num_id(item["check_id"]))

    for collection in (sources, dependents):
        collection.sort(key=lambda item: _num_id(item["id"]))

    return {
        "memory": _memory_dict(row, grounded),
        "evidence": evidence,
        "history": [
            {
                "seq": int(item["seq"]),
                "from_state": item["from_state"],
                "to_state": item["to_state"],
                "reason": item["reason"],
                "at": item["at"],
            }
            for item in history
        ],
        "sources": [
            _memory_dict(item, grounded) for item in sources
        ],
        "dependents": [
            _memory_dict(item, grounded) for item in dependents
        ],
        "supersedes": (
            _memory_dict(supersedes, grounded)
            if supersedes is not None
            else None
        ),
        "superseded_by": (
            _memory_dict(superseded_by, grounded)
            if superseded_by is not None
            else None
        ),
        "checks": [
            {
                "check_id": item["check_id"],
                "verdict": item["verdict"],
                "value": item["value"],
                "at": item["at"],
            }
            for item in checks
        ],
    }


def index(store: Store) -> dict:
    """The ``index`` tool: the table of contents of memory."""
    # Lazy: keeps `python -m lmnl.index` free of a runpy warning.
    from .index import build_index

    return {"index": build_index(store)}


def verify_reply(store: Store, text: str) -> dict:
    """The ``verify_reply`` tool: run the say-time gate over a draft
    reply. ``ok`` is false only when a finding is CONTRADICTED."""
    # Lazy: keeps `python -m lmnl.gate` free of a runpy warning.
    from .gate import load_keys, scan

    keys = load_keys(store)
    findings = scan(text, keys)
    return {
        "ok": not any(
            finding.verdict == "CONTRADICTED" for finding in findings
        ),
        "findings": [
            {
                "verdict": finding.verdict,
                "message": finding.message,
                "memory_id": finding.memory_id,
                "subject": finding.subject,
                "asserted": finding.asserted,
                "holds": finding.holds,
            }
            for finding in findings
        ],
    }
