"""Tests for the Claude Code Stop hook (lmnl/hook_stop.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from lmnl.memory import Memory

ROOT = Path(__file__).parent.parent
SUBJECT, PREDICATE = "payments database", "is"

CONTRADICTING = "The payments database runs on MySQL now."
CLEAN = "The payments database is Postgres 16."


def _build_db(tmp_path: Path) -> str:
    """Build the demo graph; return the store path."""
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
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
    finally:
        mem.close()
    return path


def _write_transcript(tmp_path: Path, entries: list[dict]) -> str:
    path = tmp_path / "transcript.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry) + "\n")
    return str(path)


def _assistant(text: str, **extra) -> dict:
    return {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        **extra,
    }


def _user(content, **extra) -> dict:
    return {
        "type": "user",
        "message": {"role": "user", "content": content},
        **extra,
    }


def _run_hook(db: str, transcript: str, payload: dict | None = None) -> subprocess.CompletedProcess:
    if payload is None:
        payload = {"transcript_path": transcript, "stop_hook_active": False}
    return subprocess.run(
        [sys.executable, "-m", "lmnl.hook_stop", "--db", db],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=ROOT,
    )


def test_contradicting_final_reply_is_blocked(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("What database does payments run on?"),
            _assistant(CONTRADICTING),
        ],
    )
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["decision"] == "block"
    assert payload["reason"].startswith("LMNL gate:")
    assert "docs/adr-007.md" in payload["reason"]
    assert "Postgres 16" in payload["reason"]


def test_clean_reply_gives_no_output(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("What database does payments run on?"),
            _assistant(CLEAN),
        ],
    )
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    assert result.stdout == ""


def test_stop_hook_active_gives_no_output_even_when_contradicting(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("What database does payments run on?"),
            _assistant(CONTRADICTING),
        ],
    )
    result = _run_hook(
        db,
        transcript,
        payload={
            "transcript_path": transcript,
            "stop_hook_active": True,
        },
    )
    assert result.returncode == 0
    assert result.stdout == ""


def test_only_final_assistant_turn_counts(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("What database does payments run on?"),
            _assistant(CONTRADICTING),
            _user("Now answer again, carefully."),
            _assistant(CLEAN),
        ],
    )
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    assert result.stdout == ""


def test_only_final_assistant_turn_is_clean(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("q1"),
            _assistant("old bad: the payments database is on MySQL 8."),
            _user("q2"),
            _assistant("clean: the payments database is on Postgres 16."),
        ],
    )
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    assert result.stdout == ""


def test_is_meta_and_is_sidechain_entries_are_skipped(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("q1"),
            _assistant(CONTRADICTING, isMeta=True),
            _user("q2"),
            _assistant(CLEAN, isSidechain=True),
        ],
    )
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    assert result.stdout == ""


def test_last_assistant_message_from_payload(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("q1"),
            _assistant(CLEAN),
        ],
    )
    result = _run_hook(
        db,
        transcript,
        payload={
            "transcript_path": transcript,
            "stop_hook_active": False,
            "last_assistant_message": CONTRADICTING,
        },
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["decision"] == "block"
    assert payload["reason"].startswith("LMNL gate:")


def test_tool_result_user_entries_do_not_end_a_turn(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(
        tmp_path,
        [
            _user("What database does payments run on?"),
            _assistant(CONTRADICTING),
            # A tool result is not a real user message: the final turn
            # still includes the contradicting assistant text above.
            _user([{"type": "tool_result", "text": "check result"}]),
            _assistant(CLEAN),
        ],
    )
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["decision"] == "block"


def test_missing_database_gives_no_crash(tmp_path):
    db = str(tmp_path / "does-not-exist")
    transcript = _write_transcript(
        tmp_path,
        [
            _user("What database does payments run on?"),
            _assistant(CONTRADICTING),
        ],
    )
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr.strip() != ""


def test_garbage_transcript_gives_no_crash(tmp_path):
    db = _build_db(tmp_path)
    transcript = _write_transcript(tmp_path, [])
    with open(transcript, "w", encoding="utf-8") as fh:
        fh.write("not json at all\n\t\t\n{broken\n")
    result = _run_hook(db, transcript)
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr.strip() != ""
