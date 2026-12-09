"""Probe what relate-db 1.6.0 actually does on this machine.

Every check prints exactly one line:
    PASS <name>: <detail>
    FAIL <name>: <exception type and message>

Each check is isolated; one failure does not stop the rest.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path

import relate

BASE = Path(__file__).resolve().parent
DB = BASE / "_db"

CONN = None


def _conn():
    if CONN is None:
        raise RuntimeError("store is not open (an earlier open/close check failed)")
    return CONN


def _one_line(value: object) -> str:
    return " ".join(str(value).splitlines())


def _fail_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {_one_line(exc)}"


def check_open() -> str:
    global CONN
    CONN = relate.connect(str(DB))
    return f"opened writable directory store at {DB}"


def check_constraint() -> str:
    c = _conn()
    c.execute(
        "CREATE CONSTRAINT claim_id IF NOT EXISTS "
        "FOR (c:Claim) REQUIRE c.id IS UNIQUE"
    )
    c.execute("CREATE (:Claim {id: 'dup-1', text: 'first'})")
    try:
        c.execute("CREATE (:Claim {id: 'dup-1', text: 'second'})")
    except relate.Error as exc:
        return f"duplicate Claim.id rejected: {_fail_text(exc)}"
    raise AssertionError("duplicate Claim.id was accepted despite the constraint")


def check_merge_params() -> str:
    c = _conn()
    q = "MERGE (c:Claim {id: $id}) SET c.text = $text, c.state = $state"
    params = {"id": "claim-merge", "text": "merged text", "state": "open"}
    c.execute(q, params)
    # Run it a second time: MERGE must match, not duplicate.
    c.execute(q, {"id": "claim-merge", "text": "merged text v2", "state": "closed"})
    row = c.execute(
        "MATCH (c:Claim {id: $id}) "
        "RETURN c.text AS text, c.state AS state, count(c) AS n",
        {"id": "claim-merge"},
    ).single()
    return (
        f"read back text={row['text']!r} state={row['state']!r} "
        f"matching_nodes={row['n']}"
    )


def check_list_props() -> str:
    c = _conn()
    c.execute(
        "MATCH (c:Claim {id: 'claim-merge'}) SET c.tags = ['a', 'b']"
    )
    row = c.execute(
        "MATCH (c:Claim {id: 'claim-merge'}) "
        "RETURN c.tags AS tags, valueType(c.tags) AS engine_type"
    ).single()
    tags = row["tags"]
    return (
        f"tags={tags!r} python_type={type(tags).__name__} "
        f"engine_type={row['engine_type']!r}"
    )


def check_datetime() -> str:
    c = _conn()
    c.execute("MATCH (c:Claim {id: 'claim-merge'}) SET c.at = datetime()")
    row = c.execute(
        "MATCH (c:Claim {id: 'claim-merge'}) RETURN c.at AS at"
    ).single()
    value = row["at"]
    return f"python_type={type(value).__name__} value={value!r}"


def check_rels() -> str:
    c = _conn()
    c.execute(
        "MATCH (c:Claim {id: 'claim-merge'}) "
        "CREATE (c)-[:SUPPORTED_BY {at: 1}]->(:Evidence {id: 'e1', kind: 'document'})"
    )
    c.execute(
        "CREATE (a:Claim {id: 'chain-1'})-[:DERIVED_FROM]->"
        "(b:Claim {id: 'chain-2'})-[:DERIVED_FROM]->"
        "(d:Claim {id: 'chain-3'})"
    )
    rows = c.execute(
        "MATCH (a:Claim)-[:DERIVED_FROM*1..10]->(b:Claim) "
        "RETURN a.id AS a, b.id AS b ORDER BY a, b"
    ).fetchall()
    pairs = [(r["a"], r["b"]) for r in rows]
    support = c.execute(
        "MATCH (:Claim {id: 'claim-merge'})-[:SUPPORTED_BY]->(e:Evidence) "
        "RETURN e.id AS id, e.kind AS kind"
    ).single()
    return (
        f"SUPPORTED_BY -> Evidence(id={support['id']!r}, kind={support['kind']!r}); "
        f"DERIVED_FROM pairs={pairs}"
    )


def check_fulltext() -> str:
    c = _conn()
    c.execute(
        "CREATE FULLTEXT INDEX claim_text IF NOT EXISTS "
        "FOR (c:Claim) ON EACH [c.text]"
    )
    c.execute("CREATE (:Claim {id: 'ft-1', text: 'Postgres is a relational database'})")
    c.execute("CREATE (:Claim {id: 'ft-2', text: 'Cypher is a graph query language'})")
    c.execute("CREATE (:Claim {id: 'ft-3', text: 'Relate embeds a graph engine'})")
    q = (
        "MATCH (c:Claim) "
        "SEARCH c IN (FULLTEXT INDEX claim_text FOR $q LIMIT 5) SCORE AS score "
        "RETURN c.id AS id, c.text AS text, score "
        "ORDER BY score DESC, id"
    )
    rows = c.execute(q, {"q": "postgres"}).fetchall()
    result = [(r["id"], r["text"], r["score"]) for r in rows]
    return f"cypher={q!r} params={{'q': 'postgres'}} rows={result}"


def check_transaction() -> str:
    c = _conn()
    c.autocommit = False
    try:
        c.execute("CREATE (:Claim {id: 'tx-rollback', text: 'should vanish'})")
        c.rollback()
    finally:
        c.autocommit = True
    row = c.execute(
        "MATCH (c:Claim {id: 'tx-rollback'}) RETURN count(c) AS n"
    ).single()
    if row["n"] != 0:
        raise AssertionError(f"rolled-back node is still present (count={row['n']})")
    return f"rolled-back node absent (count={row['n']})"


def check_persist() -> str:
    global CONN
    c = _conn()
    before = c.execute("MATCH (c:Claim) RETURN count(c) AS n").single()["n"]
    c.close()
    CONN = None
    CONN = relate.connect(str(DB))
    after = CONN.execute("MATCH (c:Claim) RETURN count(c) AS n").single()["n"]
    if after != before:
        raise AssertionError(f"Claim count changed across reopen: {before} -> {after}")
    return f"Claim count {before} before close, {after} after reopen"


def check_second_writer() -> str:
    child = (
        "import sys, relate\n"
        "try:\n"
        "    conn = relate.connect(sys.argv[1])\n"
        "except Exception as e:\n"
        "    print(type(e).__name__ + ': ' + str(e))\n"
        "    sys.exit(3)\n"
        "print('OPENED')\n"
        "conn.close()\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", child, str(DB)],
        cwd=str(BASE.parent),
        capture_output=True,
        text=True,
        timeout=60,
    )
    text = _one_line((proc.stdout + proc.stderr).strip())
    if proc.returncode == 0 and "OPENED" in proc.stdout:
        raise AssertionError("second writer opened successfully while writer was open")
    return f"refused (exit={proc.returncode}): {text}"


def check_read_only_beside_writer() -> str:
    reader = relate.connect(str(DB), read_only=True)
    try:
        n = reader.execute("MATCH (c:Claim) RETURN count(c) AS n").single()["n"]
    finally:
        reader.close()
    return f"read-only connection opened beside writer; Claim count={n}"


def check_thread() -> str:
    outcome = {}

    def worker() -> None:
        try:
            row = CONN.execute("RETURN 1 AS one").single()
            outcome["ok"] = row["one"]
        except BaseException as exc:  # informational either way
            outcome["err"] = (type(exc).__name__, getattr(exc, "kind", None), str(exc))

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    if "ok" in outcome:
        return (
            "call from a different thread succeeded: "
            f"RETURN 1 -> {outcome['ok']} (informational)"
        )
    name, kind, message = outcome["err"]
    return (
        f"call from a different thread raised {name} kind={kind}: "
        f"{_one_line(message)} (informational)"
    )


CHECKS = [
    ("open", check_open),
    ("constraint", check_constraint),
    ("merge_params", check_merge_params),
    ("list_props", check_list_props),
    ("datetime", check_datetime),
    ("rels", check_rels),
    ("fulltext", check_fulltext),
    ("transaction", check_transaction),
    ("persist", check_persist),
    ("second_writer", check_second_writer),
    ("read_only_beside_writer", check_read_only_beside_writer),
    ("thread", check_thread),
]


def main() -> None:
    DB.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(DB, ignore_errors=True)

    for name, fn in CHECKS:
        try:
            detail = fn()
        except BaseException as exc:
            print(f"FAIL {name}: {_fail_text(exc)}")
        else:
            print(f"PASS {name}: {_one_line(detail)}")

    if CONN is not None:
        try:
            CONN.close()
        except BaseException:
            pass


if __name__ == "__main__":
    main()
