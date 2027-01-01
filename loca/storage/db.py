"""SQLite history database engine for LOCA.

Manages execution history logging, truncation, user_version tracking,
and query retrieval. Replaces placeholder in Prompt 3.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Union

logger = logging.getLogger("loca")


class HistoryError(Exception):
    """Raised when SQLite history database encounters an unrecoverable error."""
    pass


@dataclass
class HistoryEntry:
    tool: str
    args: Union[dict[str, Any], str] = field(default_factory=dict)
    status: str = "success"
    duration_ms: float = 0.0
    decision: str = "allow"
    reason: str | None = None
    error: str | None = None
    timestamp: str | None = None
    id: int | None = None
    level: str = "safe"
    confirmed: int | None = None
    ok: int = 1
    message: str = ""

    def __init__(
        self,
        tool: str,
        args: Union[dict[str, Any], str] = None,
        status: str = "success",
        duration_ms: float = 0.0,
        decision: str = "allow",
        reason: str | None = None,
        error: str | None = None,
        timestamp: str | None = None,
        id: int | None = None,
        level: str | None = None,
        confirmed: int | None = None,
        ok: int | None = None,
        message: str | None = None,
        **kwargs,
    ):
        self.tool = tool
        self.args = args if args is not None else kwargs.get("args_json", {})
        self.status = status
        self.duration_ms = duration_ms
        self.decision = decision
        self.reason = reason
        self.timestamp = timestamp or kwargs.get("ts")
        self.id = id

        msg_val = message if message is not None else (error or kwargs.get("message") or "")
        err_val = error if error is not None else (msg_val if status != "success" else None)
        self.message = msg_val
        self.error = err_val

        lvl_val = level or kwargs.get("level")
        if lvl_val:
            self.level = lvl_val.value if hasattr(lvl_val, "value") else str(lvl_val)
        else:
            self.level = decision if decision in ("safe", "controlled", "critical", "blocked") else "unknown"

        if ok is not None:
            self.ok = int(ok)
        else:
            self.ok = 1 if status == "success" else 0

        if confirmed is not None:
            self.confirmed = confirmed
        elif "confirmed" in kwargs:
            self.confirmed = kwargs["confirmed"]
        else:
            if decision == "confirm":
                self.confirmed = 1 if self.ok else 0
            else:
                self.confirmed = None

    @property
    def ts(self) -> str | None:
        return self.timestamp


class Database:
    """SQLite execution history database with parameterised queries and truncation."""

    def __init__(self, path: Union[str, Path] = "data/loca.db"):
        self.path = Path(path) if isinstance(path, (str, Path)) and str(path) != ":memory:" else path
        self._lock = threading.Lock()
        db_target = ":memory:" if str(self.path) == ":memory:" else str(self.path)
        if db_target != ":memory:":
            Path(db_target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_target, timeout=5.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        return self._conn

    def _init_db(self):
        try:
            with self._lock:
                if str(self.path) != ":memory:":
                    self._conn.execute("PRAGMA journal_mode = WAL;")
                self._conn.execute("PRAGMA busy_timeout = 5000;")
                cur = self._conn.execute("PRAGMA user_version;")
                row = cur.fetchone()
                current_ver = row[0] if row else 0
                if current_ver == 0:
                    self._conn.execute("PRAGMA user_version = 1;")
                self._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        tool TEXT NOT NULL,
                        level TEXT NOT NULL,
                        args TEXT NOT NULL,
                        confirmed INTEGER,
                        ok INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        duration_ms REAL NOT NULL,
                        decision TEXT NOT NULL,
                        reason TEXT,
                        error TEXT,
                        message TEXT NOT NULL
                    );
                    """
                )
                self._conn.commit()
        except Exception as e:
            logger.error("Failed to initialize database at '%s': %s", self.path, e)
            raise HistoryError(f"Failed to initialize database at '{self.path}': {e}") from e

    def record(self, entry: HistoryEntry) -> int:
        """Records an execution attempt into SQLite history using parameterized SQL."""
        args_str = json.dumps(entry.args) if isinstance(entry.args, dict) else str(entry.args or "{}")
        if len(args_str) > 2000:
            args_str = json.dumps({"_truncated": True})

        msg_val = entry.message or entry.error or ""
        if len(msg_val) > 500:
            msg_val = msg_val[:497] + "..."

        error_val = entry.error
        if error_val is not None and len(error_val) > 500:
            error_val = error_val[:497] + "..."

        ts = entry.timestamp or datetime.now(timezone.utc).isoformat()

        query = """
            INSERT INTO history (timestamp, tool, level, args, confirmed, ok, status, duration_ms, decision, reason, error, message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """
        params = (
            ts,
            entry.tool,
            entry.level,
            args_str,
            entry.confirmed,
            int(entry.ok),
            entry.status,
            float(entry.duration_ms),
            entry.decision,
            entry.reason,
            error_val,
            msg_val,
        )
        try:
            with self._lock:
                cur = self._conn.execute(query, params)
                self._conn.commit()
                return cur.lastrowid
        except Exception as e:
            logger.error("Failed to record history entry into '%s': %s", self.path, e)
            return -1

    def get_recent(self, limit: int = 10) -> list[HistoryEntry]:
        """Returns the most recent history entries, newest first."""
        if limit <= 0:
            return []
        query = """
            SELECT id, timestamp, tool, level, args, confirmed, ok, status, duration_ms, decision, reason, error, message
            FROM history
            ORDER BY id DESC
            LIMIT ?;
        """
        try:
            with self._lock:
                cur = self._conn.execute(query, (limit,))
                rows = cur.fetchall()
                entries = []
                for r in rows:
                    raw_args = r["args"]
                    try:
                        parsed_args = json.loads(raw_args)
                    except Exception:
                        parsed_args = raw_args
                    entries.append(
                        HistoryEntry(
                            id=r["id"],
                            timestamp=r["timestamp"],
                            tool=r["tool"],
                            level=r["level"],
                            args=parsed_args,
                            confirmed=r["confirmed"],
                            ok=r["ok"],
                            status=r["status"],
                            duration_ms=r["duration_ms"],
                            decision=r["decision"],
                            reason=r["reason"],
                            error=r["error"],
                            message=r["message"],
                        )
                    )
                return entries
        except Exception as e:
            logger.error("Failed to query history entries from '%s': %s", self.path, e)
            return []

    def recent(self, limit: int = 10) -> list[HistoryEntry]:
        """Alias for get_recent."""
        return self.get_recent(limit)

    def count(self) -> int:
        """Returns total number of recorded history entries."""
        try:
            with self._lock:
                cur = self._conn.execute("SELECT COUNT(*) FROM history;")
                return cur.fetchone()[0]
        except Exception as e:
            logger.error("Failed to count history entries from '%s': %s", self.path, e)
            return 0

    def clear(self):
        """Deletes all rows from history table."""
        try:
            with self._lock:
                self._conn.execute("DELETE FROM history;")
                self._conn.commit()
        except Exception as e:
            logger.error("Failed to clear history entries from '%s': %s", self.path, e)

    def close(self):
        """Closes the underlying database connection."""
        try:
            with self._lock:
                self._conn.close()
        except Exception:
            pass
