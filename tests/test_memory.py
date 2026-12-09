"""Tests for the Relate-backed Memory."""

import json
import threading

import pytest

from lmnl import rules
from lmnl.memory import Memory


class Clock:
    """Deterministic, strictly increasing ISO-8601 clock."""

    def __init__(self) -> None:
        self.n = 0

    def __call__(self) -> str:
        self.n += 1
        return f"2026-01-01T00:00:{self.n:02d}Z"


@pytest.fixture
def memory(tmp_path):
    store = Memory(str(tmp_path / "db"), clock=Clock())
    try:
        yield store
    finally:
        store.close()


def doc(ref="docs/adr-007.md", supports=True, excerpt=""):
    return {"kind": "document", "ref": ref, "supports": supports, "excerpt": excerpt}


def gen(ref="chat:turn-1", supports=True):
    return {"kind": "generated", "ref": ref, "supports": supports}


def ids(entries):
    return [entry["id"] for entry in entries]


# --------------------------------------------------------------- remember


def test_remember_established_with_document(memory):
    result = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
    )
    assert result["created"] is True
    assert result["memory"]["state"] == "established"
    assert result["memory"]["grounded"] is True
    assert result["note"] == "supported by non-generated evidence"


def test_remember_established_with_only_generated_evidence(memory):
    result = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[gen("chat:turn-1")],
    )
    assert result["memory"]["state"] == "assumption"
    assert result["memory"]["grounded"] is False
    assert "generated" in result["note"]


def test_remember_created_with_a_document_raises_and_stores_nothing(memory):
    with pytest.raises(rules.RuleError):
        memory.remember(
            "model invented a fact",
            state="created",
            evidence=[doc("docs/adr-007.md")],
        )
    assert memory.facts() == []
    assert memory.recall("invented") == []


def test_remember_partial_key_raises(memory):
    with pytest.raises(rules.RuleError):
        memory.remember("keyed claim", subject="payments database", predicate="is")
    with pytest.raises(rules.RuleError):
        memory.remember("keyed claim", subject="payments database")
    with pytest.raises(rules.RuleError):
        memory.remember("keyed claim", value="Postgres 16")
    assert memory.facts() == []


def test_remember_empty_text_raises(memory):
    with pytest.raises(rules.RuleError):
        memory.remember("   ")
    assert memory.facts() == []


# ------------------------------------------------------------- repetition


def test_repetition_never_promotes_by_itself(memory):
    results = [
        memory.remember(
            "the cache is Redis",
            state="established",
            evidence=[gen(f"chat:turn-{i}")],
        )
        for i in range(5)
    ]
    assert results[0]["created"] is True
    assert all(result["created"] is False for result in results[1:])
    assert results[-1]["memory"]["state"] == "assumption"
    assert results[-1]["memory"]["seen"] == 5
    assert "5" in results[-1]["note"]
    assert "assumption" in results[-1]["note"]


def test_created_over_assumption_raises(memory):
    memory.remember("the cache is Redis")
    with pytest.raises(rules.RuleError):
        memory.remember("the cache is Redis", state="created")
    assert memory.recall("cache")[0]["seen"] == 1


def test_repeat_with_a_document_promotes_through_evidence(memory):
    first = memory.remember(
        "the cache is Redis",
        state="established",
        evidence=[gen("chat:turn-1")],
    )
    assert first["memory"]["state"] == "assumption"
    second = memory.remember(
        "the cache is Redis",
        state="established",
        evidence=[doc("docs/cache.md")],
    )
    assert second["created"] is False
    assert second["memory"]["state"] == "established"
    assert second["memory"]["grounded"] is True
    assert second["memory"]["seen"] == 2


# ---------------------------------------------------------------- derived


def test_derived_unknown_source_raises(memory):
    with pytest.raises(rules.RuleError, match="unknown memory: m-9"):
        memory.remember("derived claim", state="derived", derived_from=["m-9"])
    assert memory.facts() == []


def test_derived_grounding_follows_its_source(memory):
    source = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
    )
    grounded = memory.remember(
        "the payments database is relational",
        state="derived",
        derived_from=[source["memory"]["id"]],
    )
    assert grounded["memory"]["grounded"] is True

    assumption = memory.remember("the cache is Redis")
    ungrounded = memory.remember(
        "the cache is fast",
        state="derived",
        derived_from=[assumption["memory"]["id"]],
    )
    assert ungrounded["memory"]["grounded"] is False


def test_cascade_loses_grounding_when_the_root_is_refuted(memory):
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
    )
    b = memory.remember(
        "the payments database is relational",
        state="derived",
        derived_from=[a["memory"]["id"]],
    )
    c = memory.remember(
        "the payments database is SQL",
        state="derived",
        derived_from=[b["memory"]["id"]],
    )
    assert ids(memory.facts()) == [a["memory"]["id"], b["memory"]["id"], c["memory"]["id"]]

    refuted = memory.attach_evidence(
        a["memory"]["id"], doc("docs/refute.md", supports=False)
    )
    assert refuted["old_state"] == "established"
    assert refuted["memory"]["state"] == "verifiable"
    assert memory.facts() == []

    supported = memory.attach_evidence(
        a["memory"]["id"], doc("docs/support-again.md", supports=True)
    )
    assert supported["memory"]["state"] == "verifiable"
    assert memory.facts() == []


# -------------------------------------------------------------- supersede


def test_supersede_replaces_a_value_end_to_end(memory):
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    a_id = a["memory"]["id"]
    b = memory.remember(
        "the payments database is relational",
        state="derived",
        derived_from=[a_id],
    )
    b_id = b["memory"]["id"]

    new = memory.remember(
        "the payments database is MySQL 8",
        state="established",
        evidence=[doc("docs/migration-2026-12.md")],
        subject="payments database",
        predicate="is",
        value="MySQL 8",
        supersedes=a_id,
        reason="migrated in 2026",
    )
    new_id = new["memory"]["id"]
    assert new["created"] is True
    assert new["memory"]["state"] == "established"
    assert new["memory"]["superseded"] is False

    old = memory.explain(a_id)
    assert old["memory"]["superseded"] is True
    assert old["superseded_by"]["id"] == new_id
    assert old["history"][-1]["reason"] == (
        f"superseded by {new_id}: migrated in 2026"
    )
    assert old["history"][-1]["to_state"] == "established"

    assert memory.explain(new_id)["supersedes"]["id"] == a_id
    assert memory.explain(b_id)["memory"]["grounded"] is False
    assert a_id not in ids(memory.facts())
    assert memory.explain(b_id)["memory"]["grounded"] is False

    contradicted = memory.check("payments database", "is", "Postgres 16")
    assert contradicted["verdict"] == "CONTRADICTED"
    assert ids(contradicted["cited"]) == [new_id]

    supported = memory.check("payments database", "is", "MySQL 8")
    assert supported["verdict"] == "SUPPORTED"
    assert ids(supported["cited"]) == [new_id]


def test_supersede_with_only_generated_evidence_raises_and_changes_nothing(memory):
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    a_id = a["memory"]["id"]
    before = memory.explain(a_id)

    with pytest.raises(rules.RuleError):
        memory.remember(
            "the payments database is MySQL 8",
            state="established",
            evidence=[gen("chat:turn-9")],
            subject="payments database",
            predicate="is",
            value="MySQL 8",
            supersedes=a_id,
            reason="a guess",
        )
    after = memory.explain(a_id)
    assert after["memory"]["superseded"] is False
    assert after["history"] == before["history"]
    assert memory.check("payments database", "is", "Postgres 16")["verdict"] == "SUPPORTED"


def test_supersede_without_reason_raises(memory):
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    a_id = a["memory"]["id"]
    with pytest.raises(rules.RuleError):
        memory.remember(
            "the payments database is MySQL 8",
            state="established",
            evidence=[doc("docs/migration-2026-12.md")],
            subject="payments database",
            predicate="is",
            value="MySQL 8",
            supersedes=a_id,
        )
    assert memory.explain(a_id)["memory"]["superseded"] is False


# --------------------------------------------------------- keyed conflict


def test_keyed_conflict_is_stored_as_verifiable(memory):
    first = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    first_id = first["memory"]["id"]
    second = memory.remember(
        "the payments database is MySQL 8",
        state="established",
        evidence=[doc("docs/migration-2026-12.md")],
        subject="payments database",
        predicate="is",
        value="MySQL 8",
    )
    assert second["memory"]["state"] == "verifiable"
    assert "conflicts with established " + first_id in second["note"]
    assert "Postgres 16" in second["note"]
    assert f'supersedes="{first_id}"' in second["note"]


# ------------------------------------------------------------------ check


def test_check_all_four_verdicts_and_audit_trail(memory):
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    b = memory.remember(
        "the payments database is MySQL 8",
        state="established",
        evidence=[doc("docs/migration-2026-12.md")],
        subject="payments database",
        predicate="is",
        value="MySQL 8",
        supersedes=a["memory"]["id"],
        reason="migrated in 2026",
    )
    b_id = b["memory"]["id"]
    memory.remember(
        "the cache engine is Redis",
        subject="cache engine",
        predicate="is",
        value="Redis",
    )

    supported = memory.check("payments database", "is", "MySQL 8")
    contradicted = memory.check("payments database", "is", "Postgres 16")
    ungrounded = memory.check("cache engine", "is", "Redis")
    unknown = memory.check("nobody", "knows", "this")

    assert supported["verdict"] == "SUPPORTED"
    assert ids(supported["cited"]) == [b_id]
    assert supported["cited"][0]["evidence"] == [
        {
            "kind": "document",
            "ref": "docs/migration-2026-12.md",
            "excerpt": "",
            "supports": True,
        }
    ]
    assert contradicted["verdict"] == "CONTRADICTED"
    assert ids(contradicted["cited"]) == [b_id]
    assert ungrounded["verdict"] == "UNGROUNDED"
    assert ids(ungrounded["cited"]) == ["m-3"]
    assert unknown["verdict"] == "UNKNOWN"
    assert unknown["cited"] == []

    for result in (supported, contradicted, ungrounded, unknown):
        assert result["check_id"].startswith("c-")

    audit = memory.explain(b_id)["checks"]
    assert ids([{"id": item["check_id"]} for item in audit]) == [
        supported["check_id"],
        contradicted["check_id"],
    ]
    assert {item["verdict"] for item in audit} == {"SUPPORTED", "CONTRADICTED"}
    assert {item["value"] for item in audit} == {"MySQL 8", "Postgres 16"}


# ----------------------------------------------------------------- recall


def test_recall_search_facts_and_superseded(memory):
    memory.remember(
        "the payments database runs on Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
    )
    memory.remember("the cache holds sessions")
    old = memory.remember(
        "the old gateway runs Apache",
        state="established",
        evidence=[doc("docs/gateway-old.md")],
    )
    new = memory.remember(
        "the new gateway runs Nginx",
        state="established",
        evidence=[doc("docs/gateway-new.md")],
        supersedes=old["memory"]["id"],
        reason="gateway replaced",
    )

    payments = memory.recall("payments")
    assert ids(payments) == ["m-1"]
    assert payments[0]["fact"] is True

    cache = memory.recall("cache")
    assert ids(cache) == ["m-2"]
    assert cache[0]["fact"] is False

    live = memory.recall("gateway")
    assert ids(live) == [new["memory"]["id"]]
    history = memory.recall("gateway", include_superseded=True)
    assert {entry["id"] for entry in history} == {
        old["memory"]["id"],
        new["memory"]["id"],
    }
    assert {entry["id"]: entry["superseded"] for entry in history} == {
        old["memory"]["id"]: True,
        new["memory"]["id"]: False,
    }

    assert memory.recall("!!!") == []
    with pytest.raises(rules.RuleError):
        memory.recall("cache", limit=0)
    with pytest.raises(rules.RuleError):
        memory.recall("cache", limit=51)
    assert len(memory.recall("cache", limit=1)) == 1


# ---------------------------------------------------------------- explain


def test_explain_history_sources_and_dependents(memory):
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
    )
    a_id = a["memory"]["id"]
    b = memory.remember(
        "the payments database is relational",
        state="derived",
        derived_from=[a_id],
    )
    b_id = b["memory"]["id"]
    memory.attach_evidence(a_id, doc("docs/refute.md", supports=False))

    explained = memory.explain(a_id)
    assert [entry["seq"] for entry in explained["history"]] == [1, 2]
    assert [entry["from_state"] for entry in explained["history"]] == [
        "none",
        "established",
    ]
    assert [entry["to_state"] for entry in explained["history"]] == [
        "established",
        "verifiable",
    ]
    assert ids(explained["dependents"]) == [b_id]
    assert explained["sources"] == []
    assert [item["ref"] for item in explained["evidence"]] == [
        "docs/adr-007.md",
        "docs/refute.md",
    ]
    assert [item["supports"] for item in explained["evidence"]] == [True, False]
    assert explained["supersedes"] is None
    assert explained["superseded_by"] is None

    derived = memory.explain(b_id)
    assert ids(derived["sources"]) == [a_id]
    assert derived["dependents"] == []
    assert derived["evidence"] == []
    assert derived["history"][0]["from_state"] == "none"
    assert derived["history"][0]["to_state"] == "derived"


def test_explain_unknown_memory_raises(memory):
    with pytest.raises(rules.RuleError, match="unknown memory: m-9"):
        memory.explain("m-9")


def test_attach_evidence_unknown_or_superseded_raises(memory):
    with pytest.raises(rules.RuleError, match="unknown memory: m-9"):
        memory.attach_evidence("m-9", doc())
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
    )
    memory.remember(
        "the payments database is MySQL 8",
        state="established",
        evidence=[doc("docs/migration-2026-12.md")],
        supersedes=a["memory"]["id"],
        reason="migrated",
    )
    with pytest.raises(rules.RuleError):
        memory.attach_evidence(a["memory"]["id"], doc("docs/more.md"))


# ------------------------------------------------------------------ facts


def test_facts_only_grounded_live_memories_in_numeric_order(memory):
    memory.remember("item one is alpha")
    memory.remember(
        "item two is beta",
        state="established",
        evidence=[doc("docs/two.md")],
    )
    for word in ("gamma", "delta", "epsilon", "zeta", "eta", "theta", "iota"):
        memory.remember(f"item is {word}")
    memory.remember(
        "item ten is kappa",
        state="established",
        evidence=[doc("docs/ten.md")],
    )

    facts = memory.facts()
    assert ids(facts) == ["m-2", "m-10"]
    assert all(entry["grounded"] and not entry["superseded"] for entry in facts)


# ----------------------------------------------------------------- thread


def test_calling_from_another_thread_raises(memory):
    memory.remember("the cache is Redis")
    outcome = {}

    def worker() -> None:
        try:
            memory.facts()
        except BaseException as exc:  # noqa: BLE001 - we only assert it raises
            outcome["error"] = exc

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert "error" in outcome


# ------------------------------------------------------------------- json


def test_every_return_value_is_json_serializable(memory):
    a = memory.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    a_id = a["memory"]["id"]
    values = [a, memory.remember("the payments database is Postgres 16", state="established")]
    replacement = memory.remember(
        "the payments database is MySQL 8",
        state="established",
        evidence=[doc("docs/migration-2026-12.md")],
        subject="payments database",
        predicate="is",
        value="MySQL 8",
        supersedes=a_id,
        reason="migrated",
    )
    values.append(replacement)
    values.append(memory.check("payments database", "is", "MySQL 8"))
    values.append(memory.recall("payments"))
    values.append(memory.recall("payments", include_superseded=True))
    values.append(memory.explain(a_id))
    values.append(memory.facts())
    values.append(
        memory.attach_evidence(
            replacement["memory"]["id"],
            {"kind": "observation", "ref": "chat:42", "supports": False},
        )
    )
    for value in values:
        json.dumps(value)


# ------------------------------------------------------------ persistence


def test_persistence_across_close_and_reopen(tmp_path):
    path = str(tmp_path / "db")
    first = Memory(path, clock=Clock())
    a = first.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    a_id = a["memory"]["id"]
    first.remember("the payments database is Postgres 16", state="established")
    first.attach_evidence(
        a_id, {"kind": "observation", "ref": "chat:42", "supports": False}
    )
    before = first.explain(a_id)
    assert before["memory"]["seen"] == 2
    first.close()

    second = Memory(path, clock=Clock())
    try:
        after = second.explain(a_id)
        assert after["memory"]["state"] == "verifiable"
        assert after["memory"]["seen"] == 2
        assert after["history"] == before["history"]
        assert [item["ref"] for item in after["evidence"]] == [
            "docs/adr-007.md",
            "chat:42",
        ]
        assert [item["supports"] for item in after["evidence"]] == [True, False]
    finally:
        second.close()


def test_recall_treats_punctuation_as_a_separator(tmp_path):
    mem = Memory(str(tmp_path / "db"))
    mem.remember("payments runs on Postgres 16", state="assumption")
    assert [r["text"] for r in mem.recall("Postgres-16")] == ["payments runs on Postgres 16"]
    mem.close()


def test_repeated_memory_cannot_supersede(tmp_path):
    mem = Memory(str(tmp_path / "db"))
    doc = [{"kind": "document", "ref": "docs/a.md", "supports": True}]
    a = mem.remember("alpha", state="established", evidence=doc)["memory"]["id"]
    mem.remember("beta", state="established", evidence=doc)
    with pytest.raises(rules.RuleError):
        mem.remember("beta", state="established", supersedes=a, reason="x")
    assert mem.explain(a)["memory"]["superseded"] is False
    mem.close()


def test_supersede_note_names_the_memory_it_replaced(tmp_path):
    mem = Memory(str(tmp_path / "db"))
    old = mem.remember(
        "the payments database is Postgres 16",
        state="established",
        evidence=[doc("docs/adr-007.md")],
        subject="payments database",
        predicate="is",
        value="Postgres 16",
    )
    old_id = old["memory"]["id"]
    new = mem.remember(
        "the payments database is MySQL 8",
        state="established",
        evidence=[doc("docs/migration-2026-12.md")],
        subject="payments database",
        predicate="is",
        value="MySQL 8",
        supersedes=old_id,
        reason="migration completed 2026-12-08",
    )
    assert new["note"].endswith(
        f"; supersedes {old_id} (migration completed 2026-12-08)"
    )
    mem.close()
