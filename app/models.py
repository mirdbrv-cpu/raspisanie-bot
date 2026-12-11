"""Pydantic-модели ответов (заодно дают красивый OpenAPI)."""
from __future__ import annotations

from datetime import date as Date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class Item(BaseModel):
    id: str
    name: str


class Source(BaseModel):
    type: Literal["group", "teacher"]
    id: str


class Lesson(BaseModel):
    number: int
    subject: str = ""
    room: str | None = None
    teacher: str | None = None
    group: str | None = None


class CatalogResponse(BaseModel):
    requested_date: Date
    items: list[Item] = Field(default_factory=list)
    cache: str
    stale: bool
    updated_at: datetime | None = None


class ScheduleResponse(BaseModel):
    source: Source
    date: Date
    lessons: list[Lesson] = Field(default_factory=list)
    cache: str
    stale: bool
    updated_at: datetime | None = None


class DayResponse(BaseModel):
    date: Date
    lessons: list[Lesson] = Field(default_factory=list)
    cache: str
    stale: bool
    updated_at: datetime | None = None


class WeekResponse(BaseModel):
    source: Source
    week_start: Date
    days: list[DayResponse] = Field(default_factory=list)
    partial: bool = False
    cache: str
    stale: bool
    updated_at: datetime | None = None


class HealthResponse(BaseModel):
    status: str
    db: bool
    version: str
    cache: dict[str, int]


class UpstreamHealthResponse(BaseModel):
    ok: bool
    detail: str
    checked_at: datetime
