"""The say-time gate: flag claims in an agent's finished reply that the
memory contradicts.

Reads the agent's final reply and, for every sentence that names a
remembered subject together with a value that memory does not hold,
produces a :class:`Finding`. A Claude Code ``Stop`` hook
(:mod:`lmnl.hook_stop`) runs this on every reply so that the agent can be
asked to correct itself before the conversation ends.

No model is involved anywhere: it is deterministic word matching against
the memory graph, using only the standard library.

Limits (part of the design):

- It only knows keyed memories (subject / predicate / value). Unkeyed
  memories can never be checked.
- It only catches a wrong value when that value is one memory already
  knows for the same key (an alternative or superseded value, or an
  assumption). If the sentence states a value memory has never stored,
  nothing is said.
- It does not understand paraphrase. A subject is mentioned only when
  every subject token (length >= 2, stopwords dropped, plain plurals
  allowed) appears as a token in the sentence, and a value is asserted
  only when its first token appears in the sentence.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass

from . import rules
from .store import Store

# Words never meaningful as subject/value tokens in this gate.
_STOPWORDS = frozenset(
    "a an the is are was were be been of to in on for with and or at by "
    "from as it its this that these those our your their we you they".split()
)

# Text tokens expanded before matching (e.g. "db" for "database").
_ABBREV = {"db": "database", "dbs": "databases"}

# A negation immediately before the first token of an asserted value
# cancels the assertion.
_NEGATION = frozenset("not no never isnt isn't nor".split())

# Split sentences on . ! ? ; only when followed by whitespace or end of
# text (so "5.7", "payments.db", "adr-007.md" stay whole); newlines
# always split.
_SENTENCES = re.compile(r"(?<=[.!?;])(?=\s|$)|\n")


@dataclass(frozen=True)
class KeyValue:
    memory_id: str
    value: str
    state: str
    grounded: bool
    superseded: bool
    refs: tuple[str, ...]  # evidence refs of SUPPORTED_BY evidence, sorted


@dataclass(frozen=True)
class Key:
    subject: str
    predicate: str
    values: tuple[KeyValue, ...]


@dataclass(frozen=True)
class Finding:
    verdict: str  # "CONTRADICTED" or "UNGROUNDED"
    sentence: str  # the original sentence, stripped
    subject: str
    asserted: str  # the value the sentence asserts
    holds: str | None  # the value memory holds as grounded and live, if any
    memory_id: str  # the memory behind `holds`, or the ungrounded memory for UNGROUNDED
    refs: tuple[str, ...]
    message: str  # one line, e.g. 'says "MySQL 8" for payments database, but memory holds "Postgres 16" (m-1, docs/adr-007.md)'


def _num_id(identifier: str) -> tuple[str, int]:
    """Sort key for ids like ``m-2`` so ``m-2`` sorts before ``m-10``."""
    prefix, _, number = str(identifier).partition("-")
    try:
        return (prefix, int(number))
    except ValueError:
        return (str(identifier), 0)


def tokens(s: str) -> list[str]:
    """Normalize ``s``, split on any non-alphanumeric character, keep
    tokens of length >= 2, drop stopwords."""
    out = []
    for tok in re.split(r"[^a-z0-9]+", rules.normalize(s)):
        if len(tok) >= 2 and tok not in _STOPWORDS:
            out.append(tok)
    return out


def subject_tokens(s: str) -> list[str]:
    """Like :func:`tokens`, but single digits are kept too, so that the
    "5" in "service 5 database" is part of the subject."""
    out = []
    for tok in re.split(r"[^a-z0-9]+", rules.normalize(s)):
        if (len(tok) >= 2 or tok.isdigit()) and tok not in _STOPWORDS:
            out.append(tok)
    return out


def _token_matches(memory_tok: str, text_tok: str) -> bool:
    """Plain plural matching only: equal, or one side is the other plus
    ``s`` or ``es``."""
    if memory_tok == text_tok:
        return True
    if text_tok == memory_tok + "s" or text_tok == memory_tok + "es":
        return True
    if memory_tok == text_tok + "s" or memory_tok == text_tok + "es":
        return True
    return False


def _strip_fences(text: str) -> str:
    """Remove lines inside fenced code blocks (between ``` or ~~~ markers).

    A line with an opening and a closing fence on the same line does not
    toggle; an unclosed fence at the end of the text is scanned as normal
    text."""
    lines = text.splitlines()
    ranges: list[tuple[int, int]] = []
    in_fence = False
    fence_start = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = stripped[:3]
            if marker in stripped[3:]:
                continue  # opening and closing on the same line: no toggle
            if not in_fence:
                in_fence = True
                fence_start = i
            else:
                in_fence = False
                ranges.append((fence_start + 1, i))
    return "\n".join(
        line
        for i, line in enumerate(lines)
        if not any(start <= i < end for start, end in ranges)
    )


def _split_sentences(text: str) -> list[str]:
    """Split into sentences on ``.``/``!``/``?``/``;`` and newlines."""
    out = []
    for part in _SENTENCES.split(text):
        part = part.strip().rstrip(".!?;").strip()
        if part:
            out.append(part)
    return out


def _asserts_value(value: str, sent_tokens: list[str], sentence: str) -> bool:
    """True if the sentence asserts ``value``: the first token of the
    value matches a sentence token (not immediately after a negation),
    and (when the value carries digits such as a version) those digits
    also appear in the sentence or no other number appears in the
    sentence. Digits come from ``re.findall(r"\\d+", rules.normalize(s))``,
    so single-digit versions (``8``, ``5.7``) count."""
    v_tokens = tokens(value)
    if not v_tokens:
        return False
    first = v_tokens[0]
    if not any(
        _token_matches(first, t) and not (i > 0 and sent_tokens[i - 1] in _NEGATION)
        for i, t in enumerate(sent_tokens)
    ):
        return False
    v_digits = re.findall(r"\d+", rules.normalize(value))
    sent_numbers = re.findall(r"\d+", rules.normalize(sentence))
    if not v_digits:
        return True
    if all(d in sent_numbers for d in v_digits):
        return True
    return not (set(sent_numbers) - set(v_digits))


def load_keys(store: Store) -> list[Key]:
    """Read every memory that has a non-null key and group them by key.

    Grounding matches :mod:`lmnl.memory` exactly: every memory's
    ``(state, derived_from ids, superseded)`` is loaded, with the state
    ``"superseded"`` passed for superseded memories, and
    ``rules.grounded_map`` decides the ground truth.
    """
    rows = store.rows(
        "MATCH (m:Memory) WHERE m.key IS NOT NULL "
        "RETURN m.id AS id, m.key AS key, m.value AS value, "
        "m.state AS state, m.superseded AS superseded"
    )
    refs_rows = store.rows(
        "MATCH (m:Memory) WHERE m.key IS NOT NULL "
        "MATCH (m)-[:SUPPORTED_BY]->(e:Evidence) "
        "RETURN m.id AS id, e.ref AS ref"
    )
    refs_by_id: dict[str, list[str]] = {}
    for row in refs_rows:
        refs_by_id.setdefault(row["id"], []).append(row["ref"])

    ground_rows = store.rows(
        "MATCH (m:Memory) OPTIONAL MATCH (m)-[:DERIVED_FROM]->(s:Memory) "
        "RETURN m.id AS id, m.state AS state, m.superseded AS superseded, "
        "collect(s.id) AS sources"
    )
    memories: dict[str, tuple[str, list[str]]] = {}
    for row in ground_rows:
        state = "superseded" if row["superseded"] else row["state"]
        memories[row["id"]] = (state, list(row["sources"] or ()))
    grounded = rules.grounded_map(memories)

    groups: dict[str, list[KeyValue]] = {}
    for row in rows:
        key = row["key"]
        assert " | " in key, f"malformed key: {key!r}"
        subject, predicate = key.split(" | ", 1)
        refs = tuple(sorted(refs_by_id.get(row["id"], ())))
        groups.setdefault(key, []).append(
            KeyValue(
                memory_id=row["id"],
                value=row["value"],
                state=row["state"],
                grounded=grounded.get(row["id"], False),
                superseded=bool(row["superseded"]),
                refs=refs,
            )
        )
    keys = KeyList()
    for key in sorted(groups):
        subject, predicate = key.split(" | ", 1)
        values = tuple(sorted(groups[key], key=lambda v: _num_id(v.memory_id)))
        keys.append(Key(subject=subject, predicate=predicate, values=values))
    return keys


class KeyList(list):
    """List of keys returned by ``load_keys``; carries a lazily built
    subject-token index so repeated ``scan`` calls skip the full loop."""

    _index: "_KeyIndex | None" = None
    _snapshot: tuple = ()


class _KeyIndex:
    """Inverted index: one anchor subject token per key -> key positions.
    Keys with no subject tokens match every sentence and are always
    candidates."""

    def __init__(self, keys: list[Key]):
        self.by_anchor: dict[str, list[int]] = {}
        self.always: list[int] = []
        self.subject_tokens: list[list[str]] = []
        freq: dict[str, int] = {}
        for key in keys:
            toks = subject_tokens(key.subject)
            self.subject_tokens.append(toks)
            for t in set(toks):
                freq[t] = freq.get(t, 0) + 1
        for i, toks in enumerate(self.subject_tokens):
            if not toks:
                self.always.append(i)
            else:
                # Rarest token as anchor keeps buckets small.
                anchor = min(toks, key=lambda t: (freq[t], -len(t)))
                self.by_anchor.setdefault(anchor, []).append(i)

    def candidates(self, sent_set: set[str]) -> list[int]:
        found = set(self.always)
        get = self.by_anchor.get
        for t in sent_set:
            # every memory token m with _token_matches(m, t)
            variants = [t, t + "s", t + "es"]
            if t.endswith("s"):
                variants.append(t[:-1])
            if t.endswith("es"):
                variants.append(t[:-2])
            for m in variants:
                hit = get(m)
                if hit:
                    found.update(hit)
        return sorted(found)


_last_plain: tuple[tuple, _KeyIndex] | None = None


def _index_for(keys: list[Key]) -> _KeyIndex:
    global _last_plain
    if isinstance(keys, KeyList):
        if keys._index is None or keys._snapshot != tuple(keys):
            keys._snapshot = tuple(keys)
            keys._index = _KeyIndex(keys)
        return keys._index
    if _last_plain is not None and _last_plain[0] == tuple(keys):
        return _last_plain[1]
    index = _KeyIndex(keys)
    _last_plain = (tuple(keys), index)
    return index


def _mentions_tokens(subject_tokens: list[str], sent_tokens) -> bool:
    """True if every subject token matches some token in ``sent_tokens``."""
    return all(
        any(_token_matches(st, t) for t in sent_tokens) for st in subject_tokens
    )


def _sentence_mentions(subject: str, sent_tokens: set[str]) -> bool:
    """True if every subject token matches some token in the sentence."""
    return _mentions_tokens(subject_tokens(subject), sent_tokens)


def _without_value(sent_tokens: list[str], value: str) -> list[str]:
    """The sentence token multiset with the value's tokens removed, once
    per occurrence (exact match preferred, then plain plural match)."""
    rest = list(sent_tokens)
    for vt in subject_tokens(value):
        vt = _ABBREV.get(vt, vt)
        if vt in rest:
            rest.remove(vt)
            continue
        for j, t in enumerate(rest):
            if _token_matches(vt, t):
                del rest[j]
                break
    return rest


def _subject_in_sentence(
    subject_tokens: list[str], sent_tokens: list[str], value: str
) -> bool:
    """True if the sentence talks about the subject using words other
    than those that belong to ``value``."""
    return _mentions_tokens(subject_tokens, set(_without_value(sent_tokens, value)))


def scan(text: str, keys: list[Key]) -> list[Finding]:
    """Scan ``text`` against the keyed memories and return findings in
    text order, deduplicated."""
    text = _split_sentences(_strip_fences(text))
    findings: list[Finding] = []
    index = _index_for(keys)
    for sentence in text:
        if not sentence:
            continue
        # Text tokens are expanded with ABBREV before matching.
        sent_tokens = [_ABBREV.get(t, t) for t in tokens(sentence)]
        # Subject matching also sees single digits.
        subj_sent = [_ABBREV.get(t, t) for t in subject_tokens(sentence)]
        sent_set = set(subj_sent)
        for ki in index.candidates(sent_set):
            key = keys[ki]
            subj = index.subject_tokens[ki]
            # Cheap necessary test: removing value tokens only shrinks
            # the sentence, so no match here means no match anywhere.
            if not _mentions_tokens(subj, sent_set):
                continue
            live_grounded = [v for v in key.values if v.grounded and not v.superseded]
            if any(
                _asserts_value(v.value, sent_tokens, sentence)
                and _subject_in_sentence(subj, subj_sent, v.value)
                for v in live_grounded
            ):
                continue
            for value in key.values:
                if value.grounded and not value.superseded:
                    continue
                if not _asserts_value(value.value, sent_tokens, sentence):
                    continue
                if not _subject_in_sentence(subj, subj_sent, value.value):
                    continue
                if live_grounded:
                    held = live_grounded[0]
                    finding = Finding(
                        verdict="CONTRADICTED",
                        sentence=sentence,
                        subject=key.subject,
                        asserted=value.value,
                        holds=held.value,
                        memory_id=held.memory_id,
                        refs=held.refs,
                        message=_contradicted_message(
                            value.value, key.subject, held.value, held.memory_id, held.refs
                        ),
                    )
                else:
                    finding = Finding(
                        verdict="UNGROUNDED",
                        sentence=sentence,
                        subject=key.subject,
                        asserted=value.value,
                        holds=None,
                        memory_id=value.memory_id,
                        refs=(),
                        message=_ungrounded_message(value.value, key.subject, value.memory_id),
                    )
                if finding not in findings:
                    findings.append(finding)
    return findings


def _contradicted_message(
    asserted: str,
    subject: str,
    holds: str,
    memory_id: str,
    refs: tuple[str, ...],
) -> str:
    if refs:
        tail = f"({memory_id}, {', '.join(refs)})"
    else:
        tail = f"({memory_id})"
    return f'says "{asserted}" for {subject}, but memory holds "{holds}" {tail}'


def _ungrounded_message(asserted: str, subject: str, memory_id: str) -> str:
    return (
        f'says "{asserted}" for {subject}, but memory holds no grounded '
        f"value for it ({memory_id})"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lmnl.gate", description="Flag claims in text that memory contradicts."
    )
    parser.add_argument("--db", required=True, help="path to the Relate store")
    parser.add_argument("--text", help="text to scan")
    parser.add_argument("--file", help="path to a file to scan")
    args = parser.parse_args(argv)
    if args.text is None and args.file is None:
        parser.error("one of --text or --file is required")
    if args.text is not None:
        text = args.text
    else:
        from pathlib import Path

        text = Path(args.file).read_text(encoding="utf-8")
    store = Store(args.db, read_only=True)
    try:
        keys = load_keys(store)
    finally:
        store.close()
    findings = scan(text, keys)
    for finding in findings:
        print(finding.message)
    return 1 if any(f.verdict == "CONTRADICTED" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
