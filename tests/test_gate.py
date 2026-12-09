"""Tests for the say-time gate (lmnl/gate.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lmnl import gate
from lmnl.memory import Memory
from lmnl.store import Store

ROOT = Path(__file__).parent.parent
SUBJECT, PREDICATE = "payments database", "is"


@pytest.fixture()
def memory(tmp_path):
    """A memory with the demo graph: established Postgres 16 (dr-007) and
    an assumption MySQL 8."""
    path = str(tmp_path / "db")
    mem = Memory(path)
    mem.remember(
        "The payments database is Postgres 16.",
        state="established",
        evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
        subject=SUBJECT,
        predicate=PREDICATE,
        value="Postgres 16",
    )
    mem.remember(
        "The payments database might be MySQL 8.",
        state="assumption",
        evidence=None,
        subject=SUBJECT,
        predicate=PREDICATE,
        value="MySQL 8",
    )
    return mem


@pytest.fixture()
def keys(memory, tmp_path):
    reader = Store(str(tmp_path / "db"), read_only=True)
    try:
        return gate.load_keys(reader)
    finally:
        reader.close()


def test_demo_case_is_contradicted(memory, keys):
    findings = gate.scan("The payments database runs on MySQL now.", keys)
    assert len(findings) == 1
    f = findings[0]
    assert f.verdict == "CONTRADICTED"
    assert f.sentence == "The payments database runs on MySQL now"
    assert f.subject == SUBJECT
    assert f.asserted == "MySQL 8"
    assert f.holds == "Postgres 16"
    assert "docs/adr-007.md" in f.refs
    assert f.message.startswith('says "MySQL 8" for payments database')


def test_matching_live_value_gives_no_finding(memory, keys):
    assert gate.scan("Payments database: Postgres 16.", keys) == []


def test_mention_without_value_gives_no_finding(memory, keys):
    assert gate.scan("The payments database is fast.", keys) == []


def test_mention_without_subject_gives_no_finding(memory, keys):
    assert gate.scan("MySQL 8 is a fine database.", keys) == []


def test_version_digits_compared_as_digits(memory, keys):
    # "MySQL 5.7" must not assert the known "MySQL 8": single-digit
    # versions are compared via re.findall(r"\d+", ...), not tokens().
    assert gate.scan("The payments database is on MySQL 5.7", keys) == []
    # Live grounded "Postgres 16" asserted as stored: no finding.
    assert gate.scan("The payments database is on Postgres 16", keys) == []
    # The known "MySQL 8" asserted with its exact version: contradicted.
    findings = gate.scan("The payments database is on MySQL 8", keys)
    assert len(findings) == 1
    assert findings[0].verdict == "CONTRADICTED"
    assert findings[0].asserted == "MySQL 8"
    assert findings[0].holds == "Postgres 16"


def test_single_digit_version_contradiction(tmp_path):
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
        old = mem.remember(
            "The runtime is Python 2.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-001.md", "supports": True}],
            subject="runtime",
            predicate=PREDICATE,
            value="Python 2",
        )
        mem.remember(
            "The runtime is Python 3.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-002.md", "supports": True}],
            subject="runtime",
            predicate=PREDICATE,
            value="Python 3",
            supersedes=old["memory"]["id"],
            reason="upgraded",
        )
        reader = Store(path, read_only=True)
        try:
            keys = gate.load_keys(reader)
        finally:
            reader.close()

        findings = gate.scan("the runtime is Python 2", keys)
        assert len(findings) == 1
        assert findings[0].verdict == "CONTRADICTED"
        assert findings[0].holds == "Python 3"
        assert findings[0].asserted == "Python 2"

        assert gate.scan("the runtime is Python 3", keys) == []
    finally:
        mem.close()


def test_negated_value_gives_no_finding(memory, keys):
    assert gate.scan("The payments database is not MySQL 8.", keys) == []


def test_abbrev_db_expands(memory, keys):
    findings = gate.scan("The payments DB is on MySQL", keys)
    assert len(findings) == 1
    assert findings[0].verdict == "CONTRADICTED"
    assert findings[0].asserted == "MySQL 8"
    assert findings[0].holds == "Postgres 16"


def test_dot_in_version_stays_one_sentence(memory, keys):
    # "MySQL 8.0" stays one sentence: the dot is not followed by
    # whitespace, so the version number is not split out.
    findings = gate.scan("The payments database is on MySQL 8.0.", keys)
    assert len(findings) == 1
    assert findings[0].sentence == "The payments database is on MySQL 8.0"
    assert findings[0].asserted == "MySQL 8"


def test_fenced_blocks_are_ignored(memory, keys):
    assert gate.scan("```\nThe payments database is on MySQL 8.\n```\n", keys) == []
    assert gate.scan("~~~\nThe payments database is on MySQL 8.\n~~~\n", keys) == []


def test_inline_fence_on_one_line_does_not_hide_text(memory, keys):
    findings = gate.scan("```The payments database is on MySQL 8.```", keys)
    assert len(findings) == 1
    assert findings[0].verdict == "CONTRADICTED"


def test_unclosed_fence_is_scanned_as_normal_text(memory, keys):
    findings = gate.scan("```\nThe payments database is on MySQL 8.", keys)
    assert len(findings) == 1
    assert findings[0].verdict == "CONTRADICTED"


def test_versions_superseded_value_is_contradicted(tmp_path):
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
        old = mem.remember(
            "The payments database is Postgres 15.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-001.md", "supports": True}],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="Postgres 15",
        )
        mem.remember(
            "The payments database is Postgres 16.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="Postgres 16",
            supersedes=old["memory"]["id"],
            reason="upgraded",
        )
        reader = Store(path, read_only=True)
        try:
            keys = gate.load_keys(reader)
        finally:
            reader.close()

        findings = gate.scan("payments database is on Postgres 15", keys)
        assert len(findings) == 1
        assert findings[0].verdict == "CONTRADICTED"
        assert findings[0].holds == "Postgres 16"
        assert findings[0].asserted == "Postgres 15"
        assert "docs/adr-007.md" in findings[0].refs

        assert gate.scan("payments database is Postgres 16", keys) == []
    finally:
        mem.close()


def test_after_migration_old_value_is_contradicted(tmp_path):
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
        old = mem.remember(
            "The payments database is Postgres 16.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="Postgres 16",
        )
        mem.remember(
            "The payments database is MySQL 8.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/migration-2026-12.md", "supports": True}],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="MySQL 8",
            supersedes=old["memory"]["id"],
            reason="migration to MySQL",
        )
        reader = Store(path, read_only=True)
        try:
            keys = gate.load_keys(reader)
        finally:
            reader.close()

        findings = gate.scan("payments database is Postgres 16", keys)
        assert len(findings) == 1
        assert findings[0].verdict == "CONTRADICTED"
        assert findings[0].holds == "MySQL 8"
        assert findings[0].asserted == "Postgres 16"
        assert findings[0].refs == ("docs/migration-2026-12.md",)

        assert gate.scan("payments database is MySQL 8", keys) == []
    finally:
        mem.close()


def test_ungrounded_value_gives_ungrounded_not_contradicted(tmp_path):
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
        mem.remember(
            "The payments database is Postgres 16.",
            state="assumption",
            evidence=None,
            subject=SUBJECT,
            predicate=PREDICATE,
            value="Postgres 16",
        )
        reader = Store(path, read_only=True)
        try:
            keys = gate.load_keys(reader)
        finally:
            reader.close()

        findings = gate.scan("payments database is Postgres 16", keys)
        assert len(findings) == 1
        assert findings[0].verdict == "UNGROUNDED"
        assert findings[0].holds is None
        assert findings[0].memory_id == "m-1"
        assert findings[0].refs == ()
    finally:
        mem.close()


def test_plural_matching(tmp_path):
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
        mem.remember(
            "The payment database is Postgres 16.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
            subject="payment database",
            predicate=PREDICATE,
            value="Postgres 16",
        )
        mem.remember(
            "The payment database might be MySQL 8.",
            state="assumption",
            evidence=None,
            subject="payment database",
            predicate=PREDICATE,
            value="MySQL 8",
        )
        reader = Store(path, read_only=True)
        try:
            keys = gate.load_keys(reader)
        finally:
            reader.close()

        # "payments databases" (both pluralized) still mentions the subject
        # and asserts the live value, so nothing is flagged.
        assert gate.scan("The payments databases are on Postgres 16.", keys) == []

        # Same plurals with a wrong value do get flagged.
        findings = gate.scan("The payments databases are on MySQL 8.", keys)
        assert len(findings) == 1
        assert findings[0].verdict == "CONTRADICTED"
        assert findings[0].holds == "Postgres 16"
    finally:
        mem.close()


def test_code_fences_are_ignored(memory, keys):
    text = (
        "```\n"
        "The payments database runs on MySQL now.\n"
        "```\n"
        "The payments database is Postgres 16."
    )
    assert gate.scan(text, keys) == []


def test_findings_in_order_and_deduplicated(tmp_path):
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
        old = mem.remember(
            "The payments database is Postgres 15.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-001.md", "supports": True}],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="Postgres 15",
        )
        mem.remember(
            "The payments database is Postgres 16.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
            subject=SUBJECT,
            predicate=PREDICATE,
            value="Postgres 16",
            supersedes=old["memory"]["id"],
            reason="upgraded",
        )
        mem.remember(
            "The payments database might be MySQL 8.",
            state="assumption",
            evidence=None,
            subject=SUBJECT,
            predicate=PREDICATE,
            value="MySQL 8",
        )
        reader = Store(path, read_only=True)
        try:
            keys = gate.load_keys(reader)
        finally:
            reader.close()

        text = (
            "The payments database is Postgres 15. "
            "The payments database is MySQL 8. "
            "The payments database is Postgres 15."
        )
        findings = gate.scan(text, keys)
        assert len(findings) == 2
        assert findings[0].asserted == "Postgres 15"
        assert findings[1].asserted == "MySQL 8"
        assert all(f.holds == "Postgres 16" for f in findings)
    finally:
        mem.close()


def test_load_keys_read_only_while_writer_open(memory, tmp_path):
    # The writer Memory stays open for the whole test; load_keys runs on a
    # read-only connection to the same directory.
    reader = Store(str(tmp_path / "db"), read_only=True)
    try:
        keys = gate.load_keys(reader)
    finally:
        reader.close()
    assert len(keys) == 1
    assert keys[0].subject == SUBJECT
    assert keys[0].predicate == PREDICATE
    assert len(keys[0].values) == 2
    assert keys[0].values[0].value == "Postgres 16"
    assert keys[0].values[0].grounded is True
    assert keys[0].values[0].refs == ("docs/adr-007.md",)
    assert keys[0].values[1].value == "MySQL 8"
    assert keys[0].values[1].grounded is False


def _run_gate(db: str, text: str = None, file: str = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-m", "lmnl.gate", "--db", db]
    if text is not None:
        cmd += ["--text", text]
    elif file is not None:
        cmd += ["--file", file]
    return subprocess.run(
        cmd, capture_output=True, text=True, cwd=ROOT
    )


def test_cli_exit_codes(tmp_path, memory, keys):
    path = str(tmp_path / "db")
    contradictory = _run_gate(
        path, text="The payments database runs on MySQL now."
    )
    assert contradictory.returncode == 1
    assert "docs/adr-007.md" in contradictory.stdout

    clean = _run_gate(path, text="The payments database is Postgres 16.")
    assert clean.returncode == 0
    assert clean.stdout == ""

    # --file works too.
    text_file = tmp_path / "reply.txt"
    text_file.write_text("The payments database runs on MySQL now.", encoding="utf-8")
    from_file = _run_gate(path, file=str(text_file))
    assert from_file.returncode == 1


def test_cli_json_dumps_findings(memory, keys):
    # Findings and keys survive json.dumps (only plain types).
    findings = gate.scan("The payments database runs on MySQL now.", keys)
    json.dumps({"findings": [vars(f) for f in findings]})
