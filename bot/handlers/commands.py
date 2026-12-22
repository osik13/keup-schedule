"""Основные команды: /start, /help, /schedule, /tomorrow, /week,
/nextmonday, /nextweek, /setprofile, /mode + текстовые триггеры."""
import logging
import re

from aiogram import F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from scripts.api import fetch_schedule, get_people_cached
from scripts.bot_instance import dp
from scripts.modes import MODE_TABLE, MODE_TEXT, get_mode, set_mode
from scripts.permissions import is_user_admin
from scripts.search_state import pending_search, search_results
from scripts.sender import send_schedule, safe_send_plain
from scripts.storage import (
    full_names_data, refs_data, save_full_names, save_refs,
    save_users, users_data,
)
from scripts.utils import get_next_day_date, get_next_monday_date


@dp.message(Command("start"))
async def start_command(message: types.Message, command: CommandObject):
    logging.info(f"Команда /start от {message.chat.id}")

    # --- Учёт реферального перехода ---
    payload = (command.args or "").strip() if command else ""
    if payload and message.from_user and payload in refs_data:
        uid = message.from_user.id
        users_list = refs_data[payload].setdefault("users", [])
        if uid not in users_list:
            users_list.append(uid)
            save_refs()
            logging.info(
                f"[ref] '{payload}': +1 пользователь {uid} "
                f"(итого {len(users_list)})"
            )
        else:
            logging.debug(f"[ref] '{payload}': пользователь {uid} уже учтён")

    text = (
        "👋 <b>Привет!</b>\n"
        "Я бот‑помощник для просмотра расписания <b>ТКТТС</b>.\n"
        "\n"
        "🚀 <b>Быстрый старт</b>\n"
        "1. Выберите группу — /groups\n"
        "2. Запросите расписание — /schedule\n"
        "\n"
        "📚 <b>Команды</b>\n"
        "• /schedule — сегодня\n"
        "• /tomorrow — завтра\n"
        "• /week — оставшиеся дни недели\n"
        "• /nextmonday — следующий понедельник\n"
        "• /nextweek — следующая неделя\n"
        "• /teachers — расписание преподавателя\n"
        "• /auditories — расписание кабинета\n"
        "• /mode — режим отображения (текст / таблица)\n"
        "• /notes — добавить заметку к паре\n"
        "\n"
        "💡 <b>Инлайн-режим</b>\n"
        "Напишите в любом чате:\n"
        "<code>@rasspisanie_tktts_bot ВАША_ГРУППА</code>\n"
        "и расписание вставится прямо туда.\n"
        "\n"
        "💬 <b>Обратная связь</b>\n"
        "<a href='https://t.me/rasspisanie_tktts'>ТГ канал</a>"
    )
    try:
        await message.answer(text, disable_web_page_preview=True)
    except Exception:
        logging.exception("Ошибка при отправке /start")


@dp.message(Command("help"))
async def help_command(message: types.Message):
    await message.answer(
        "Бот работает. /schedule — расписание, /groups — выбор группы, "
        "/teachers — расписание преподавателя, /auditories — кабинета, "
        "/mode — режим отображения, "
        "«заметка Предмет Текст» — заметки.\n\n"
        "💡 Инлайн: @rasspisanie_tktts_bot ВАША_ГРУППА."
    )


def _mode_kb(current: str) -> InlineKeyboardMarkup:
    def label(base: str, value: str) -> str:
        return base + (" ✓" if current == value else "")
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=label("📄 Текстом", MODE_TEXT),
                                 callback_data="mode_set_text"),
            InlineKeyboardButton(text=label("📊 Таблицей", MODE_TABLE),
                                 callback_data="mode_set_table"),
        ],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="mode_close")],
    ])


@dp.message(Command("mode"))
async def cmd_mode(message: types.Message):
    current = get_mode(message.chat.id)
    pretty = "📄 текст" if current == MODE_TEXT else "📊 таблица"
    await message.answer(
        f"⚙️ <b>Режим отображения расписания</b>\n"
        f"Текущий: <b>{pretty}</b>\n\n"
        f"Выберите режим:",
        reply_markup=_mode_kb(current),
    )


@dp.callback_query(F.data == "mode_set_text")
async def mode_set_text_cb(callback: CallbackQuery):
    set_mode(callback.message.chat.id, MODE_TEXT)
    await callback.answer("✅ Режим: текст")
    try:
        await callback.message.edit_text(
            "✅ Режим отображения: <b>📄 текст</b>\n"
            "Все расписания теперь приходят текстом.\n"
            "Поменять можно командой /mode.",
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"mode_set_text edit: {e}")


@dp.callback_query(F.data == "mode_set_table")
async def mode_set_table_cb(callback: CallbackQuery):
    set_mode(callback.message.chat.id, MODE_TABLE)
    await callback.answer("✅ Режим: таблица")
    try:
        await callback.message.edit_text(
            "✅ Режим отображения: <b>📊 таблица</b>\n"
            "Все расписания теперь приходят таблицей.\n"
            "Поменять можно командой /mode.",
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"mode_set_table edit: {e}")


@dp.callback_query(F.data == "mode_close")
async def mode_close_cb(callback: CallbackQuery):
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()


async def _get_profile_or_warn(message: types.Message):
    chat_id = str(message.chat.id)
    if chat_id not in users_data:
        await message.answer("❌ Сначала пришли ссылку на профиль или используйте /groups.")
        return None
    return users_data[chat_id]


@dp.message(Command("schedule"))
async def cmd_schedule(message: types.Message):
    profile = await _get_profile_or_warn(message)
    if not profile:
        return
    schedule = await fetch_schedule(profile["type"], profile["id"])
    if not schedule:
        await message.answer("❌ Не удалось получить расписание.")
        return
    await send_schedule(message.chat.id, schedule, only_today=True)


@dp.message(Command("week"))
async def cmd_week(message: types.Message):
    profile = await _get_profile_or_warn(message)
    if not profile:
        return
    schedule = await fetch_schedule(profile["type"], profile["id"])
    if not schedule:
        await message.answer("❌ Не удалось получить расписание.")
        return
    await send_schedule(message.chat.id, schedule, show_future_week=True)


@dp.message(Command("nextmonday"))
async def cmd_next_monday(message: types.Message):
    profile = await _get_profile_or_warn(message)
    if not profile:
        return
    schedule = await fetch_schedule(profile["type"], profile["id"])
    if not schedule:
        await message.answer("❌ Не удалось получить расписание.")
        return
    await send_schedule(message.chat.id, schedule, specific_day=get_next_monday_date())


@dp.message(Command("nextweek"))
async def next_week_handler(message: types.Message):
    profile = await _get_profile_or_warn(message)
    if not profile:
        return
    schedule = await fetch_schedule(profile["type"], profile["id"])
    if not schedule:
        await message.answer("❌ Не удалось получить расписание.")
        return
    await send_schedule(message.chat.id, schedule, next_week=True)


@dp.message(Command("tomorrow"))
async def cmd_tomorrow(message: types.Message):
    profile = await _get_profile_or_warn(message)
    if not profile:
        return
    schedule = await fetch_schedule(profile["type"], profile["id"])
    if not schedule:
        await message.answer("❌ Не удалось получить расписание.")
        return
    await send_schedule(message.chat.id, schedule, specific_day=get_next_day_date())


@dp.message(Command("setprofile"))
async def setprofile_command(message: types.Message):
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Только администраторы могут менять профиль группы.")
        return
    parts = (message.text or "").split(maxsplit=1)
    args = parts[1].strip() if len(parts) > 1 else ""
    if not args:
        from handlers.groups import cmd_groups
        await cmd_groups(message)
        return
    await _store_profile(message, args)


async def _store_profile(message: types.Message, url: str):
    try:
        match = re.search(r'/(groups|teachers|auditories)/([^/?]+)', url)
        if not match:
            raise ValueError("Ссылка должна содержать /groups/, /teachers/ или /auditories/")
        profile_type_raw, profile_id = match.groups()
        profile_type = profile_type_raw[:-1]
        users_data[str(message.chat.id)] = {"type": profile_type, "id": profile_id}
        save_users()
        await message.answer(
            f"✅ Профиль сохранён!\n"
            f"Тип: {profile_type}, ID: {profile_id}\n"
            f"Чат: {message.chat.title or message.chat.first_name}"
        )
    except Exception as e:
        logging.exception("Ошибка при сохранении профиля")
        await message.answer(f"❌ Не удалось сохранить ссылку: {e}")


def _has_pending_search(message: types.Message) -> bool:
    return str(message.chat.id) in pending_search


@dp.message(_has_pending_search, F.text)
async def handle_search_input(message: types.Message):
    from scripts.api import get_groups_cached, get_people_cached
    from scripts.utils import filter_by_campus, filter_by_query
    from handlers.groups import _groups_search_result_kb, _groups_search_header
    from handlers.people import _people_list_kb, _people_header

    chat_id = str(message.chat.id)
    state = pending_search.pop(chat_id, None)
    if not state:
        return
    query = (message.text or "").strip()
    if not query:
        await message.answer("Пустой запрос, отмена.")
        return

    kind = state["kind"]
    campus = state.get("campus") or "ALL"

    if kind == "groups":
        all_items = await get_groups_cached(force=False) or []
    else:
        all_items = await get_people_cached(kind) or []

    if not all_items:
        await message.answer("❌ Список пуст или устарел, откройте команду заново.")
        return

    by_campus = filter_by_campus(all_items, campus) if campus != "ALL" else list(all_items)
    results = filter_by_query(by_campus, query)
    search_results[chat_id] = {
        "kind": kind,
        "campus": campus,
        "query": query,
        "items": results,
    }

    if not results:
        await message.answer(f"🔍 Ничего не найдено по запросу «{query}».")
        return

    if kind == "groups":
        kb = _groups_search_result_kb(results, 0, campus, query)
        header = _groups_search_header(campus, query, results, 0)
    else:
        kb = _people_list_kb(results, 0, kind, campus, search_mode=True)
        header = _people_header(kind, results, 0, campus=campus, query=query)
    await message.answer(header, reply_markup=kb)


def _is_profile_link(message: types.Message) -> bool:
    text = message.text or ""
    if text.startswith("/"):
        return False
    return bool(re.search(r'/(groups|teachers|auditories)/[\w\-]+', text))


@dp.message(_is_profile_link, F.text)
async def auto_save_link(message: types.Message):
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Только администраторы могут менять профиль группы.")
        return
    await _store_profile(message, message.text)


@dp.message(Command("fio"))
async def cmd_fio(message: types.Message):
    """Поиск преподавателя по фамилии."""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: `/fio Кобзева` (поиск по фамилии или части ФИО)")
        return

    query = parts[1].strip().lower()

    teachers = await get_people_cached("teachers")
    if not teachers:
        await message.answer("❌ Не удалось загрузить список преподавателей. API недоступен.")
        return

    matches = []
    for t in teachers:
        t_name = str(t.get("name", "")).lower()
        if query in t_name:
            matches.append(t)

    if not matches:
        await message.answer(f"🔍 Преподаватель по запросу «{parts[1]}» не найден.")
        return

    if len(matches) == 1:
        t = matches[0]
        tid = str(t['id'])
        # Если полное ФИО есть в базе — показываем его, иначе то, что дал API
        display_name = full_names_data.get(tid, t['name'])

        text = f"👨‍🏫 <b>{display_name}</b>"
        if tid not in full_names_data:
            text += f"\n\n⚠️ <i>В API только инициалы. Чтобы добавить полное ФИО, напишите:</i>\n<code>/setfio {tid} Иванов Иван Иванович</code>"

        await message.answer(text)
    else:
        # Если нашли несколько человек (например, однофамильцы)
        lines = [f"🔍 Найдено несколько преподавателей ({len(matches)}):\n"]
        for t in matches[:15]:
            tid = str(t['id'])
            display_name = full_names_data.get(tid, t['name'])
            lines.append(f"• <b>{display_name}</b> (ID: <code>{tid}</code>)")

        if len(matches) > 15:
            lines.append("\n<i>...и другие. Уточните запрос.</i>")
        await message.answer("\n".join(lines))


@dp.message(Command("setfio"))
async def cmd_setfio(message: types.Message):
    """Команда для админов, чтобы заполнять базу полных ФИО."""
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Только администраторы могут менять ФИО.")
        return

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Использование: `/setfio <ID> <Полное ФИО>`\nПример: `/setfio 12 Кобзева Елена Николаевна`")
        return

    tid = parts[1].strip()
    full_name = parts[2].strip()

    if not tid.isdigit():
        await message.answer("❌ ID должен быть числом (например, 12).")
        return

    full_names_data[tid] = full_name
    save_full_names()

    await message.answer(f"✅ Сохранено: <b>{full_name}</b>\nID: <code>{tid}</code>")