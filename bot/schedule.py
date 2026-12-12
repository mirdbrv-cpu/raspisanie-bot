"""Асинхронная обёртка над синхронным ScheduleService."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date
from pathlib import Path

from app.service import ScheduleService

log = logging.getLogger(__name__)

_BUNDLED_GROUPS = Path(__file__).with_name("groups.json")


def _load_json_list(path: Path) -> list[dict[str, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    items: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        gid = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        if gid and name:
            items.append({"id": gid, "name": name})
    return items


def _save_json_list(path: Path, items: list[dict[str, str]]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        log.warning("Не удалось сохранить каталог групп в %s", path)


class ScheduleReader:
    def __init__(self, service: ScheduleService, data_dir: Path | None = None) -> None:
        self._service = service
        self._cache_path = (data_dir or Path("./data")) / "groups_catalog.json"
        self._bundled = _load_json_list(_BUNDLED_GROUPS)

    async def catalog(self, day: date) -> list[dict[str, str]]:
        try:
            result = await asyncio.to_thread(self._service.catalog, "group", day)
            items = [
                {"id": str(i["id"]), "name": str(i["name"])}
                for i in result.payload
                if isinstance(i, dict) and i.get("id") and i.get("name")
            ]
            if items:
                _save_json_list(self._cache_path, items)
                return items
        except Exception:
            log.warning("Живой каталог групп недоступен, использую запасной")

        cached = _load_json_list(self._cache_path)
        if cached:
            log.info("Использую кэшированный каталог групп (%s шт.)", len(cached))
            return cached

        if self._bundled:
            log.info("Использую встроенный каталог групп (%s шт.)", len(self._bundled))
            return list(self._bundled)
        return []

    async def day(self, group_id: str, day: date) -> list[dict]:
        result = await asyncio.to_thread(self._service.day, "group", group_id, day)
        return list(result.payload)
