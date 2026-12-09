"""Relate-backed memory with the phase-2 verification rules on top.

``Memory`` stores every memory, its evidence, its history and its checks in
a Relate graph, and asks the pure functions in :mod:`lmnl.rules` what state
each memory is in and what a check returns.

Thread rule: a ``Memory`` (and the Relate connection inside it) is bound to
the thread that created it. Calling a method from another thread raises
``relate.ProgrammingError``. Create one ``Memory`` per thread.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from . import rules
from .store import Store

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


class Memory:
    """A Relate-backed LMNL memory.

    Use it only from the thread that constructed it.
    """

    def __init__(self, path: str, clock=None) -> None:
        self._store = Store(path)
        self._clock = clock

    # ------------------------------------------------------------- helpers

    def _now(self) -> str:
        if self._clock is not None:
            return self._clock()
        return datetime.now(timezone.utc).isoformat()

    def _memory_rows(self) -> list[dict]:
        return self._store.rows(
            "MATCH (m:Memory) OPTIONAL MATCH (m)-[:DERIVED_FROM]->(s:Memory) "
            "RETURN m.id AS id, m.state AS state, m.superseded AS superseded, "
            "collect(s.id) AS sources"
        )

    def _grounded(self) -> dict[str, bool]:
        memories: dict[str, tuple[str, list[str]]] = {}
        for row in self._memory_rows():
            state = "superseded" if row["superseded"] else row["state"]
            memories[row["id"]] = (state, list(row["sources"]))
        return rules.grounded_map(memories)

    def _load_row(self, memory_id: str) -> dict:
        row = self._store.one(
            f"MATCH (m:Memory {{id: $id}}) RETURN {_MEMORY_RETURN}",
            {"id": memory_id},
        )
        if row is None:
            raise rules.RuleError(f"unknown memory: {memory_id}")
        return row

    def _memory_dict(self, row: dict, grounded: dict[str, bool]) -> dict:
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

    def _evidence_rows(self, memory_id: str) -> list[dict]:
        rows = self._store.rows(
            "MATCH (:Memory {id: $id})-[r:SUPPORTED_BY|REFUTED_BY]->(e:Evidence) "
            "RETURN e.id AS id, e.kind AS kind, e.ref AS ref, "
            "e.excerpt AS excerpt, e.added_at AS added_at, type(r) AS rel",
            {"id": memory_id},
        )
        for row in rows:
            row["supports"] = row.pop("rel") == "SUPPORTED_BY"
        rows.sort(key=lambda row: _num_id(row["id"]))
        return rows

    def _evidence_objects(self, memory_id: str) -> list[rules.Evidence]:
        return [
            rules.Evidence(
                kind=row["kind"],
                ref=row["ref"],
                supports=row["supports"],
                excerpt=row["excerpt"] or "",
            )
            for row in self._evidence_rows(memory_id)
        ]

    def _add_evidence(self, memory_id: str, item: rules.Evidence, now: str) -> str:
        evidence_id = self._store.next_id("e")
        self._store.run(
            "CREATE (:Evidence {id: $id, kind: $kind, ref: $ref, "
            "excerpt: $excerpt, added_at: $at})",
            {
                "id": evidence_id,
                "kind": item.kind,
                "ref": item.ref,
                "excerpt": item.excerpt,
                "at": now,
            },
        )
        rel = "SUPPORTED_BY" if item.supports else "REFUTED_BY"
        self._store.run(
            f"MATCH (m:Memory {{id: $mid}}), (e:Evidence {{id: $eid}}) "
            f"CREATE (m)-[:{rel}]->(e)",
            {"mid": memory_id, "eid": evidence_id},
        )
        return evidence_id

    def _add_transition(
        self,
        memory_id: str,
        from_state: str,
        to_state: str,
        reason: str,
        now: str,
    ) -> None:
        row = self._store.one(
            "MATCH (t:Transition)-[:OF]->(:Memory {id: $id}) "
            "RETURN max(t.seq) AS n",
            {"id": memory_id},
        )
        seq = int(row["n"]) + 1 if row is not None and row["n"] is not None else 1
        self._store.run(
            "MATCH (m:Memory {id: $id}) "
            "CREATE (t:Transition {seq: $seq, from_state: $from_state, "
            "to_state: $to_state, reason: $reason, at: $at})-[:OF]->(m)",
            {
                "id": memory_id,
                "seq": seq,
                "from_state": from_state,
                "to_state": to_state,
                "reason": reason,
                "at": now,
            },
        )

    def _sources_of(self) -> dict[str, list[str]]:
        sources: dict[str, list[str]] = {}
        for row in self._store.rows(
            "MATCH (a:Memory)-[:DERIVED_FROM]->(b:Memory) "
            "RETURN a.id AS a, b.id AS b"
        ):
            sources.setdefault(row["a"], []).append(row["b"])
        return sources

    def _validate_sources(self, sources: list[str]) -> None:
        rows = self._store.rows(
            "MATCH (m:Memory) WHERE m.id IN $ids "
            "RETURN m.id AS id, m.superseded AS superseded",
            {"ids": list(sources)},
        )
        found = {row["id"]: row for row in rows}
        for source in sources:
            row = found.get(source)
            if row is None:
                raise rules.RuleError(f"unknown memory: {source}")
            if row["superseded"]:
                raise rules.RuleError(f"memory is superseded: {source}")

    def _find_conflict(
        self, key: str, value: str, exclude: str | None = None
    ) -> dict | None:
        grounded = self._grounded()
        rows = self._store.rows(
            "MATCH (m:Memory {key: $key}) WHERE m.superseded = false "
            "RETURN m.id AS id, m.value AS value",
            {"key": key},
        )
        rows.sort(key=lambda row: _num_id(row["id"]))
        for row in rows:
            if exclude is not None and row["id"] == exclude:
                continue
            if grounded.get(row["id"], False) and rules.normalize(
                row["value"]
            ) != rules.normalize(value):
                return row
        return None

    @staticmethod
    def _conflict_note(conflict: dict) -> str:
        return (
            f'conflicts with established {conflict["id"]} ("{conflict["value"]}"); '
            f'pass supersedes="{conflict["id"]}" with a reason to replace it'
        )

    def _attach_one(
        self, row: dict, item: rules.Evidence, now: str
    ) -> tuple[str, str, str]:
        """Attach one evidence item to `row`, returning (old, new, note)."""
        memory_id = row["id"]
        current = row["state"]
        self._add_evidence(memory_id, item, now)
        new_state, note = rules.next_state(
            current, self._evidence_objects(memory_id)
        )
        if new_state == "established" and row["key"] is not None:
            conflict = self._find_conflict(row["key"], row["value"], memory_id)
            if conflict is not None:
                new_state = "verifiable"
                note = self._conflict_note(conflict)
        self._store.run(
            "MATCH (m:Memory {id: $id}) SET m.state = $state, m.updated_at = $at",
            {"id": memory_id, "state": new_state, "at": now},
        )
        if new_state != current:
            self._add_transition(memory_id, current, new_state, note, now)
        return current, new_state, note

    # ------------------------------------------------------------- writes

    def remember(
        self,
        text: str,
        state: str = "assumption",
        evidence: list[dict] | None = None,
        subject: str | None = None,
        predicate: str | None = None,
        value: str | None = None,
        derived_from: list[str] | None = None,
        supersedes: str | None = None,
        reason: str | None = None,
    ) -> dict:
        """Store a memory, or count a repetition of one already known."""
        if not isinstance(text, str) or not text.strip():
            raise rules.RuleError("text must be a non-empty string")
        parts = (subject, predicate, value)
        given = [part is not None for part in parts]
        if any(given) and not all(given):
            raise rules.RuleError(
                "subject, predicate and value must be given together"
            )
        if all(given) and not all(isinstance(part, str) for part in parts):
            raise rules.RuleError(
                "subject, predicate and value must be strings"
            )

        items = [rules.Evidence.from_dict(item) for item in (evidence or [])]
        sources = list(derived_from or [])
        now = self._now()
        norm = rules.normalize(text)

        with self._store.transaction():
            existing = self._store.one(
                "MATCH (m:Memory {norm: $norm}) WHERE m.superseded = false "
                f"RETURN {_MEMORY_RETURN} ORDER BY m.id LIMIT 1",
                {"norm": norm},
            )
            if existing is not None:
                if supersedes is not None:
                    raise rules.RuleError(
                        f"{existing['id']} already holds this text; "
                        "a repeated memory cannot supersede another"
                    )
                rules.check_repeat(existing["state"], state)
                seen = int(existing["seen"]) + 1
                self._store.run(
                    "MATCH (m:Memory {id: $id}) "
                    "SET m.seen = $seen, m.updated_at = $at",
                    {"id": existing["id"], "seen": seen, "at": now},
                )
                current_state = existing["state"]
                for item in items:
                    _, current_state, _ = self._attach_one(existing, item, now)
                    existing["state"] = current_state
                note = f"seen {seen} times; state is {current_state}"
                memory = self._memory_dict(
                    self._load_row(existing["id"]), self._grounded()
                )
                return {"memory": memory, "created": False, "note": note}

            if sources:
                self._validate_sources(sources)
            new_id = self._store.next_id("m")
            if sources and rules.would_cycle(
                self._sources_of(), new_id, sources
            ):
                raise rules.RuleError(
                    f"derived_from would make {new_id} depend on itself"
                )

            final_state, note = rules.initial_state(state, items, sources)

            key = None
            if subject is not None:
                key = (
                    rules.normalize(subject)
                    + " | "
                    + rules.normalize(predicate)
                )

            if (
                key is not None
                and final_state == "established"
                and supersedes is None
            ):
                conflict = self._find_conflict(key, value)
                if conflict is not None:
                    final_state = "verifiable"
                    note = self._conflict_note(conflict)

            target = None
            if supersedes is not None:
                target = self._load_row(supersedes)
                if target["superseded"]:
                    raise rules.RuleError(
                        f"memory is superseded: {supersedes}"
                    )
                if final_state != "established":
                    raise rules.RuleError(
                        "only an established memory can supersede another"
                    )
                if not isinstance(reason, str) or not reason.strip():
                    raise rules.RuleError(
                        "a reason is required to supersede a memory"
                    )

            self._store.run(
                "CREATE (:Memory {id: $id, text: $text, norm: $norm, "
                "state: $state, seen: 1, subject: $subject, "
                "predicate: $predicate, value: $value, key: $key, "
                "superseded: false, created_at: $at, updated_at: $at})",
                {
                    "id": new_id,
                    "text": text,
                    "norm": norm,
                    "state": final_state,
                    "subject": subject,
                    "predicate": predicate,
                    "value": value,
                    "key": key,
                    "at": now,
                },
            )
            for item in items:
                self._add_evidence(new_id, item, now)
            for source in sources:
                self._store.run(
                    "MATCH (n:Memory {id: $id}), (s:Memory {id: $src}) "
                    "CREATE (n)-[:DERIVED_FROM]->(s)",
                    {"id": new_id, "src": source},
                )
            if target is not None:
                self._store.run(
                    "MATCH (m:Memory {id: $id}) "
                    "SET m.superseded = true, m.updated_at = $at",
                    {"id": supersedes, "at": now},
                )
                self._store.run(
                    "MATCH (n:Memory {id: $new_id}), (o:Memory {id: $old_id}) "
                    "CREATE (n)-[:SUPERSEDES {reason: $reason, at: $at}]->(o)",
                    {
                        "new_id": new_id,
                        "old_id": supersedes,
                        "reason": reason,
                        "at": now,
                    },
                )
                self._add_transition(
                    supersedes,
                    target["state"],
                    target["state"],
                    f"superseded by {new_id}: {reason}",
                    now,
                )
            self._add_transition(new_id, "none", final_state, note, now)
            if target is not None:
                note = f"{note}; supersedes {supersedes} ({reason})"
            memory = self._memory_dict(self._load_row(new_id), self._grounded())
            return {"memory": memory, "created": True, "note": note}

    def attach_evidence(self, memory_id: str, evidence: dict) -> dict:
        """Attach one evidence item to an existing memory."""
        item = rules.Evidence.from_dict(evidence)
        now = self._now()
        with self._store.transaction():
            row = self._load_row(memory_id)
            if row["superseded"]:
                raise rules.RuleError(f"memory is superseded: {memory_id}")
            old_state, _, note = self._attach_one(row, item, now)
            memory = self._memory_dict(
                self._load_row(memory_id), self._grounded()
            )
        return {"memory": memory, "old_state": old_state, "note": note}

    # -------------------------------------------------------------- reads

    def check(self, subject: str, predicate: str, value: str) -> dict:
        """Answer a keyed claim from the stored memories and record it."""
        key = rules.normalize(subject) + " | " + rules.normalize(predicate)
        now = self._now()
        with self._store.transaction():
            grounded = self._grounded()
            rows = self._store.rows(
                "MATCH (m:Memory {key: $key}) RETURN m.id AS id, "
                "m.value AS value, m.state AS state, "
                "m.superseded AS superseded",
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

            check_id = self._store.next_id("c")
            self._store.run(
                "CREATE (:Check {id: $id, subject: $subject, "
                "predicate: $predicate, value: $value, verdict: $verdict, "
                "reason: $reason, at: $at})",
                {
                    "id": check_id,
                    "subject": subject,
                    "predicate": predicate,
                    "value": value,
                    "verdict": verdict,
                    "reason": reason,
                    "at": now,
                },
            )
            for cited_id in cited_ids:
                self._store.run(
                    "MATCH (c:Check {id: $check}), (m:Memory {id: $memory}) "
                    "CREATE (c)-[:CITES]->(m)",
                    {"check": check_id, "memory": cited_id},
                )

            cited = []
            for cited_id in cited_ids:
                entry = self._memory_dict(
                    self._load_row(cited_id), grounded
                )
                entry["evidence"] = [
                    {
                        "kind": item["kind"],
                        "ref": item["ref"],
                        "excerpt": item["excerpt"],
                        "supports": item["supports"],
                    }
                    for item in self._evidence_rows(cited_id)
                ]
                cited.append(entry)

        return {
            "check_id": check_id,
            "verdict": verdict,
            "reason": reason,
            "cited": cited,
        }

    def recall(
        self, query: str, limit: int = 10, include_superseded: bool = False
    ) -> list[dict]:
        """Full-text search over memory text."""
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
        rows = self._store.rows(
            "MATCH (m:Memory) "
            f"SEARCH m IN (FULLTEXT INDEX memory_text FOR $q LIMIT $k) "
            f"SCORE AS score {where}"
            f"RETURN {_MEMORY_RETURN}, score",
            {"q": cleaned, "k": limit},
        )
        rows.sort(
            key=lambda row: (-float(row["score"]), _num_id(row["id"]))
        )
        grounded = self._grounded()
        results = []
        for row in rows:
            entry = self._memory_dict(row, grounded)
            entry["score"] = float(row["score"])
            entry["fact"] = entry["grounded"] and not entry["superseded"]
            results.append(entry)
        return results

    def explain(self, memory_id: str) -> dict:
        """Everything stored about one memory."""
        row = self._load_row(memory_id)
        grounded = self._grounded()

        evidence = [
            {
                "id": item["id"],
                "kind": item["kind"],
                "ref": item["ref"],
                "excerpt": item["excerpt"],
                "supports": item["supports"],
                "added_at": item["added_at"],
            }
            for item in self._evidence_rows(memory_id)
        ]
        history = self._store.rows(
            "MATCH (t:Transition)-[:OF]->(:Memory {id: $id}) "
            "RETURN t.seq AS seq, t.from_state AS from_state, "
            "t.to_state AS to_state, t.reason AS reason, t.at AS at "
            "ORDER BY t.seq",
            {"id": memory_id},
        )
        sources = self._store.rows(
            f"MATCH (:Memory {{id: $id}})-[:DERIVED_FROM]->(m:Memory) "
            f"RETURN {_MEMORY_RETURN}",
            {"id": memory_id},
        )
        dependents = self._store.rows(
            f"MATCH (m:Memory)-[:DERIVED_FROM]->(:Memory {{id: $id}}) "
            f"RETURN {_MEMORY_RETURN}",
            {"id": memory_id},
        )
        supersedes = self._store.one(
            f"MATCH (:Memory {{id: $id}})-[:SUPERSEDES]->(m:Memory) "
            f"RETURN {_MEMORY_RETURN}",
            {"id": memory_id},
        )
        superseded_by = self._store.one(
            f"MATCH (m:Memory)-[:SUPERSEDES]->(:Memory {{id: $id}}) "
            f"RETURN {_MEMORY_RETURN}",
            {"id": memory_id},
        )
        checks = self._store.rows(
            "MATCH (c:Check)-[:CITES]->(:Memory {id: $id}) "
            "RETURN c.id AS check_id, c.verdict AS verdict, "
            "c.value AS value, c.at AS at",
            {"id": memory_id},
        )
        checks.sort(key=lambda item: _num_id(item["check_id"]))

        for collection in (sources, dependents):
            collection.sort(key=lambda item: _num_id(item["id"]))

        return {
            "memory": self._memory_dict(row, grounded),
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
                self._memory_dict(item, grounded) for item in sources
            ],
            "dependents": [
                self._memory_dict(item, grounded) for item in dependents
            ],
            "supersedes": (
                self._memory_dict(supersedes, grounded)
                if supersedes is not None
                else None
            ),
            "superseded_by": (
                self._memory_dict(superseded_by, grounded)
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

    def facts(self) -> list[dict]:
        """Every grounded, live memory, in numeric id order."""
        grounded = self._grounded()
        rows = self._store.rows(
            f"MATCH (m:Memory) WHERE m.superseded = false "
            f"RETURN {_MEMORY_RETURN}"
        )
        result = [
            self._memory_dict(row, grounded)
            for row in rows
        ]
        result = [entry for entry in result if entry["grounded"]]
        result.sort(key=lambda entry: _num_id(entry["id"]))
        return result

    def close(self) -> None:
        self._store.close()
