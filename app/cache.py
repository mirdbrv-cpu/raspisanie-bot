"""Маленький SQLite-кэш: свежие ответы + запас «устаревших» на случай падения сайта."""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Entry:
    key: str
    payload: str
    fetched_at: float
    expires_at: float


class SqliteCache:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cache (
                key        TEXT PRIMARY KEY,
                payload    TEXT NOT NULL,
                fetched_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        self._conn.commit()

    def get(self, key: str) -> Entry | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT key, payload, fetched_at, expires_at FROM cache WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return Entry(key=row[0], payload=row[1], fetched_at=row[2], expires_at=row[3])

    def put(self, key: str, payload: str, ttl: float) -> Entry:
        now = time.time()
        expires_at = now + max(0.0, ttl)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cache (key, payload, fetched_at, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    payload = excluded.payload,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at
                """,
                (key, payload, now, expires_at),
            )
            self._conn.commit()
        return Entry(key=key, payload=payload, fetched_at=now, expires_at=expires_at)

    def prune(self, older_than_seconds: float) -> int:
        cutoff = time.time() - older_than_seconds
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cache WHERE fetched_at < ?", (cutoff,)
            )
            self._conn.commit()
            return cursor.rowcount

    def stats(self) -> dict[str, int]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
            now = time.time()
            fresh = self._conn.execute(
                "SELECT COUNT(*) FROM cache WHERE expires_at > ?", (now,)
            ).fetchone()[0]
        return {"entries": int(total), "fresh": int(fresh), "stale": int(total) - int(fresh)}

    def ping(self) -> bool:
        try:
            with self._lock:
                self._conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def close(self) -> None:
        with self._lock:
            self._conn.close()
