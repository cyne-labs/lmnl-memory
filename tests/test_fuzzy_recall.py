"""Tests for fuzzy_recall: typo- and partial-word-tolerant search."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import Client

from lmnl import gateway, rules
from lmnl.mcp_server import INSTRUCTIONS, create_server
from lmnl.memory import Memory

ROOT = Path(__file__).resolve().parents[1]
PAYMENTS = "The payments service database is MySQL 8"


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "db")
    mem = Memory(path)
    mem.remember(PAYMENTS, state="assumption")
    mem.remember("The search cluster runs Elasticsearch", state="assumption")
    mem.remember("Deploys happen on Fridays", state="assumption")
    mem.close()
    return path


@pytest.fixture()
def mem(db):
    m = Memory(db)
    yield m
    m.close()


@pytest.mark.parametrize("query", ["paymnts databse", "paymen db", "payments databse"])
def test_typo_and_partial_queries_find_memory(mem, query):
    got = mem.fuzzy_recall(query)
    assert got and got[0]["text"] == PAYMENTS
    assert 0.5 <= got[0]["score"] <= 1.0
    assert got[0]["fact"] is False


def test_partial_word(mem):
    assert mem.fuzzy_recall("elastic")[0]["text"].startswith("The search cluster")
    assert mem.fuzzy_recall("frida")[0]["text"].startswith("Deploys")


def test_same_shape_as_recall(mem):
    exact = mem.recall("payments database")[0]
    fuzzy = mem.fuzzy_recall("payments database")[0]
    assert set(exact) == set(fuzzy)
    assert fuzzy["score"] == 1.0


def test_unrelated_text_matches_nothing(mem):
    assert mem.fuzzy_recall("quantum chromodynamics") == []
    assert mem.fuzzy_recall("   ") == []


def test_sorted_by_score_then_id(mem):
    mem.remember("payments are slow", state="assumption")
    got = mem.fuzzy_recall("paymnts")
    keys = [(-r["score"], int(r["id"].split("-")[1])) for r in got]
    assert keys == sorted(keys)


def test_superseded_hidden_by_default(mem):
    old = mem.recall("payments")[0]["id"]
    mem.remember(
        "The payments service database is Postgres 16",
        state="established",
        evidence=[{"kind": "observation", "ref": "chat:1", "supports": True}],
        supersedes=old,
        reason="migrated",
    )
    ids = [r["id"] for r in mem.fuzzy_recall("paymnts databse")]
    assert old not in ids and ids
    with_old = [r["id"] for r in mem.fuzzy_recall("paymnts databse", include_superseded=True)]
    assert old in with_old


@pytest.mark.parametrize("bad", [0, 51, -1, True, "3", 2.5])
def test_limit_validation(mem, bad):
    with pytest.raises(rules.RuleError, match="limit must be an integer from 1 to 50"):
        mem.fuzzy_recall("payments", limit=bad)


def test_limit_applies(mem):
    for i in range(5):
        mem.remember(f"payments note {i}", state="assumption")
    assert len(mem.fuzzy_recall("paymnts", limit=2)) == 2


def _cli(db, tool, args):
    r = subprocess.run(
        [sys.executable, "-m", "lmnl.cli", "--db", db, tool, json.dumps(args)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=60,
    )
    return r.returncode, json.loads(r.stdout)


def test_cli_and_mcp_agree(db):
    args = {"query": "paymnts databse", "limit": 5}
    code, cli_body = _cli(db, "fuzzy_recall", args)
    assert code == 0 and cli_body["results"][0]["text"] == PAYMENTS

    async def go():
        async with Client(create_server(db), mode="legacy") as client:
            tool = next(t for t in (await client.list_tools()).tools if t.name == "fuzzy_recall")
            assert tool.description.startswith("Typo-tolerant search. Use when recall finds nothing.")
            res = await client.call_tool("fuzzy_recall", args)
            assert res.is_error is False
            return res.structured_content, res.content[0].text

    mcp_body, text = asyncio.run(go())
    assert mcp_body == cli_body
    assert text.startswith(cli_body["results"][0]["id"])


def test_cli_and_mcp_limit_error(db):
    code, body = _cli(db, "fuzzy_recall", {"query": "x", "limit": 99})
    assert code == 2 and "limit must be" in body["error"]

    async def go():
        async with Client(create_server(db), mode="legacy") as client:
            return await client.call_tool("fuzzy_recall", {"query": "x", "limit": 99})

    res = asyncio.run(go())
    assert res.is_error and "limit must be an integer from 1 to 50" in res.content[0].text


def test_rules_text_mentions_fuzzy_recall():
    line = "If `recall` finds nothing, try `fuzzy_recall` before concluding that memory has nothing."
    assert line in INSTRUCTIONS
    assert "If `lmnl_recall` finds nothing, try `lmnl_fuzzy_recall`" in gateway.lmnl_rules(INSTRUCTIONS)
    assert "`lmnl_fuzzy_recall`" in gateway._served_instructions()


def test_pi_extension_registers_tool():
    src = (ROOT / "integrations" / "pi" / "lmnl.ts").read_text(encoding="utf-8")
    assert '"fuzzy_recall"' in src
    assert "Typo-tolerant search. Use when recall finds nothing." in src
    assert "recall|fuzzy_recall|attach_evidence" in src


def test_gateway_serves_fuzzy_recall(db):
    names = [t["function"]["name"] for t in gateway._served_tool_defs()]
    assert "lmnl_fuzzy_recall" in names
    out = gateway._run_tool(
        db, str(ROOT),
        {"function": {"name": "lmnl_fuzzy_recall", "arguments": json.dumps({"query": "paymnts databse"})}},
    )
    assert out["results"][0]["text"] == PAYMENTS
    bad = gateway._run_tool(
        db, str(ROOT),
        {"function": {"name": "lmnl_fuzzy_recall", "arguments": json.dumps({"query": "a", "limit": 0})}},
    )
    assert "limit must be" in bad["error"]
