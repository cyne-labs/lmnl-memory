"""Thin wrapper around a Relate connection.

A Store owns exactly one Relate connection. Relate connections are
thread-bound: use a Store (and any Memory built on it) only from the thread
that created it, otherwise Relate raises ``ProgrammingError``.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, Optional

import relate

SCHEMA = (
    "CREATE CONSTRAINT memory_id IF NOT EXISTS "
    "FOR (m:Memory) REQUIRE m.id IS UNIQUE",
    "CREATE CONSTRAINT evidence_id IF NOT EXISTS "
    "FOR (e:Evidence) REQUIRE e.id IS UNIQUE",
    "CREATE CONSTRAINT check_id IF NOT EXISTS "
    "FOR (c:Check) REQUIRE c.id IS UNIQUE",
    "CREATE FULLTEXT INDEX memory_text IF NOT EXISTS "
    "FOR (m:Memory) ON EACH [m.text]",
)


class Store:
    """A small wrapper over one Relate connection.

    ``Store(path)`` opens the connection (creating the directory if needed)
    and creates the schema, which is safe to run on every open.

    ``Store(path, read_only=True)`` opens a read-only connection, which is
    allowed beside a writer connection on the same directory. Schema
    creation is skipped, and any write method may fail as Relate decides.
    """

    def __init__(self, path: str, read_only: bool = False) -> None:
        self._conn = relate.connect(path, read_only=read_only)
        self._depth = 0
        if not read_only:
            self._create_schema()

    def _create_schema(self) -> None:
        for statement in SCHEMA:
            self._conn.execute(statement)

    def rows(self, cypher: str, params: Optional[dict] = None) -> list[dict]:
        result = self._conn.execute(cypher, params or {})
        return [dict(record) for record in result.fetchall()]

    def one(self, cypher: str, params: Optional[dict] = None) -> Optional[dict]:
        result = self.rows(cypher, params)
        return result[0] if result else None

    def run(self, cypher: str, params: Optional[dict] = None) -> None:
        self._conn.execute(cypher, params or {})

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run a block as one transaction.

        Nested calls join the outer transaction, since Relate has no
        savepoints. The outermost block commits on success, rolls back on
        any exception (re-raising it), and always restores autocommit.
        """
        if self._depth:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self._depth = 1
        self._conn.autocommit = False
        try:
            yield
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        finally:
            self._depth = 0
            self._conn.autocommit = True

    def next_id(self, prefix: str) -> str:
        """Allocate the next sequential id for a prefix, e.g. ``m-3``."""
        row = self.one(
            "MERGE (c:Counter {name: $name}) ON CREATE SET c.n = 0 "
            "WITH c SET c.n = c.n + 1 RETURN c.n AS n",
            {"name": prefix},
        )
        return f"{prefix}-{row['n']}"

    def close(self) -> None:
        self._conn.close()

    @property
    def autocommit(self) -> bool:
        """Whether the connection is in autocommit mode (for tests/diag)."""
        return bool(self._conn.autocommit)
