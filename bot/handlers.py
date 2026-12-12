"""Обработчики Telegram: добавление в чат, привязка группы, «Расписание»."""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from datetime import date, datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.upstream import UpstreamError

from .config import BotSettings
from .formatting import render_empty, render_error, render_schedule
from .matching import match_group
from .schedule import ScheduleReader
from .storage import ChatConfig, ChatStorage
from .texts import (
    ADMIN_DENIED,
    ADMIN_EMPTY,
    ALREADY_CONFIGURED,
    CANCELLED,
    CATALOG_ERROR,
    CHOOSE_GROUP,
    HELP_CONFIGURED,
    NOT_CONFIGURED,
    NOT_FOUND,
    OWNER_ONLY,
    PRIVATE_HELP,
    SAVED,
    SETGROUP_PROMPT,
    STALE_CHOICE,
    WELCOME,
    is_change_request,
    is_schedule_request,
)

log = logging.getLogger(__name__)


def create_router(
    settings: BotSettings,
    storage: ChatStorage,
    reader: ScheduleReader,
) -> Router:
    router = Router()
    pending: dict[int, tuple[str, list[dict]]] = {}
    last_manual: dict[int, float] = {}

    def now_local() -> datetime:
        return datetime.now(ZoneInfo(settings.tz))

    def today_local() -> date:
        return now_local().date()

    def is_group(chat_type: ChatType) -> bool:
        return chat_type in (ChatType.GROUP, ChatType.SUPERGROUP)

    def get_or_create(chat_id: int, title: str | None, user_id: int) -> ChatConfig:
        cfg = storage.get(chat_id)
        if cfg is None:
            cfg = storage.upsert_on_add(chat_id, title or "", user_id)
        return cfg

    async def send_safe(bot: Bot, chat_id: int, text: str) -> bool:
        try:
            await bot.send_message(chat_id, text)
            return True
        except TelegramForbiddenError:
            storage.deactivate(chat_id)
            return False
        except TelegramBadRequest as exc:
            message = str(exc).lower()
            if (
                "chat not found" in message
                or "bot was kicked" in message
                or "bot is not a member" in message
            ):
                storage.deactivate(chat_id)
            else:
                log.warning("Telegram отклонил сообщение в %s: %s", chat_id, exc)
            return False
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            try:
                await bot.send_message(chat_id, text)
                return True
            except Exception:
                log.exception("Повторная отправка в %s не удалась", chat_id)
                return False
        except Exception:
            log.exception("Ошибка отправки в %s", chat_id)
            return False

    async def deliver_today(
        bot: Bot,
        cfg: ChatConfig,
        *,
        empty_message: bool,
        mark_daily: bool,
    ) -> None:
        if not cfg.group_id:
            return

        day = today_local()
        try:
            lessons = await reader.day(cfg.group_id, day)
        except UpstreamError:
            await send_safe(bot, cfg.chat_id, render_error())
            return
        except Exception:
            log.exception("Не удалось получить расписание %s", cfg.group_id)
            await send_safe(bot, cfg.chat_id, render_error())
            return

        group_name = cfg.group_name or cfg.group_id
        if lessons:
            text = render_schedule(group_name, day, lessons)
            status = "sent"
        elif empty_message:
            text = render_empty(group_name, day)
            status = "empty"
        else:
            text = None
            status = "empty"

        if text is not None:
            await send_safe(bot, cfg.chat_id, text)

        if mark_daily:
            try:
                storage.mark_daily(cfg.chat_id, day.isoformat(), status)
            except Exception:
                log.exception("Не удалось отметить рассылку для %s", cfg.chat_id)

    async def save_group(bot: Bot, cfg: ChatConfig, item: dict) -> None:
        group_id = str(item.get("id") or "").strip()
        group_name = str(item.get("name") or group_id).strip()
        if not group_id or not group_name:
            return
        storage.set_group(cfg.chat_id, group_id, group_name)
        pending.pop(cfg.chat_id, None)
        updated = storage.get(cfg.chat_id) or cfg
        await send_safe(
            bot,
            cfg.chat_id,
            SAVED.format(group=escape(updated.group_name or updated.group_id or "")),
        )
        await deliver_today(
            bot,
            updated,
            empty_message=True,
            mark_daily=True,
        )

    async def apply_group_name(
        bot: Bot,
        message: Message,
        cfg: ChatConfig,
        raw_name: str,
    ) -> None:
        query = raw_name.strip()
        if not query:
            return

        try:
            items = await reader.catalog(today_local())
        except UpstreamError:
            await send_safe(bot, cfg.chat_id, CATALOG_ERROR)
            return
        except Exception:
            log.exception("Справочник групп недоступен")
            await send_safe(bot, cfg.chat_id, CATALOG_ERROR)
            return

        match = match_group(query, items)
        if match.exact is not None:
            await save_group(bot, cfg, match.exact)
            return

        if match.options:
            token = secrets.token_hex(3)
            pending[cfg.chat_id] = (token, list(match.options))
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=str(item["name"]),
                            callback_data=f"pick:{token}:{index}",
                        )
                    ]
                    for index, item in enumerate(match.options)
                ]
            )
            await message.answer(CHOOSE_GROUP, reply_markup=keyboard)
            return

        await message.answer(NOT_FOUND.format(query=escape(query)))

    async def handle_schedule(bot: Bot, message: Message, cfg: ChatConfig) -> None:
        if not cfg.group_id:
            if message.from_user is not None and message.from_user.id == cfg.owner_user_id:
                storage.set_awaiting(cfg.chat_id, True)
                await message.answer(WELCOME)
            else:
                await message.answer(NOT_CONFIGURED)
            return

        now = time.monotonic()
        if now - last_manual.get(cfg.chat_id, 0.0) < settings.manual_cooldown:
            return
        last_manual[cfg.chat_id] = now

        await deliver_today(bot, cfg, empty_message=True, mark_daily=False)

    @router.my_chat_member()
    async def on_my_chat_member(update: ChatMemberUpdated, bot: Bot) -> None:
        if not is_group(update.chat.type):
            return

        old = update.old_chat_member.status
        new = update.new_chat_member.status

        if new in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
            storage.deactivate(update.chat.id)
            return

        added = old in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED) and new in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
        )
        if not added:
            return

        adder = update.from_user
        if adder is None or adder.is_bot:
            return

        cfg = storage.upsert_on_add(update.chat.id, update.chat.title or "", adder.id)
        if cfg.group_id:
            await send_safe(
                bot,
                cfg.chat_id,
                ALREADY_CONFIGURED.format(
                    group=escape(cfg.group_name or cfg.group_id)
                ),
            )
            return

        storage.set_awaiting(cfg.chat_id, True)
        await send_safe(bot, cfg.chat_id, WELCOME)

    def is_admin(user_id: int | None) -> bool:
        return bool(user_id and user_id in settings.admin_user_ids)

    def render_admin_panel() -> list[str]:
        chats = storage.all_chats()
        if not chats:
            return [ADMIN_EMPTY]

        active = [chat for chat in chats if chat.active]
        configured = [chat for chat in active if chat.group_id]
        waiting = [chat for chat in active if not chat.group_id]
        inactive = [chat for chat in chats if not chat.active]

        lines = [
            "<b>Админка</b>",
            "",
            f"Активных чатов: {len(active)}",
            f"С группой: {len(configured)}",
            f"Без группы: {len(waiting)}",
            f"Неактивных: {len(inactive)}",
        ]

        if configured:
            lines.extend(["", "<b>Группы:</b>"])
            for chat in configured:
                title = escape(chat.title or "без названия")
                group = escape(chat.group_name or chat.group_id or "?")
                status = escape(chat.last_daily_status or "—")
                day = escape(chat.last_daily_date or "—")
                lines.append(
                    f"• <b>{group}</b> — {title} "
                    f"(id <code>{chat.chat_id}</code>, владелец <code>{chat.owner_user_id}</code>, "
                    f"последняя рассылка: {day} {status})"
                )

        if waiting:
            lines.extend(["", "<b>Ждут настройки:</b>"])
            for chat in waiting:
                title = escape(chat.title or "без названия")
                lines.append(
                    f"• {title} (id <code>{chat.chat_id}</code>, владелец <code>{chat.owner_user_id}</code>)"
                )

        if inactive:
            lines.extend(["", "<b>Неактивные:</b>"])
            for chat in inactive[:20]:
                title = escape(chat.title or "без названия")
                group = escape(chat.group_name or chat.group_id or "без группы")
                lines.append(f"• {group} — {title} (id <code>{chat.chat_id}</code>)")
            if len(inactive) > 20:
                lines.append(f"• ... и ещё {len(inactive) - 20}")

        text = "\n".join(lines)
        if len(text) <= 3500:
            return [text]

        chunks: list[str] = []
        current = ""
        for line in lines:
            candidate = line if not current else current + "\n" + line
            if len(candidate) > 3500 and current:
                chunks.append(current)
                current = line
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks or [text[:3500]]

    @router.message(Command("admin"))
    async def on_admin(message: Message) -> None:
        if message.from_user is None:
            return
        if not is_admin(message.from_user.id):
            if not is_group(message.chat.type):
                await message.answer(ADMIN_DENIED)
            return
        if is_group(message.chat.type):
            await message.answer("Напиши /admin мне в личку, чтобы не светить данные.")
            return
        for chunk in render_admin_panel():
            await message.answer(chunk)

    def parse_admin_date(arg: str) -> date | None:
        value = (arg or "").strip().lower()
        if not value or value in {"today", "сегодня"}:
            return today_local()
        if value in {"tomorrow", "завтра"}:
            return today_local() + timedelta(days=1)
        if value in {"monday", "понедельник", "пн"}:
            cur = today_local()
            days = (0 - cur.weekday()) % 7
            if days == 0:
                days = 7
            return cur + timedelta(days=days)
        for fmt in ("%d.%m.%Y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%y"):
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
        return None

    @router.message(Command("announce"))
    async def on_announce(message: Message, command: CommandObject, bot: Bot) -> None:
        if message.from_user is None or is_group(message.chat.type):
            return
        if not is_admin(message.from_user.id):
            await message.answer(ADMIN_DENIED)
            return
        text = (command.args or "").strip()
        if not text and message.reply_to_message:
            text = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
        if not text:
            await message.answer("Формат: /announce текст сообщения\nИли ответь командой /announce на сообщение, которое нужно разослать.")
            return
        chats = [c for c in storage.all_active() if c.group_id]
        if not chats:
            await message.answer("Нет настроенных чатов для рассылки.")
            return
        await message.answer(f"Рассылаю сообщение в {len(chats)} чатов...")
        sent = failed = 0
        for chat in chats:
            ok = await send_safe(bot, chat.chat_id, text)
            if ok:
                sent += 1
            else:
                failed += 1
            if settings.send_delay:
                await asyncio.sleep(settings.send_delay)
        await message.answer(f"Готово. Отправлено: {sent}. Ошибок: {failed}.")

    @router.message(Command("sendall"))
    async def on_sendall(message: Message, command: CommandObject, bot: Bot) -> None:
        if message.from_user is None or is_group(message.chat.type):
            return
        if not is_admin(message.from_user.id):
            await message.answer(ADMIN_DENIED)
            return

        day = parse_admin_date(command.args or "")
        if day is None:
            await message.answer(
                "Формат: /sendall today\n"
                "или /sendall 14.12.2026\n"
                "или /sendall monday"
            )
            return

        chats = [c for c in storage.all_active() if c.group_id]
        if not chats:
            await message.answer("Нет настроенных чатов для рассылки.")
            return

        await message.answer(f"Запускаю рассылку на {day.isoformat()} для {len(chats)} чатов...")

        by_group: dict[str, list[ChatConfig]] = {}
        for chat in chats:
            assert chat.group_id is not None
            by_group.setdefault(chat.group_id, []).append(chat)

        sent = empty = failed = 0
        for group_id, group_chats in by_group.items():
            try:
                lessons = await reader.day(group_id, day)
            except Exception:
                log.exception("sendall: не удалось получить расписание %s", group_id)
                for chat in group_chats:
                    ok = await send_safe(bot, chat.chat_id, render_error())
                    if ok:
                        failed += 1  # сообщение об ошибке доставлено
                    else:
                        failed += 1
                    if settings.send_delay:
                        await asyncio.sleep(settings.send_delay)
                continue

            text = (
                render_schedule(group_chats[0].group_name or group_id, day, lessons)
                if lessons
                else render_empty(group_chats[0].group_name or group_id, day)
            )
            for chat in group_chats:
                ok = await send_safe(bot, chat.chat_id, text)
                if not ok:
                    failed += 1
                elif lessons:
                    sent += 1
                else:
                    empty += 1
                if settings.send_delay:
                    await asyncio.sleep(settings.send_delay)

        await message.answer(
            f"Готово.\nДата: {day.isoformat()}\nЧатов: {len(chats)}\nГрупп: {len(by_group)}\nС расписанием: {sent}\nПустых: {empty}\nОшибок: {failed}"
        )

    @router.message(CommandStart())
    async def on_start(message: Message, command: CommandObject, bot: Bot) -> None:
        if not is_group(message.chat.type):
            await message.answer(
                PRIVATE_HELP.format(user_id=message.from_user.id if message.from_user else 0)
            )
            return

        if message.from_user is None:
            return

        cfg = get_or_create(
            message.chat.id, message.chat.title, message.from_user.id
        )
        args = (command.args or "").strip()
        if args and message.from_user.id == cfg.owner_user_id:
            storage.set_awaiting(cfg.chat_id, True)
            await apply_group_name(bot, message, cfg, args)
            return

        if not cfg.group_id:
            if message.from_user.id == cfg.owner_user_id:
                storage.set_awaiting(cfg.chat_id, True)
                await message.answer(WELCOME)
            else:
                await message.answer(NOT_CONFIGURED)
            return

        await message.answer(
            HELP_CONFIGURED.format(group=escape(cfg.group_name or cfg.group_id))
        )

    @router.message(Command("help"))
    async def on_help(message: Message) -> None:
        if not is_group(message.chat.type):
            await message.answer(
                PRIVATE_HELP.format(user_id=message.from_user.id if message.from_user else 0)
            )
            return

        cfg = storage.get(message.chat.id)
        if cfg is not None and cfg.group_id:
            await message.answer(
                HELP_CONFIGURED.format(
                    group=escape(cfg.group_name or cfg.group_id)
                )
            )
        else:
            await message.answer(WELCOME)

    @router.message(Command("setgroup"))
    async def on_setgroup(message: Message, command: CommandObject, bot: Bot) -> None:
        if not is_group(message.chat.type) or message.from_user is None:
            return

        cfg = get_or_create(
            message.chat.id, message.chat.title, message.from_user.id
        )
        if message.from_user.id != cfg.owner_user_id:
            await message.reply(OWNER_ONLY)
            return

        args = (command.args or "").strip()
        if args:
            await apply_group_name(bot, message, cfg, args)
            return

        storage.set_awaiting(cfg.chat_id, True)
        await message.reply(SETGROUP_PROMPT)

    @router.message(Command("cancel"))
    async def on_cancel(message: Message) -> None:
        if not is_group(message.chat.type) or message.from_user is None:
            return

        cfg = storage.get(message.chat.id)
        if cfg is None or cfg.owner_user_id != message.from_user.id:
            return

        storage.set_awaiting(cfg.chat_id, False)
        await message.reply(CANCELLED)

    @router.message(F.text)
    async def on_text(message: Message, bot: Bot) -> None:
        if message.from_user is None:
            return

        if not is_group(message.chat.type):
            await message.answer(
                PRIVATE_HELP.format(user_id=message.from_user.id if message.from_user else 0)
            )
            return

        text = message.text or ""
        cfg = storage.get(message.chat.id)
        if cfg is None:
            # Восстановление после потери базы: владелец пишет название группы.
            candidate = text.strip()
            if re.fullmatch(r"[0-9]{2}[A-Za-zА-Яа-яЁё]{1,8}-\d{1,2}", candidate):
                cfg = storage.upsert_on_add(
                    message.chat.id, message.chat.title or "", message.from_user.id
                )
                storage.set_awaiting(cfg.chat_id, True)
                await apply_group_name(bot, message, cfg, candidate)
            return

        if is_schedule_request(text):
            await handle_schedule(bot, message, cfg)
            return

        if is_change_request(text):
            if message.from_user.id != cfg.owner_user_id:
                await message.reply(OWNER_ONLY)
                return
            storage.set_awaiting(cfg.chat_id, True)
            await message.reply(SETGROUP_PROMPT)
            return

        if cfg.awaiting_group:
            if message.from_user.id != cfg.owner_user_id:
                return
            if text.strip():
                await apply_group_name(bot, message, cfg, text)
            return

        # Упрощение: если группа ещё не выбрана, владелец может просто написать
        # название группы (например "24КСК-2") без команд.
        if not cfg.group_id and message.from_user.id == cfg.owner_user_id:
            candidate = text.strip()
            if re.fullmatch(r"[0-9]{2}[A-Za-zА-Яа-яЁё]{1,8}-\d{1,2}", candidate):
                storage.set_awaiting(cfg.chat_id, True)
                await apply_group_name(bot, message, cfg, candidate)
                return

    @router.callback_query(F.data.startswith("pick:"))
    async def on_pick(callback: CallbackQuery, bot: Bot) -> None:
        if not isinstance(callback.message, Message):
            await callback.answer()
            return
        if not is_group(callback.message.chat.type):
            await callback.answer()
            return

        cfg = storage.get(callback.message.chat.id)
        if cfg is None or callback.from_user.id != cfg.owner_user_id:
            await callback.answer(OWNER_ONLY, show_alert=True)
            return

        parts = (callback.data or "").split(":")
        if len(parts) != 3:
            await callback.answer(STALE_CHOICE, show_alert=True)
            return

        token, raw_index = parts[1], parts[2]
        entry = pending.get(cfg.chat_id)
        if entry is None or entry[0] != token:
            await callback.answer(STALE_CHOICE, show_alert=True)
            return

        _, options = entry
        try:
            index = int(raw_index)
        except ValueError:
            await callback.answer(STALE_CHOICE, show_alert=True)
            return

        if index < 0 or index >= len(options):
            await callback.answer(STALE_CHOICE, show_alert=True)
            return

        await callback.answer("Готово")
        await save_group(bot, cfg, options[index])

    return router
