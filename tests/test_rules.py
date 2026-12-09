import pytest

from lmnl import (
    KeyedClaim,
    RuleError,
    Evidence,
    check_repeat,
    grounded_map,
    initial_state,
    next_state,
    normalize,
    tally,
    verdict,
    would_cycle,
)


def ev(kind, ref, supports, excerpt=""):
    return Evidence(kind=kind, ref=ref, supports=supports, excerpt=excerpt)


# --- normalize -------------------------------------------------------------


def test_normalize_case_whitespace_and_trailing_full_stop():
    assert normalize("  Postgres   16. ") == "postgres 16"


def test_normalize_only_one_trailing_full_stop_dropped():
    assert normalize("a..") == "a."


def test_normalize_plain():
    assert normalize("Hello   WORLD.") == "hello world"
    assert normalize("") == ""


# --- Evidence validation ---------------------------------------------------


def test_evidence_bad_kind():
    with pytest.raises(RuleError):
        ev("bogus", "ref", True).validate()
    with pytest.raises(RuleError):
        Evidence.from_dict({"kind": "bogus", "ref": "ref", "supports": True})


def test_evidence_empty_ref():
    with pytest.raises(RuleError):
        ev("document", "", True).validate()
    with pytest.raises(RuleError):
        Evidence.from_dict({"kind": "document", "ref": "", "supports": True})


def test_evidence_whitespace_ref():
    with pytest.raises(RuleError):
        ev("document", "   ", True).validate()
    with pytest.raises(RuleError):
        Evidence.from_dict({"kind": "document", "ref": "   ", "supports": True})


def test_evidence_from_dict_missing_key():
    for missing in ("kind", "ref", "supports"):
        d = {"kind": "document", "ref": "ref", "supports": True}
        del d[missing]
        with pytest.raises(RuleError):
            Evidence.from_dict(d)


def test_evidence_from_dict_with_excerpt():
    e = Evidence.from_dict(
        {"kind": "document", "ref": "docs/adr-007.md", "supports": True, "excerpt": "hi"}
    )
    assert e.excerpt == "hi"
    assert e.kind == "document"
    assert e.supports is True


# --- tally -----------------------------------------------------------------


def test_tally_counts_non_generated_only():
    assert tally([ev("document", "a", True)]) == (1, 0)
    assert tally([ev("document", "a", False)]) == (0, 1)
    assert tally([ev("document", "a", True), ev("observation", "b", False)]) == (1, 1)


def test_tally_ignores_generated_both_ways():
    assert tally([ev("generated", "a", True)]) == (0, 0)
    assert tally([ev("generated", "a", True), ev("generated", "b", False)]) == (0, 0)
    assert (
        tally(
            [
                ev("document", "a", True),
                ev("generated", "b", False),
                ev("generated", "c", True),
            ]
        )
        == (1, 0)
    )


# --- initial_state ---------------------------------------------------------


def test_initial_state_unknown_state_raises():
    with pytest.raises(RuleError):
        initial_state("bogus", [], [])


def test_initial_state_derived_without_sources_raises():
    with pytest.raises(RuleError):
        initial_state("derived", [], [])


def test_initial_state_sources_with_non_derived_raises():
    with pytest.raises(RuleError):
        initial_state("established", [], ["m1"])


def test_initial_state_created_with_document_evidence_raises():
    with pytest.raises(RuleError):
        initial_state("created", [ev("document", "a", True)], [])


def test_initial_state_created_with_generated_evidence_ok():
    state, _ = initial_state("created", [ev("generated", "a", True)], [])
    assert state == "created"


def test_initial_state_established_with_supporting_document():
    state, _ = initial_state("established", [ev("document", "a", True)], [])
    assert state == "established"


def test_initial_state_established_with_only_generated_is_assumption():
    state, reason = initial_state("established", [ev("generated", "a", True)], [])
    assert state == "assumption"
    assert "generated" in reason


def test_initial_state_established_with_nothing_is_assumption():
    state, _ = initial_state("established", [], [])
    assert state == "assumption"


def test_initial_state_assumption_with_supporting_document_is_established():
    state, _ = initial_state("assumption", [ev("document", "a", True)], [])
    assert state == "established"


def test_initial_state_supporting_and_refuting_is_verifiable():
    state, _ = initial_state(
        "established", [ev("document", "a", True), ev("document", "b", False)], []
    )
    assert state == "verifiable"


def test_initial_state_refuting_only_is_verifiable():
    state, _ = initial_state("established", [ev("document", "a", False)], [])
    assert state == "verifiable"


# --- next_state ------------------------------------------------------------


def test_next_state_assumption_plus_supporting_document_is_established():
    state, _ = next_state("assumption", [ev("document", "a", True)])
    assert state == "established"


def test_next_state_established_plus_refuting_document_is_verifiable():
    state, _ = next_state(
        "established", [ev("document", "a", False), ev("document", "b", True)]
    )
    assert state == "verifiable"


def test_next_state_generated_evidence_leaves_state_unchanged():
    state, reason = next_state("assumption", [ev("generated", "a", True)])
    assert state == "assumption"
    assert "unchanged" in reason


def test_next_state_derived_never_changes():
    state, _ = next_state(
        "derived", [ev("document", "a", True), ev("document", "b", False)]
    )
    assert state == "derived"


# --- check_repeat ----------------------------------------------------------


def test_check_repeat_same_state_passes():
    check_repeat("assumption", "assumption")
    check_repeat("established", "established")


def test_check_repeat_established_over_assumption_passes():
    check_repeat("assumption", "established")


def test_check_repeat_created_over_assumption_raises():
    with pytest.raises(RuleError):
        check_repeat("assumption", "created")


def test_check_repeat_established_over_verifiable_raises():
    with pytest.raises(RuleError):
        check_repeat("verifiable", "established")


# --- would_cycle -----------------------------------------------------------


def test_would_cycle_self_source():
    assert would_cycle({"a": []}, "n", ["n"])


def test_would_cycle_two_step():
    assert would_cycle({"b": ["a"]}, "a", ["b"])


def test_would_cycle_no_cycle():
    assert not would_cycle({"b": ["a"]}, "c", ["b"])
    assert not would_cycle({"a": ["b"], "b": []}, "c", ["a", "b"])


# --- grounded_map ----------------------------------------------------------


def test_grounded_established_true():
    assert grounded_map({"m": ("established", [])}) == {"m": True}


def test_grounded_assumption_false():
    assert grounded_map({"m": ("assumption", [])}) == {"m": False}


def test_grounded_created_false():
    assert grounded_map({"m": ("created", [])}) == {"m": False}


def test_grounded_derived_over_established_true():
    memories = {
        "root": ("established", []),
        "d": ("derived", ["root"]),
    }
    assert grounded_map(memories) == {"root": True, "d": True}


def test_grounded_derived_over_assumption_false():
    memories = {
        "root": ("assumption", []),
        "d": ("derived", ["root"]),
    }
    assert grounded_map(memories) == {"root": False, "d": False}


def test_grounded_derived_over_derived_over_established_true():
    memories = {
        "r": ("established", []),
        "d1": ("derived", ["r"]),
        "d2": ("derived", ["d1"]),
    }
    assert grounded_map(memories) == {"r": True, "d1": True, "d2": True}


def test_grounded_missing_source_false():
    memories = {"d": ("derived", ["nope"])}
    assert grounded_map(memories) == {"d": False}


def test_grounded_cycle_false_without_hanging():
    memories = {
        "a": ("derived", ["b"]),
        "b": ("derived", ["a"]),
    }
    assert grounded_map(memories) == {"a": False, "b": False}


def test_grounded_long_chain():
    n = 10_000
    memories = {"m0": ("established", [])}
    for i in range(1, n):
        memories[f"m{i}"] = ("derived", [f"m{i - 1}"])
    result = grounded_map(memories)
    assert len(result) == n
    assert all(result[f"m{i}"] for i in range(n))


def test_grounded_dependents_listed_first():
    """Reviewer's case: dependents listed before their sources.
    B's only source C is an assumption, so B must be False regardless of
    dict order."""
    memories = {
        "A": ("derived", ["B"]),
        "B": ("derived", ["C"]),
        "C": ("assumption", []),
    }
    assert grounded_map(memories) == {"A": False, "B": False, "C": False}


def test_grounded_random_dags_order_independent_and_correct():
    import random

    def reference(memories):
        memo = {}
        visiting = set()

        def resolve(mid):
            if mid in memo:
                return memo[mid]
            if mid in visiting:
                return False
            visiting.add(mid)
            state, sources = memories[mid]
            if state == "established":
                result = True
            elif state == "derived" and sources:
                result = all(
                    src in memories and resolve(src) for src in sources
                )
            else:
                result = False
            memo[mid] = result
            visiting.discard(mid)
            return result

        for mid in memories:
            resolve(mid)
        return memo

    rng = random.Random(12345)
    states = ("established", "assumption", "verifiable", "created", "derived")
    for _ in range(300):
        n = rng.randint(1, 40)
        memories = {}
        for i in range(n):
            if i == 0:
                state = rng.choice([s for s in states if s != "derived"])
            else:
                state = rng.choice(states)
            if state == "derived":
                k = rng.randint(1, min(3, i))
                sources = rng.sample(range(i), k)
                sources = [f"m{src}" for src in sources]
            else:
                sources = []
            memories[f"m{i}"] = (state, sources)

        expected = reference(dict(memories))
        for _ in range(5):
            keys = list(memories)
            rng.shuffle(keys)
            reordered = {k: memories[k] for k in keys}
            assert grounded_map(reordered) == expected
        assert grounded_map(dict(memories)) == expected


def test_grounded_diamond():
    memories = {
        "A": ("established", []),
        "B": ("derived", ["A"]),
        "C": ("derived", ["A"]),
        "D": ("derived", ["B", "C"]),
    }
    assert grounded_map(memories) == {
        "A": True,
        "B": True,
        "C": True,
        "D": True,
    }
    memories["A"] = ("assumption", [])
    assert grounded_map(memories) == {
        "A": False,
        "B": False,
        "C": False,
        "D": False,
    }


def test_grounded_cascade_flip_root():
    memories = {
        "r": ("established", []),
        "d1": ("derived", ["r"]),
        "d2": ("derived", ["d1"]),
        "d3": ("derived", ["d2"]),
    }
    assert grounded_map(memories) == {
        "r": True,
        "d1": True,
        "d2": True,
        "d3": True,
    }
    memories["r"] = ("verifiable", [])
    assert grounded_map(memories) == {"r": False, "d1": False, "d2": False, "d3": False}
    memories["r"] = ("established", [])
    assert grounded_map(memories) == {"r": True, "d1": True, "d2": True, "d3": True}


# --- verdict ---------------------------------------------------------------


def test_verdict_supported():
    claims = [KeyedClaim("m1", "postgres 16", "established", True, False)]
    v, ids, reason = verdict("postgres 16", claims)
    assert v == "SUPPORTED"
    assert ids == ["m1"]


def test_verdict_contradicted():
    claims = [KeyedClaim("m1", "mysql", "established", True, False)]
    v, ids, reason = verdict("postgres 16", claims)
    assert v == "CONTRADICTED"
    assert ids == ["m1"]
    assert 'memory says "mysql"' in reason


def test_verdict_superseded_ignored():
    claims = [
        KeyedClaim("m1", "mysql", "established", True, True),
        KeyedClaim("m2", "postgres 16", "established", True, False),
    ]
    v, ids, reason = verdict("mysql", claims)
    assert v == "CONTRADICTED"
    assert ids == ["m2"]
    assert 'memory says "postgres 16"' in reason


def test_verdict_ungrounded():
    claims = [KeyedClaim("m1", "postgres 16", "assumption", False, False)]
    v, ids, reason = verdict("postgres 16", claims)
    assert v == "UNGROUNDED"
    assert ids == ["m1"]
    assert "assumption" in reason


def test_verdict_unknown():
    # only ungrounded claims with a different value: nothing grounded, no match
    claims = [KeyedClaim("m1", "mysql", "assumption", False, False)]
    v, ids, _ = verdict("postgres 16", claims)
    assert v == "UNKNOWN"
    assert ids == []


def test_verdict_normalization():
    claims = [KeyedClaim("m1", "Postgres 16.", "established", True, False)]
    v, ids, _ = verdict("postgres 16", claims)
    assert v == "SUPPORTED"
    assert ids == ["m1"]


def test_verdict_cited_ids_correct():
    claims = [
        KeyedClaim("m1", "postgres 16", "established", True, False),
        KeyedClaim("m2", "Postgres   16", "established", True, False),
        KeyedClaim("m3", "mysql", "established", True, False),
    ]
    v, ids, _ = verdict("postgres 16", claims)
    assert v == "SUPPORTED"
    assert ids == ["m1", "m2"]
