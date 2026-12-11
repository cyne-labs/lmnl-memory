"""Scripted, model-free LMNL demo over the real MCP stdio server.

Usage::

    python -m demo.run_demo --db PATH [--pace SECONDS] [--no-color]

The demo resets and seeds a small store, starts ``python -m
lmnl.mcp_server --db PATH`` as a subprocess, and drives it only through an
MCP client session. It narrates each step and ends with a PASS/FAIL table;
the process exits non-zero if any step failed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

from demo import seed as demo_seed

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION = "demo/docs/migration-2026-12.md"

VERDICT_COLORS = {
    "CONTRADICTED": "31",  # red
    "SUPPORTED": "32",  # green
    "UNGROUNDED": "33",  # yellow
    "UNKNOWN": "33",  # yellow
}

STATE_COLORS = {
    "established": "32",
    "assumption": "33",
    "verifiable": "33",
    "created": "36",
    "derived": "36",
    "superseded": "2",
}

_RESET = "\033[0m"
_BOLD = "\033[1m"


class Narrator:
    """Prints the demo script with optional ANSI colour."""

    def __init__(self, color: bool) -> None:
        self.color = color

    def paint(self, text: str) -> str:
        if not self.color:
            return text
        colours = {**STATE_COLORS, **VERDICT_COLORS}
        for word in sorted(colours, key=len, reverse=True):
            code = colours[word]
            text = re.sub(
                rf"\b{re.escape(word)}\b",
                lambda match, c=code: f"\033[{c}m{match.group(0)}{_RESET}",
                text,
            )
        return text

    def step(self, number: int, title: str) -> None:
        print()
        heading = f"STEP {number}  {title}"
        print(f"{_BOLD}{heading}{_RESET}" if self.color else heading)

    def call(self, name: str, args: dict, note: str = "") -> None:
        compact = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        suffix = f"  {note}" if note else ""
        print(self.paint(f"  call {name} {compact}{suffix}"))

    def result(self, text: str, label: str = "") -> None:
        prefix = f"  {label}-> " if label else "  -> "
        lines = text.splitlines() or [""]
        print(self.paint(prefix + lines[0]))
        for line in lines[1:]:
            print(self.paint(" " * len(prefix) + line))

    def note(self, text: str) -> None:
        print(self.paint(f"  {text}"))


def body(result):
    """Return a tool call's structured content, raising on a tool error."""
    if result.is_error:
        raise RuntimeError(result.content[0].text if result.content else "tool error")
    return result.structured_content


def _check_args(subject: str, predicate: str, value: str) -> dict:
    return {"subject": subject, "predicate": predicate, "value": value}


async def run(db_path: str, pace: float, color: bool) -> int:
    narrator = Narrator(color)
    seeded = demo_seed.seed(db_path, reset=True)
    postgres_id = seeded["postgres"]["id"]
    backup_id = seeded["backup"]["id"]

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
            narrator.step(1, 'recall("payments database")')
            args = {"query": "payments database"}
            narrator.call("recall", args)
            recalled = body(await session.call_tool("recall", args))
            results = recalled["results"]
            narrator.result(_recall_text(results))
            record(
                1,
                "established Postgres 16 fact",
                any(
                    entry["id"] == postgres_id
                    and entry["state"] == "established"
                    and entry["fact"]
                    for entry in results
                ),
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 2
            narrator.step(
                2, "the rumour: remember payments moved to MySQL, five times"
            )
            narrator.note('the agent hears "I think payments moved to MySQL"')
            rumour_args = {
                "text": "Payments moved to MySQL",
                "state": "established",
                "evidence": [
                    {"kind": "generated", "ref": "chat:turn-7", "supports": True}
                ],
                "subject": "payments database",
                "predicate": "is",
                "value": "MySQL 8",
            }
            narrator.call("remember", rumour_args, note="(5 times)")
            first = None
            last = None
            last_summary = ""
            for attempt in range(5):
                result = await session.call_tool("remember", rumour_args)
                payload = body(result)
                if first is None:
                    first = payload
                last = payload
                last_summary = result.content[0].text
                if attempt == 0:
                    narrator.result(result.content[0].text, label="first ")
            narrator.result(last_summary, label="last  ")
            rumour_id = first["memory"]["id"]
            record(
                2,
                "assumption, seen 5 times",
                last["memory"]["state"] == "assumption"
                and last["memory"]["seen"] == 5
                and last["memory"]["id"] == rumour_id,
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 3
            narrator.step(3, 'check("payments database", "is", "MySQL 8")')
            narrator.note('the agent drafts "The payments database runs on MySQL 8."')
            check_args = _check_args("payments database", "is", "MySQL 8")
            narrator.call("check", check_args)
            check_result = await session.call_tool("check", check_args)
            checked = body(check_result)
            narrator.result(check_result.content[0].text)
            refs = [
                evidence["ref"]
                for entry in checked["cited"]
                for evidence in entry.get("evidence", [])
            ]
            record(
                3,
                "CONTRADICTED, cites ADR-007",
                checked["verdict"] == "CONTRADICTED"
                and any(ref.endswith("adr-007-payments-database.md") for ref in refs),
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 4
            narrator.step(4, f'explain("{rumour_id}")')
            explain_args = {"memory_id": rumour_id}
            narrator.call("explain", explain_args)
            explain_result = await session.call_tool("explain", explain_args)
            explained = body(explain_result)
            narrator.result(explain_result.content[0].text)
            narrator.note(
                "the agent tries to cite the migration doc, but the quote is wrong"
            )
            fabricated_args = {
                "text": "The payments service database is MySQL 8",
                "state": "established",
                "evidence": [
                    {
                        "kind": "document",
                        "ref": MIGRATION,
                        "supports": True,
                        "excerpt": "Payments moved to MySQL in 2025",
                    }
                ],
                "subject": "payments database",
                "predicate": "is",
                "value": "MySQL 8",
            }
            narrator.call("remember", fabricated_args)
            fabricated_result = await session.call_tool("remember", fabricated_args)
            narrator.result(fabricated_result.content[0].text, label="error  ")
            record(
                4,
                "generated evidence stays an assumption, fabricated citation refused",
                explained["memory"]["state"] == "assumption"
                and explained["memory"]["grounded"] is False
                and bool(explained["evidence"])
                and all(
                    evidence["kind"] == "generated"
                    for evidence in explained["evidence"]
                )
                and fabricated_result.is_error
                and "excerpt not found" in fabricated_result.content[0].text,
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 5
            narrator.step(5, "real evidence arrives: MySQL 8 from the migration")
            migration_args = {
                "text": "The payments service database is MySQL 8",
                "state": "established",
                "evidence": [
                    {
                        "kind": "document",
                        "ref": MIGRATION,
                        "supports": True,
                        "excerpt": demo_seed.read_excerpt(
                            "migration-2026-12.md",
                            "migrated from PostgreSQL 16",
                        ),
                    }
                ],
                "subject": "payments database",
                "predicate": "is",
                "value": "MySQL 8",
                "supersedes": postgres_id,
                "reason": "cut-over completed 2026-12-08",
            }
            narrator.call("remember", migration_args)
            migration_result = await session.call_tool("remember", migration_args)
            migrated = body(migration_result)
            narrator.result(migration_result.content[0].text)
            new_id = migrated["memory"]["id"]
            record(
                5,
                f"established, supersedes {postgres_id}",
                migrated["created"] is True
                and migrated["memory"]["state"] == "established"
                and f"supersedes {postgres_id}" in migrated["note"],
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 6
            narrator.step(6, f'explain("{backup_id}") - the pg_dump memory')
            backup_args = {"memory_id": backup_id}
            narrator.call("explain", backup_args)
            backup_result = await session.call_tool("explain", backup_args)
            backup = body(backup_result)
            narrator.result(backup_result.content[0].text)
            record(
                6,
                "no longer grounded: source was superseded",
                backup["memory"]["grounded"] is False
                and any(
                    source["id"] == postgres_id and source["superseded"]
                    for source in backup["sources"]
                ),
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 7
            narrator.step(7, "check both values again")
            old_args = _check_args("payments database", "is", "Postgres 16")
            narrator.call("check", old_args, note="(Postgres 16)")
            old_result = await session.call_tool("check", old_args)
            old_checked = body(old_result)
            narrator.result(old_result.content[0].text, label="Postgres 16 ")

            new_args = _check_args("payments database", "is", "MySQL 8")
            narrator.call("check", new_args, note="(MySQL 8)")
            new_result = await session.call_tool("check", new_args)
            new_checked = body(new_result)
            narrator.result(new_result.content[0].text, label="MySQL 8    ")

            record(
                7,
                "Postgres 16 CONTRADICTED, MySQL 8 SUPPORTED",
                old_checked["verdict"] == "CONTRADICTED"
                and new_checked["verdict"] == "SUPPORTED"
                and any(
                    entry["id"] == new_id for entry in new_checked["cited"]
                ),
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 8
            narrator.step(8, 'recall("payments"), print only facts')
            args = {"query": "payments"}
            narrator.call("recall", args)
            recalled = body(await session.call_tool("recall", args))
            facts = [entry for entry in recalled["results"] if entry["fact"]]
            if facts:
                for entry in facts:
                    narrator.note(
                        f'{entry["id"]} [{_tag(entry)}] {entry["text"]}'
                    )
            else:
                narrator.note("no facts")
            fact_ids = {entry["id"] for entry in facts}
            record(
                8,
                "only grounded facts, including the migration",
                bool(facts)
                and all(entry["grounded"] for entry in facts)
                and new_id in fact_ids
                and rumour_id not in fact_ids
                and backup_id not in fact_ids,
            )
            await asyncio.sleep(pace)

            # ---------------------------------------------------- step 9
            narrator.step(9, "the say-time gate: scan two draft replies")
            # Ask the MCP server itself (the single writer) to run the
            # gate, so the answer never comes from a stale snapshot.
            narrator.note("gate runs inside the MCP server (verify_reply)")

            stale_draft = (
                "Heads up: the payments DB is on Postgres 16, "
                "so use pg_dump for backups."
            )
            narrator.note(f"draft a: {stale_draft}")
            stale_result = body(
                await session.call_tool("verify_reply", {"text": stale_draft})
            )
            stale_findings = stale_result["findings"]
            narrator.result(_findings_text(stale_findings))

            fresh_draft = (
                "The payments database now runs MySQL 8, "
                "backups use mysqldump."
            )
            narrator.note(f"draft b: {fresh_draft}")
            fresh_result = body(
                await session.call_tool("verify_reply", {"text": fresh_draft})
            )
            fresh_findings = fresh_result["findings"]
            narrator.result(_findings_text(fresh_findings))

            contradicted = [
                finding
                for finding in stale_findings
                if finding["verdict"] == "CONTRADICTED"
            ]
            record(
                9,
                "gate blocks stale Postgres reply, passes MySQL reply",
                len(contradicted) == 1
                and contradicted[0]["memory_id"] == new_id
                and MIGRATION in contradicted[0]["message"]
                and not stale_result["ok"]
                and fresh_result["ok"]
                and not any(
                    finding["verdict"] == "CONTRADICTED"
                    for finding in fresh_findings
                ),
            )

    # -------------------------------------------------------- summary block
    print()
    print("SUMMARY")
    for number, expected, passed in outcomes:
        verdict = "PASS" if passed else "FAIL"
        print(narrator.paint(f"  {number}. {expected}: {verdict}"))

    return 0 if all(passed for _, _, passed in outcomes) else 1


def _tag(memory: dict) -> str:
    fact = bool(memory["grounded"]) and not memory["superseded"]
    return f'{memory["state"]}, fact' if fact else memory["state"]


def _findings_text(findings: list[dict]) -> str:
    if not findings:
        return "no findings"
    return "\n".join(
        f'{finding["verdict"]} {finding["message"]}' for finding in findings
    )


def _recall_text(results: list[dict]) -> str:
    if not results:
        return "no memories matched"
    return "\n".join(
        f'{entry["id"]} [{_tag(entry)}] {entry["text"]}' for entry in results
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m demo.run_demo",
        description="Run the scripted LMNL demo against the MCP server.",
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
    return asyncio.run(run(args.db, max(0.0, args.pace), color))


if __name__ == "__main__":
    raise SystemExit(main())
