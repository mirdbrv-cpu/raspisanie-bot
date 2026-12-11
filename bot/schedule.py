"""Асинхронная обёртка над синхронным ScheduleService."""
from __future__ import annotations

import asyncio
from datetime import date

from app.service import ScheduleService


class ScheduleReader:
    def __init__(self, service: ScheduleService) -> None:
        self._service = service

    async def catalog(self, day: date) -> list[dict[str, str]]:
        result = await asyncio.to_thread(self._service.catalog, "group", day)
        return list(result.payload)

    async def day(self, group_id: str, day: date) -> list[dict]:
        result = await asyncio.to_thread(self._service.day, "group", group_id, day)
        return list(result.payload)
