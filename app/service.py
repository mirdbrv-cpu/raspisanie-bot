"""Бизнес-логика: кэш + загрузка расписания с сайта."""
from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date as Date, timedelta
from typing import Any, Callable

from .cache import Entry, SqliteCache
from .config import Settings
from .parser import parse_catalog, parse_day
from .upstream import UpstreamClient, UpstreamError

log = logging.getLogger(__name__)

TYPE_IDS = {"group": "1", "teacher": "2"}
DATE_FORMAT = "%d-%m-%Y"


@dataclass(frozen=True)
class Result:
    payload: Any
    cache_status: str  # hit | miss | stale
    updated_at: float
    stale: bool


def format_date(value: Date) -> str:
    return value.strftime(DATE_FORMAT)


class ScheduleService:
    def __init__(
        self,
        settings: Settings,
        cache: SqliteCache,
        upstream: UpstreamClient,
    ) -> None:
        self.settings = settings
        self.cache = cache
        self.upstream = upstream
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # --- публичные методы ---

    def catalog(self, kind: str, day: Date) -> Result:
        key = f"catalog:{kind}:{day.isoformat()}"
        return self._get_or_fetch(
            key,
            loader=lambda: self._load_catalog(kind, day),
            ttl_for=lambda payload: self.settings.empty_ttl
            if not payload
            else self.settings.catalog_ttl,
        )

    def day(self, kind: str, source_id: str, day: Date) -> Result:
        key = f"day:{kind}:{source_id}:{day.isoformat()}"
        return self._get_or_fetch(
            key,
            loader=lambda: self._load_day(kind, source_id, day),
            ttl_for=lambda payload: self.settings.empty_ttl
            if not payload
            else self.settings.day_ttl,
        )

    def week(self, kind: str, source_id: str, monday: Date) -> Result:
        dates = [monday + timedelta(days=offset) for offset in range(6)]
        fetched: dict[Date, Result] = {}
        errors: list[Exception] = []

        workers = max(1, min(self.settings.week_workers, len(dates)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(self.day, kind, source_id, day): day for day in dates
            }
            for future in as_completed(futures):
                day = futures[future]
                try:
                    fetched[day] = future.result()
                except UpstreamError as exc:
                    errors.append(exc)

        if not fetched:
            raise errors[0] if errors else UpstreamError("Расписание недоступно")

        days: list[dict[str, Any]] = []
        for day in dates:
            result = fetched.get(day)
            if result is None:
                days.append(
                    {
                        "date": day.isoformat(),
                        "lessons": [],
                        "cache": "unavailable",
                        "stale": False,
                        "updated_at": None,
                    }
                )
                continue
            days.append(
                {
                    "date": day.isoformat(),
                    "lessons": result.payload,
                    "cache": result.cache_status,
                    "stale": result.stale,
                    "updated_at": _iso(result.updated_at),
                }
            )

        statuses = {result.cache_status for result in fetched.values()}
        stale = any(result.stale for result in fetched.values())
        cache_status = (
            "stale"
            if stale
            else ("miss" if "miss" in statuses else "hit")
        )
        updated_at = min(result.updated_at for result in fetched.values())

        return Result(
            payload={
                "week_start": monday.isoformat(),
                "days": days,
                "partial": len(fetched) < len(dates),
            },
            cache_status=cache_status,
            updated_at=updated_at,
            stale=stale,
        )

    # --- загрузка ---

    def _load_catalog(self, kind: str, day: Date) -> list[dict[str, str]]:
        type_id = TYPE_IDS[kind]
        cursor = day

        # Перебираем предыдущие дни только если сайт ответил, но список пуст.
        # Сетевые ошибки не превращаем в 6 таймаутов подряд: сразу наверх,
        # где сработает stale-кэш или 503.
        for _ in range(max(1, self.settings.catalog_lookback_days)):
            raw = self.upstream.post_form(
                "back_parametr.php",
                {"type_id": type_id, "data": format_date(cursor)},
            )
            items = parse_catalog(raw)
            if items:
                return items
            cursor -= timedelta(days=1)

        return []

    def _load_day(self, kind: str, source_id: str, day: Date) -> list[dict]:
        raw = self.upstream.post_form(
            "generate_data.php",
            {
                "type": TYPE_IDS[kind],
                "data": format_date(day),
                "id": source_id,
            },
        )
        return parse_day(raw, second_line_as_group=(kind == "teacher"))

    # --- кэш и single-flight ---

    def _get_or_fetch(
        self,
        key: str,
        loader: Callable[[], Any],
        ttl_for: Callable[[Any], float],
    ) -> Result:
        now = time.time()
        entry = self.cache.get(key)
        payload = _decode(entry)

        if entry is not None and payload is not None and entry.expires_at > now:
            return Result(payload, "hit", entry.fetched_at, False)

        lock = self._lock_for(key)
        with lock:
            # Пока ждали лок, другой поток мог уже обновить кэш.
            now = time.time()
            entry = self.cache.get(key) or entry
            payload = _decode(entry)
            if entry is not None and payload is not None and entry.expires_at > now:
                return Result(payload, "hit", entry.fetched_at, False)

            try:
                fresh = loader()
            except UpstreamError:
                if (
                    entry is not None
                    and payload is not None
                    and now - entry.fetched_at <= self.settings.stale_max_age
                ):
                    log.warning("Serving stale cache for %s", key)
                    return Result(payload, "stale", entry.fetched_at, True)
                raise

            saved = self.cache.put(key, json.dumps(fresh, ensure_ascii=False), ttl_for(fresh))
            return Result(fresh, "miss", saved.fetched_at, False)

    def _lock_for(self, key: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    def close(self) -> None:
        self.cache.close()


def _decode(entry: Entry | None) -> Any | None:
    if entry is None:
        return None
    try:
        return json.loads(entry.payload)
    except (TypeError, ValueError):
        return None


def _iso(timestamp: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()
