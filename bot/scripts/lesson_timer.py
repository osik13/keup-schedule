"""Обратный отсчёт и обновление последнего расписания в чате."""
import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, time
import logging
from math import ceil

from aiogram.exceptions import (
    ClientDecodeError, TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter,
)

from scripts.schedule_automation import TYUMEN


def next_countdown(lessons, day, now):
    """Возвращает индекс ближайшей будущей пары и подпись для её строки."""
    nearest = None
    for index, lesson in enumerate(lessons):
        if lesson["cancelled"]:
            continue
        for interval in lesson.get("times") or ():
            try:
                start = time.fromisoformat(interval.partition("–")[0].strip())
            except ValueError:
                continue
            starts_at = datetime.combine(date.fromisoformat(day), start, tzinfo=TYUMEN)
            if starts_at > now and (nearest is None or starts_at < nearest[0]):
                nearest = starts_at, index
    if nearest is None:
        return None

    starts_at, index = nearest
    remaining = (starts_at - now).total_seconds()
    if remaining < 60:
        return index, "до <1 мин"
    minutes = ceil(remaining / 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = ([f"{days} д"] if days else []) + ([f"{hours} ч"] if hours else [])
    if minutes:
        parts.append(f"{minutes} мин")
    return index, "до " + " ".join(parts)


@dataclass
class ActiveTimer:
    message_id: int
    selection: str
    day: str
    by_room: bool
    rich: bool
    data: dict
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class LessonTimers:
    def __init__(self, get_schedule, render_schedule):
        self.get_schedule = get_schedule
        self.render_schedule = render_schedule
        self.active: dict[int, ActiveTimer] = {}
        self.retry_after = 0.0

    async def forget(self, bot, chat):
        timer = self.active.pop(chat, None)
        if timer is not None:
            async with timer.lock:
                await self.edit(bot, chat, timer, timer.data, None)

    async def track(self, bot, chat, timer, enabled):
        previous = self.active.pop(chat, None)
        # Сразу регистрируем новое сообщение, чтобы команда отключения могла его найти.
        if enabled():
            self.active[chat] = timer
        else:
            await self.edit(bot, chat, timer, timer.data, None)
        if previous is not None:
            async with previous.lock:
                await self.edit(bot, chat, previous, previous.data, None)

    async def edit(self, bot, chat, timer, data, now):
        index = next((i for i, day in enumerate(data["days"]) if day["date"] == timer.day), None)
        if index is None:
            data = timer.data
            index = next(i for i, day in enumerate(data["days"]) if day["date"] == timer.day)
            now = None
        text, rich, countdown = self.render_schedule(
            data, timer.selection, index, by_room=timer.by_room, chat_id=chat,
            mode="table" if timer.rich else "text", timer_now=now,
        )
        payload = {"rich_message": rich} if rich else {"text": text}
        try:
            await bot.edit_message_text(chat_id=chat, message_id=timer.message_id, request_timeout=8, **payload)
        except ClientDecodeError as error:
            if not isinstance(error.data, dict) or not error.data.get("ok"):
                logging.warning("Не удалось прочитать ответ Telegram при обновлении таймера")
        except TelegramRetryAfter as error:
            self.retry_after = asyncio.get_running_loop().time() + error.retry_after
            return now is not None
        except TelegramBadRequest as error:
            reason = error.message.casefold()
            if "message is not modified" not in reason:
                logging.info("Таймер остановлен для сообщения %s: %s", timer.message_id, error.message)
                return False
        except TelegramForbiddenError:
            return False
        except TelegramAPIError as error:
            logging.warning("Не удалось обновить таймер: %s", error.message)
            return now is not None
        timer.data = data
        return countdown

    async def update(self, bot, chat, timer, data, now):
        async with timer.lock:
            if self.active.get(chat) is timer:
                try:
                    keep = await self.edit(bot, chat, timer, data, now)
                except Exception:
                    logging.exception("Ошибка обновления таймера пары")
                    keep = False
                if not keep and self.active.get(chat) is timer:
                    del self.active[chat]

    async def run(self, bot):
        while True:
            # Пары начинаются в целую минуту. Обновляем отсчёт на её границе.
            now = datetime.now(TYUMEN)
            await asyncio.sleep(60 - now.second - now.microsecond / 1_000_000)
            if not self.active or asyncio.get_running_loop().time() < self.retry_after:
                continue
            data = await self.get_schedule()
            if data is None:
                continue
            now = datetime.now(TYUMEN)
            timers = list(self.active.items())
            for start in range(0, len(timers), 8):
                if asyncio.get_running_loop().time() < self.retry_after:
                    break
                await asyncio.gather(*(
                    self.update(bot, chat, timer, data, now) for chat, timer in timers[start:start + 8]
                ))
