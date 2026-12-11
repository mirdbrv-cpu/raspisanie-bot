"""Состояние чатов: кто добавил бота, какая группа привязана, когда слали."""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class ChatConfig:
    chat_id: int
    title: str
    group_id: str | None
    group_name: str | None
    owner_user_id: int
    awaiting_group: bool
    active: bool
    last_daily_date: str | None
    last_daily_status: str | None


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


class ChatStorage:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id           INTEGER PRIMARY KEY,
                title             TEXT NOT NULL DEFAULT '',
                group_id          TEXT,
                group_name        TEXT,
                owner_user_id     INTEGER NOT NULL,
                awaiting_group    INTEGER NOT NULL DEFAULT 0,
                active            INTEGER NOT NULL DEFAULT 1,
                last_daily_date   TEXT,
                last_daily_status TEXT,
                created_at        TEXT NOT NULL,
                updated_at        TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def get(self, chat_id: int) -> ChatConfig | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        return _row(row) if row is not None else None

    def upsert_on_add(self, chat_id: int, title: str, owner_user_id: int) -> ChatConfig:
        """Бота добавили (или пере-добавили): владельцем становится тот, кто добавил."""
        now = _now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO chats (
                    chat_id, title, owner_user_id,
                    awaiting_group, active, created_at, updated_at
                )
                VALUES (?, ?, ?, 0, 1, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    owner_user_id = excluded.owner_user_id,
                    awaiting_group = 0,
                    active = 1,
                    updated_at = excluded.updated_at
                """,
                (chat_id, title or "", owner_user_id, now, now),
            )
            self._conn.commit()
        cfg = self.get(chat_id)
        if cfg is None:
            raise RuntimeError("Не удалось сохранить чат")
        return cfg

    def set_group(self, chat_id: int, group_id: str, group_name: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE chats
                SET group_id = ?, group_name = ?, awaiting_group = 0,
                    active = 1, updated_at = ?
                WHERE chat_id = ?
                """,
                (group_id, group_name, _now(), chat_id),
            )
            self._conn.commit()

    def set_awaiting(self, chat_id: int, awaiting: bool) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE chats SET awaiting_group = ?, updated_at = ? WHERE chat_id = ?",
                (1 if awaiting else 0, _now(), chat_id),
            )
            self._conn.commit()

    def mark_daily(self, chat_id: int, day: str, status: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE chats
                SET last_daily_date = ?, last_daily_status = ?, updated_at = ?
                WHERE chat_id = ?
                """,
                (day, status, _now(), chat_id),
            )
            self._conn.commit()

    def deactivate(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE chats SET active = 0, updated_at = ? WHERE chat_id = ?",
                (_now(), chat_id),
            )
            self._conn.commit()

    def all_active(self) -> list[ChatConfig]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM chats WHERE active = 1 ORDER BY chat_id"
            ).fetchall()
        return [_row(row) for row in rows]

    def all_chats(self) -> list[ChatConfig]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM chats
                ORDER BY active DESC, group_name IS NULL, group_name, title, chat_id
                """
            ).fetchall()
        return [_row(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _row(row: sqlite3.Row) -> ChatConfig:
    return ChatConfig(
        chat_id=int(row["chat_id"]),
        title=str(row["title"] or ""),
        group_id=row["group_id"],
        group_name=row["group_name"],
        owner_user_id=int(row["owner_user_id"]),
        awaiting_group=bool(row["awaiting_group"]),
        active=bool(row["active"]),
        last_daily_date=row["last_daily_date"],
        last_daily_status=row["last_daily_status"],
    )
