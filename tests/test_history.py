"""Unit tests for the SQLite history storage layer."""

from pathlib import Path
import threading
import pytest

from loca.storage.db import Database, HistoryEntry


def test_schema_and_version(tmp_path: Path):
    db_file = tmp_path / "test.db"
    db = Database(db_file)
    with db._get_connection() as conn:
        cursor = conn.execute("PRAGMA user_version;")
        version = cursor.fetchone()[0]
    assert version == 1


def test_insert_and_query_roundtrip(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    entry1 = HistoryEntry(
        tool="ping",
        args={"msg": "hello"},
        status="success",
        duration_ms=12.5,
        decision="allow",
        reason=None,
        error=None,
    )
    entry2 = HistoryEntry(
        tool="critical_demo",
        args={},
        status="denied",
        duration_ms=0.0,
        decision="confirm",
        reason="Needs confirmation",
        error="User denied",
    )
    db.record(entry1)
    db.record(entry2)

    assert db.count() == 2
    entries = db.get_recent(limit=10)
    assert len(entries) == 2

    # Newest first
    assert entries[0].tool == "critical_demo"
    assert entries[0].status == "denied"
    assert entries[0].error == "User denied"
    assert entries[0].decision == "confirm"
    assert entries[0].timestamp is not None

    assert entries[1].tool == "ping"
    assert entries[1].args == {"msg": "hello"}
    assert entries[1].status == "success"
    assert entries[1].duration_ms == 12.5
    assert entries[1].error is None


def test_truncation_of_long_error(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    long_error = "E" * 600
    entry = HistoryEntry(
        tool="ping",
        args={},
        status="error",
        duration_ms=5.0,
        decision="allow",
        reason=None,
        error=long_error,
    )
    db.record(entry)

    recent = db.get_recent(limit=1)[0]
    assert len(recent.error) == 500
    assert recent.error.endswith("...")


def test_query_limit_and_ordering(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    for i in range(5):
        db.record(HistoryEntry(tool=f"tool_{i}", args={}, status="success", duration_ms=1.0, decision="allow"))

    assert db.count() == 5
    one = db.get_recent(limit=1)
    assert len(one) == 1
    assert one[0].tool == "tool_4"

    empty = db.get_recent(limit=0)
    assert len(empty) == 0

    neg = db.get_recent(limit=-1)
    assert len(neg) == 0


def test_clear_empties_table(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    db.record(HistoryEntry(tool="ping", args={}, status="success", duration_ms=1.0, decision="allow"))
    assert db.count() == 1
    db.clear()
    assert db.count() == 0
    assert len(db.get_recent()) == 0


def test_concurrency_multi_threaded_inserts(tmp_path: Path):
    db = Database(tmp_path / "concur.db")
    num_threads = 5
    records_per_thread = 10
    errors = []

    def worker(tid: int):
        try:
            for i in range(records_per_thread):
                db.record(
                    HistoryEntry(
                        tool=f"thread_{tid}",
                        args={"step": i},
                        status="success",
                        duration_ms=0.5,
                        decision="allow",
                    )
                )
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Threading errors occurred: {errors}"
    assert db.count() == num_threads * records_per_thread

