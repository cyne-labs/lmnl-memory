"""The LMNL JSON CLI: the MCP tools as commands.

Usage::

    python -m lmnl.cli --db PATH <tool> [JSON]
    python -m lmnl.cli --db PATH verify_reply - < draft.json

``<tool>`` is one of ``remember``, ``check``, ``recall``,
``attach_evidence``, ``explain``, ``index`` or ``verify_reply``. ``JSON``
is the tool's arguments as one JSON object; omit it for ``{}`` or use
``-`` to read the JSON from stdin.

The CLI prints exactly what the MCP tool returns, as JSON on one line,
on stdout. Read-only tools (``recall``, ``explain``, ``index``,
``verify_reply``) open the store read-only, so they work while the MCP
server (or any other writer) holds the store. Write tools
(``remember``, ``check``, ``attach_evidence``) open the writer.

Exit codes: 0 on success, 1 for ``verify_reply`` when a finding is
CONTRADICTED, 2 on bad input, 3 when the store is locked by another
LMNL process.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import rules, tools
from .memory import Memory
from .store import Store

_TOOLS = (
    "remember",
    "check",
    "recall",
    "fuzzy_recall",
    "attach_evidence",
    "explain",
    "index",
    "verify_reply",
)
_WRITE_TOOLS = ("remember", "check", "attach_evidence")

_LOCKED_ERROR = (
    "store is locked by another LMNL process; use that process "
    "(for example its MCP server) instead"
)


def _print_json(payload: dict) -> None:
    print(json.dumps(payload))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lmnl",
        description=(
            "The LMNL tools as commands: remember, check, recall, "
            "fuzzy_recall, attach_evidence, explain, index or verify_reply."
        ),
    )
    parser.add_argument(
        "--db",
        required=True,
        help="Path to the memory directory store (created if missing).",
    )
    parser.add_argument(
        "--docs-root",
        default=None,
        help="Directory to verify document evidence against. Defaults to "
        "the current working directory; pass --no-verify-documents to turn "
        "verification off.",
    )
    parser.add_argument(
        "--no-verify-documents",
        action="store_true",
        help="Do not verify document evidence. Document evidence is "
        "verified against --docs-root when verification is on.",
    )
    parser.add_argument(
        "tool",
        choices=_TOOLS + ("instructions",),
        help="The tool to run. (instructions, not a memory tool, prints "
        "the MCP server's INSTRUCTIONS text.)",
    )
    parser.add_argument(
        "json",
        nargs="?",
        default=None,
        help="The tool's arguments as one JSON object; '-' reads them "
        "from stdin.",
    )
    args = parser.parse_args(argv)

    if args.tool == "instructions":
        # Hidden: lets adapters without MCP reuse the server's rules text.
        from .mcp_server import INSTRUCTIONS

        _print_json({"instructions": INSTRUCTIONS})
        return 0

    if args.json is None:
        raw = "{}"
    elif args.json == "-":
        raw = sys.stdin.read()
    else:
        raw = args.json
    try:
        tool_args = json.loads(raw)
    except json.JSONDecodeError as exc:
        _print_json({"error": f"invalid JSON: {exc}"})
        return 2
    if not isinstance(tool_args, dict):
        _print_json({"error": "arguments must be a JSON object"})
        return 2

    docs_root = None
    if not args.no_verify_documents:
        docs_root = (
            args.docs_root if args.docs_root is not None else str(Path.cwd())
        )

    memory: Memory | None = None
    store: Store | None = None
    try:
        if args.tool in _WRITE_TOOLS:
            memory = Memory(args.db, docs_root=docs_root)
        else:
            store = Store(args.db, read_only=True)
    except Exception as exc:  # noqa: BLE001 - report a clean CLI error
        if "storage locked" in str(exc):
            _print_json({"error": _LOCKED_ERROR})
            return 3
        _print_json({"error": str(exc)})
        return 2

    try:
        if args.tool == "check":
            # Like the MCP server, a check records a Check node, so it
            # runs through the writer (Memory.check), not the read-only
            # store function.
            result = memory.check(**tool_args)
        elif args.tool in _WRITE_TOOLS:
            result = getattr(tools, args.tool)(memory, **tool_args)
        else:
            result = getattr(tools, args.tool)(store, **tool_args)
    except rules.RuleError as exc:
        _print_json({"error": str(exc)})
        return 2
    except Exception as exc:  # noqa: BLE001 - report a clean CLI error
        _print_json({"error": str(exc)})
        return 2
    finally:
        if memory is not None:
            memory.close()
        if store is not None:
            store.close()

    _print_json(result)
    if args.tool == "verify_reply" and result.get("ok") is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
