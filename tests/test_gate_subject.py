"""Subject matching must not use words that belong to the value."""

from __future__ import annotations

from lmnl import gate
from lmnl.gate import Key, KeyValue


def _key(subject, value, grounded=True, mid="m-1"):
    return Key(subject=subject, predicate="is",
               values=(KeyValue(mid, value, "established" if grounded else "assumption",
                                grounded, False, ()),))


def _store_keys():
    """service 5 database: grounded engine 5 plus assumption engine 3,
    among many "service N database" keys."""
    five = Key("service 5 database", "is", (
        KeyValue("m-6", "engine 5", "established", True, False, ()),
        KeyValue("m-7", "engine 3", "assumption", False, False, ())))
    others = [_key(f"service {n} database", "engine 9", mid=f"m-{100 + n}")
              for n in range(10, 60)]
    return gate.KeyList([five] + others)


def test_repro_no_finding_against_service_5():
    keys = _store_keys()
    got = gate.scan("The service 4242 database is engine 5.", keys)
    assert not any(f.memory_id == "m-6" for f in got)
    assert got == []


def test_true_positive_still_fires():
    keys = _store_keys()
    got = gate.scan("The service 5 database is engine 3.", keys)
    assert len(got) == 1
    assert got[0].verdict == "CONTRADICTED"
    assert got[0].asserted == "engine 3"
    assert got[0].holds == "engine 5"


def test_order_independent_subject():
    keys = [_key("payments database", "Postgres 16"),
            Key("payments database", "is", (
                KeyValue("m-1", "Postgres 16", "established", True, False, ()),
                KeyValue("m-2", "MySQL 8", "assumption", False, False, ())))]
    got = gate.scan("The payments service database is MySQL 8.", keys[1:])
    assert [f.verdict for f in got] == ["CONTRADICTED"]


def test_overlap_subject_word_also_in_value():
    keys = [Key("redis cache", "is", (
        KeyValue("m-1", "Redis 7", "established", True, False, ()),
        KeyValue("m-2", "cache cluster", "assumption", False, False, ())))]
    # Word "cache" said once: it is part of the value, not the subject.
    assert gate.scan("The redis is a cache cluster.", keys) == []
    # Said twice: one for the subject, one for the value.
    got = gate.scan("The redis cache is a cache cluster.", keys)
    assert len(got) == 1 and got[0].asserted == "cache cluster"


def test_ungrounded_path_uses_fix():
    keys = [_key("service 5 database", "engine 5", grounded=False)]
    assert gate.scan("The service 4242 database is engine 5.", keys) == []
    got = gate.scan("The service 5 database is engine 5.", keys)
    assert [f.verdict for f in got] == ["UNGROUNDED"]
