"""Ежедневная рассылка в 07:00 по Оренбургу с догоном пропущенного запуска."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)

from .config import BotSettings
from .formatting import render_error, render_schedule
from .schedule import ScheduleReader
from .storage import ChatConfig, ChatStorage

log = logging.getLogger(__name__)


def next_run_at(now: datetime, hour: int) -> datetime:
    """Ближайшее наступление часа `hour` в той же таймзоне."""
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def should_catch_up(now: datetime, daily_hour: int, until_hour: int) -> bool:
    """Догоняем только утром, чтобы не прислать расписание вечером."""
    return daily_hour <= now.hour < until_hour


class DailyScheduler:
    def __init__(
        self,
        bot: Bot,
        storage: ChatStorage,
        reader: ScheduleReader,
        settings: BotSettings,
        tz: ZoneInfo,
    ) -> None:
        self.bot = bot
        self.storage = storage
        self.reader = reader
        self.settings = settings
        self.tz = tz
        self._lock = asyncio.Lock()

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now().date()

    async def run(self) -> None:
        if should_catch_up(
            self.now(), self.settings.daily_hour, self.settings.catchup_until_hour
        ):
            log.info("Догоняем пропущенную рассылку за сегодня")
            await self._safe_run_daily()

        while True:
            now = self.now()
            target = next_run_at(now, self.settings.daily_hour)
            delay = max(1.0, (target - now).total_seconds())
            log.info("Следующая рассылка: %s (через %.0f с)", target.isoformat(), delay)
            await asyncio.sleep(delay)
            await self._safe_run_daily()

    async def _safe_run_daily(self) -> None:
        try:
            await self.run_daily()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ежедневная рассылка упала")

    async def run_daily(self) -> None:
        if self._lock.locked():
            return

        async with self._lock:
            today = self.today()
            today_iso = today.isoformat()

            chats = [
                chat
                for chat in self.storage.all_active()
                if chat.group_id and chat.last_daily_date != today_iso
            ]
            if not chats:
                log.info("Рассылка за %s: нечего отправлять", today_iso)
                return

            by_group: dict[str, list[ChatConfig]] = {}
            for chat in chats:
                assert chat.group_id is not None
                by_group.setdefault(chat.group_id, []).append(chat)

            semaphore = asyncio.Semaphore(self.settings.fetch_concurrency)

            async def fetch(group_id: str) -> tuple[str, list[dict] | None, Exception | None]:
                async with semaphore:
                    try:
                        return group_id, await self.reader.day(group_id, today), None
                    except Exception as exc:
                        return group_id, None, exc

            tasks = [asyncio.create_task(fetch(group_id)) for group_id in by_group]
            results: dict[str, tuple[list[dict] | None, Exception | None]] = {}
            try:
                for completed in asyncio.as_completed(tasks):
                    group_id, payload, error = await completed
                    results[group_id] = (payload, error)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            sent = empty = failed = 0
            for group_id, group_chats in by_group.items():
                payload, error = results.get(group_id, (None, RuntimeError("нет результата")))

                if error is not None:
                    log.warning("Не удалось получить расписание %s: %s", group_id, error)
                    text = render_error()
                    status = "error"
                elif payload:
                    text = render_schedule(
                        group_chats[0].group_name or group_id, today, payload
                    )
                    status = "sent"
                else:
                    text = None
                    status = "empty"

                for chat in group_chats:
                    delivered = True
                    if text is not None:
                        delivered = await self._send(chat.chat_id, text)
                        if not delivered:
                            log.info("Чат %s не получил рассылку", chat.chat_id)
                    if delivered:
                        self.storage.mark_daily(chat.chat_id, today_iso, status)
                    if self.settings.send_delay:
                        await asyncio.sleep(self.settings.send_delay)

                    if status == "sent" and delivered:
                        sent += 1
                    elif status == "empty" and delivered:
                        empty += 1
                    else:
                        failed += 1

            log.info(
                "Рассылка за %s: чатов %s, групп %s, отправлено %s, пусто %s, ошибок %s",
                today_iso,
                len(chats),
                len(by_group),
                sent,
                empty,
                failed,
            )

    async def _send(self, chat_id: int, text: str) -> bool:
        try:
            await self.bot.send_message(chat_id, text)
            return True
        except TelegramForbiddenError:
            self.storage.deactivate(chat_id)
            return False
        except TelegramBadRequest as exc:
            message = str(exc).lower()
            if (
                "chat not found" in message
                or "bot was kicked" in message
                or "bot is not a member" in message
            ):
                self.storage.deactivate(chat_id)
            else:
                log.warning("Telegram отклонил сообщение в %s: %s", chat_id, exc)
            return False
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            try:
                await self.bot.send_message(chat_id, text)
                return True
            except Exception:
                log.exception("Повторная отправка в %s не удалась", chat_id)
                return False
        except Exception:
            log.exception("Ошибка отправки в %s", chat_id)
            return False
