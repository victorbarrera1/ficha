"""SQLite storage for balances, credit history, holds, usage and orders.

Everything lives in one file. Each change runs inside ``BEGIN IMMEDIATE`` so
two processes (or threads) can never spend the same credit twice.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    plan TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    delta INTEGER NOT NULL,
    kind TEXT NOT NULL,
    feature TEXT,
    ref TEXT,
    idem_key TEXT UNIQUE,
    cost_usd TEXT,
    note TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS entries_user ON entries (user_id, id);
CREATE TABLE IF NOT EXISTS holds (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    amount INTEGER NOT NULL,
    feature TEXT,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    charged INTEGER,
    overage INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS holds_open ON holds (user_id, status);
CREATE TABLE IF NOT EXISTS usage (
    user_id TEXT NOT NULL,
    feature TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_lookup ON usage (user_id, feature, created_at);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    pack TEXT NOT NULL,
    credits INTEGER NOT NULL,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    provider TEXT NOT NULL,
    status TEXT NOT NULL,
    provider_ref TEXT,
    created_at REAL NOT NULL,
    paid_at REAL
);
CREATE INDEX IF NOT EXISTS orders_user ON orders (user_id, created_at);
CREATE TABLE IF NOT EXISTS allowances (
    user_id TEXT NOT NULL,
    period TEXT NOT NULL,
    credits INTEGER NOT NULL,
    PRIMARY KEY (user_id, period)
);
"""


@dataclass(frozen=True)
class Entry:
    """One line of a user's credit history."""

    id: int
    user: str
    delta: int
    kind: str
    feature: str | None
    ref: str | None
    note: str | None
    created_at: float


class Store:
    """A thin, thread-safe wrapper around one SQLite connection."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False, timeout=30
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 30000")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Run a block as one atomic write transaction."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def read(self) -> sqlite3.Connection:
        return self._conn

    # Helpers that must be called inside ``tx()``.

    @staticmethod
    def ensure_user(conn: sqlite3.Connection, user: str, plan: str, now: float) -> str:
        row = conn.execute("SELECT plan FROM users WHERE id = ?", (user,)).fetchone()
        if row is not None:
            return row["plan"]
        conn.execute(
            "INSERT INTO users (id, plan, created_at) VALUES (?, ?, ?)", (user, plan, now)
        )
        return plan

    @staticmethod
    def ledger_balance(conn: sqlite3.Connection, user: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(SUM(delta), 0) AS total FROM entries WHERE user_id = ?",
            (user,),
        ).fetchone()
        return int(row["total"])

    @staticmethod
    def expire_holds(conn: sqlite3.Connection, user: str, now: float) -> None:
        conn.execute(
            "UPDATE holds SET status = 'expired' "
            "WHERE user_id = ? AND status = 'open' AND expires_at <= ?",
            (user, now),
        )

    @staticmethod
    def held(conn: sqlite3.Connection, user: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM holds "
            "WHERE user_id = ? AND status = 'open'",
            (user,),
        ).fetchone()
        return int(row["total"])

    @classmethod
    def available(cls, conn: sqlite3.Connection, user: str) -> int:
        """Ledger balance minus the credits held by calls still running."""
        return cls.ledger_balance(conn, user) - cls.held(conn, user)

    @staticmethod
    def add_entry(
        conn: sqlite3.Connection,
        *,
        user: str,
        delta: int,
        kind: str,
        now: float,
        feature: str | None = None,
        ref: str | None = None,
        key: str | None = None,
        cost_usd: str | None = None,
        note: str | None = None,
    ) -> bool:
        """Insert an entry. Returns False if ``key`` was already used."""
        if key is not None:
            seen = conn.execute(
                "SELECT 1 FROM entries WHERE idem_key = ?", (key,)
            ).fetchone()
            if seen is not None:
                return False
        conn.execute(
            "INSERT INTO entries (user_id, delta, kind, feature, ref, idem_key, "
            "cost_usd, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user, delta, kind, feature, ref, key, cost_usd, note, now),
        )
        return True

    @staticmethod
    def to_entry(row: sqlite3.Row) -> Entry:
        return Entry(
            id=row["id"],
            user=row["user_id"],
            delta=row["delta"],
            kind=row["kind"],
            feature=row["feature"],
            ref=row["ref"],
            note=row["note"],
            created_at=row["created_at"],
        )
