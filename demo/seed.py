"""Seed the demo memory store through :class:`lmnl.memory.Memory`.

Usage::

    python -m demo.seed --db PATH [--reset]

``--reset`` removes the store directory first, but only when that path is
a directory whose name ends in ``-db``. This keeps a typo from deleting
something that is not a demo store.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from lmnl.memory import Memory

DOCS = Path(__file__).resolve().parent / "docs"
REPO_ROOT = Path(__file__).resolve().parents[1]

ADR = "demo/docs/adr-007-payments-database.md"
ROSTER = "demo/docs/team-roster.md"
RELEASE = "demo/docs/release-plan.md"
MIGRATION = "demo/docs/migration-2026-12.md"


def read_excerpt(filename: str, needle: str) -> str:
    """Return the first line of ``demo/docs/<filename>`` containing ``needle``."""
    path = DOCS / filename
    text = path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if needle in line:
            return line.strip()
    raise ValueError(f"{filename} has no line containing {needle!r}")


def document(ref: str, excerpt: str) -> dict:
    return {
        "kind": "document",
        "ref": ref,
        "supports": True,
        "excerpt": excerpt,
    }


def generated(ref: str) -> dict:
    return {"kind": "generated", "ref": ref, "supports": True}


def _reset(path: Path) -> None:
    if not path.exists():
        return
    if not path.is_dir() or not path.name.endswith("-db"):
        raise ValueError(
            f"refusing to delete {path}: --reset only removes a directory "
            "whose name ends in '-db'"
        )
    shutil.rmtree(path)


def seed(db_path: str, reset: bool = False) -> dict[str, dict]:
    """Reset (optionally) and seed the demo store. Returns the memories by name."""
    path = Path(db_path)
    if reset:
        _reset(path)

    memory = Memory(str(path), docs_root=str(REPO_ROOT))
    try:
        postgres = memory.remember(
            "The payments database is Postgres 16",
            state="established",
            evidence=[
                document(
                    ADR,
                    read_excerpt(
                        "adr-007-payments-database.md", "PostgreSQL 16"
                    ),
                )
            ],
            subject="payments database",
            predicate="is",
            value="Postgres 16",
        )["memory"]

        backup = memory.remember(
            "Payments backups run nightly with pg_dump",
            state="derived",
            derived_from=[postgres["id"]],
        )["memory"]

        owner = memory.remember(
            "The payments service owner is Priya Raman",
            state="established",
            evidence=[
                document(
                    ROSTER,
                    read_excerpt("team-roster.md", "Service owner: Priya Raman"),
                )
            ],
            subject="payments service owner",
            predicate="is",
            value="Priya Raman",
        )["memory"]

        release = memory.remember(
            "Payments v2 releases on 2027-01-20",
            state="established",
            evidence=[
                document(
                    RELEASE,
                    read_excerpt("release-plan.md", "Target date: 2027-01-20"),
                )
            ],
            subject="payments v2 release",
            predicate="is",
            value="2027-01-20",
        )["memory"]

        assumption = memory.remember(
            "The payments team prefers Friday deploys",
            state="assumption",
        )["memory"]

        tagline = memory.remember(
            "Draft tagline: payments that never sleep",
            state="created",
            evidence=[generated("chat:turn-2")],
        )["memory"]
    finally:
        memory.close()

    seeded = {
        "postgres": postgres,
        "backup": backup,
        "owner": owner,
        "release": release,
        "assumption": assumption,
        "tagline": tagline,
    }
    for item in seeded.values():
        print(f'{item["id"]} {item["state"]} {item["text"]}')
    return seeded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m demo.seed",
        description="Seed the LMNL demo memory store.",
    )
    parser.add_argument("--db", required=True, help="Path to the memory store.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete the store first (only a directory ending in '-db').",
    )
    args = parser.parse_args(argv)

    try:
        seed(args.db, reset=args.reset)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
