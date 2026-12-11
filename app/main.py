"""FastAPI-приложение: кэширующий прокси расписания колледжа."""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from datetime import date as Date, datetime, timedelta, timezone
from typing import Literal

from fastapi import FastAPI, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .cache import SqliteCache
from .config import Settings
from .models import (
    CatalogResponse,
    HealthResponse,
    ScheduleResponse,
    UpstreamHealthResponse,
    WeekResponse,
)
from .service import Result, ScheduleService, format_date
from .upstream import UpstreamClient, UpstreamError

Kind = Literal["group", "teacher"]


def create_app(
    settings: Settings | None = None,
    upstream: UpstreamClient | None = None,
    cache: SqliteCache | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    cache = cache or SqliteCache(settings.db_path)
    upstream = upstream or UpstreamClient(settings)
    service = ScheduleService(settings, cache, upstream)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if isinstance(upstream, UpstreamClient):
            upstream.close()
        cache.close()

    app = FastAPI(
        title="Raspisos API",
        version=settings.version,
        description=(
            "Кэширующий прокси расписания Университетского колледжа ОГУ. "
            "Сервер сам ходит на uc.osu.ru, отдаёт нормализованный JSON и переживает "
            "недоступность сайта за счёт устаревшего кэша."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET"],
        allow_headers=["*"],
        expose_headers=["X-Cache", "X-Stale", "Age", "Warning"],
    )

    @app.exception_handler(UpstreamError)
    async def upstream_error_handler(_, exc: UpstreamError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc)},
            headers={"Retry-After": "30", "X-Cache": "miss"},
        )

    # --- служебные ---

    @app.get("/", include_in_schema=False)
    def root() -> dict:
        return {
            "name": "Raspisos API",
            "version": settings.version,
            "docs": "/docs",
            "health": "/health",
        }

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            db=cache.ping(),
            version=settings.version,
            cache=cache.stats(),
        )

    @app.get("/health/upstream", response_model=UpstreamHealthResponse)
    def upstream_health() -> UpstreamHealthResponse:
        ping = upstream.ping()
        return UpstreamHealthResponse(
            ok=ping.ok,
            detail=ping.detail,
            checked_at=datetime.fromtimestamp(ping.checked_at, tz=timezone.utc),
        )

    # --- справочники ---

    @app.get("/api/v1/groups", response_model=CatalogResponse)
    def groups(
        response: Response,
        day: Date | None = Query(None, alias="date"),
    ) -> CatalogResponse:
        requested = day or _today()
        result = service.catalog("group", requested)
        _apply_meta(response, result, settings.catalog_ttl)
        return CatalogResponse(
            requested_date=requested,
            items=result.payload,
            cache=result.cache_status,
            stale=result.stale,
            updated_at=_dt(result.updated_at),
        )

    @app.get("/api/v1/teachers", response_model=CatalogResponse)
    def teachers(
        response: Response,
        day: Date | None = Query(None, alias="date"),
    ) -> CatalogResponse:
        requested = day or _today()
        result = service.catalog("teacher", requested)
        _apply_meta(response, result, settings.catalog_ttl)
        return CatalogResponse(
            requested_date=requested,
            items=result.payload,
            cache=result.cache_status,
            stale=result.stale,
            updated_at=_dt(result.updated_at),
        )

    # --- расписание ---

    @app.get("/api/v1/schedule", response_model=ScheduleResponse)
    def schedule(
        response: Response,
        kind: Kind = Query(..., alias="type"),
        source_id: str = Query(..., alias="id", min_length=1),
        day: Date | None = Query(None, alias="date"),
    ) -> ScheduleResponse:
        requested = day or _today()
        result = service.day(kind, source_id, requested)
        _apply_meta(response, result, settings.day_ttl)
        return ScheduleResponse(
            source={"type": kind, "id": source_id},
            date=requested,
            lessons=result.payload,
            cache=result.cache_status,
            stale=result.stale,
            updated_at=_dt(result.updated_at),
        )

    @app.get("/api/v1/week", response_model=WeekResponse)
    def week(
        response: Response,
        kind: Kind = Query(..., alias="type"),
        source_id: str = Query(..., alias="id", min_length=1),
        week_start: Date | None = Query(None),
    ) -> WeekResponse:
        monday = week_start or _monday(_today())
        result = service.week(kind, source_id, monday)
        _apply_meta(response, result, settings.day_ttl)
        payload = result.payload
        return WeekResponse(
            source={"type": kind, "id": source_id},
            week_start=monday,
            days=payload["days"],
            partial=payload["partial"],
            cache=result.cache_status,
            stale=result.stale,
            updated_at=_dt(result.updated_at),
        )

    return app


def _today() -> Date:
    return Date.today()


def _monday(day: Date) -> Date:
    return day - timedelta(days=day.weekday())


def _dt(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc)


def _apply_meta(response: Response, result: Result, ttl: float) -> None:
    response.headers["X-Cache"] = result.cache_status
    response.headers["X-Stale"] = "true" if result.stale else "false"
    response.headers["Age"] = str(max(0, int(time.time() - result.updated_at)))
    if result.stale:
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Warning"] = '110 - "Response is stale"'
    else:
        response.headers["Cache-Control"] = f"public, max-age={max(1, int(ttl))}"


app = create_app()
