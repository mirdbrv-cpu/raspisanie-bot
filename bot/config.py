"""Настройки Telegram-бота. Читаются из переменных окружения."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return float(raw)


def _parse_ints(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in (raw or "").replace(";", ",").replace(" ", ",").split(","):
        value = part.strip()
        if not value:
            continue
        ids.add(int(value))
    return ids


def _env_ints(name: str) -> frozenset[int]:
    return frozenset(_parse_ints(os.getenv(name, "")))


@dataclass(frozen=True)
class BotSettings:
    token: str
    data_dir: Path = Path("./data")
    tz: str = "Asia/Yekaterinburg"
    daily_hour: int = 7
    catchup_until_hour: int = 12
    fetch_concurrency: int = 3
    send_delay: float = 0.05
    manual_cooldown: float = 8.0
    admin_user_ids: frozenset[int] = frozenset()

    @classmethod
    def from_env(cls) -> "BotSettings":
        # TELEGRAM_TOKEN — ручное переопределение. Нужен, когда панель хостинга
        # хранит токен только для чтения и его нельзя заменить штатно.
        token = (
            os.getenv("TELEGRAM_TOKEN")
            or os.getenv("BOT_TOKEN")
            or os.getenv("TELEGRAM_BOT_TOKEN")
            or os.getenv("API_TOKEN")
            or ""
        ).strip()
        if not token:
            raise RuntimeError(
                "BOT_TOKEN не задан. Создай бота через @BotFather "
                "и укажи токен в переменной окружения."
            )
        # На Bothost постоянный каталог — /app/data. Если DATA_DIR не задан,
        # используем его, чтобы база не терялась при перезапуске.
        default_data = "/app/data" if Path("/app/data").is_dir() else "./data"
        data_dir = Path(os.getenv("DATA_DIR", default_data))
        admin_user_ids = set(_env_ints("ADMIN_USER_IDS"))
        admin_file = data_dir / "admin_ids.txt"
        if admin_file.exists():
            try:
                admin_user_ids.update(_parse_ints(admin_file.read_text(encoding="utf-8")))
            except OSError:
                pass
        return cls(
            token=token,
            data_dir=data_dir,
            tz=os.getenv("BOT_TZ", "Asia/Yekaterinburg"),
            daily_hour=_env_int("DAILY_HOUR", 7),
            catchup_until_hour=_env_int("CATCHUP_UNTIL_HOUR", 12),
            fetch_concurrency=max(1, _env_int("FETCH_CONCURRENCY", 3)),
            send_delay=max(0.0, _env_float("SEND_DELAY", 0.05)),
            manual_cooldown=max(0.0, _env_float("MANUAL_COOLDOWN", 8.0)),
            admin_user_ids=frozenset(admin_user_ids),
        )
