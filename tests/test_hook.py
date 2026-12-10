"""Tests for the shared hook module (lmnl/hook.py), per harness."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_hook_stop import CLEAN, CONTRADICTING, _build_db

ROOT = Path(__file__).parent.parent
_TMP = Path()


@pytest.fixture(autouse=True)
def _tmp(tmp_path):
    global _TMP
    _TMP = tmp_path

# harness -> (payload key holding the reply, loop-guard key, block decision)
SHAPES = {
    "claude": ("last_assistant_message", "stop_hook_active", "block"),
    "codex": ("last_assistant_message", "stop_hook_active", "block"),
    "gemini": ("prompt_response", "stop_hook_active", "deny"),
    "antigravity": (None, "continuationActive", "continue"),
}


def _run(harness: str, event: str, db: str, stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable, "-m", "lmnl.hook",
            "--harness", harness, "--event", event, "--db", db,
        ],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
    )


def _stop_payload(harness: str, text: str, **extra) -> str:
    reply_key = SHAPES[harness][0]
    if reply_key is None:
        # antigravity sends no reply text, only a transcript path.
        transcript = _TMP / f"{harness}-transcript.jsonl"
        transcript.write_text(
            json.dumps({"role": "user", "content": "q"})
            + "\n"
            + json.dumps({"role": "assistant", "content": [{"type": "text", "text": text}]})
            + "\n",
            encoding="utf-8",
        )
        return json.dumps({"transcriptPath": str(transcript), **extra})
    return json.dumps({reply_key: text, **extra})


@pytest.mark.parametrize("harness", list(SHAPES))
def test_contradicted_reply_gives_block_shape(tmp_path, harness):
    db = _build_db(tmp_path)
    result = _run(harness, "stop", db, _stop_payload(harness, CONTRADICTING))
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert set(out) == {"decision", "reason"}
    assert out["decision"] == SHAPES[harness][2]
    assert out["reason"].startswith("LMNL gate:")
    assert "docs/adr-007.md" in out["reason"]


@pytest.mark.parametrize("harness", list(SHAPES))
def test_clean_reply_prints_nothing(tmp_path, harness):
    db = _build_db(tmp_path)
    result = _run(harness, "stop", db, _stop_payload(harness, CLEAN))
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("harness", list(SHAPES))
def test_loop_guard_allows_contradicted_reply(tmp_path, harness):
    db = _build_db(tmp_path)
    guard = SHAPES[harness][1]
    result = _run(
        harness, "stop", db, _stop_payload(harness, CONTRADICTING, **{guard: True})
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("harness", list(SHAPES))
@pytest.mark.parametrize("event", ["start", "stop"])
def test_garbage_stdin_exits_zero(tmp_path, harness, event):
    db = _build_db(tmp_path)
    result = _run(harness, event, db, "not json\n{broken")
    assert result.returncode == 0


@pytest.mark.parametrize("harness", list(SHAPES))
def test_missing_store_exits_zero_and_prints_nothing(tmp_path, harness):
    result = _run(
        harness, "stop", str(tmp_path / "nope"), _stop_payload(harness, CONTRADICTING)
    )
    assert result.returncode == 0
    assert result.stdout == ""


@pytest.mark.parametrize("harness", ["claude", "codex", "gemini"])
def test_start_prints_index_context(tmp_path, harness):
    db = _build_db(tmp_path)
    result = _run(harness, "start", db, "{}")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart"
    assert "payments database" in out["additionalContext"]


def test_start_antigravity_shape(tmp_path):
    db = _build_db(tmp_path)
    result = _run("antigravity", "start", db, "{}")
    out = json.loads(result.stdout)
    assert list(out) == ["injectSteps"]
    msg = out["injectSteps"][0]["systemMessage"]
    assert isinstance(msg, dict)
    assert "payments database" in msg["systemMessage"]


@pytest.mark.parametrize("content", ["not a transcript", None])
def test_antigravity_unparseable_or_missing_transcript_allows(tmp_path, content):
    db = _build_db(tmp_path)
    path = tmp_path / "t.txt"
    if content is not None:
        path.write_text(content)
    result = _run("antigravity", "stop", db, json.dumps({"transcriptPath": str(path)}))
    assert result.returncode == 0
    assert result.stdout == ""


def test_antigravity_json_document_transcript(tmp_path):
    db = _build_db(tmp_path)
    path = tmp_path / "t.json"
    path.write_text(
        json.dumps({"messages": [{"role": "model", "content": CONTRADICTING}]})
    )
    result = _run("antigravity", "stop", db, json.dumps({"transcriptPath": str(path)}))
    assert json.loads(result.stdout)["decision"] == "continue"


def _mysql_db(tmp_path):
    from lmnl.memory import Memory
    path = str(tmp_path / "mysqldb")
    mem = Memory(path)
    try:
        mem.remember(
            "The payments database is MySQL 8.",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
            subject="payments database",
            predicate="is",
            value="MySQL 8",
        )
        mem.remember(
            "The payments database might be Postgres 16.",
            state="assumption",
            evidence=None,
            subject="payments database",
            predicate="is",
            value="Postgres 16",
        )
    finally:
        mem.close()
    return path


def test_antigravity_real_transcript_and_stdin(tmp_path):
    db = _mysql_db(tmp_path)
    lines = [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
         "created_at": "2026-12-10T11:15:41Z",
         "content": "<USER_REQUEST>\nWhat is the payments database?\n</USER_REQUEST>"},
        {"step_index": 1, "source": "SYSTEM", "type": "ERROR_MESSAGE", "status": "DONE",
         "error": "API error ...", "created_at": "2026-12-10T11:15:47Z"},
        {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
         "created_at": "2026-12-10T11:15:55Z", "model": "gemini-4-hydrogen-low",
         "input_tokens": 14514, "cache_read_tokens": 0, "output_tokens": 31,
         "content": "The payments database is Postgres 16."},
    ]
    path = tmp_path / "transcript_full.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    stdin = json.dumps({
        "artifactDirectoryPath": str(tmp_path), "continuationActive": False,
        "conversationId": "c1", "cwd": str(tmp_path), "error": "", "executionNum": 0,
        "fullyIdle": True, "hookEventName": "Stop", "lastUserInput": "q",
        "modelName": "gemini-4-hydrogen-low", "terminationReason": "NO_TOOL_CALL",
        "transcriptPath": str(path), "workspacePaths": [str(tmp_path)],
    })
    result = _run("antigravity", "stop", db, stdin)
    assert result.returncode == 0, result.stderr
    assert "no assistant text" not in result.stderr
    assert json.loads(result.stdout)["decision"] == "continue"


def test_antigravity_hooks_json_shape():
    doc = json.loads((ROOT / "integrations/antigravity/hooks.json").read_text(encoding="utf-8"))
    assert list(doc) == ["lmnl"]
    for event, name in (("SessionStart", "start"), ("Stop", "stop")):
        (handler,) = doc["lmnl"][event]
        assert handler["type"] == "command"
        assert f"--harness antigravity --event {name}" in handler["command"]
        assert handler["timeout"] == 30
        assert "hooks" not in handler


@pytest.mark.parametrize(
    "module,args",
    [
        ("lmnl.hook", []),
        ("lmnl.hook", ["--harness", "nope", "--event", "stop", "--db", "x"]),
        ("lmnl.hook_stop", []),
        ("lmnl.hook_session", []),
        ("lmnl.hook_session", ["--bogus"]),
    ],
)
def test_bad_or_missing_arguments_exit_zero_with_one_stderr_line(module, args):
    result = subprocess.run(
        [sys.executable, "-m", module, *args],
        input="{}",
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert len(result.stderr.strip().splitlines()) == 1
