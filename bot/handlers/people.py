"""Команды /teachers, /auditories + меню выбора."""
import logging
from datetime import datetime, timedelta
from typing import List

import pytz
from aiogram import F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from scripts.api import (
    KIND_TITLES, KIND_TO_PROFILE_TYPE, PEOPLE_PAGE_SIZE,
    fetch_schedule, get_people_cached,
)
from scripts.bells import apply_bells_for_profile
from scripts.bot_instance import dp
from scripts.config import TIMEZONE
from scripts.formatting import (
    format_day_rich, format_week_rich,
    format_day_text, format_week_text,
)
from scripts.modes import MODE_TEXT, get_mode
from scripts.search_state import pending_search, search_results
from scripts.sender import safe_send_plain, safe_send_rich
from scripts.utils import CAMPUS_TITLES, _date_for_weekday, filter_by_campus


def _people_campus_kb(kind: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="В · Войновка", callback_data=f"{kind}_c_В"),
            InlineKeyboardButton(text="Р · Респа", callback_data=f"{kind}_c_Р"),
            InlineKeyboardButton(text="М · Малиновского", callback_data=f"{kind}_c_М"),
        ],
        [InlineKeyboardButton(text="📋 Все", callback_data=f"{kind}_c_ALL")],
        [InlineKeyboardButton(text="🔍 Поиск", callback_data=f"{kind}_search_ALL")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="pk_close")],
    ])


def _people_list_kb(items, page, kind, campus, search_mode=False) -> InlineKeyboardMarkup:
    total = len(items)
    total_pages = max(1, (total + PEOPLE_PAGE_SIZE - 1) // PEOPLE_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start = page * PEOPLE_PAGE_SIZE
    chunk = items[start:start + PEOPLE_PAGE_SIZE]

    rows: List[List[InlineKeyboardButton]] = []
    for item in chunk:
        item_id = item.get("id")
        if item_id is None:
            continue
        name = str(item.get("name") or item_id)
        if len(name) > 55:
            name = name[:54] + "…"
        rows.append([InlineKeyboardButton(text=name, callback_data=f"pk_sel_{kind}_{item_id}")])

    tag = "sp" if search_mode else "l"
    nav: List[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"{kind}_{tag}_{campus}_{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"стр. {page + 1} / {total_pages}", callback_data="pk_noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"{kind}_{tag}_{campus}_{page + 1}"))
    rows.append(nav)

    if search_mode:
        rows.append([
            InlineKeyboardButton(text="🔍 Новый поиск", callback_data=f"{kind}_search_{campus}"),
            InlineKeyboardButton(text="⬅️ К списку", callback_data=f"{kind}_l_{campus}_0"),
        ])
    else:
        rows.append([
            InlineKeyboardButton(text="🔍 Поиск", callback_data=f"{kind}_search_{campus}"),
            InlineKeyboardButton(text="⬅️ Корпус", callback_data=f"{kind}_campus"),
        ])
    rows.append([InlineKeyboardButton(text="❌ Закрыть", callback_data="pk_close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _people_header(kind, items, page, campus=None, query=None) -> str:
    total = len(items)
    total_pages = max(1, (total + PEOPLE_PAGE_SIZE - 1) // PEOPLE_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    if query:
        return (
            f"🔍 <b>Результаты поиска · {KIND_TITLES[kind]}</b>\n"
            f"Запрос: «{query}»\n"
            f"Найдено: {total} · страница {page + 1} из {total_pages}"
        )
    title = KIND_TITLES[kind]
    if campus and campus != "ALL":
        title += f" · {CAMPUS_TITLES.get(campus, campus)}"
    return f"{title}\nВсего: {total} · страница {page + 1} из {total_pages}"


async def _open_people_list(message: types.Message, kind: str):
    items = await get_people_cached(kind, force=True)
    if not items:
        await message.answer(f"❌ Не удалось получить список ({kind}).")
        return
    await message.answer("🏫 <b>Выберите корпус</b>", reply_markup=_people_campus_kb(kind))


@dp.message(Command("teachers"))
async def cmd_teachers(message: types.Message):
    await _open_people_list(message, "teachers")


@dp.message(Command("auditories"))
async def cmd_auditories(message: types.Message):
    await _open_people_list(message, "auditories")


@dp.callback_query(F.data == "teachers_campus")
async def teachers_campus(callback: CallbackQuery):
    try:
        await callback.message.edit_text("🏫 <b>Выберите корпус</b>", reply_markup=_people_campus_kb("teachers"))
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"teachers_campus edit: {e}")
    await callback.answer()


@dp.callback_query(F.data == "auditories_campus")
async def auditories_campus(callback: CallbackQuery):
    try:
        await callback.message.edit_text("🏫 <b>Выберите корпус</b>", reply_markup=_people_campus_kb("auditories"))
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"auditories_campus edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("teachers_c_"))
async def teachers_choose_campus(callback: CallbackQuery):
    campus = callback.data[len("teachers_c_"):]
    items_all = await get_people_cached("teachers")
    if not items_all:
        await callback.answer("Список устарел, откройте /teachers заново", show_alert=True)
        return
    items = filter_by_campus(items_all, campus)
    kb = _people_list_kb(items, 0, "teachers", campus)
    try:
        await callback.message.edit_text(_people_header("teachers", items, 0, campus=campus), reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"teachers_choose_campus edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("auditories_c_"))
async def auditories_choose_campus(callback: CallbackQuery):
    campus = callback.data[len("auditories_c_"):]
    items_all = await get_people_cached("auditories")
    if not items_all:
        await callback.answer("Список устарел, откройте /auditories заново", show_alert=True)
        return
    items = filter_by_campus(items_all, campus)
    kb = _people_list_kb(items, 0, "auditories", campus)
    try:
        await callback.message.edit_text(_people_header("auditories", items, 0, campus=campus), reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"auditories_choose_campus edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("teachers_l_"))
async def teachers_list(callback: CallbackQuery):
    rest = callback.data[len("teachers_l_"):]
    campus, _, page_s = rest.rpartition("_")
    try:
        page = int(page_s)
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return
    items_all = await get_people_cached("teachers")
    if not items_all:
        await callback.answer("Список устарел", show_alert=True)
        return
    items = filter_by_campus(items_all, campus)
    kb = _people_list_kb(items, page, "teachers", campus)
    try:
        await callback.message.edit_text(_people_header("teachers", items, page, campus=campus), reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"teachers_list edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("auditories_l_"))
async def auditories_list(callback: CallbackQuery):
    rest = callback.data[len("auditories_l_"):]
    campus, _, page_s = rest.rpartition("_")
    try:
        page = int(page_s)
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return
    items_all = await get_people_cached("auditories")
    if not items_all:
        await callback.answer("Список устарел", show_alert=True)
        return
    items = filter_by_campus(items_all, campus)
    kb = _people_list_kb(items, page, "auditories", campus)
    try:
        await callback.message.edit_text(_people_header("auditories", items, page, campus=campus), reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"auditories_list edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("teachers_search_"))
async def teachers_search_start(callback: CallbackQuery):
    campus = callback.data[len("teachers_search_"):]
    chat_id = str(callback.message.chat.id)
    pending_search[chat_id] = {"kind": "teachers", "campus": campus}
    try:
        await callback.message.edit_text(
            "🔍 <b>Введите текст для поиска</b>\n\n"
            "Отправьте следующим сообщением часть ФИО преподавателя.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="⬅️ Отмена", callback_data=f"teachers_l_{campus}_0"),
            ]]),
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"teachers_search edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("auditories_search_"))
async def auditories_search_start(callback: CallbackQuery):
    campus = callback.data[len("auditories_search_"):]
    chat_id = str(callback.message.chat.id)
    pending_search[chat_id] = {"kind": "auditories", "campus": campus}
    try:
        await callback.message.edit_text(
            "🔍 <b>Введите текст для поиска</b>\n\n"
            "Отправьте следующим сообщением часть номера/названия аудитории.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="⬅️ Отмена", callback_data=f"auditories_l_{campus}_0"),
            ]]),
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"auditories_search edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("teachers_sp_"))
async def teachers_search_page(callback: CallbackQuery):
    rest = callback.data[len("teachers_sp_"):]
    campus, _, page_s = rest.rpartition("_")
    try:
        page = int(page_s)
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return
    chat_id = str(callback.message.chat.id)
    session = search_results.get(chat_id)
    if not session or session.get("kind") != "teachers":
        await callback.answer("Сессия поиска устарела", show_alert=True)
        return
    items = session["items"]
    query = session["query"]
    kb = _people_list_kb(items, page, "teachers", campus, search_mode=True)
    try:
        await callback.message.edit_text(
            _people_header("teachers", items, page, campus=campus, query=query), reply_markup=kb,
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"teachers_sp edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("auditories_sp_"))
async def auditories_search_page(callback: CallbackQuery):
    rest = callback.data[len("auditories_sp_"):]
    campus, _, page_s = rest.rpartition("_")
    try:
        page = int(page_s)
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return
    chat_id = str(callback.message.chat.id)
    session = search_results.get(chat_id)
    if not session or session.get("kind") != "auditories":
        await callback.answer("Сессия поиска устарела", show_alert=True)
        return
    items = session["items"]
    query = session["query"]
    kb = _people_list_kb(items, page, "auditories", campus, search_mode=True)
    try:
        await callback.message.edit_text(
            _people_header("auditories", items, page, campus=campus, query=query), reply_markup=kb,
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"auditories_sp edit: {e}")
    await callback.answer()


@dp.callback_query(F.data == "pk_noop")
async def pk_noop(callback: CallbackQuery):
    await callback.answer()


@dp.callback_query(F.data == "pk_close")
async def pk_close(callback: CallbackQuery):
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()


def _day_menu_kb(kind: str, item_id: str) -> InlineKeyboardMarkup:
    def cb(day: str) -> str:
        return f"pk_day_{kind}_{day}_{item_id}"
    back_cb = f"{kind}_campus"
    rows = [
        [
            InlineKeyboardButton(text="Пн", callback_data=cb("d0")),
            InlineKeyboardButton(text="Вт", callback_data=cb("d1")),
            InlineKeyboardButton(text="Ср", callback_data=cb("d2")),
            InlineKeyboardButton(text="Чт", callback_data=cb("d3")),
        ],
        [
            InlineKeyboardButton(text="Пт", callback_data=cb("d4")),
            InlineKeyboardButton(text="Сб", callback_data=cb("d5")),
            InlineKeyboardButton(text="Вс", callback_data=cb("d6")),
        ],
        [InlineKeyboardButton(text="📅 Вся неделя", callback_data=cb("week"))],
        [
            InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb),
            InlineKeyboardButton(text="❌ Закрыть", callback_data="pk_close"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data.startswith("pk_sel_"))
async def pk_select(callback: CallbackQuery):
    parts = callback.data.split("_", 3)
    if len(parts) < 4 or parts[2] not in KIND_TITLES:
        await callback.answer("Ошибка", show_alert=True)
        return
    kind = parts[2]
    item_id = parts[3]

    name = item_id
    items = await get_people_cached(kind)
    if items:
        for it in items:
            if str(it.get("id")) == str(item_id):
                name = it.get("name") or item_id
                break

    text = f"{KIND_TITLES[kind]}\n\n<b>{name}</b>\n\nВыберите день недели:"
    try:
        await callback.message.edit_text(text, reply_markup=_day_menu_kb(kind, item_id))
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"pk_select edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("pk_day_"))
async def pk_day(callback: CallbackQuery):
    parts = callback.data.split("_", 4)
    if len(parts) < 5 or parts[2] not in KIND_TITLES:
        await callback.answer("Ошибка", show_alert=True)
        return
    kind = parts[2]
    day_key = parts[3]
    item_id = parts[4]
    profile_type = KIND_TO_PROFILE_TYPE[kind]

    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)

    specific_date = None
    is_week = False
    if day_key == "week":
        is_week = True
    elif len(day_key) == 2 and day_key[0] == "d" and day_key[1].isdigit():
        wd = int(day_key[1])
        if 0 <= wd <= 6:
            specific_date = _date_for_weekday(wd, tz)
    if specific_date is None and not is_week:
        await callback.answer("Ошибка", show_alert=True)
        return

    await callback.answer("Загружаю…")

    schedule = await fetch_schedule(profile_type, item_id)
    if not schedule:
        await callback.message.answer("❌ Не удалось получить расписание.")
        return

    try:
        schedule = await apply_bells_for_profile(schedule, profile_type, item_id)
    except Exception:
        logging.exception("[people] apply_bells_for_profile упал в pk_day")

    chat_id = callback.message.chat.id
    mode = get_mode(chat_id)
    use_text = (mode == MODE_TEXT)

    if is_week:
        monday = now.date() - timedelta(days=now.weekday())
        sunday = monday + timedelta(days=6)
        m_str, s_str = monday.strftime("%Y-%m-%d"), sunday.strftime("%Y-%m-%d")
        days = [d for d in schedule if m_str <= d.get("date", "") <= s_str]

        if use_text:
            text = format_week_text(days, title="📅 Расписание на неделю")
            if not text:
                await callback.message.answer("✅ На этой неделе пар нет.")
                return
            await safe_send_plain(chat_id, text)
        else:
            rich = format_week_rich(days, title="📅 Расписание на неделю")
            if not rich:
                await callback.message.answer("✅ На этой неделе пар нет.")
                return
            await safe_send_rich(chat_id, rich)
    else:
        day = next((d for d in schedule if d.get("date") == specific_date), None)
        if not day or not day.get("lessons"):
            try:
                ds = datetime.strptime(specific_date, "%Y-%m-%d").strftime("%d.%m.%Y")
            except Exception:
                ds = specific_date
            await callback.message.answer(f"❌ На {ds} пар нет.")
            return

        if use_text:
            await safe_send_plain(chat_id, format_day_text(day))
        else:
            await safe_send_rich(chat_id, format_day_rich(day))