"""Tests for the read-only CLI beside an open writer."""

import subprocess
import sys
from pathlib import Path

from demo.seed import seed
from lmnl.memory import Memory

REPO_ROOT = Path(__file__).resolve().parents[1]


def cli(db, *args):
    return subprocess.run(
        [sys.executable, "-m", "lmnl.cli", "--db", str(db), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )


def tag(memory):
    fact = bool(memory["grounded"]) and not memory["superseded"]
    return f'{memory["state"]}, fact' if fact else memory["state"]


def line(memory):
    return f'{memory["id"]} [{tag(memory)}] {memory["text"]}'


def test_cli_reads_beside_an_open_writer(tmp_path):
    db = tmp_path / "cli-db"
    seeded = seed(str(db), reset=True)
    postgres_id = seeded["postgres"]["id"]

    writer = Memory(str(db))
    try:
        facts = writer.facts()
        result = cli(db, "facts")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [line(memory) for memory in facts]

        recalled = writer.recall("payments")
        result = cli(db, "recall", "payments")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [line(memory) for memory in recalled]

        explained = writer.explain(postgres_id)
        result = cli(db, "explain", postgres_id)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0] == line(explained["memory"])
        assert "1. none -> established" in result.stdout

        verdict = writer.check(
            "payments database", "is", "MySQL 8"
        )["verdict"]
        checks_before = writer.explain(postgres_id)["checks"]

        result = cli(db, "check", "payments database", "is", "MySQL 8")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0].startswith(f"{verdict}:")
        assert "no Check node was written" in result.stdout
        assert writer.explain(postgres_id)["checks"] == checks_before
    finally:
        writer.close()
