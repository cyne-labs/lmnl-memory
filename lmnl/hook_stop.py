"""Claude Code ``Stop`` hook for the LMNL gate.

Thin wrapper over :mod:`lmnl.hook` with ``--harness claude --event stop``.
Run as ``python -m lmnl.hook_stop --db PATH``. See :mod:`lmnl.hook` for the
payload, the decision and the failure rules.
"""

from __future__ import annotations

from . import hook


def main(argv: list[str] | None = None) -> int:
    parser = hook._Parser(
        prog="lmnl.hook_stop", description="Claude Code Stop hook for the LMNL gate"
    )
    parser.add_argument("--db", required=True, help="path to the Relate store")
    args = hook.parse_args(parser, argv)
    if args is None:
        return 0
    return hook.main(["--harness", "claude", "--event", "stop", "--db", args.db])


if __name__ == "__main__":
    hook.run_wrapper(main)
