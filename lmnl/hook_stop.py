"""Claude Code ``Stop`` hook for the LMNL gate.

Run as ``python -m lmnl.hook_stop --db PATH``. Claude Code sends a JSON
object on stdin with at least ``transcript_path`` and
``stop_hook_active``. The transcript is JSONL; assistant entries have
``"type": "assistant"`` and ``message.content`` as a list of blocks,
where text blocks are ``{"type": "text", "text": ...}``.

The hook scans only the final assistant turn (all assistant text blocks
after the last real user message; tool-result entries are not user
messages). If any finding is CONTRADICTED it prints
``{"decision": "block", "reason": "..."}`` to stdout (the reason starts
with ``LMNL gate:`` and ends with an instruction to correct the reply)
and exits 0. UNGROUNDED findings go to stderr as warnings.

The hook must never break the agent session: any internal error
(missing db, bad JSON, lock) is written to stderr and the hook exits 0.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import tools
from .store import Store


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


def main(argv: list[str] | None = None) -> int:
    # Never crash on non-UTF-8 bytes in the hook's I/O.
    try:
        sys.stderr.reconfigure(errors="replace")
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(
        prog="lmnl.hook_stop", description="Claude Code Stop hook for the LMNL gate"
    )
    parser.add_argument("--db", required=True, help="path to the Relate store")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("hook payload is not a JSON object")
    except Exception as exc:
        print(f"lmnl hook: failed to parse hook payload: {exc}", file=sys.stderr)
        return 0

    if payload.get("stop_hook_active"):
        # Claude Code asks us to stop the loop; never output.
        return 0

    last_assistant_message = payload.get("last_assistant_message")
    if isinstance(last_assistant_message, str):
        # The payload carries the final reply directly; skip the transcript.
        text = last_assistant_message
    else:
        transcript_path = payload.get("transcript_path")
        if not isinstance(transcript_path, str) or not transcript_path:
            print("lmnl hook: missing transcript_path", file=sys.stderr)
            return 0

        try:
            entries = _load_entries(transcript_path)
        except OSError as exc:
            print(f"lmnl hook: cannot read transcript: {exc}", file=sys.stderr)
            return 0
        if not entries:
            print("lmnl hook: transcript has no parseable entries", file=sys.stderr)
            return 0

        text = _final_assistant_text(entries)
    try:
        store = Store(args.db, read_only=True)
    except Exception as exc:
        print(f"lmnl hook: cannot open store: {exc}", file=sys.stderr)
        return 0
    try:
        result = tools.verify_reply(store, text)
    except Exception as exc:
        print(f"lmnl hook: cannot load keys: {exc}", file=sys.stderr)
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
        print(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # the hook must never break the agent session
        print(f"lmnl hook: internal error: {exc}", file=sys.stderr)
        sys.exit(0)
