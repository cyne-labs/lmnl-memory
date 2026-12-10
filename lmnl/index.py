"""The memory index: a compact table of contents of what memory holds.

The index is injected at session start (see :mod:`lmnl.hook_session`) so
the agent knows what exists and can recall or check it precisely. It
deliberately contains no values: values injected at session start go stale
if a fact is superseded mid-session, and they would let the agent state
facts without calling ``check``. The index says *where* to look, never
*what* is true.
"""

from __future__ import annotations

import argparse
import re
import sys

from . import rules
from .store import Store

# Words of the untitled unkeyed memory text used as its label.
_UNKEYED_TITLE_WORDS = 8

# Longest label printed for any user-supplied text.
_LABEL_MAX = 80

# The header and the end-of-truncation note.
_HEADER_PREFIX = "LMNL memory index ({memories} memories, {facts} facts). "
_HEADER_SUFFIX = "Names only, no values: call check or recall before stating anything."
_MORE = "... and {n} more: use recall"
_NOTHING = "Nothing stored yet."


def _num_id(identifier: str) -> tuple[str, int]:
    """Sort key for ids like ``m-2`` so ``m-2`` sorts before ``m-10``."""
    prefix, _, number = str(identifier).partition("-")
    try:
        return (prefix, int(number))
    except ValueError:
        return (str(identifier), 0)


def _label(text: object) -> str:
    """Make user-supplied text safe to print in the index.

    Whitespace and control characters (newlines included) collapse to one
    space, so a label can never start a line of its own; ``"`` becomes
    ``'`` so it cannot close the quoted label early; the result is cut to
    80 characters with an ellipsis. The index is injected into prompts.
    """
    text = re.sub(r"[\s\x00-\x1f\x7f-\x9f]+", " ", str(text)).strip()
    text = text.replace('"', "'")
    if len(text) > _LABEL_MAX:
        text = text[: _LABEL_MAX - 1].rstrip() + "…"
    return text


def _unkeyed_label(text: str) -> str:
    """The first 8 words of ``text``, with an ellipsis if it is cut."""
    words = text.split()
    if len(words) <= _UNKEYED_TITLE_WORDS:
        return _label(" ".join(words))
    return _label(" ".join(words[:_UNKEYED_TITLE_WORDS]) + " …")


def _status(state: str, superseded: bool, grounded: bool) -> str:
    """The index status of a memory: ``fact``, ``superseded`` or the state."""
    if superseded:
        return "superseded"
    if grounded:
        return "fact"
    return state


def build_index(store: Store, limit: int = 60) -> str:
    """Build the index text for a (read-only) store.

    Groups keyed memories by subject (newest subject first), then by
    predicate; lists unkeyed memories one per line; never prints values or
    keyed memory text. Cap the lines after the header at ``limit``.
    """
    rows = store.rows(
        "MATCH (m:Memory) OPTIONAL MATCH (m)-[:DERIVED_FROM]->(s:Memory) "
        "RETURN m.id AS id, m.subject AS subject, m.predicate AS predicate, "
        "m.state AS state, m.superseded AS superseded, m.title AS title, "
        "m.text AS text, m.updated_at AS updated_at, collect(s.id) AS sources"
    )
    memories: dict[str, tuple[str, list[str]]] = {}
    for row in rows:
        state = "superseded" if row["superseded"] else row["state"]
        memories[row["id"]] = (state, list(row["sources"] or ()))
    grounded = rules.grounded_map(memories)

    # Group keyed memories by subject, then predicate.
    keyed: dict[str, dict[str, list[dict]]] = {}
    unkeyed: list[dict] = []
    for row in rows:
        if row["subject"] is not None:
            keyed.setdefault(row["subject"], {}).setdefault(row["predicate"], []).append(row)
        else:
            unkeyed.append(row)

    def subject_key(subject: str) -> str:
        """Most recent updated_at in the subject, newest first."""
        rows_in_subject = [
            row for values in keyed[subject].values() for row in values
        ]
        return max(row["updated_at"] for row in rows_in_subject)

    # Ties on updated_at fall back to the subject name, so the order is stable.
    subjects = sorted(sorted(keyed), key=subject_key, reverse=True)

    lines: list[str] = []
    for subject in subjects:
        # Order predicates by the smallest memory id in them.
        predicates = sorted(
            keyed[subject],
            key=lambda p: min(
                (_num_id(row["id"]),) for row in keyed[subject][p]
            ),
        )
        for predicate in predicates:
            entries = keyed[subject][predicate]
            # Facts first, then the others by id.
            entries.sort(
                key=lambda row: (
                    not (grounded.get(row["id"], False) and not row["superseded"]),
                    _num_id(row["id"]),
                )
            )
            parts = []
            for row in entries:
                part = f"{row['id']} {_status(row['state'], row['superseded'], grounded.get(row['id'], False))}"
                if row["title"] is not None:
                    part += f" \"{_label(row['title'])}\""
                parts.append(part)
            lines.append(
                f"{_label(subject)}: {_label(predicate)} ({'; '.join(parts)})"
            )

    for row in sorted(unkeyed, key=lambda row: _num_id(row["id"])):
        if row["superseded"]:
            continue
        label = _label(row["title"]) if row["title"] is not None else _unkeyed_label(row["text"])
        lines.append(
            f"unkeyed: {row['id']} "
            f"{_status(row['state'], row['superseded'], grounded.get(row['id'], False))} "
            f'"{label}"'
        )

    facts = sum(
        1
        for row in rows
        if not row["superseded"] and grounded.get(row["id"], False)
    )
    header = _HEADER_PREFIX.format(memories=len(rows), facts=facts) + _HEADER_SUFFIX
    if not lines:
        return header + "\n" + _NOTHING
    if len(lines) > limit:
        total = len(lines)
        lines = lines[:limit]
        lines.append(_MORE.format(n=total - limit))
    return header + "\n" + "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lmnl.index", description="Print the memory index: a table of contents of what memory holds."
    )
    parser.add_argument("--db", required=True, help="path to the Relate store")
    parser.add_argument(
        "--limit", type=int, default=60, help="maximum number of lines after the header"
    )
    args = parser.parse_args(argv)
    store = Store(args.db, read_only=True)
    try:
        print(build_index(store, args.limit))
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
