"""Расписание звонков колледжа.

Пары по 95 минут, большая перемена 20 минут после второй пары,
остальные перемены — по 10 минут.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Bell:
    number: int
    start: str
    end: str


BELLS: tuple[Bell, ...] = (
    Bell(1, "08:00", "09:35"),
    Bell(2, "09:45", "11:20"),
    Bell(3, "11:40", "13:15"),
    Bell(4, "13:25", "15:00"),
    Bell(5, "15:10", "16:45"),
    Bell(6, "16:55", "18:30"),
    Bell(7, "18:40", "20:15"),
)

_BY_NUMBER = {bell.number: bell for bell in BELLS}


def bell_for(number: int) -> Bell | None:
    """Возвращает звонок по номеру пары или None, если номера нет в сетке."""
    return _BY_NUMBER.get(number)
