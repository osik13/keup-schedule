"""Отправка сообщений и расписания с учётом режима."""
import asyncio
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import pytz
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramBadRequest,
    TelegramForbiddenError,
)
from aiogram.types import InputRichMessage

from scripts.bells import apply_bells_for_profile
from scripts.bot_instance import bot
from scripts.config import TIMEZONE
from scripts.formatting import (
    format_day_rich, format_day_text,
    format_week_rich, format_week_text,
)
from scripts.modes import MODE_TEXT, get_mode
from scripts.notes import resolve_all_notes
from scripts.storage import drop_chat, pinned_data, save_pinned, users_data
from scripts.utils import get_actual_day, get_next_monday_date


CHAT_GONE_MARKERS = (
    "chat not found",
    "bot was blocked by the user",
    "bot was kicked",
    "user is deactivated",
    "peer_id_invalid",
    "chat_write_forbidden",
    "group chat was upgraded",
)

QUIET_HOURS_START = 23
QUIET_HOURS_END = 8


class _SentMarker:
    __slots__ = ("message_id", "chat")

    def __init__(self, chat_id: int, message_id: Optional[int] = None):
        self.message_id = message_id
        self.chat = type("_Chat", (), {"id": chat_id})()


def is_chat_gone(exc: Exception) -> bool:
    if isinstance(exc, TelegramForbiddenError):
        return True
    if isinstance(exc, TelegramBadRequest):
        msg = str(exc).lower()
        return any(marker in msg for marker in CHAT_GONE_MARKERS)
    return False


def _is_quiet_hours() -> bool:
    hour = datetime.now(pytz.timezone(TIMEZONE)).hour
    if QUIET_HOURS_START <= QUIET_HOURS_END:
        return QUIET_HOURS_START <= hour < QUIET_HOURS_END
    return hour >= QUIET_HOURS_START or hour < QUIET_HOURS_END


async def safe_send_message(chat_id, text, retry_count=4, sleep_between=2.0):
    last_exc = None
    for attempt in range(1, retry_count + 1):
        try:
            msg = await bot.send_message(chat_id, text)
            if attempt > 1:
                logging.info(f"Успешная отправка в {chat_id} на попытке #{attempt}.")
            return msg
        except Exception as e:
            if is_chat_gone(e):
                logging.warning(f"Чат {chat_id} недоступен: {e}. Пропускаю.")
                drop_chat(chat_id)
                return None
            last_exc = e
            err_str = str(e).lower()
            if "flood" in err_str or "retry after" in err_str or "flood_wait" in err_str:
                m = re.search(r"(\d+)", str(e))
                wait_seconds = int(m.group(1)) + 1 if m else 10
                logging.warning(f"Flood control {chat_id}: ждём {wait_seconds}s.")
                await asyncio.sleep(wait_seconds)
                continue
            logging.error(f"Ошибка отправки {chat_id} (попытка {attempt}): {e}")
            await asyncio.sleep(sleep_between)
    logging.error(f"Не удалось отправить в {chat_id} за {retry_count} попыток. {last_exc}")
    return None


async def safe_send_plain(chat_id, text, retry_count=4, sleep_between=2.0):
    last_exc = None
    for attempt in range(1, retry_count + 1):
        try:
            return await bot.send_message(chat_id, text, parse_mode=None)
        except Exception as e:
            if is_chat_gone(e):
                logging.warning(f"Чат {chat_id} недоступен: {e}. Пропускаю.")
                drop_chat(chat_id)
                return None
            last_exc = e
            err_str = str(e).lower()
            if "flood" in err_str or "retry after" in err_str or "flood_wait" in err_str:
                m = re.search(r"(\d+)", str(e))
                wait_seconds = int(m.group(1)) + 1 if m else 10
                await asyncio.sleep(wait_seconds)
                continue
            await asyncio.sleep(sleep_between)
    logging.error(f"Не удалось отправить plain в {chat_id}. {last_exc}")
    return None


async def safe_send_rich(chat_id, rich: InputRichMessage):
    try:
        return await bot.send_rich_message(chat_id=chat_id, rich_message=rich)
    except ClientDecodeError as e:
        message_id = None
        try:
            data = getattr(e, "data", None)
            if isinstance(data, dict):
                result = data.get("result") or {}
                pinned = result.get("pinned_message") or {}
                mid = pinned.get("message_id")
                if isinstance(mid, int):
                    message_id = mid
        except Exception:
            pass
        if message_id:
            logging.info(f"send_rich {chat_id}: message_id={message_id} из ClientDecodeError.")
        else:
            logging.warning(f"send_rich {chat_id}: ClientDecodeError, message_id нет.")
        return _SentMarker(chat_id, message_id)
    except Exception as e:
        if is_chat_gone(e):
            logging.warning(f"Чат {chat_id} недоступен: {e}. Пропускаю.")
            drop_chat(chat_id)
            return None
        logging.exception(f"Ошибка Rich Message в {chat_id}: {e}")
        return None


async def send_schedule(chat_id, schedule, *, only_today=False, specific_day=None,
                        show_future_week=False, next_week=False,
                        notify_change_title: Optional[str] = None):
    mode = get_mode(chat_id)
    tz = pytz.timezone(TIMEZONE)
    today_str = datetime.now(tz).strftime("%Y-%m-%d")

    profile = users_data.get(str(chat_id))
    if profile:
        try:
            schedule = await apply_bells_for_profile(
                schedule, profile["type"], profile["id"]
            )
        except Exception:
            logging.exception("[sender] apply_bells_for_profile упал в send_schedule")

    resolved = resolve_all_notes(chat_id, schedule)

    async def _send_day(day):
        if mode == MODE_TEXT:
            await safe_send_plain(chat_id, format_day_text(day, chat_id, resolved_notes=resolved))
        else:
            await safe_send_rich(chat_id, format_day_rich(day, chat_id, resolved_notes=resolved))

    async def _send_week(days, title):
        if mode == MODE_TEXT:
            text = format_week_text(days, title=title, chat_id=chat_id, resolved_notes=resolved)
            if not text:
                await safe_send_plain(chat_id, "✅ Пар нет.")
            else:
                await safe_send_plain(chat_id, text)
        else:
            rich = format_week_rich(days, title=title, chat_id=chat_id, resolved_notes=resolved)
            if not rich:
                await safe_send_message(chat_id, "✅ Пар нет.")
            else:
                await safe_send_rich(chat_id, rich)

    if specific_day:
        for day in schedule:
            if day.get("date") == specific_day:
                await _send_day(day)
                return
        await safe_send_message(chat_id, f"❌ На {specific_day} пар нет.")
        return

    if only_today:
        for day in schedule:
            if day.get("date") == today_str:
                await _send_day(day)
                return
        await safe_send_message(chat_id, "❌ На сегодня пар нет.")
        return

    if show_future_week:
        future_days = [d for d in schedule if d.get("date", "") >= today_str]
        title = notify_change_title or "📅 Расписание на оставшиеся дни недели"
        await _send_week(future_days, title)
        return

    if next_week:
        try:
            next_monday_dt = datetime.strptime(get_next_monday_date(), "%Y-%m-%d").date()
        except Exception:
            next_monday_dt = datetime.now(tz).date()
        week_end = next_monday_dt + timedelta(days=6)
        week_days = []
        for d in schedule:
            try:
                d_date = datetime.strptime(d.get("date", "1970-01-01"), "%Y-%m-%d").date()
            except Exception:
                continue
            if next_monday_dt <= d_date <= week_end:
                week_days.append(d)
        title = notify_change_title or "📅 Расписание на следующую неделю"
        await _send_week(week_days, title)
        return

    title = notify_change_title or "📅 Расписание на неделю"
    await _send_week(schedule, title)


async def _get_our_current_pin_id(chat_id: int) -> Optional[int]:
    chat_str = str(chat_id)
    pinned = pinned_data.get(chat_str)
    
    try:
        chat = await bot.get_chat(chat_id)
    except Exception as e:
        if is_chat_gone(e):
            drop_chat(chat_id)
        return None
        
    current_pin = getattr(chat, "pinned_message", None)
    if not current_pin:
        return None
        
    # 1. Самая надежная проверка: совпадает ли ID с тем, что в нашей базе
    if pinned and pinned.get("message_id") == current_pin.message_id:
        return current_pin.message_id
        
    # 2. Проверка по автору (если API отдал from_user)
    from_user = getattr(current_pin, "from_user", None)
    if from_user and from_user.id == bot.id:
        return current_pin.message_id

    return None


async def pin_schedule_message(chat_id: int, msg, date_str: str):
    if msg is None:
        return
    chat_str = str(chat_id)

    if getattr(msg, "message_id", None) is None:
        pinned_data[chat_str] = {"message_id": None, "date": date_str}
        save_pinned()
        logging.info(f"Закреп в {chat_id} на {date_str} без pin (message_id неизвестен).")
        return

    to_delete = set()
    pinned = pinned_data.get(chat_str)
    
    # Собираем ID старых сообщений на удаление
    if pinned and pinned.get("message_id") and pinned["message_id"] != msg.message_id:
        to_delete.add(pinned["message_id"])
        
    current_pin_id = await _get_our_current_pin_id(chat_id)
    if current_pin_id and current_pin_id != msg.message_id:
        to_delete.add(current_pin_id)

    # Удаляем старые сообщения (чтобы не засорять чат)
    for mid in to_delete:
        try:
            await bot.delete_message(chat_id, mid)
        except Exception as e:
            if is_chat_gone(e):
                drop_chat(chat_id)
                return
            try:
                await bot.unpin_chat_message(chat_id, mid)
            except Exception:
                pass

    try:
        await bot.pin_chat_message(chat_id, msg.message_id, disable_notification=True)
        pinned_data[chat_str] = {"message_id": msg.message_id, "date": date_str}
        save_pinned()
        logging.info(f"Закреплено расписание на {date_str} в чате {chat_id}")
    except Exception as e:
        if is_chat_gone(e):
            drop_chat(chat_id)
            return

        # Сохраняем дату и message_id даже при ошибке — чтобы не спамить закрепами
        pinned_data[chat_str] = {
            "message_id": msg.message_id,
            "date": date_str,
            "pin_failed": True,
            "pin_failed_at": time.time(),
        }
        save_pinned()

        err = str(e).lower()
        if "not enough rights" in err or "chat_admin_required" in err:
            logging.warning(
                f"Нет прав на закрепление в {chat_id}. "
                f"Дайте боту право «Закреплять сообщения»."
            )
        else:
            logging.warning(f"Не удалось закрепить в {chat_id}: {e}")


async def update_pinned_schedule(chat_id: int, profile: Dict[str, str], force: bool = False):
    from scripts.api import fetch_schedule, fetch_schedule_for_profile

    if not force and _is_quiet_hours():
        return

    chat_str = str(chat_id)
    if chat_str not in users_data:
        return

    schedule = await fetch_schedule_for_profile(profile)
    if not schedule:
        return

    try:
        schedule = await apply_bells_for_profile(
            schedule, profile["type"], profile["id"]
        )
    except Exception:
        logging.exception("[sender] apply_bells_for_profile упал в update_pinned_schedule")

    actual_day = get_actual_day(schedule)
    if not actual_day:
        return

    actual_date = actual_day.get("date")

    if not force:
        try:
            tz = pytz.timezone(TIMEZONE)
            target = datetime.strptime(actual_date, "%Y-%m-%d").date()
            today = datetime.now(tz).date()
            if (target - today).days > 1:
                return
        except Exception:
            pass

    pinned = pinned_data.get(chat_str)

    if not force and pinned and pinned.get("date") == actual_date:
        # Если в прошлый раз закрепить не удалось — ждем сутки
        if pinned.get("pin_failed"):
            last_attempt = pinned.get("pin_failed_at", 0)
            if time.time() - last_attempt < 24 * 3600:
                return
            mid = pinned.get("message_id")
            if mid:
                try:
                    await bot.pin_chat_message(chat_id, mid, disable_notification=True)
                    pinned_data[chat_str] = {"message_id": mid, "date": actual_date}
                    save_pinned()
                    logging.info(f"Закреп восстановлен в {chat_id} (после fail)")
                    return
                except Exception as e:
                    if is_chat_gone(e):
                        drop_chat(chat_id)
                        return
                    pinned["pin_failed_at"] = time.time()
                    save_pinned()
            return

        # Проверяем, висит ли наш закреп сейчас
        current_pin_id = await _get_our_current_pin_id(chat_id)
        if current_pin_id:
            return
            
        # Если мы знаем message_id, но он не закреплен (юзер открепил или закрепил другое)
        # Пытаемся закрепить старый, не шлем новый!
        mid = pinned.get("message_id")
        if mid:
            try:
                await bot.pin_chat_message(chat_id, mid, disable_notification=True)
                logging.info(f"Старый закреп восстановлен в {chat_id} (сообщение {mid})")
                return
            except Exception as e:
                if is_chat_gone(e):
                    drop_chat(chat_id)
                    return
                err_str = str(e).lower()
                # Если старое сообщение удалено, вот ТОГДА шлем новое
                if "message to pin not found" in err_str or "message not found" in err_str:
                    logging.info(f"Старое сообщение для закрепа удалено в {chat_id}, шлем новое.")
                else:
                    logging.warning(f"Не удалось перезакрепить {mid} в {chat_id}: {e}")
                    return

    resolved = resolve_all_notes(chat_id, schedule)

    if get_mode(chat_id) == MODE_TEXT:
        msg = await safe_send_plain(chat_id, format_day_text(actual_day, chat_id, resolved_notes=resolved))
    else:
        msg = await safe_send_rich(chat_id, format_day_rich(actual_day, chat_id, resolved_notes=resolved))

    if not msg:
        return
    await pin_schedule_message(chat_id, msg, actual_date)