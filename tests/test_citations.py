"""Tests for verified document citations (phase 7)."""

import asyncio
import hashlib

import pytest
from mcp import Client

from lmnl import rules
from lmnl.memory import Memory
from lmnl.mcp_server import create_server
from lmnl.store import Store

DOCS_TEXT = "The payments service uses **PostgreSQL 16**, managed."

MIGRATION_TEXT = (
    "# Payments database migration, 2026-12\n\n"
    "The payments database was migrated from PostgreSQL 16 to MySQL 8.4\n"
    "after a vendor consolidation.\n\n"
    "Status: cut-over completed"
)


@pytest.fixture
def docs_root(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "adr.md").write_text(DOCS_TEXT, encoding="utf-8")
    (root / "migration.md").write_text(MIGRATION_TEXT, encoding="utf-8")
    return root


def make_memory(tmp_path, docs_root=None):
    path = str(tmp_path / "db")
    return Memory(path, docs_root=str(docs_root) if docs_root is not None else None)


def node_count(path):
    store = Store(str(path), read_only=True)
    try:
        row = store.one("MATCH (n) RETURN count(n) AS n")
        return int(row["n"])
    finally:
        store.close()


def document(ref, excerpt, supports=True):
    return {"kind": "document", "ref": ref, "supports": supports, "excerpt": excerpt}


def remember(memory, evidence):
    return memory.remember(
        "The payments service uses PostgreSQL 16",
        state="established",
        evidence=evidence,
    )


# ------------------------------------------------------------ exact quotes


def test_exact_excerpt_is_accepted_and_stored(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        result = remember(
            memory,
            [document("adr.md", DOCS_TEXT)],
        )
        assert result["created"] is True
        assert result["memory"]["state"] == "established"
        assert result["memory"]["grounded"] is True
        explained = memory.explain(result["memory"]["id"])
        evidence = explained["evidence"][0]
        assert evidence["verified_at"] is not None
        assert evidence["digest"] == (
            "sha256:" + hashlib.sha256(DOCS_TEXT.encode("utf-8")).hexdigest()
        )
    finally:
        memory.close()


def test_whitespace_case_and_markdown_emphasis_are_ignored(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        result = remember(
            memory,
            [document("adr.md", "the  payments  service uses postgresql 16")],
        )
        assert result["memory"]["state"] == "established"
        assert result["memory"]["grounded"] is True

        explained = memory.explain(result["memory"]["id"])
        assert explained["evidence"][0]["digest"].startswith("sha256:")
    finally:
        memory.close()


# ------------------------------------------------------------ rejections


def test_fabricated_excerpt_raises_and_writes_nothing(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        assert node_count(str(tmp_path / "db")) == 0
        with pytest.raises(rules.RuleError, match="excerpt not found"):
            remember(memory, [document("adr.md", "It uses Oracle, allegedly")])
        assert memory.facts() == []
        assert node_count(str(tmp_path / "db")) == 0
    finally:
        memory.close()


def test_missing_file_raises(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        with pytest.raises(rules.RuleError, match="cited document not found"):
            remember(memory, [document("missing.md", "The payments service uses PostgreSQL 16")])
        assert memory.facts() == []
    finally:
        memory.close()


def test_ref_outside_docs_root_raises(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        with pytest.raises(rules.RuleError, match="inside the docs root"):
            remember(
                memory,
                [document("../outside.md", "The payments service uses PostgreSQL 16")],
            )
        with pytest.raises(rules.RuleError, match="inside the docs root"):
            remember(
                memory,
                [
                    document(
                        str(docs_root / "adr.md"),
                        "The payments service uses PostgreSQL 16",
                    )
                ],
            )
    finally:
        memory.close()


def test_empty_excerpt_raises(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        with pytest.raises(rules.RuleError, match="needs an excerpt"):
            remember(memory, [document("adr.md", "   ")])
        assert memory.facts() == []
    finally:
        memory.close()


def test_too_short_excerpts_are_refused(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        for excerpt in ("***", "_", "a", "16", "   "):
            with pytest.raises(rules.RuleError, match="needs an excerpt"):
                remember(memory, [document("adr.md", excerpt)])
        assert memory.facts() == []
    finally:
        memory.close()


def test_excerpt_not_menting_the_value_is_refused(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        with pytest.raises(
            rules.RuleError,
            match='no cited excerpt mentions the value "MySQL 8"',
        ):
            memory.remember(
                "The payments database is MySQL 8",
                state="established",
                evidence=[document("migration.md", "Status: cut-over completed")],
                subject="payments database",
                predicate="is",
                value="MySQL 8",
            )
        assert memory.facts() == []
    finally:
        memory.close()


def test_postgres_15_not_mentioned_by_postgresql_16_excerpt(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        with pytest.raises(
            rules.RuleError,
            match='no cited excerpt mentions the value "Postgres 15"',
        ):
            memory.remember(
                "The payments database is Postgres 15",
                state="established",
                evidence=[
                    document("adr.md", "The payments service uses PostgreSQL 16, managed")
                ],
                subject="payments database",
                predicate="is",
                value="Postgres 15",
            )
    finally:
        memory.close()


def test_value_mentioned_by_excerpt_is_accepted(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        result = memory.remember(
            "The payments database is MySQL 8",
            state="established",
            evidence=[
                document(
                    "migration.md",
                    "The payments database was migrated from PostgreSQL 16 to MySQL 8.4",
                )
            ],
            subject="payments database",
            predicate="is",
            value="MySQL 8",
        )
        assert result["memory"]["state"] == "established"
        assert result["memory"]["grounded"] is True

        result = memory.remember(
            "The payments service uses PostgreSQL 16",
            state="established",
            evidence=[
                document("adr.md", "The payments service uses PostgreSQL 16, managed")
            ],
            subject="payments service",
            predicate="uses",
            value="Postgres 16",
        )
        assert result["memory"]["state"] == "established"
        assert result["memory"]["grounded"] is True
    finally:
        memory.close()


def test_unkeyed_memory_is_not_checked_against_the_value(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        result = memory.remember(
            "The payments database was migrated",
            state="established",
            evidence=[document("migration.md", "Status: cut-over completed")],
        )
        assert result["memory"]["state"] == "established"
    finally:
        memory.close()


def test_refuting_document_evidence_is_not_checked_against_the_value(
    docs_root, tmp_path
):
    memory = make_memory(tmp_path, docs_root)
    try:
        result = memory.remember(
            "The payments database is MySQL 8",
            state="established",
            evidence=[
                document(
                    "migration.md", "Status: cut-over completed", supports=False
                )
            ],
            subject="payments database",
            predicate="is",
            value="MySQL 8",
        )
        assert result["memory"]["state"] == "verifiable"
    finally:
        memory.close()


def test_oversized_file_is_refused(docs_root, tmp_path):
    (docs_root / "big.md").write_text("a" * 5_000_001, encoding="utf-8")
    memory = make_memory(tmp_path, docs_root)
    try:
        with pytest.raises(rules.RuleError, match="cited document too large"):
            remember(memory, [document("big.md", "a a a a a a a a a")])
    finally:
        memory.close()


def test_binary_file_is_refused(docs_root, tmp_path):
    (docs_root / "binary.md").write_bytes(b"\x00\x01\x02")
    memory = make_memory(tmp_path, docs_root)
    try:
        with pytest.raises(rules.RuleError, match="cited document is not text"):
            remember(memory, [document("binary.md", "a a a a a a a a a")])
    finally:
        memory.close()


def test_bad_refs_are_refused_as_outside_the_docs_root(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        for ref in ("a\x00b.md", "docs/adr.md:", "C:\\windows\\adr.md"):
            with pytest.raises(rules.RuleError, match="inside the docs root"):
                remember(memory, [document(ref, DOCS_TEXT)])
    finally:
        memory.close()


def test_ref_is_stored_canonically(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        first = memory.remember(
            "The payments service uses PostgreSQL 16",
            state="established",
            evidence=[document("ADR.MD", DOCS_TEXT)],
        )
        second = memory.remember(
            "Another note about the payments service",
            evidence=[document("adr.md.", DOCS_TEXT)],
        )
        for result in (first, second):
            explained = memory.explain(result["memory"]["id"])
            assert explained["evidence"][0]["ref"] == "adr.md"
    finally:
        memory.close()


def test_verified_at_and_added_at_share_one_timestamp(docs_root, tmp_path):
    stamps = []

    def clock() -> str:
        stamps.append(str(len(stamps)))
        return f"2026-12-08T00:00:0{len(stamps)}+00:00"

    memory = Memory(str(tmp_path / "db"), clock=clock, docs_root=str(docs_root))
    try:
        result = remember(memory, [document("adr.md", DOCS_TEXT)])
        evidence = memory.explain(result["memory"]["id"]) ["evidence"][0]
        assert evidence["verified_at"] == evidence["added_at"]
        assert len(stamps) == 1
    finally:
        memory.close()


def test_attach_evidence_applies_the_same_checks(docs_root, tmp_path):
    memory = make_memory(tmp_path, docs_root)
    try:
        remembered = memory.remember("The payments service uses PostgreSQL 16")
        memory_id = remembered["memory"]["id"]
        with pytest.raises(rules.RuleError, match="excerpt not found"):
            memory.attach_evidence(
                memory_id, document("adr.md", "no such quote")
            )
        with pytest.raises(rules.RuleError, match="needs an excerpt"):
            memory.attach_evidence(memory_id, document("adr.md", ""))

        attached = memory.attach_evidence(
            memory_id,
            document("adr.md", "the payments service uses postgresql 16"),
        )
        assert attached["old_state"] == "assumption"
        assert attached["memory"]["state"] == "established"
        assert attached["memory"]["grounded"] is True
        explained = memory.explain(memory_id)
        assert explained["evidence"][0]["digest"].startswith("sha256:")
    finally:
        memory.close()


# ----------------------------------------------------------- back-compat


def test_no_docs_root_means_no_verification(tmp_path):
    memory = make_memory(tmp_path)
    try:
        result = remember(
            memory,
            [document("docs/whatever.md", "a totally made-up quote")],
        )
        assert result["memory"]["state"] == "established"
        evidence = memory.explain(result["memory"]["id"])["evidence"][0]
        assert evidence["verified_at"] is None
        assert evidence["digest"] is None
    finally:
        memory.close()


# ------------------------------------------------------------------- mcp


def test_fabricated_excerpt_is_an_error_over_mcp(docs_root, tmp_path):
    async def scenario():
        client = Client(
            create_server(str(tmp_path / "db"), docs_root=str(docs_root)),
            mode="legacy",
        )
        async with client:
            result = await client.call_tool(
                "remember",
                {
                    "text": "The payments service uses Oracle",
                    "state": "established",
                    "evidence": [
                        {
                            "kind": "document",
                            "ref": "adr.md",
                            "supports": True,
                            "excerpt": "It uses Oracle, allegedly",
                        }
                    ],
                },
            )
            assert result.is_error is True
            assert "excerpt not found" in result.content[0].text

    asyncio.run(scenario())
