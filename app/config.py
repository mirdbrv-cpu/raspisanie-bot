"""Настройки прокси. Всё читается из переменных окружения."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_urls(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    urls = tuple(part.strip() for part in raw.split(",") if part.strip())
    return urls or default


@dataclass(frozen=True)
class Settings:
    """Все параметры имеют безопасные значения по умолчанию."""

    # Источники. Порядок важен: пробуем по очереди, пока один не ответит.
    base_urls: tuple[str, ...] = (
        "https://www.uc.osu.ru/",
        "https://uc.osu.ru/",
        "http://www.uc.osu.ru/",
        "http://uc.osu.ru/",
    )

    data_dir: Path = Path("./data")
    day_ttl: int = 600          # 10 минут — расписание на день
    catalog_ttl: int = 21_600   # 6 часов — справочники групп/преподавателей
    empty_ttl: int = 60         # пустой ответ перепроверяем через минуту
    stale_max_age: int = 14 * 24 * 3600  # 14 дней отдаём устаревшее

    connect_timeout: float = 6.0
    read_timeout: float = 18.0
    request_budget: float = 40.0  # общий дедлайн на один апстрим-запрос
    retries: int = 2              # число проходов по списку хостов
    catalog_lookback_days: int = 6

    force_ipv4: bool = True       # VPN часто ломает IPv6
    trust_env_proxy: bool = True  # учитывать HTTP(S)_PROXY из окружения
    upstream_proxy: str | None = None  # отдельный прокси только для uc.osu.ru

    circuit_failures: int = 5
    circuit_cooldown: float = 30.0

    week_workers: int = 6
    version: str = "1.0.0"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            base_urls=_env_urls(
                "UPSTREAM_BASE_URLS",
                (
                    "https://www.uc.osu.ru/",
                    "https://uc.osu.ru/",
                    "http://www.uc.osu.ru/",
                    "http://uc.osu.ru/",
                ),
            ),
            data_dir=Path(os.getenv("DATA_DIR", "./data")),
            day_ttl=_env_int("DAY_TTL", 600),
            catalog_ttl=_env_int("CATALOG_TTL", 21_600),
            empty_ttl=_env_int("EMPTY_TTL", 60),
            stale_max_age=_env_int("STALE_MAX_AGE", 14 * 24 * 3600),
            connect_timeout=_env_float("CONNECT_TIMEOUT", 6.0),
            read_timeout=_env_float("READ_TIMEOUT", 18.0),
            request_budget=_env_float("REQUEST_BUDGET", 40.0),
            retries=_env_int("RETRIES", 2),
            catalog_lookback_days=_env_int("CATALOG_LOOKBACK_DAYS", 6),
            force_ipv4=_env_bool("FORCE_IPV4", True),
            trust_env_proxy=_env_bool("TRUST_ENV_PROXY", True),
            upstream_proxy=os.getenv("UPSTREAM_PROXY") or None,
            circuit_failures=_env_int("CIRCUIT_FAILURES", 5),
            circuit_cooldown=_env_float("CIRCUIT_COOLDOWN", 30.0),
            week_workers=_env_int("WEEK_WORKERS", 6),
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "cache.sqlite3"
