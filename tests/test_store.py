"""Tests for the thin Relate wrapper."""

import relate
import pytest

from lmnl.store import Store


def _count(store: Store, label: str) -> int:
    row = store.one(f"MATCH (n:{label}) RETURN count(n) AS n")
    return row["n"]


def test_schema_creation_twice_is_harmless(tmp_path):
    path = str(tmp_path / "db")
    store = Store(path)
    store.run("CREATE (:Memory {id: 'm-1', text: 'hello', norm: 'hello'})")
    store.close()

    # Reopening runs the schema statements again; the data is still there.
    store = Store(path)
    try:
        assert _count(store, "Memory") == 1
    finally:
        store.close()


def test_duplicate_memory_id_raises(tmp_path):
    store = Store(str(tmp_path / "db"))
    try:
        store.run("CREATE (:Memory {id: 'm-1'})")
        with pytest.raises(relate.IntegrityError):
            store.run("CREATE (:Memory {id: 'm-1'})")
    finally:
        store.close()


def test_transaction_rolls_back_and_restores_autocommit(tmp_path):
    store = Store(str(tmp_path / "db"))
    try:
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.run("CREATE (:Memory {id: 'm-tx'})")
                raise RuntimeError("boom")
        assert store.one("MATCH (m:Memory {id: 'm-tx'}) RETURN m.id AS id") is None
        assert store.autocommit is True

        # A write after the rollback is committed without a transaction.
        store.run("CREATE (:Memory {id: 'm-after'})")
        assert store.one(
            "MATCH (m:Memory {id: 'm-after'}) RETURN m.id AS id"
        ) == {"id": "m-after"}
    finally:
        store.close()


def test_nested_transaction_joins_outer(tmp_path):
    store = Store(str(tmp_path / "db"))
    try:
        with pytest.raises(RuntimeError):
            with store.transaction():
                with store.transaction():
                    store.run("CREATE (:Memory {id: 'm-inner'})")
                raise RuntimeError("outer fails")
        assert store.one("MATCH (m:Memory {id: 'm-inner'}) RETURN m.id AS id") is None
        assert store.autocommit is True
    finally:
        store.close()


def test_next_id_sequential_and_survives_reopen(tmp_path):
    path = str(tmp_path / "db")
    store = Store(path)
    try:
        assert [store.next_id("m") for _ in range(3)] == ["m-1", "m-2", "m-3"]
    finally:
        store.close()

    store = Store(path)
    try:
        assert store.next_id("m") == "m-4"
        assert store.next_id("e") == "e-1"
    finally:
        store.close()


def test_second_writer_refused_and_read_only_reader_works(tmp_path):
    path = str(tmp_path / "db")
    store = Store(path)
    try:
        store.run("CREATE (:Memory {id: 'm-1'})")
        with pytest.raises(relate.OperationalError):
            Store(path)

        reader = relate.connect(path, read_only=True)
        try:
            row = reader.execute(
                "MATCH (m:Memory) RETURN count(m) AS n"
            ).single()
            assert row["n"] == 1
        finally:
            reader.close()
    finally:
        store.close()
