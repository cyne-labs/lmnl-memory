"""One hook module for every hook-capable harness.

Run as ``python -m lmnl.hook --harness {claude,codex,gemini,antigravity}
--event
{start,stop} --db PATH``. The harness sends a JSON object on stdin; the
hook prints a JSON decision on stdout, in the shape that harness expects.

``start`` prints the memory index as injected context. ``stop`` finds the
last assistant text, runs the shared ``tools.verify_reply`` over it and,
if a finding is CONTRADICTED, prints a block decision whose reason starts
with ``LMNL gate:``. UNGROUNDED findings go to stderr as warnings.

The hook must never break the agent session: any failure (missing db,
bad JSON, lock) writes one line to stderr, prints nothing and exits 0.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import tools
from .index import build_index
from .store import Store

HARNESSES = ("claude", "codex", "gemini", "antigravity")

# The decision word each harness expects for "do not stop yet".
_BLOCK_DECISION = {"claude": "block", "codex": "block", "gemini": "deny",
                   "antigravity": "continue"}

# The payload key that signals the agent already had one correction.
_LOOP_GUARD = {
    "claude": "stop_hook_active",
    "codex": "stop_hook_active",
    "gemini": "stop_hook_active",
    "antigravity": "continuationActive",
}

# Payload key that carries the final reply directly, when the harness
# sends one.
_REPLY_KEY = {
    "claude": "last_assistant_message",
    "codex": "last_assistant_message",
    "gemini": "prompt_response",
    # antigravity sends no reply text: see _antigravity_text.
}


def _content(entry: dict):
    """The entry's content: real Claude Code entries carry it at
    ``entry["message"]["content"]``, fall back to ``entry["content"]"."""
    return (entry.get("message") or {}).get("content", entry.get("content"))


def _is_skipped(entry: dict) -> bool:
    """isMeta / isSidechain entries are skipped entirely."""
    return bool(entry.get("isMeta")) or bool(entry.get("isSidechain"))


def _is_user_message(entry: dict) -> bool:
    """A user entry with a real user message: content is a string, or a
    list containing a text block. Tool results are not user messages."""
    content = _content(entry)
    if isinstance(content, str):
        return True
    if isinstance(content, list):
        return any(
            isinstance(block, dict) and block.get("type") == "text"
            for block in content
        )
    return False


def _load_entries(path: str) -> list[dict]:
    """Parse a JSONL transcript, skipping lines that fail to parse or
    have another shape."""
    entries: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            entries.append(entry)
    return entries


def _final_assistant_text(entries: list[dict]) -> str:
    """Collect the text of the final assistant turn: all assistant text
    blocks after the last real user message."""
    last_user = None
    for i, entry in enumerate(entries):
        if _is_skipped(entry):
            continue
        if entry.get("type") == "user" and _is_user_message(entry):
            last_user = i
    start = last_user + 1 if last_user is not None else 0
    blocks: list[str] = []
    for entry in entries[start:]:
        if _is_skipped(entry) or entry.get("type") != "assistant":
            continue
        content = _content(entry)
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(
                block.get("text"), str
            ):
                blocks.append(block["text"])
    return "\n".join(blocks)


_ASSISTANT_ROLES = ("assistant", "model", "agent", "ai")


def _entry_text(entry: dict) -> str | None:
    """Text of one transcript entry, if it is an assistant entry."""
    role = entry.get("role") or entry.get("type") or entry.get("author")
    if not isinstance(role, str) or role.lower() not in _ASSISTANT_ROLES:
        return None
    content = entry.get("content", entry.get("text", entry.get("message")))
    if isinstance(content, dict):
        content = content.get("content", content.get("text"))
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts) if parts else None
    return None


def _antigravity_text(path: str) -> str | None:
    """Last assistant text in an antigravity ``transcriptPath``, read as
    JSONL or as one JSON document (a list, or an object holding one).
    None when the file is missing or has a shape we cannot parse."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        _warn(f"cannot read transcript: {exc}")
        return None
    entries: list = []
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError:
        doc = None
        for line in raw.splitlines():
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if isinstance(doc, list):
        entries = doc
    elif isinstance(doc, dict):
        for key in ("messages", "steps", "entries", "transcript"):
            if isinstance(doc.get(key), list):
                entries = doc[key]
                break
        else:
            entries = [doc]
    for entry in reversed(entries):
        if (
            isinstance(entry, dict)
            and entry.get("source") == "MODEL"
            and entry.get("type") == "PLANNER_RESPONSE"
            and isinstance(entry.get("content"), str)
            and entry["content"].strip()
        ):
            return entry["content"]
    for entry in reversed(entries):
        if isinstance(entry, dict):
            text = _entry_text(entry)
            if text:
                return text
    _warn("transcript has no assistant text")
    return None


def _warn(message: str) -> None:
    print(f"lmnl hook: {message}", file=sys.stderr)


def _reply_text(harness: str, payload: dict) -> str | None:
    """The last assistant text for this harness, or None to allow the
    reply (a warning has been written)."""
    if harness == "antigravity":
        path = payload.get("transcriptPath")
        if not isinstance(path, str) or not path:
            _warn("missing transcriptPath")
            return None
        return _antigravity_text(path)
    direct = payload.get(_REPLY_KEY[harness])
    if isinstance(direct, str):
        return direct
    if harness != "claude":
        _warn(f"payload has no {_REPLY_KEY[harness]}")
        return None
    transcript_path = payload.get("transcript_path")
    if not isinstance(transcript_path, str) or not transcript_path:
        _warn("missing transcript_path")
        return None
    try:
        entries = _load_entries(transcript_path)
    except OSError as exc:
        _warn(f"cannot read transcript: {exc}")
        return None
    if not entries:
        _warn("transcript has no parseable entries")
        return None
    return _final_assistant_text(entries)


def _start(harness: str, db: str) -> int:
    try:
        store = Store(db, read_only=True)
    except Exception as exc:
        _warn(f"cannot open store: {exc}")
        return 0
    try:
        index = build_index(store)
    except Exception as exc:
        _warn(f"cannot build index: {exc}")
        return 0
    finally:
        store.close()
    if harness == "antigravity":
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": index}}]}))
        return 0
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": index,
                }
            }
        )
    )
    return 0


def _stop(harness: str, payload: dict, db: str) -> int:
    if payload.get(_LOOP_GUARD[harness]):
        # The agent already had one correction; never output.
        return 0
    text = _reply_text(harness, payload)
    if text is None:
        return 0
    try:
        store = Store(db, read_only=True)
    except Exception as exc:
        _warn(f"cannot open store: {exc}")
        return 0
    try:
        result = tools.verify_reply(store, text)
    except Exception as exc:
        _warn(f"cannot load keys: {exc}")
        return 0
    finally:
        store.close()

    findings = result["findings"]
    for finding in findings:
        if finding["verdict"] == "UNGROUNDED":
            print(f"lmnl gate (ungrounded): {finding['message']}", file=sys.stderr)

    contradicted = [f for f in findings if f["verdict"] == "CONTRADICTED"]
    if contradicted:
        reason = (
            "LMNL gate: "
            + "; ".join(f["message"] for f in contradicted)
            + " Correct your reply: state what memory holds and cite the "
            "source, or call check / remember with real evidence if memory is "
            "out of date."
        )
        print(json.dumps({"decision": _BLOCK_DECISION[harness], "reason": reason}))
    return 0


class _ArgError(Exception):
    """A command-line argument error; the hook allows and exits 0."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # argparse would exit 2
        raise _ArgError(message)


def parse_args(parser: argparse.ArgumentParser, argv) -> argparse.Namespace | None:
    """Parse ``argv``; on any argument error write one stderr line and
    return None, so a misconfigured hook never breaks the session."""
    try:
        return parser.parse_args(argv)
    except _ArgError as exc:
        _warn(f"bad arguments: {exc}")
    return None


def main(argv: list[str] | None = None) -> int:
    # Never crash on non-UTF-8 bytes in the hook's I/O.
    try:
        sys.stderr.reconfigure(errors="replace")
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    parser = _Parser(
        prog="lmnl.hook", description="LMNL hook for hook-capable harnesses"
    )
    parser.add_argument("--harness", required=True, choices=HARNESSES)
    parser.add_argument("--event", required=True, choices=("start", "stop"))
    parser.add_argument("--db", required=True, help="path to the Relate store")
    args = parse_args(parser, argv)
    if args is None:
        return 0
    try:
        raw = sys.stdin.read()
    except Exception as exc:
        _warn(f"cannot read stdin: {exc}")
        return 0
    if args.event == "start":
        # The start payload is not needed.
        return _start(args.harness, args.db)
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("hook payload is not a JSON object")
    except Exception as exc:
        _warn(f"failed to parse hook payload: {exc}")
        return 0
    return _stop(args.harness, payload, args.db)


def run_wrapper(entry) -> None:
    """Run ``entry`` as a script; the hook never breaks the session."""
    try:
        sys.exit(entry())
    except SystemExit:
        raise
    except BaseException as exc:  # the hook must never break the agent session
        _warn(f"internal error: {exc}")
        sys.exit(0)


if __name__ == "__main__":
    run_wrapper(main)
