"""Claude Code ``SessionStart`` hook for the LMNL index.

Thin wrapper over :mod:`lmnl.hook` with ``--harness claude --event start``.
Run as ``python -m lmnl.hook_session --db PATH``. See :mod:`lmnl.hook` for the
payload, the decision and the failure rules.
"""

from __future__ import annotations

from . import hook


def main(argv: list[str] | None = None) -> int:
    parser = hook._Parser(
        prog="lmnl.hook_session", description="Claude Code SessionStart hook for the LMNL index"
    )
    parser.add_argument("--db", required=True, help="path to the Relate store")
    args = hook.parse_args(parser, argv)
    if args is None:
        return 0
    return hook.main(["--harness", "claude", "--event", "start", "--db", args.db])


if __name__ == "__main__":
    hook.run_wrapper(main)
