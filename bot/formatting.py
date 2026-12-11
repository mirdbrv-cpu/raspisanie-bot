"""Формирование сообщений с расписанием (HTML для Telegram)."""
from __future__ import annotations

from datetime import date
from html import escape
from typing import Any, Iterable

from app.bells import bell_for

from .texts import format_day


def render_schedule(group_name: str, day: date, lessons: Iterable[dict[str, Any]]) -> str:
    grouped: dict[int, list[dict[str, Any]]] = {}
    order: list[int] = []
    for lesson in lessons:
        try:
            number = int(lesson.get("number") or 0)
        except (TypeError, ValueError):
            continue
        if number not in grouped:
            grouped[number] = []
            order.append(number)
        grouped[number].append(lesson)

    if not order:
        return render_empty(group_name, day)

    sections = [f"📅 <b>{escape(group_name)}</b> · {format_day(day)}"]
    for number in sorted(order):
        bell = bell_for(number)
        header = f"<b>{number} пара</b>"
        if bell is not None:
            header += f" · {bell.start}–{bell.end}"

        lines = [header]
        for index, lesson in enumerate(grouped[number]):
            if index:
                lines.append("")
            lines.extend(_lesson_lines(lesson))
        sections.append("\n".join(lines))

    return "\n\n".join(sections)


def render_empty(group_name: str, day: date) -> str:
    return (
        f"📅 <b>{escape(group_name)}</b> · {format_day(day)}\n\n"
        "На сегодня пар нет."
    )


def render_error() -> str:
    return (
        "⚠️ Не удалось получить расписание: сайт колледжа сейчас недоступен.\n"
        "Попробуй позже — напиши «Расписание»."
    )


def _lesson_lines(lesson: dict[str, Any]) -> list[str]:
    subject = escape(str(lesson.get("subject") or "—").strip())
    room = str(lesson.get("room") or "").strip()
    teacher = str(lesson.get("teacher") or "").strip()

    first = subject
    if room:
        first += f" · каб. {escape(room)}"

    lines = [first]
    if teacher:
        lines.append(escape(teacher))
    return lines
