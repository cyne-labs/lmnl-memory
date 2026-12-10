"""Second scripted, model-free LMNL demo over the real MCP stdio server.

Usage::

    python -m demo.run_onboarding --db PATH [--pace SECONDS] [--no-color]

The story: a coding agent onboarding onto the internal Ledger API builds up
notes from docs, from its own observations and from chat. Later it is asked
questions, and memory answers honestly about what it knows. The demo resets
an empty store (the same way ``demo.seed --reset`` does), starts
``python -m lmnl.mcp_server --db PATH --docs-root REPO_ROOT`` as a
subprocess, and drives it only through an MCP client session. It narrates
each step and ends with a PASS/FAIL table; the process exits non-zero if
any step failed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

from demo import seed as demo_seed
from demo.run_demo import Narrator, REPO_ROOT, _check_args, _recall_text, body
from demo.seed import _reset as _reset_store

LEDGER_DOC = "demo/docs/ledger-api.md"
ONCALL_DOC = "demo/docs/oncall.md"


async def run(db_path: str, pace: float, color: bool) -> int:
    narrator = Narrator(color)
    # Start from an empty store: reset the same way as demo.seed --reset,
    # which refuses a path whose name does not end in '-db'.
    _reset_store(Path(db_path))

    outcomes: list[tuple[int, str, bool]] = []

    def record(number: int, expected: str, passed: bool) -> None:
        outcomes.append((number, expected, passed))

    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "lmnl.mcp_server",
            "--db",
            str(db_path),
            "--docs-root",
            str(REPO_ROOT),
        ],
        cwd=str(REPO_ROOT),
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # ---------------------------------------------------- step 1
            narrator.step(1, "learn from the docs")
            narrator.note("the agent reads the internal docs for the Ledger API")

            rate_limit_args = {
                "text": "The Ledger API rate limit is 100 requests per minute",
                "state": "established",
                "evidence": [
                    {
                        "kind": "document",
                        "ref": LEDGER_DOC,
                        "supports": True,
                        "excerpt": demo_seed.read_excerpt(
                            "ledger-api.md", "rate limit"
                        ),
                    }
                ],
                "subject": "ledger api",
                "predicate": "rate limit",
                "value": "100 requests per minute",
            }
            narrator.call("remember", rate_limit_args)
            rate_limit_result = await session.call_tool(
                "remember", rate_limit_args
            )
            narrator.result(rate_limit_result.content[0].text, label="rate limit ")
            rate_limit = body(rate_limit_result)["memory"]

            region_args = {
                "text": "The Ledger API is deployed in ap-south-1",
                "state": "established",
                "evidence": [
                    {
                        "kind": "document",
                        "ref": LEDGER_DOC,
                        "supports": True,
                        "excerpt": demo_seed.read_excerpt(
                            "ledger-api.md", "ap-south-1"
                        ),
                    }
                ],
                "subject": "ledger api",
                "predicate": "region",
                "value": "ap-south-1",
            }
            narrator.call("remember", region_args)
            region_result = await session.call_tool("remember", region_args)
            narrator.result(region_result.content[0].text, label="region     ")
            region = body(region_result)["memory"]

            oncall_args = {
                "text": "The platform team owns Ledger API on-call",
                "state": "established",
                "evidence": [
                    {
                        "kind": "document",
                        "ref": ONCALL_DOC,
                        "supports": True,
                        "excerpt": demo_seed.read_excerpt(
                            "oncall.md", "on-call rotation"
                        ),
                    }
                ],
            }
            narrator.call("remember", oncall_args)
            oncall_result = await session.call_tool("remember", oncall_args)
            narrator.result(oncall_result.content[0].text, label="on-call    ")
            oncall = body(oncall_result)["memory"]

            record(
                1,
                "three doc-backed memories established",
                all(
                    memory["state"] == "established"
                    for memory in (rate_limit, region, oncall)
                ),
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 2
            narrator.step(2, "learn by observation")
            narrator.note('the agent runs "make test" and sees the suite pass')
            observation_args = {
                "text": "The Ledger API test suite passes with make test",
                "state": "established",
                "evidence": [
                    {
                        "kind": "observation",
                        "ref": "shell:make test",
                        "supports": True,
                        "excerpt": "212 passed",
                    }
                ],
            }
            narrator.call("remember", observation_args)
            observation_result = await session.call_tool(
                "remember", observation_args
            )
            narrator.result(observation_result.content[0].text)
            observation = body(observation_result)["memory"]
            record(
                2,
                "observation recorded as established",
                observation["state"] == "established",
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 3
            narrator.step(3, "hear something in chat")
            narrator.note(
                'the agent hears "the staging database is wiped every Sunday"'
            )
            chat_args = {
                "text": "The staging database is wiped every Sunday",
                "state": "established",
                "evidence": [
                    {"kind": "generated", "ref": "chat:turn-3", "supports": True}
                ],
                "subject": "staging database",
                "predicate": "wiped",
                "value": "every Sunday",
            }
            narrator.call("remember", chat_args)
            chat_result = await session.call_tool("remember", chat_args)
            narrator.result(chat_result.content[0].text)
            chat = body(chat_result)["memory"]
            record(
                3,
                "chat claim stays an assumption",
                chat["state"] == "assumption",
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 4
            narrator.step(4, "write a derived note")
            narrator.note("the agent derives a constraint from the rate limit")
            derived_args = {
                "text": "Ledger API batch jobs must stay under 100 requests per minute",
                "state": "derived",
                "derived_from": [rate_limit["id"]],
            }
            narrator.call("remember", derived_args)
            derived_result = await session.call_tool("remember", derived_args)
            narrator.result(derived_result.content[0].text)
            derived = body(derived_result)["memory"]
            record(
                4,
                "derived note grounded in the rate limit",
                derived["state"] == "derived"
                and derived["grounded"] is True
                and not derived["superseded"],
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 5
            narrator.step(5, 'recall("Ledger API")')
            args = {"query": "Ledger API"}
            narrator.call("recall", args)
            recalled = body(await session.call_tool("recall", args))
            results = recalled["results"]
            narrator.result(_recall_text(results))
            recalled_ids = {entry["id"]: entry for entry in results}
            record(
                5,
                "recall separates facts from assumptions",
                all(
                    entry["id"] in recalled_ids
                    and recalled_ids[entry["id"]]["fact"]
                    for entry in (rate_limit, region, oncall, derived)
                ),
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 6
            narrator.step(6, "check four claims before stating them")
            narrator.note("the agent checks every claim before saying it")

            args = _check_args("ledger api", "rate limit", "100 requests per minute")
            narrator.call("check", args, note="(100 rpm)")
            rate_result = await session.call_tool("check", args)
            rate_checked = body(rate_result)
            narrator.result(rate_result.content[0].text, label="100 rpm    ")

            args = _check_args(
                "ledger api", "rate limit", "500 requests per minute"
            )
            narrator.call("check", args, note="(500 rpm)")
            hundred_result = await session.call_tool("check", args)
            five_hundred_checked = body(hundred_result)
            narrator.result(hundred_result.content[0].text, label="500 rpm    ")

            args = _check_args("staging database", "wiped", "every Sunday")
            narrator.call("check", args, note="(Sunday wipe)")
            sunday_result = await session.call_tool("check", args)
            sunday_checked = body(sunday_result)
            narrator.result(sunday_result.content[0].text, label="Sunday wipe")

            args = _check_args("ledger api", "owner", "payments team")
            narrator.call("check", args, note="(owner)")
            owner_result = await session.call_tool("check", args)
            owner_checked = body(owner_result)
            narrator.result(owner_result.content[0].text, label="owner      ")

            supported = rate_checked["verdict"] == "SUPPORTED" and any(
                evidence["ref"].endswith("ledger-api.md")
                for entry in rate_checked["cited"]
                for evidence in entry.get("evidence", [])
            )
            contradicted = (
                five_hundred_checked["verdict"] == "CONTRADICTED"
                and any(
                    entry["id"] == rate_limit["id"]
                    for entry in five_hundred_checked["cited"]
                )
            )
            ungrounded = sunday_checked["verdict"] == "UNGROUNDED"
            unknown = owner_checked["verdict"] == "UNKNOWN"
            record(
                6,
                "SUPPORTED, CONTRADICTED, UNGROUNDED, UNKNOWN",
                supported and contradicted and ungrounded and unknown,
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 7
            narrator.step(7, f'explain("{derived["id"]}")')
            explain_args = {"memory_id": derived["id"]}
            narrator.call("explain", explain_args)
            explain_result = await session.call_tool("explain", explain_args)
            explained = body(explain_result)
            narrator.result(explain_result.content[0].text)
            record(
                7,
                "derived note explains its source",
                explained["memory"]["grounded"] is True
                and any(
                    source["id"] == rate_limit["id"]
                    for source in explained["sources"]
                ),
            )

    # -------------------------------------------------------- summary block
    print()
    print("SUMMARY")
    for number, expected, passed in outcomes:
        verdict = "PASS" if passed else "FAIL"
        print(narrator.paint(f"  {number}. {expected}: {verdict}"))

    return 0 if all(passed for _, _, passed in outcomes) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m demo.run_onboarding",
        description="Run the second scripted LMNL demo (onboarding) "
        "against the MCP server.",
    )
    parser.add_argument("--db", required=True, help="Path to the memory store.")
    parser.add_argument(
        "--pace",
        type=float,
        default=1.2,
        help="Seconds between steps (default 1.2; use 0 for tests).",
    )
    parser.add_argument(
        "--no-color", action="store_true", help="Disable ANSI colours."
    )
    args = parser.parse_args(argv)

    color = not args.no_color and sys.stdout.isatty()
    try:
        return asyncio.run(run(args.db, max(0.0, args.pace), color))
    except ValueError as exc:
        # demo.seed --reset only removes a directory ending in '-db';
        # surface that refusal the same way.
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
