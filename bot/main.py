"""Точка входа Telegram-бота."""
from __future__ import annotations

import asyncio
import logging
import sys
from dataclasses import replace
from pathlib import Path
from zoneinfo import ZoneInfo

# Позволяет запускать и `python -m bot.main` из server/, и `python bot/main.py`.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "bot"

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.types import BotCommand

from app.cache import SqliteCache
from app.config import Settings
from app.service import ScheduleService
from app.upstream import UpstreamClient

from .config import BotSettings
from .handlers import create_router
from .schedule import ScheduleReader
from .scheduler import DailyScheduler
from .storage import ChatStorage

log = logging.getLogger(__name__)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        bot_settings = BotSettings.from_env()
    except RuntimeError as exc:
        log.error("%s", exc)
        raise SystemExit(1) from exc

    bot_settings.data_dir.mkdir(parents=True, exist_ok=True)

    upstream_settings = replace(
        Settings.from_env(), data_dir=bot_settings.data_dir
    )
    cache = SqliteCache(upstream_settings.db_path)
    removed = cache.prune(upstream_settings.stale_max_age)
    if removed:
        log.info("Из кэша удалено %s старых записей", removed)

    upstream = UpstreamClient(upstream_settings)
    service = ScheduleService(upstream_settings, cache, upstream)
    storage = ChatStorage(bot_settings.data_dir / "bot.sqlite3")
    reader = ScheduleReader(service, bot_settings.data_dir)

    bot = Bot(
        token=bot_settings.token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    try:
        me = await bot.get_me()
    except TelegramUnauthorizedError:
        log.error("Токен бота неверен. Проверь BOT_TOKEN или TELEGRAM_TOKEN.")
        service.close()
        storage.close()
        await bot.session.close()
        raise SystemExit(1)
    except TelegramNetworkError:
        log.error("Не удалось связаться с Telegram. Проверь сеть на хостинге.")
        service.close()
        storage.close()
        await bot.session.close()
        raise SystemExit(1)

    log.info("Бот @%s (id=%s) запущен", me.username, me.id)

    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Что я умею"),
            BotCommand(command="help", description="Помощь"),
            BotCommand(
                command="setgroup",
                description="Сменить группу (тот, кто добавил бота)",
            ),
            BotCommand(command="cancel", description="Отменить настройку"),
        ]
    )

    dispatcher = Dispatcher()
    dispatcher.include_router(create_router(bot_settings, storage, reader))

    scheduler = DailyScheduler(
        bot=bot,
        storage=storage,
        reader=reader,
        settings=bot_settings,
        tz=ZoneInfo(bot_settings.tz),
    )
    scheduler_task = asyncio.create_task(scheduler.run(), name="daily-scheduler")

    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        scheduler_task.cancel()
        try:
            await scheduler_task
        except asyncio.CancelledError:
            pass
        service.close()
        storage.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
