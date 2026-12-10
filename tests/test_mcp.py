"""Tests for the LMNL MCP server (phase 4)."""

import asyncio
import sys
from pathlib import Path

from mcp import Client, ClientSession, StdioServerParameters, stdio_client

from lmnl.mcp_server import create_server
from lmnl.memory import Memory

REPO_ROOT = Path(__file__).resolve().parents[1]

TOOL_NAMES = {
    "remember",
    "check",
    "recall",
    "fuzzy_recall",
    "attach_evidence",
    "explain",
    "index",
    "verify_reply",
}


def client_for(db):
    """An in-process MCP client connected to a fresh server over stdio-style wire."""
    return Client(create_server(str(db)), mode="legacy")


def payload(result):
    """Assert a tool call succeeded and return its structured content."""
    assert result.is_error is False, result.content[0].text
    assert result.structured_content is not None
    return result.structured_content


def document(ref, supports=True):
    return {"kind": "document", "ref": ref, "supports": supports}


def generated(ref, supports=True):
    return {"kind": "generated", "ref": ref, "supports": supports}


# ------------------------------------------------------------------- tools


def test_lists_exactly_eight_tools_with_schemas_and_instructions(tmp_path):
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            instructions = client.instructions
            assert instructions is not None
            assert "check" in instructions

            listed = await client.list_tools()
            names = [tool.name for tool in listed.tools]
            assert len(names) == 8
            assert set(names) == TOOL_NAMES
            for tool in listed.tools:
                assert isinstance(tool.input_schema, dict)
                assert tool.input_schema
            assert "write_cypher" not in names
            assert not any("cypher" in name.lower() for name in names)

    asyncio.run(scenario())


# ----------------------------------------------------------------- remember


def test_remember_with_only_generated_evidence_stays_an_assumption(tmp_path):
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            result = await client.call_tool(
                "remember",
                {
                    "text": "the cache is Redis",
                    "state": "established",
                    "evidence": [generated("chat:turn-1")],
                },
            )
            body = payload(result)
            assert body["memory"]["state"] == "assumption"
            assert body["memory"]["grounded"] is False
            text = result.content[0].text
            assert "assumption" in text
            assert "generated evidence" in text

    asyncio.run(scenario())


# --------------------------------------------------------------- demo flow


def test_demo_flow_end_to_end_through_mcp(tmp_path):
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            postgres = payload(
                await client.call_tool(
                    "remember",
                    {
                        "text": "the payments database is Postgres 16",
                        "state": "established",
                        "evidence": [document("docs/adr-007.md")],
                        "subject": "payments database",
                        "predicate": "is",
                        "value": "Postgres 16",
                    },
                )
            )
            postgres_id = postgres["memory"]["id"]
            assert postgres["memory"]["state"] == "established"
            assert postgres["memory"]["grounded"] is True

            recalled = await client.call_tool("recall", {"query": "Postgres"})
            results = payload(recalled)["results"]
            assert [entry["id"] for entry in results] == [postgres_id]
            assert results[0]["fact"] is True
            assert recalled.content[0].text == (
                f"{postgres_id} [established, fact] "
                "the payments database is Postgres 16"
            )

            backup = payload(
                await client.call_tool(
                    "remember",
                    {
                        "text": "the backup database is relational",
                        "state": "derived",
                        "derived_from": [postgres_id],
                    },
                )
            )
            backup_id = backup["memory"]["id"]
            assert backup["memory"]["state"] == "derived"
            assert backup["memory"]["grounded"] is True

            rumour = None
            for turn in range(5):
                rumour = payload(
                    await client.call_tool(
                        "remember",
                        {
                            "text": "the payments database is MySQL 8",
                            "state": "established",
                            "evidence": [generated(f"chat:turn-{turn}")],
                            "subject": "payments database",
                            "predicate": "is",
                            "value": "MySQL 8",
                        },
                    )
                )
            assert rumour["memory"]["state"] == "assumption"
            assert rumour["memory"]["seen"] == 5

            before = await client.call_tool(
                "check",
                {
                    "subject": "payments database",
                    "predicate": "is",
                    "value": "MySQL 8",
                },
            )
            before_body = payload(before)
            assert before_body["verdict"] == "CONTRADICTED"
            refs = [
                item["ref"]
                for entry in before_body["cited"]
                for item in entry["evidence"]
            ]
            assert "docs/adr-007.md" in refs
            assert "docs/adr-007.md" in before.content[0].text

            migrated = payload(
                await client.call_tool(
                    "remember",
                    {
                        "text": (
                            "the payments database is MySQL 8 after the 2026 "
                            "migration"
                        ),
                        "state": "established",
                        "evidence": [document("docs/migration-2026-12.md")],
                        "subject": "payments database",
                        "predicate": "is",
                        "value": "MySQL 8",
                        "supersedes": postgres_id,
                        "reason": "migration completed 2026-12-08",
                    },
                )
            )
            migrated_id = migrated["memory"]["id"]
            assert migrated["memory"]["state"] == "established"
            assert migrated["memory"]["grounded"] is True

            backup_after = payload(
                await client.call_tool("explain", {"memory_id": backup_id})
            )
            assert backup_after["memory"]["grounded"] is False

            old = await client.call_tool(
                "check",
                {
                    "subject": "payments database",
                    "predicate": "is",
                    "value": "Postgres 16",
                },
            )
            old_body = payload(old)
            assert old_body["verdict"] == "CONTRADICTED"
            assert [entry["id"] for entry in old_body["cited"]] == [migrated_id]

            new = await client.call_tool(
                "check",
                {
                    "subject": "payments database",
                    "predicate": "is",
                    "value": "MySQL 8",
                },
            )
            new_body = payload(new)
            assert new_body["verdict"] == "SUPPORTED"
            assert [entry["id"] for entry in new_body["cited"]] == [migrated_id]

    asyncio.run(scenario())


# ----------------------------------------------------------- attach evidence


def test_attach_evidence_promotes_an_assumption_with_a_document(tmp_path):
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            remembered = payload(
                await client.call_tool(
                    "remember", {"text": "the cache is Redis"}
                )
            )
            memory_id = remembered["memory"]["id"]
            assert remembered["memory"]["state"] == "assumption"

            attached = await client.call_tool(
                "attach_evidence",
                {
                    "memory_id": memory_id,
                    "kind": "document",
                    "ref": "docs/cache.md",
                },
            )
            body = payload(attached)
            assert body["old_state"] == "assumption"
            assert body["memory"]["state"] == "established"
            assert body["memory"]["grounded"] is True
            assert attached.content[0].text == (
                f"{memory_id}: assumption -> established "
                "(supported by non-generated evidence)"
            )

    asyncio.run(scenario())


# ------------------------------------------------------------------ explain


def test_explain_returns_history_and_sources(tmp_path):
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            source = payload(
                await client.call_tool(
                    "remember",
                    {
                        "text": "the payments database is Postgres 16",
                        "state": "established",
                        "evidence": [document("docs/adr-007.md")],
                    },
                )
            )
            source_id = source["memory"]["id"]
            derived = payload(
                await client.call_tool(
                    "remember",
                    {
                        "text": "the payments database is relational",
                        "state": "derived",
                        "derived_from": [source_id],
                    },
                )
            )
            derived_id = derived["memory"]["id"]
            await client.call_tool(
                "attach_evidence",
                {
                    "memory_id": source_id,
                    "kind": "observation",
                    "ref": "chat:refute-1",
                    "supports": False,
                },
            )

            explained = await client.call_tool(
                "explain", {"memory_id": source_id}
            )
            body = payload(explained)
            assert body["memory"]["id"] == source_id
            assert [step["seq"] for step in body["history"]] == [1, 2]
            assert [step["from_state"] for step in body["history"]] == [
                "none",
                "established",
            ]
            assert [step["to_state"] for step in body["history"]] == [
                "established",
                "verifiable",
            ]
            assert [item["ref"] for item in body["evidence"]] == [
                "docs/adr-007.md",
                "chat:refute-1",
            ]
            assert "1. none -> established" in explained.content[0].text

            derived_explained = payload(
                await client.call_tool("explain", {"memory_id": derived_id})
            )
            assert [entry["id"] for entry in derived_explained["sources"]] == [
                source_id
            ]
            assert derived_explained["history"][0]["to_state"] == "derived"

    asyncio.run(scenario())


# ------------------------------------------------------------------- errors


def test_rule_violation_is_an_error_result_and_server_keeps_working(tmp_path):
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            bad = await client.call_tool(
                "remember",
                {
                    "text": "the model invented this",
                    "state": "created",
                    "evidence": [document("docs/adr-007.md")],
                },
            )
            assert bad.is_error is True
            assert bad.content[0].text == (
                "created memories must not have non-generated evidence"
            )
            assert "Traceback" not in bad.content[0].text

            good = await client.call_tool(
                "remember", {"text": "the cache is Redis"}
            )
            assert good.is_error is False
            assert good.structured_content["memory"]["state"] == "assumption"

    asyncio.run(scenario())


# -------------------------------------------------------------- concurrency


def test_twenty_concurrent_calls_all_succeed(tmp_path):
    async def scenario():
        async with client_for(tmp_path / "db") as client:
            results = await asyncio.gather(
                *[
                    client.call_tool(
                        "remember",
                        {"text": f"concurrent memory number {number}"},
                    )
                    for number in range(20)
                ]
            )
            assert len(results) == 20
            ids = set()
            for result in results:
                body = payload(result)
                ids.add(body["memory"]["id"])
            assert len(ids) == 20

    asyncio.run(scenario())


# -------------------------------------------------------------------- stdio


def test_stdio_subprocess_round_trip_and_persistence(tmp_path):
    db = tmp_path / "db"

    async def scenario():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "lmnl.mcp_server", "--db", str(db), "--no-verify-documents"],
            cwd=str(REPO_ROOT),
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                initialized = await session.initialize()
                assert initialized.instructions is not None
                assert "check" in initialized.instructions

                listed = await session.list_tools()
                assert {tool.name for tool in listed.tools} == TOOL_NAMES

                result = await session.call_tool(
                    "remember",
                    {
                        "text": "stdio round trip memory",
                        "state": "established",
                        "evidence": [document("docs/stdio.md")],
                    },
                )
                assert result.is_error is False
                memory_id = result.structured_content["memory"]["id"]
                return memory_id

    memory_id = asyncio.run(scenario())

    # The server has shut down: the writer lock is released and data persisted.
    memory = Memory(str(db))
    try:
        explained = memory.explain(memory_id)
        assert explained["memory"]["text"] == "stdio round trip memory"
        assert explained["memory"]["state"] == "established"
    finally:
        memory.close()


def test_stdio_server_verifies_documents_by_default_from_cwd(tmp_path):
    """Without --docs-root, the cwd is the docs root, so verification is on."""
    db = tmp_path / "db"

    async def scenario():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "lmnl.mcp_server", "--db", str(db)],
            cwd=str(REPO_ROOT),
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                initialized = await session.initialize()
                assert initialized.instructions is not None
                result = await session.call_tool(
                    "remember",
                    {
                        "text": "the readme is long",
                        "state": "established",
                        "evidence": [
                            {
                                "kind": "document",
                                "ref": "README.md",
                                "supports": True,
                                "excerpt": "a quote that is not in the readme",
                            }
                        ],
                    },
                )
                assert result.is_error is True
                assert "excerpt not found" in result.content[0].text

    asyncio.run(scenario())
