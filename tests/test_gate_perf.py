"""Equivalence and timing tests for the indexed gate.scan."""

from __future__ import annotations

import random
import time

from lmnl import gate
from lmnl.gate import Finding, Key, KeyValue

NOUNS = ["payment", "database", "queue", "cache", "service", "user", "index",
         "worker", "gateway", "cluster", "bus", "box", "church", "api", "db"]
MODS = ["primary", "backup", "billing", "search", "auth", "edge", "legacy"]
VALUES = ["Postgres 16", "MySQL 8", "Redis 7", "Kafka 3", "port 5432",
          "port 3306", "blue", "green", "enabled", "disabled", "3 replicas"]


def _subject_without(subject, sentence, value):
    """Independent restatement of the subject-from-value fix: drop the
    value's tokens from the sentence multiset (once per occurrence), then
    require every subject token to match a remaining token."""
    rest = [gate._ABBREV.get(t, t) for t in gate.subject_tokens(sentence)]
    for vt in gate.subject_tokens(value):
        vt = gate._ABBREV.get(vt, vt)
        hit = next((j for j, t in enumerate(rest) if t == vt), None)
        if hit is None:
            hit = next((j for j, t in enumerate(rest) if gate._token_matches(vt, t)), None)
        if hit is not None:
            del rest[hit]
    return all(any(gate._token_matches(st, t) for t in rest) for st in gate.subject_tokens(subject))


def _reference_scan(text, keys):
    """Copy of the pre-index scan (O(sentences x keys)) plus the
    subject-from-value fix."""
    text = gate._split_sentences(gate._strip_fences(text))
    findings = []
    for sentence in text:
        if not sentence:
            continue
        sent_tokens = [gate._ABBREV.get(t, t) for t in gate.tokens(sentence)]
        sent_set = {gate._ABBREV.get(t, t) for t in gate.subject_tokens(sentence)}
        for key in keys:
            if not gate._sentence_mentions(key.subject, sent_set):
                continue
            live_grounded = [v for v in key.values if v.grounded and not v.superseded]
            if any(gate._asserts_value(v.value, sent_tokens, sentence)
                   and _subject_without(key.subject, sentence, v.value)
                   for v in live_grounded):
                continue
            for value in key.values:
                if value.grounded and not value.superseded:
                    continue
                if not gate._asserts_value(value.value, sent_tokens, sentence):
                    continue
                if not _subject_without(key.subject, sentence, value.value):
                    continue
                if live_grounded:
                    held = live_grounded[0]
                    finding = Finding(
                        verdict="CONTRADICTED", sentence=sentence, subject=key.subject,
                        asserted=value.value, holds=held.value, memory_id=held.memory_id,
                        refs=held.refs,
                        message=gate._contradicted_message(
                            value.value, key.subject, held.value, held.memory_id, held.refs),
                    )
                else:
                    finding = Finding(
                        verdict="UNGROUNDED", sentence=sentence, subject=key.subject,
                        asserted=value.value, holds=None, memory_id=value.memory_id,
                        refs=(),
                        message=gate._ungrounded_message(value.value, key.subject, value.memory_id),
                    )
                if finding not in findings:
                    findings.append(finding)
    return findings


def _word(rng, plural_ok=True):
    w = rng.choice(NOUNS)
    if plural_ok and rng.random() < 0.3:
        w += "es" if w.endswith(("s", "x", "ch")) else "s"
    return w


def _subject(rng):
    n = rng.choice([1, 2, 2, 3])
    parts = [rng.choice(MODS) for _ in range(n - 1)] + [rng.choice(NOUNS)]
    rng.shuffle(parts)
    return " ".join(parts)


def _make_keys(rng, n, mid=0):
    groups = {}
    for _ in range(n):
        subj = _subject(rng)
        pred = rng.choice(["is", "uses"])
        groups.setdefault(f"{subj} | {pred}", [])
    keys = []
    for k in sorted(groups):
        subj, pred = k.split(" | ")
        vals = []
        for _ in range(rng.choice([1, 2, 3])):
            mid += 1
            vals.append(KeyValue(
                memory_id=f"m-{mid}", value=rng.choice(VALUES),
                state=rng.choice(["established", "assumption"]),
                grounded=rng.random() < 0.5, superseded=rng.random() < 0.2,
                refs=("docs/a.md",) if rng.random() < 0.5 else (),
            ))
        keys.append(Key(subject=subj, predicate=pred, values=tuple(vals)))
    return keys


def _sentence(rng, keys):
    key = rng.choice(keys)
    words = []
    for tok in key.subject.split():
        if rng.random() < 0.3:
            tok += "es" if tok.endswith(("s", "x", "ch")) else "s"
        elif rng.random() < 0.1 and tok.endswith("s"):
            tok = tok[:-1]
        words.append(tok)
    val = rng.choice(key.values).value if rng.random() < 0.8 else rng.choice(VALUES)
    return f"The {' '.join(words)} {rng.choice(['is', 'uses', 'runs'])} {val}."


def test_scan_equivalent_to_reference():
    rng = random.Random(1234)
    total = 0
    for case in range(400):
        keys = _make_keys(rng, rng.randint(1, 60))
        if case % 7 == 0:
            keys.append(Key(subject="", predicate="is", values=keys[0].values))
        if case % 5 == 0:
            keys = gate.KeyList(keys)
        text = " ".join(_sentence(rng, keys) for _ in range(rng.randint(1, 8)))
        if case % 11 == 0:
            text += "\nThe db is Redis 7."
        want = _reference_scan(text, keys)
        assert gate.scan(text, keys) == want, (case, text)
        total += len(want)
    assert total > 50


def test_scan_timing_5000_keys():
    rng = random.Random(99)
    keys = []
    for i in range(5000):
        keys.append(Key(
            subject=f"{rng.choice(MODS)} {rng.choice(NOUNS)} z{i}", predicate="is",
            values=(KeyValue(f"m-{i}", rng.choice(VALUES), "assumption", False, False, ()),),
        ))
    text = " ".join(_sentence(rng, keys) for _ in range(25))
    gate.scan(text, keys)  # builds index (cached on repeat calls)
    t0 = time.perf_counter()
    got = gate.scan(text, keys)
    ms = (time.perf_counter() - t0) * 1000
    print(f"\nscan 25 sentences x 5000 keys: {ms:.1f} ms")
    assert got == _reference_scan(text, keys)
    assert ms < 50, ms
