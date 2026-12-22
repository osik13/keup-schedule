"""Команда /groups и все callback-и выбора группы."""
import logging
from typing import Dict, List

from aiogram import F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from scripts.api import GROUPS_PER_PAGE, get_groups_cached
from scripts.bot_instance import dp
from scripts.permissions import is_user_admin
from scripts.search_state import pending_search, search_results
from scripts.storage import save_users, users_data
from scripts.utils import CAMPUS_TITLES, filter_by_campus, filter_by_query


def _groups_campus_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="В · Войновка", callback_data="gsel_c_В"),
            InlineKeyboardButton(text="Р · Респа", callback_data="gsel_c_Р"),
            InlineKeyboardButton(text="М · Малиновского", callback_data="gsel_c_М"),
        ],
        [InlineKeyboardButton(text="📋 Все группы", callback_data="gsel_c_ALL")],
        [InlineKeyboardButton(text="🔍 Поиск", callback_data="gsel_search_ALL")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="gsel_close")],
    ])


def _groups_list_kb(items: List[Dict[str, str]], page: int, campus: str) -> InlineKeyboardMarkup:
    total = len(items)
    total_pages = max(1, (total + GROUPS_PER_PAGE - 1) // GROUPS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    start = page * GROUPS_PER_PAGE
    chunk = items[start:start + GROUPS_PER_PAGE]

    rows: List[List[InlineKeyboardButton]] = []
    for item in chunk:
        profile_type = item.get("type") or "group"
        profile_id = item.get("id")
        if profile_id is None:
            continue
        name = str(item.get("name") or profile_id)
        if len(name) > 55:
            name = name[:54] + "…"
        cb = f"select_{profile_type}_{profile_id}"
        if len(cb.encode("utf-8")) > 64:
            cb = cb[:64]
        rows.append([InlineKeyboardButton(text=name, callback_data=cb)])

    nav: List[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"gsel_l_{campus}_{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"стр. {page + 1} / {total_pages}", callback_data="gsel_noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"gsel_l_{campus}_{page + 1}"))
    rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="🔍 Поиск", callback_data=f"gsel_search_{campus}"),
        InlineKeyboardButton(text="⬅️ Корпус", callback_data="gsel_back_campus"),
    ])
    rows.append([InlineKeyboardButton(text="❌ Закрыть", callback_data="gsel_close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _groups_header(campus: str, items, page: int, query: str = "") -> str:
    total = len(items)
    total_pages = max(1, (total + GROUPS_PER_PAGE - 1) // GROUPS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    campus_title = CAMPUS_TITLES.get(campus, "Все корпуса") if campus != "ALL" else "Все корпуса"
    q = f" · поиск: «{query}»" if query else ""
    return f"📚 <b>Группы · {campus_title}</b>{q}\nВсего: {total} · страница {page + 1} из {total_pages}"


@dp.message(Command("groups"))
async def cmd_groups(message: types.Message):
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Только администраторы могут выбирать группу.")
        return
    groups = await get_groups_cached(force=True)
    if not groups:
        await message.answer(
            "❌ Не удалось получить список групп. Проверьте, что API (OWN_API_BASE) "
            "работает и отдаёт /api/group."
        )
        return
    await message.answer("🏫 <b>Выберите корпус</b>", reply_markup=_groups_campus_kb())


@dp.callback_query(F.data == "gsel_close")
async def gsel_close(callback: CallbackQuery):
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()


@dp.callback_query(F.data == "gsel_noop")
async def gsel_noop(callback: CallbackQuery):
    await callback.answer()


@dp.callback_query(F.data == "gsel_back_campus")
async def gsel_back_campus(callback: CallbackQuery):
    try:
        await callback.message.edit_text("🏫 <b>Выберите корпус</b>", reply_markup=_groups_campus_kb())
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"gsel_back_campus edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("gsel_c_"))
async def gsel_choose_campus(callback: CallbackQuery):
    campus = callback.data[len("gsel_c_"):]
    groups = await get_groups_cached(force=False)
    if not groups:
        await callback.answer("Список устарел, откройте /groups заново", show_alert=True)
        return
    items = filter_by_campus(groups, campus)
    kb = _groups_list_kb(items, 0, campus)
    try:
        await callback.message.edit_text(_groups_header(campus, items, 0), reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"gsel_choose_campus edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("gsel_l_"))
async def gsel_list_page(callback: CallbackQuery):
    parts = callback.data.split("_", 3)
    if len(parts) < 4:
        await callback.answer("Ошибка", show_alert=True)
        return
    campus = parts[2]
    try:
        page = int(parts[3])
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return
    groups = await get_groups_cached(force=False)
    if not groups:
        await callback.answer("Список устарел", show_alert=True)
        return
    items = filter_by_campus(groups, campus)
    kb = _groups_list_kb(items, page, campus)
    try:
        await callback.message.edit_text(_groups_header(campus, items, page), reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"gsel_list_page edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("gsel_search_"))
async def gsel_search_start(callback: CallbackQuery):
    campus = callback.data[len("gsel_search_"):]
    chat_id = str(callback.message.chat.id)
    pending_search[chat_id] = {"kind": "groups", "campus": campus}
    try:
        await callback.message.edit_text(
            "🔍 <b>Введите текст для поиска</b>\n\n"
            "Отправьте следующим сообщением часть названия группы.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="⬅️ Отмена", callback_data=f"gsel_l_{campus}_0"),
            ]]),
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"gsel_search_start edit: {e}")
    await callback.answer()


def _groups_search_result_kb(items, page, campus, query) -> InlineKeyboardMarkup:
    total = len(items)
    total_pages = max(1, (total + GROUPS_PER_PAGE - 1) // GROUPS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    start = page * GROUPS_PER_PAGE
    chunk = items[start:start + GROUPS_PER_PAGE]

    rows: List[List[InlineKeyboardButton]] = []
    for item in chunk:
        profile_type = item.get("type") or "group"
        profile_id = item.get("id")
        if profile_id is None:
            continue
        name = str(item.get("name") or profile_id)
        if len(name) > 55:
            name = name[:54] + "…"
        cb = f"select_{profile_type}_{profile_id}"
        if len(cb.encode("utf-8")) > 64:
            cb = cb[:64]
        rows.append([InlineKeyboardButton(text=name, callback_data=cb)])

    nav: List[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"gsel_sres_{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"стр. {page + 1} / {total_pages}", callback_data="gsel_noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"gsel_sres_{page + 1}"))
    rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="🔍 Новый поиск", callback_data=f"gsel_search_{campus}"),
        InlineKeyboardButton(text="⬅️ К списку", callback_data=f"gsel_l_{campus}_0"),
    ])
    rows.append([InlineKeyboardButton(text="❌ Закрыть", callback_data="gsel_close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _groups_search_header(campus, query, items, page) -> str:
    total = len(items)
    total_pages = max(1, (total + GROUPS_PER_PAGE - 1) // GROUPS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    return (
        f"🔍 <b>Результаты поиска</b>\n"
        f"Запрос: «{query}» · корпус: {CAMPUS_TITLES.get(campus, 'Все')}\n"
        f"Найдено: {total} · страница {page + 1} из {total_pages}"
    )


@dp.callback_query(F.data.startswith("gsel_sres_"))
async def gsel_search_page(callback: CallbackQuery):
    try:
        page = int(callback.data[len("gsel_sres_"):])
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return
    chat_id = str(callback.message.chat.id)
    session = search_results.get(chat_id)
    if not session or session.get("kind") != "groups":
        await callback.answer("Сессия поиска устарела, повторите", show_alert=True)
        return
    items = session["items"]
    query = session["query"]
    campus = session["campus"]
    kb = _groups_search_result_kb(items, page, campus, query)
    try:
        await callback.message.edit_text(_groups_search_header(campus, query, items, page), reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"gsel_search_page edit: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("select_"))
async def select_profile_callback(callback: CallbackQuery):
    parts = callback.data.split("_", 2)
    if len(parts) < 3:
        await callback.answer("Некорректные данные", show_alert=True)
        return
    _, profile_type, profile_id = parts
    if not await is_user_admin(callback.message.chat.id, callback.from_user.id):
        await callback.answer("⛔ Только администраторы могут менять профиль.", show_alert=True)
        return
    users_data[str(callback.message.chat.id)] = {"type": profile_type, "id": profile_id}
    save_users()
    await callback.answer(f"✅ Профиль {profile_type}/{profile_id} сохранён!")
    try:
        await callback.message.edit_text(
            f"✅ Профиль сохранён!\nТип: {profile_type}, ID: {profile_id}",
            reply_markup=None,
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            logging.warning(f"select_profile edit: {e}")