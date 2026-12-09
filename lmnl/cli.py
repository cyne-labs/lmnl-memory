"""Read-only command line view of an LMNL memory store.

Usage::

    python -m lmnl.cli --db PATH facts
    python -m lmnl.cli --db PATH recall QUERY
    python -m lmnl.cli --db PATH explain ID
    python -m lmnl.cli --db PATH check SUBJECT PREDICATE VALUE

The CLI opens the store with a read-only Relate connection, so it can run
beside the MCP server (or any other writer) that holds the writer lock.
It deliberately does not use :class:`lmnl.memory.Memory`, because every
``Memory`` opens a writer. The read paths below mirror ``Memory`` and use
:func:`lmnl.rules.grounded_map` and :func:`lmnl.rules.verdict`, so the
answers match the server. ``check`` is read-only too: no Check node is
written.
"""

from __future__ import annotations

import argparse
import re
import sys

import relate

from . import rules

_MEMORY_RETURN = (
    "m.id AS id, m.text AS text, m.state AS state, m.superseded AS superseded, "
    "m.seen AS seen, m.subject AS subject, m.predicate AS predicate, "
    "m.value AS value, m.created_at AS created_at, m.key AS key"
)


def _num_id(identifier: str) -> tuple[str, int]:
    """Sort key for ids like ``m-2`` so ``m-2`` sorts before ``m-10``."""
    prefix, _, number = str(identifier).partition("-")
    try:
        return (prefix, int(number))
    except ValueError:
        return (str(identifier), 0)


def _rows(conn, cypher: str, params: dict | None = None) -> list[dict]:
    result = conn.execute(cypher, params or {})
    return [dict(record) for record in result.fetchall()]


def _one(conn, cypher: str, params: dict | None = None) -> dict | None:
    rows = _rows(conn, cypher, params)
    return rows[0] if rows else None


def _grounded(conn) -> dict[str, bool]:
    memories: dict[str, tuple[str, list[str]]] = {}
    for row in _rows(
        conn,
        "MATCH (m:Memory) OPTIONAL MATCH (m)-[:DERIVED_FROM]->(s:Memory) "
        "RETURN m.id AS id, m.state AS state, m.superseded AS superseded, "
        "collect(s.id) AS sources",
    ):
        state = "superseded" if row["superseded"] else row["state"]
        memories[row["id"]] = (state, list(row["sources"]))
    return rules.grounded_map(memories)


def _entry(row: dict, grounded: dict[str, bool]) -> dict:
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
    }


def _tag(memory: dict) -> str:
    fact = bool(memory["grounded"]) and not memory["superseded"]
    return f'{memory["state"]}, fact' if fact else memory["state"]


def _line(memory: dict) -> str:
    return f'{memory["id"]} [{_tag(memory)}] {memory["text"]}'


def _evidence_rows(conn, memory_id: str) -> list[dict]:
    rows = _rows(
        conn,
        "MATCH (:Memory {id: $id})-[r:SUPPORTED_BY|REFUTED_BY]->(e:Evidence) "
        "RETURN e.id AS id, e.kind AS kind, e.ref AS ref, "
        "e.excerpt AS excerpt, e.added_at AS added_at, type(r) AS rel",
        {"id": memory_id},
    )
    for row in rows:
        row["supports"] = row.pop("rel") == "SUPPORTED_BY"
    rows.sort(key=lambda row: _num_id(row["id"]))
    return rows


def _clean_query(query: str) -> str:
    return re.sub(
        r"\s+",
        " ",
        "".join(
            ch if ch.isalnum() or ch.isspace() else " " for ch in query
        ),
    ).strip()


# --------------------------------------------------------------- commands


def command_facts(conn) -> int:
    grounded = _grounded(conn)
    rows = _rows(
        conn,
        f"MATCH (m:Memory) WHERE m.superseded = false RETURN {_MEMORY_RETURN}",
    )
    entries = [_entry(row, grounded) for row in rows]
    entries = [entry for entry in entries if entry["grounded"]]
    entries.sort(key=lambda entry: _num_id(entry["id"]))
    for entry in entries:
        print(_line(entry))
    return 0


def command_recall(conn, query: str, limit: int = 10) -> int:
    cleaned = _clean_query(query)
    if not cleaned:
        print("no memories matched")
        return 0
    rows = _rows(
        conn,
        "MATCH (m:Memory) "
        "SEARCH m IN (FULLTEXT INDEX memory_text FOR $q LIMIT $k) "
        "SCORE AS score WHERE m.superseded = false "
        f"RETURN {_MEMORY_RETURN}, score",
        {"q": cleaned, "k": limit},
    )
    rows.sort(key=lambda row: (-float(row["score"]), _num_id(row["id"])))
    grounded = _grounded(conn)
    entries = []
    for row in rows:
        entry = _entry(row, grounded)
        entry["score"] = float(row["score"])
        entries.append(entry)
    if not entries:
        print("no memories matched")
        return 0
    for entry in entries:
        print(_line(entry))
    return 0


def command_explain(conn, memory_id: str) -> int:
    row = _one(
        conn,
        f"MATCH (m:Memory {{id: $id}}) RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    if row is None:
        print(f"unknown memory: {memory_id}", file=sys.stderr)
        return 1

    grounded = _grounded(conn)
    memory = _entry(row, grounded)
    print(_line(memory))

    for item in _evidence_rows(conn, memory_id):
        stance = "supports" if item["supports"] else "refutes"
        excerpt = f' - "{item["excerpt"]}"' if item["excerpt"] else ""
        print(f'  evidence {item["id"]} [{item["kind"]}, {stance}] {item["ref"]}{excerpt}')

    sources = _rows(
        conn,
        f"MATCH (:Memory {{id: $id}})-[:DERIVED_FROM]->(m:Memory) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    dependents = _rows(
        conn,
        f"MATCH (m:Memory)-[:DERIVED_FROM]->(:Memory {{id: $id}}) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    for collection in (sources, dependents):
        collection.sort(key=lambda item: _num_id(item["id"]))

    if sources:
        print("sources:")
        for item in sources:
            print(f"  {_line(_entry(item, grounded))}")
    else:
        print("sources: none")
    for item in dependents:
        print(f"  dependent {_line(_entry(item, grounded))}")

    history = _rows(
        conn,
        "MATCH (t:Transition)-[:OF]->(:Memory {id: $id}) "
        "RETURN t.seq AS seq, t.from_state AS from_state, "
        "t.to_state AS to_state, t.reason AS reason, t.at AS at "
        "ORDER BY t.seq",
        {"id": memory_id},
    )
    for step in history:
        print(
            f'  {int(step["seq"])}. {step["from_state"]} -> '
            f'{step["to_state"]}: {step["reason"]}'
        )

    supersedes = _one(
        conn,
        f"MATCH (:Memory {{id: $id}})-[:SUPERSEDES]->(m:Memory) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    superseded_by = _one(
        conn,
        f"MATCH (m:Memory)-[:SUPERSEDES]->(:Memory {{id: $id}}) "
        f"RETURN {_MEMORY_RETURN}",
        {"id": memory_id},
    )
    if supersedes is not None:
        print(f"  supersedes {_line(_entry(supersedes, grounded))}")
    if superseded_by is not None:
        print(f"  superseded by {_line(_entry(superseded_by, grounded))}")

    checks = _rows(
        conn,
        "MATCH (c:Check)-[:CITES]->(:Memory {id: $id}) "
        "RETURN c.id AS check_id, c.verdict AS verdict, "
        "c.value AS value, c.at AS at",
        {"id": memory_id},
    )
    checks.sort(key=lambda item: _num_id(item["check_id"]))
    for item in checks:
        print(f'  check {item["check_id"]} {item["verdict"]} {item["value"]}')
    return 0


def command_check(conn, subject: str, predicate: str, value: str) -> int:
    key = rules.normalize(subject) + " | " + rules.normalize(predicate)
    grounded = _grounded(conn)
    rows = _rows(
        conn,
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
    print(f"{verdict}: {reason}")
    for cited_id in cited_ids:
        row = _one(
            conn,
            f"MATCH (m:Memory {{id: $id}}) RETURN {_MEMORY_RETURN}",
            {"id": cited_id},
        )
        if row is None:
            continue
        print(f"  {_line(_entry(row, grounded))}")
        for item in _evidence_rows(conn, cited_id):
            print(f'    source {item["ref"]}')
    print("(read-only check: no Check node was written)")
    return 0


# ------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lmnl",
        description="Read-only view of an LMNL memory store.",
    )
    parser.add_argument("--db", required=True, help="Path to the memory store.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("facts", help="Print every grounded, live memory.")

    recall_parser = subparsers.add_parser("recall", help="Search memory text.")
    recall_parser.add_argument("query")
    recall_parser.add_argument("--limit", type=int, default=10)

    explain_parser = subparsers.add_parser("explain", help="Explain one memory.")
    explain_parser.add_argument("memory_id")

    check_parser = subparsers.add_parser("check", help="Check a keyed claim.")
    check_parser.add_argument("subject")
    check_parser.add_argument("predicate")
    check_parser.add_argument("value")

    args = parser.parse_args(argv)

    try:
        conn = relate.connect(str(args.db), read_only=True)
    except Exception as exc:  # noqa: BLE001 - report a clean CLI error
        print(f"error: cannot open {args.db} read-only: {exc}", file=sys.stderr)
        return 1

    try:
        if args.command == "facts":
            return command_facts(conn)
        if args.command == "recall":
            if not 1 <= args.limit <= 50:
                print("error: limit must be an integer from 1 to 50", file=sys.stderr)
                return 1
            return command_recall(conn, args.query, args.limit)
        if args.command == "explain":
            return command_explain(conn, args.memory_id)
        if args.command == "check":
            return command_check(conn, args.subject, args.predicate, args.value)
    finally:
        conn.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
