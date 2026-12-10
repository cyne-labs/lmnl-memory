"""Tests for the verify_reply tool (phase 10, A5): the say-time gate as a
tool, and the lmnl://index resource (A3)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from mcp import Client

from lmnl import gate, tools
from lmnl.memory import Memory
from lmnl.mcp_server import create_server
from lmnl.store import Store

REPO_ROOT = Path(__file__).resolve().parents[1]
SUBJECT, PREDICATE = "payments database", "is"

CONTRADICTING = "The payments database is Postgres 16."
CLEAN = "The payments database is MySQL 8."


def client_for(db):
    """An in-process MCP client connected to a fresh server over stdio-style wire."""
    return Client(create_server(str(db)), mode="legacy")


def _payments_story(db: str) -> None:
    """Postgres 16 established, then superseded by MySQL 8 (established)."""
    memory = Memory(str(db))
    try:
        postgres = memory.remember(
            "The payments database is Postgres 16.",
            state="established",
            evidence=[
                {"kind": "document", "ref": "docs/adr-007.md", "supports": True}
            ],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="Postgres 16",
        )["memory"]
        memory.remember(
            "The payments database is MySQL 8 after the 2026 migration.",
            state="established",
            evidence=[
                {"kind": "document", "ref": "docs/migration-2026-12.md", "supports": True}
            ],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="MySQL 8",
            supersedes=postgres["id"],
            reason="migration completed 2026-12-08",
        )
    finally:
        memory.close()


def test_verify_reply_over_mcp_matches_gate(tmp_path):
    """The MCP tool gives the same verdicts as lmnl.gate on the payments
    story: a Postgres claim after the MySQL supersede is not ok; a MySQL
    claim is ok."""
    db = str(tmp_path / "db")
    _payments_story(db)

    async def scenario():
        async with client_for(db) as client:
            result = await client.call_tool(
                "verify_reply", {"text": CONTRADICTING}
            )
            assert result.is_error is False, result.content[0].text
            body = result.structured_content
            assert body["ok"] is False
            assert len(body["findings"]) == 1
            finding = body["findings"][0]
            assert finding["verdict"] == "CONTRADICTED"
            assert finding["subject"] == SUBJECT
            assert finding["asserted"] == "Postgres 16"
            assert finding["holds"] == "MySQL 8"

            result = await client.call_tool("verify_reply", {"text": CLEAN})
            assert result.is_error is False, result.content[0].text
            body = result.structured_content
            assert body["ok"] is True
            assert body["findings"] == []

    asyncio.run(scenario())

    # The same verdicts as lmnl.gate.
    store = Store(db, read_only=True)
    try:
        keys = gate.load_keys(store)
        assert [f.verdict for f in gate.scan(CONTRADICTING, keys)] == [
            "CONTRADICTED"
        ]
        assert gate.scan(CLEAN, keys) == []
    finally:
        store.close()


def test_verify_reply_findings_match_gate_fields(tmp_path):
    """The tool's findings carry exactly the gate's fields, one to one."""
    db = str(tmp_path / "db")
    _payments_story(db)

    store = Store(db, read_only=True)
    try:
        result = tools.verify_reply(store, CONTRADICTING)
        keys = gate.load_keys(store)
        findings = gate.scan(CONTRADICTING, keys)
        assert len(result["findings"]) == len(findings)
        for tool_finding, finding in zip(result["findings"], findings):
            assert tool_finding == {
                "verdict": finding.verdict,
                "message": finding.message,
                "memory_id": finding.memory_id,
                "subject": finding.subject,
                "asserted": finding.asserted,
                "holds": finding.holds,
            }
    finally:
        store.close()


def test_verify_reply_ungrounded_finding_is_not_ok_false(tmp_path):
    """UNGROUNDED findings alone do not make the reply not ok."""
    db = str(tmp_path / "db")
    memory = Memory(str(db))
    try:
        memory.remember(
            "The payments database might be MySQL 8.",
            state="assumption",
            evidence=None,
            subject=SUBJECT,
            predicate=PREDICATE,
            value="MySQL 8",
        )
    finally:
        memory.close()

    store = Store(db, read_only=True)
    try:
        result = tools.verify_reply(store, "The payments database runs on MySQL now.")
        assert result["ok"] is True
        assert len(result["findings"]) == 1
        assert result["findings"][0]["verdict"] == "UNGROUNDED"
    finally:
        store.close()


def test_index_resource(tmp_path):
    """The lmnl://index resource serves the table of contents of memory."""
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            resources = await client.list_resources()
            assert [resource.uri for resource in resources.resources] == [
                "lmnl://index"
            ]
            result = await client.read_resource("lmnl://index")
            content = result.contents[0]
            assert content.mime_type == "text/plain"
            assert "LMNL memory index" in content.text

    asyncio.run(scenario())
