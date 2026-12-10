"""Claude Code ``SessionStart`` hook for the LMNL index.

Run as ``python -m lmnl.hook_session --db PATH``. Claude Code sends a JSON
object on stdin; the hook ignores its content and prints
``{"hookSpecificOutput": {"hookEventName": "SessionStart",
"additionalContext": "<index text>"}}`` to stdout, so the agent sees a
table of contents of what memory holds before it starts.

The hook must never break the agent session: any internal error (missing
db, bad JSON, lock) is written to stderr and the hook exits 0.
"""

from __future__ import annotations

import argparse
import json
import sys

from .index import build_index
from .store import Store


def main(argv: list[str] | None = None) -> int:
    # Never crash on non-UTF-8 bytes in the hook's I/O.
    try:
        sys.stderr.reconfigure(errors="replace")
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(
        prog="lmnl.hook_session",
        description="Claude Code SessionStart hook for the LMNL index",
    )
    parser.add_argument("--db", required=True, help="path to the Relate store")
    args = parser.parse_args(argv)
    try:
        sys.stdin.read()  # the hook payload is not needed
        store = Store(args.db, read_only=True)
    except Exception as exc:
        print(f"lmnl hook: cannot open store: {exc}", file=sys.stderr)
        return 0
    try:
        index = build_index(store)
    except Exception as exc:
        print(f"lmnl hook: cannot build index: {exc}", file=sys.stderr)
        return 0
    finally:
        store.close()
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


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # the hook must never break the agent session
        print(f"lmnl hook: internal error: {exc}", file=sys.stderr)
        sys.exit(0)
