"""Инлайн-режим: @бот <группа> — быстрое расписание в любой чат.

Внимание: Telegram не поддерживает rich-сообщения (таблицы, details) в
инлайн-режиме — только обычный текст/HTML. Поэтому здесь всегда
используется текстовый формат из format_day_text().
"""
import asyncio
import logging
from datetime import datetime
from typing import Dict, List, Optional

import pytz
from aiogram import types
from aiogram.types import (
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
)

from scripts.api import fetch_schedule, get_groups_cached
from scripts.bells import apply_bells_for_profile
from scripts.bot_instance import dp
from scripts.config import TIMEZONE
from scripts.formatting import format_day_text
from scripts.utils import get_next_day_date


MAX_GROUPS = 5          # сколько групп матчим в одном запросе
MAX_TEXT_LEN = 3800     # лимит Telegram 4096, оставляем запас
# Telegram шлёт inline-запрос на каждое нажатие клавиши: не дёргаем API чаще.
INLINE_CACHE_SECONDS = 15
QUERY_HINT = "Например: ИС-21, ПКС-2, АТ-11"
BOT_USERNAME_PLACEHOLDER = "@ваш_бот"  # замените на username вашего бота


HELP_RESULT = InlineQueryResultArticle(
    id="help",
    title="ℹ️ Как пользоваться",
    description=QUERY_HINT,
    input_message_content=InputTextMessageContent(
        message_text=(
            "ℹ️ <b>Инлайн-режим</b>\n"
            f"Напишите в любом чате: <code>{BOT_USERNAME_PLACEHOLDER} ИС-21</code>\n"
            "и выберите расписание из списка."
        ),
        parse_mode="HTML",
    ),
)


def _trim(text: str) -> str:
    if len(text) > MAX_TEXT_LEN:
        return text[:MAX_TEXT_LEN].rstrip() + "…"
    return text


def _match_groups(groups: List[dict], query: str) -> List[dict]:
    """Матчинг по подстроке, с fallback'ом на совпадение всех слов."""
    q = query.strip().lower()
    if not q:
        return []
    # 1) прямая подстрока
    direct = [g for g in groups if q in (g.get("name") or "").lower()]
    if direct:
        return direct[:MAX_GROUPS]
    # 2) все слова запроса должны встречаться в названии
    words = q.split()
    fallback = [
        g for g in groups
        if all(w in (g.get("name") or "").lower() for w in words)
    ]
    return fallback[:MAX_GROUPS]


async def _fetch_all(group_ids: List[str]) -> List[Optional[list]]:
    """Параллельно тянем расписание для всех найденных групп."""
    tasks = [
        fetch_schedule("group", gid, max_age=INLINE_CACHE_SECONDS)
        for gid in group_ids
    ]
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
    except Exception:
        logging.exception("inline _fetch_all: ошибка при загрузке расписаний")
        return [None] * len(group_ids)

    schedules: List[Optional[list]] = []
    for gid, result in zip(group_ids, results):
        if isinstance(result, BaseException):
            logging.warning(f"inline: расписание группы {gid} не получено: {result}")
            schedules.append(None)
        else:
            schedules.append(result)
    return schedules


@dp.inline_query()
async def inline_schedule(query: InlineQuery):
    text = (query.query or "").strip()

    # Пустой или слишком короткий запрос — показываем подсказку
    if len(text) < 2:
        await query.answer([HELP_RESULT], cache_time=10, is_personal=True)
        return

    groups = await get_groups_cached()
    if not groups:
        await query.answer([], cache_time=10, is_personal=True)
        return

    matched = _match_groups(groups, text)

    if not matched:
        no_result = InlineQueryResultArticle(
            id="none",
            title="Ничего не найдено",
            description=f"По запросу «{text}» групп не найдено",
            input_message_content=InputTextMessageContent(
                message_text=f"🔍 Группа «{text}» не найдена.",
                parse_mode="HTML",
            ),
        )
        await query.answer([no_result], cache_time=10, is_personal=True)
        return

    # Параллельно получаем расписания
    ids = [str(g.get("id")) for g in matched if g.get("id")]
    names: Dict[str, str] = {
        str(g.get("id")): (g.get("name") or str(g.get("id")))
        for g in matched if g.get("id")
    }
    schedules = await _fetch_all(ids)

    tz = pytz.timezone(TIMEZONE)
    today_str = datetime.now(tz).strftime("%Y-%m-%d")
    tomorrow_str = get_next_day_date()

    results: List[InlineQueryResultArticle] = []

    for gid, schedule in zip(ids, schedules):
        gname = names.get(gid, gid)

        if schedule is None:
            results.append(InlineQueryResultArticle(
                id=f"err_{gid}",
                title=f"⚠️ {gname}",
                description="Не удалось получить расписание",
                input_message_content=InputTextMessageContent(
                    message_text=f"❌ Не удалось получить расписание для «{gname}».",
                    parse_mode="HTML",
                ),
            ))
            continue

        # --- Сегодня ---
        # Время пар подменяем по звонкам корпуса — как и в обычных сообщениях.
        today_day = next((d for d in schedule if d.get("date") == today_str), None)
        if today_day and today_day.get("lessons"):
            try:
                adjusted = await apply_bells_for_profile([today_day], "group", gid)
                today_text = format_day_text(adjusted[0])
            except Exception:
                logging.exception(f"inline: bells для группы {gid} не применились")
                today_text = format_day_text(today_day)
        else:
            today_text = f"📅 {gname}\n\n🎉 Сегодня пар нет."

        # --- Завтра ---
        tomorrow_day = next((d for d in schedule if d.get("date") == tomorrow_str), None)
        if tomorrow_day and tomorrow_day.get("lessons"):
            try:
                adjusted = await apply_bells_for_profile([tomorrow_day], "group", gid)
                tomorrow_text = format_day_text(adjusted[0])
            except Exception:
                logging.exception(f"inline: bells для группы {gid} не применились")
                tomorrow_text = format_day_text(tomorrow_day)
        else:
            tomorrow_text = f"📅 {gname}\n\n🎉 Завтра пар нет."

        results.append(InlineQueryResultArticle(
            id=f"today_{gid}",
            title=f"📅 {gname} — сегодня",
            description="Расписание на сегодня",
            input_message_content=InputTextMessageContent(
                message_text=_trim(today_text),
            ),
        ))
        results.append(InlineQueryResultArticle(
            id=f"tomorrow_{gid}",
            title=f"📅 {gname} — завтра",
            description="Расписание на завтра",
            input_message_content=InputTextMessageContent(
                message_text=_trim(tomorrow_text),
            ),
        ))

    # Telegram принимает до 50 результатов
    await query.answer(results[:50], cache_time=30, is_personal=True)