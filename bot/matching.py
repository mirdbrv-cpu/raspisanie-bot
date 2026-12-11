"""Сопоставление введённого названия с группами из справочника сайта."""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class GroupMatch:
    exact: dict | None
    options: tuple[dict, ...]


def normalize_group(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    for dash in ("–", "—", "−", "‒", "―"):
        text = text.replace(dash, "-")
    return re.sub(r"\s+", " ", text).strip()


def _compact(value: str) -> str:
    return re.sub(r"[\s\-_]+", "", normalize_group(value))


def match_group(query: str, items: list[dict]) -> GroupMatch:
    """Ищет точное совпадение, иначе возвращает варианты для кнопок."""
    if not items:
        return GroupMatch(None, ())

    q = normalize_group(query)
    if not q:
        return GroupMatch(None, tuple(items[:8]))

    exact = [
        item
        for item in items
        if normalize_group(item["name"]) == q or normalize_group(item["id"]) == q
    ]
    if len(exact) == 1:
        return GroupMatch(exact[0], ())
    if exact:
        return GroupMatch(None, tuple(exact[:8]))

    compact_query = _compact(q)
    compact = [
        item
        for item in items
        if _compact(item["name"]) == compact_query or _compact(item["id"]) == compact_query
    ]
    if len(compact) == 1:
        return GroupMatch(compact[0], ())
    if compact:
        return GroupMatch(None, tuple(compact[:8]))

    contains = [item for item in items if q in normalize_group(item["name"])]
    if len(contains) == 1:
        return GroupMatch(contains[0], ())
    if contains:
        return GroupMatch(None, tuple(contains[:8]))

    by_name = {normalize_group(item["name"]): item for item in items}
    close = difflib.get_close_matches(q, list(by_name), n=5, cutoff=0.55)
    return GroupMatch(None, tuple(by_name[name] for name in close))
