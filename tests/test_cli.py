"""Tests for the JSON CLI (lmnl/cli.py): the MCP tools as commands."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from mcp import Client

from demo.seed import seed
from lmnl.memory import Memory
from lmnl.mcp_server import create_server

REPO_ROOT = Path(__file__).resolve().parents[1]

# Fields that differ between fresh stores, or are internal to the server.
_ID_FIELDS = {"id", "check_id"}
_TS_FIELDS = {"created_at", "added_at", "verified_at", "at"}


def cli(db, *args, stdin=None):
    """Run the CLI as a subprocess against the store at ``db``."""
    return subprocess.run(
        [sys.executable, "-m", "lmnl.cli", "--db", str(db), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        input=stdin,
    )


def client_for(db):
    """An in-process MCP client connected to a fresh server over stdio-style wire."""
    return Client(create_server(str(db)), mode="legacy")


def strip(obj):
    """Drop id and timestamp fields so fresh stores compare equal."""
    if isinstance(obj, dict):
        return {
            k: strip(v) for k, v in obj.items() if k not in _ID_FIELDS | _TS_FIELDS
        }
    if isinstance(obj, list):
        return [strip(v) for v in obj]
    return obj


def test_cli_round_trip(tmp_path):
    """remember, then recall, then check, on a tmp store."""
    db = tmp_path / "db"

    result = cli(
        db,
        "remember",
        json.dumps(
            {
                "text": "the payments database is Postgres 16",
                "state": "established",
                "evidence": [
                    {"kind": "observation", "ref": "chat:turn-1", "supports": True}
                ],
                "subject": "payments database",
                "predicate": "is",
                "value": "Postgres 16",
            }
        ),
    )
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["created"] is True
    assert body["memory"]["state"] == "established"
    assert body["memory"]["grounded"] is True
    memory_id = body["memory"]["id"]

    result = cli(db, "recall", json.dumps({"query": "payments database"}))
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert [entry["id"] for entry in body["results"]] == [memory_id]
    assert body["results"][0]["fact"] is True

    result = cli(
        db,
        "check",
        json.dumps(
            {
                "subject": "payments database",
                "predicate": "is",
                "value": "Postgres 16",
            }
        ),
    )
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["verdict"] == "SUPPORTED"
    assert [entry["id"] for entry in body["cited"]] == [memory_id]


def test_cli_read_only_tools_work_beside_an_open_writer(tmp_path):
    db = tmp_path / "db"
    seeded = seed(str(db), reset=True)
    postgres_id = seeded["postgres"]["id"]

    writer = Memory(str(db))
    try:
        result = cli(db, "recall", json.dumps({"query": "payments"}))
        assert result.returncode == 0, result.stderr
        body = json.loads(result.stdout)
        assert [entry["id"] for entry in body["results"]] == [
            memory["id"] for memory in writer.recall("payments")
        ]

        result = cli(db, "explain", json.dumps({"memory_id": postgres_id}))
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["memory"]["id"] == postgres_id

        result = cli(db, "index")
        assert result.returncode == 0, result.stderr
        assert "index" in json.loads(result.stdout)

        result = cli(
            db,
            "check",
            json.dumps(
                {
                    "subject": "payments database",
                    "predicate": "is",
                    "value": "MySQL 8",
                }
            ),
        )
        # check is a write tool: it records a Check node, so it is locked
        # while another process holds the writer.
        assert result.returncode == 3, result.stderr
        assert json.loads(result.stdout)["error"] == (
            "store is locked by another LMNL process; use that process "
            "(for example its MCP server) instead"
        )
    finally:
        writer.close()

    result = cli(
        db,
        "check",
        json.dumps(
            {
                "subject": "payments database",
                "predicate": "is",
                "value": "MySQL 8",
            }
        ),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["verdict"] == "CONTRADICTED"


def test_cli_write_tools_locked_by_open_writer_exit_3(tmp_path):
    db = tmp_path / "db"
    writer = Memory(str(db))
    try:
        result = cli(db, "remember", json.dumps({"text": "the cache is Redis"}))
        assert result.returncode == 3, result.stderr
        body = json.loads(result.stdout)
        assert body["error"] == (
            "store is locked by another LMNL process; use that process "
            "(for example its MCP server) instead"
        )
    finally:
        writer.close()


def test_cli_bad_input_exits_2(tmp_path):
    db = tmp_path / "db"

    result = cli(db, "recall", "not json")
    assert result.returncode == 2
    assert "error" in json.loads(result.stdout)

    result = cli(db, "recall", json.dumps({"query": 5}))
    assert result.returncode == 2
    assert "error" in json.loads(result.stdout)

    result = cli(db, "remember", json.dumps({"state": "assumption"}))
    assert result.returncode == 2
    assert "error" in json.loads(result.stdout)


def test_cli_reads_json_from_stdin(tmp_path):
    db = tmp_path / "db"
    assert (
        cli(db, "remember", json.dumps({"text": "the cache is Redis"})).returncode
        == 0
    )
    result = cli(db, "index", "-", stdin="{}")
    assert result.returncode == 0, result.stderr
    assert "index" in json.loads(result.stdout)


def test_cli_verify_reply_exit_codes(tmp_path):
    db = str(tmp_path / "db")
    memory = Memory(db)
    try:
        memory.remember(
            "The payments database is Postgres 16.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
            subject="payments database",
            predicate="is",
            value="Postgres 16",
        )
        memory.remember(
            "The payments database might be MySQL 8.",
            state="assumption",
            evidence=None,
            subject="payments database",
            predicate="is",
            value="MySQL 8",
        )
    finally:
        memory.close()

    result = cli(db, "verify_reply", json.dumps({"text": "The payments database runs on MySQL now."}))
    assert result.returncode == 1, result.stderr
    body = json.loads(result.stdout)
    assert body["ok"] is False
    assert body["findings"][0]["verdict"] == "CONTRADICTED"
    assert body["findings"][0]["holds"] == "Postgres 16"

    result = cli(db, "verify_reply", json.dumps({"text": "The payments database is Postgres 16."}))
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["ok"] is True
    assert body["findings"] == []


def test_cli_output_matches_mcp_output(tmp_path):
    """For each tool, the CLI output equals the MCP output for the same
    arguments, on a fresh store each time (ids and timestamps aside)."""
    cases = [
        (
            "remember",
            {
                "text": "the payments team deploys on Fridays",
                "state": "assumption",
            },
        ),
        (
            # A citing check: the seeded store holds "Postgres 16" for the
            # payments database, so "MySQL 8" is CONTRADICTED and cites the
            # memory that holds.
            "check",
            {"subject": "payments database", "predicate": "is", "value": "MySQL 8"},
        ),
        (
            "recall",
            {"query": "payments", "limit": 10, "include_superseded": False},
        ),
        (
            "attach_evidence",
            {"memory_id": "m-1", "kind": "observation", "ref": "chat:turn-1"},
        ),
        ("explain", {"memory_id": "m-1"}),
        ("index", {}),
        (
            "verify_reply",
            {"text": "The payments database runs on MySQL now."},
        ),
    ]

    async def scenario():
        db_cli = tmp_path / "cli-db"
        db_mcp = tmp_path / "mcp-db"
        seed(str(db_cli), reset=True)
        seed(str(db_mcp), reset=True)

        async with client_for(db_mcp) as client:
            for tool, args in cases:
                result = await client.call_tool(tool, args)
                assert result.is_error is False, result.content[0].text
                mcp_body = result.structured_content

                result = cli(db_cli, tool, json.dumps(args))
                assert result.returncode == 0, result.stderr
                cli_body = json.loads(result.stdout)

                if tool == "check":
                    # Both sides record a Check node for the contradicting
                    # claim and cite the memory that holds the other value.
                    assert cli_body["verdict"] == "CONTRADICTED"
                    assert mcp_body["verdict"] == "CONTRADICTED"
                    assert cli_body["cited"] and mcp_body["cited"]
                    assert "check_id" in cli_body and "check_id" in mcp_body

                if tool == "index":
                    assert strip(cli_body)["index"].splitlines() == strip(
                        mcp_body
                    )["index"].splitlines()
                assert strip(cli_body) == strip(mcp_body), tool

    asyncio.run(scenario())


def test_cli_instructions_prints_the_mcp_rules(tmp_path):
    from lmnl.mcp_server import INSTRUCTIONS

    result = cli(tmp_path / "db", "instructions")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"instructions": INSTRUCTIONS}
