"""Парсеры ответов сайта: JSON-справочники и HTML-таблица расписания."""
from __future__ import annotations

import json
from dataclasses import dataclass
from html.parser import HTMLParser

BOM = "\ufeff"


@dataclass(frozen=True)
class Cell:
    text: str
    colspan: int = 1
    rowspan: int = 1


def _int(value: str | None) -> int:
    try:
        return int(value or "1")
    except (TypeError, ValueError):
        return 1


class _TargetTableParser(HTMLParser):
    """Собирает строки и ячейки только из таблицы с id="tabdata"."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[Cell]] = []
        self._table_depth = 0
        self._target_depth: int | None = None
        self._row: list[Cell] | None = None
        self._cell_parts: list[str] | None = None
        self._cell_attrs: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._table_depth += 1
            if self._target_depth is None and dict(attrs).get("id") == "tabdata":
                self._target_depth = self._table_depth
            return

        if self._target_depth is None:
            return

        if tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell_parts = []
            self._cell_attrs = {k: (v or "") for k, v in attrs}
        elif tag == "br" and self._cell_parts is not None:
            self._cell_parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._target_depth is not None and self._cell_parts is not None:
            self._cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th"):
            if self._cell_parts is not None and self._row is not None:
                text = _collapse("".join(self._cell_parts))
                self._row.append(
                    Cell(
                        text=text,
                        colspan=_int(self._cell_attrs.get("colspan")),
                        rowspan=_int(self._cell_attrs.get("rowspan")),
                    )
                )
            self._cell_parts = None
        elif tag == "tr":
            if self._row:
                self.rows.append(self._row)
            self._row = None
        elif tag == "table":
            if self._target_depth == self._table_depth:
                self._target_depth = None
            self._table_depth = max(0, self._table_depth - 1)


def _collapse(text: str) -> str:
    return " ".join(text.split())


def clean_raw(raw: str) -> str:
    return (raw or "").strip().lstrip(BOM).strip()


def parse_catalog(raw: str) -> list[dict[str, str]]:
    """Разбирает JSON {"id":"Название"} (группы) или {"ФИО":"ФИО"} (преподаватели)."""
    text = clean_raw(raw)
    if text in ("", "err", "null"):
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []

    items: list[dict[str, str]] = []
    for key, value in data.items():
        item_id = str(key).strip()
        name = str(value).strip() if value is not None else ""
        if not item_id:
            continue
        name = name or item_id
        items.append({"id": item_id, "name": name})
    items.sort(key=lambda item: item["name"])
    return items


def parse_day(raw: str, *, second_line_as_group: bool = False) -> list[dict]:
    """
    Разбирает таблицу #tabdata.

    Строки пары:
      | № (rowspan=2) | предмет | кабинет |
      | преподаватель / группа |
    """
    text = clean_raw(raw)
    if not text:
        return []

    parser = _TargetTableParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:  # html.parser на кривом HTML не должен ронять запрос
        return []

    lessons: list[dict] = []
    for row in parser.rows:
        if not row:
            continue
        first = row[0].text
        number = _to_int(first)

        if number is not None and len(row) >= 2:
            subject = row[1].text
            room = row[-1].text if len(row) >= 3 else ""
            room = room if room and room != subject else None
            lessons.append(
                {
                    "number": number,
                    "subject": subject,
                    "room": room or None,
                    "teacher": None,
                    "group": None,
                }
            )
        elif lessons and len(row) == 1:
            value = row[0].text or None
            if value is None:
                continue
            current = lessons[-1]
            if second_line_as_group:
                if not current["group"]:
                    current["group"] = value
            else:
                if not current["teacher"]:
                    current["teacher"] = value

    return lessons


def _to_int(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
