"""Relate-backed memory with the phase-2 verification rules on top.

``Memory`` stores every memory, its evidence, its history and its checks in
a Relate graph, and asks the pure functions in :mod:`lmnl.rules` what state
each memory is in and what a check returns.

Thread rule: a ``Memory`` (and the Relate connection inside it) is bound to
the thread that created it. Calling a method from another thread raises
``relate.ProgrammingError``. Create one ``Memory`` per thread.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

from . import rules, tools
from .store import Store
from .tools import (
    _MEMORY_RETURN,
    _evidence_rows,
    _grounded,
    _load_row,
    _memory_dict,
    _num_id,
)


def _normalize_quote(text: str) -> str:
    """Casefold, collapse whitespace runs, strip, and drop Markdown
    emphasis characters, so emphasis does not break an exact quote."""
    text = re.sub(r"\s+", " ", text.casefold())
    text = re.sub(r"[*_`]", "", text)
    return text.strip()


# Control characters (including \n, \r, \t) and Unicode line separators.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _squash(text: str) -> str:
    """Casefold and drop everything but letters and digits, so a value
    cannot hide in a title behind spacing or punctuation."""
    return re.sub(r"[\W_]+", "", text.casefold())


_TOKEN = re.compile(r"[a-z0-9]+")
_DIGITS = re.compile(r"\d+")

# A quoted excerpt has to be at least this many characters long and carry
# at least this many alphanumeric characters to be a usable quote.
_MIN_EXCERPT_LENGTH = 12
_MIN_EXCERPT_ALPHANUMERIC = 2

# A cited document larger than this is refused unread.
_MAX_CITED_BYTES = 5_000_000


def _token_matches(value_token: str, excerpt_token: str) -> bool:
    """True when an excerpt token speaks about a value token.

    Equal tokens match; a plural in either direction matches; and when
    the value token has four or more characters the excerpt token may
    start with it (``postgres`` speaks about ``postgresql``).
    """
    if value_token == excerpt_token:
        return True
    for left, right in (
        (value_token, excerpt_token),
        (excerpt_token, value_token),
    ):
        if (
            left + "s" == right
            or left + "es" == right
            or right + "s" == left
            or right + "es" == left
        ):
            return True
    return len(value_token) >= 4 and excerpt_token.startswith(value_token)


def _excerpt_mentions(value: str, excerpt: str) -> bool:
    """True when an excerpt speaks about the value being claimed.

    The value's first token must match some excerpt token, and every
    digit run in the value must also appear as a digit run in the
    excerpt.
    """
    value_tokens = _TOKEN.findall(value.casefold())
    excerpt_tokens = _TOKEN.findall(excerpt.casefold())
    if not value_tokens or not any(
        _token_matches(value_tokens[0], token) for token in excerpt_tokens
    ):
        return False
    value_digits = _DIGITS.findall(value)
    excerpt_digits = _DIGITS.findall(excerpt)
    return all(digit in excerpt_digits for digit in value_digits)


class Memory:
    """A Relate-backed LMNL memory.

    Use it only from the thread that constructed it.
    """

    def __init__(
        self, path: str, clock=None, docs_root: str | Path | None = None
    ) -> None:
        self._store = Store(path)
        self._clock = clock
        self._docs_root = Path(docs_root).resolve() if docs_root is not None else None

    # ------------------------------------------------------------- helpers

    def _now(self) -> str:
        if self._clock is not None:
            return self._clock()
        return datetime.now(timezone.utc).isoformat()

    def _verify_documents(
        self, evidence: list[rules.Evidence], now: str, value: str | None = None
    ) -> list[tuple[rules.Evidence, dict]]:
        """Verify document evidence against the docs root, if one is set.

        Returns one ``(evidence, extra)`` pair per evidence item: the extra
        properties to store on the evidence node (the canonical relative
        ``ref``, ``verified_at`` and ``digest``) for verified document
        evidence, an empty dict for anything else. Raises ``RuleError`` when
        any document evidence fails; nothing has been written when this
        raises."""
        results: list[tuple[rules.Evidence, dict]] = []
        for item in evidence:
            if self._docs_root is None or item.kind != "document":
                results.append((item, {}))
                continue
            ref = item.ref
            if "\x00" in ref or ":" in ref or Path(ref).is_absolute():
                raise rules.RuleError(
                    f"document evidence must be a file inside the docs root: {ref}"
                )
            try:
                path = (self._docs_root / ref).resolve()
                inside = path.is_relative_to(self._docs_root)
            except (OSError, ValueError):
                raise rules.RuleError(
                    f"document evidence must be a file inside the docs root: {ref}"
                ) from None
            if not inside:
                raise rules.RuleError(
                    f"document evidence must be a file inside the docs root: {ref}"
                )
            if not path.is_file():
                raise rules.RuleError(f"cited document not found: {ref}")
            if path.stat().st_size > _MAX_CITED_BYTES:
                raise rules.RuleError(f"cited document too large: {ref}")
            data = path.read_bytes()
            if b"\x00" in data:
                raise rules.RuleError(f"cited document is not text: {ref}")
            text = data.decode("utf-8", errors="replace")
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            normalized = _normalize_quote(item.excerpt)
            alnum = re.sub(r"[^a-z0-9]", "", normalized)
            if (
                len(normalized) < _MIN_EXCERPT_LENGTH
                or len(alnum) < _MIN_EXCERPT_ALPHANUMERIC
            ):
                raise rules.RuleError(
                    f"document evidence needs an excerpt quoted from {ref}"
                )
            if normalized not in _normalize_quote(text):
                raise rules.RuleError(
                    f'excerpt not found in {ref}: "{item.excerpt[:80]}"'
                )
            extra = {
                "ref": path.relative_to(self._docs_root).as_posix(),
                "verified_at": now,
                "digest": digest,
            }
            results.append((item, extra))

        if self._docs_root is not None and value is not None:
            supporting = [
                item
                for item, _ in results
                if item.kind == "document" and item.supports
            ]
            if supporting and not any(
                _excerpt_mentions(value, item.excerpt) for item in supporting
            ):
                raise rules.RuleError(
                    f'no cited excerpt mentions the value "{value}"'
                )
        return results

    # The read paths shared with the JSON CLI live in :mod:`lmnl.tools`;
    # these keep the same shape for the write-side methods below.

    def _grounded(self) -> dict[str, bool]:
        return tools._grounded(self._store)

    def _load_row(self, memory_id: str) -> dict:
        return tools._load_row(self._store, memory_id)

    def _memory_dict(self, row: dict, grounded: dict[str, bool]) -> dict:
        return tools._memory_dict(row, grounded)

    def _evidence_rows(self, memory_id: str) -> list[dict]:
        return tools._evidence_rows(self._store, memory_id)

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

    def _add_evidence(
        self, memory_id: str, item: rules.Evidence, now: str, extra: dict | None = None
    ) -> str:
        extra = extra or {}
        evidence_id = self._store.next_id("e")
        self._store.run(
            "CREATE (:Evidence {id: $id, kind: $kind, ref: $ref, "
            "excerpt: $excerpt, added_at: $at, verified_at: $verified_at, "
            "digest: $digest})",
            {
                "id": evidence_id,
                "kind": item.kind,
                "ref": extra.get("ref") or item.ref,
                "excerpt": item.excerpt,
                "at": now,
                "verified_at": extra.get("verified_at"),
                "digest": extra.get("digest"),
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
        self, row: dict, item: rules.Evidence, now: str, extra: dict | None = None
    ) -> tuple[str, str, str]:
        """Attach one evidence item to `row`, returning (old, new, note)."""
        memory_id = row["id"]
        current = row["state"]
        self._add_evidence(memory_id, item, now, extra)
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
        title: str | None = None,
    ) -> dict:
        """Store a memory, or count a repetition of one already known."""
        if not isinstance(text, str) or not text.strip():
            raise rules.RuleError("text must be a non-empty string")
        for name, label in (
            ("title", title),
            ("subject", subject),
            ("predicate", predicate),
        ):
            if isinstance(label, str) and _CONTROL.search(label):
                raise rules.RuleError(
                    f"{name} must not contain control characters or line breaks"
                )
        if title is not None:
            title = title.strip()
            if not title:
                title = None
            if title is not None:
                if len(title) > 80:
                    raise rules.RuleError("title must be at most 80 characters")
                value_key = _squash(value) if isinstance(value, str) else ""
                if value_key and value_key in _squash(title):
                    raise rules.RuleError(
                        "title must describe the memory, not state its value"
                    )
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
        extras = self._verify_documents(items, now, value=value)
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
                if title is not None:
                    self._store.run(
                        "MATCH (m:Memory {id: $id}) "
                        "SET m.seen = $seen, m.updated_at = $at, m.title = $title",
                        {"id": existing["id"], "seen": seen, "at": now, "title": title},
                    )
                else:
                    self._store.run(
                        "MATCH (m:Memory {id: $id}) "
                        "SET m.seen = $seen, m.updated_at = $at",
                        {"id": existing["id"], "seen": seen, "at": now},
                    )
                current_state = existing["state"]
                for item, extra in extras:
                    _, current_state, _ = self._attach_one(existing, item, now, extra)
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
                "superseded: false, created_at: $at, updated_at: $at, "
                "title: $title})",
                {
                    "id": new_id,
                    "text": text,
                    "norm": norm,
                    "state": final_state,
                    "subject": subject,
                    "predicate": predicate,
                    "value": value,
                    "key": key,
                    "title": title,
                    "at": now,
                },
            )
            for item, extra in extras:
                self._add_evidence(new_id, item, now, extra)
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
        row = self._load_row(memory_id)
        item, extra = self._verify_documents([item], now, value=row["value"])[0]
        with self._store.transaction():
            if row["superseded"]:
                raise rules.RuleError(f"memory is superseded: {memory_id}")
            old_state, _, note = self._attach_one(row, item, now, extra)
            memory = self._memory_dict(
                self._load_row(memory_id), self._grounded()
            )
        return {"memory": memory, "old_state": old_state, "note": note}

    # -------------------------------------------------------------- reads

    def check(self, subject: str, predicate: str, value: str) -> dict:
        """Answer a keyed claim from the stored memories and record it."""
        result = tools.check(self._store, subject, predicate, value)
        now = self._now()
        with self._store.transaction():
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
                    "verdict": result["verdict"],
                    "reason": result["reason"],
                    "at": now,
                },
            )
            for cited in result["cited"]:
                self._store.run(
                    "MATCH (c:Check {id: $check}), (m:Memory {id: $memory}) "
                    "CREATE (c)-[:CITES]->(m)",
                    {"check": check_id, "memory": cited["id"]},
                )
        result["check_id"] = check_id
        return result

    def recall(
        self, query: str, limit: int = 10, include_superseded: bool = False
    ) -> list[dict]:
        """Full-text search over memory text."""
        return tools.recall(
            self._store, query, limit=limit, include_superseded=include_superseded
        )["results"]

    def fuzzy_recall(
        self, query: str, limit: int = 10, include_superseded: bool = False
    ) -> list[dict]:
        """Typo- and partial-word-tolerant search over memory text."""
        return tools.fuzzy_recall(
            self._store, query, limit=limit, include_superseded=include_superseded
        )["results"]

    def explain(self, memory_id: str) -> dict:
        """Everything stored about one memory."""
        return tools.explain(self._store, memory_id)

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
