"""Telegram interface for the ТюмКЭУП website schedule."""
import asyncio
from contextlib import closing, suppress
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache
from html import escape
import json
import logging
from pathlib import Path
import re
import sqlite3

from aiohttp import ClientError, ClientSession, ClientTimeout
from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import ClientDecodeError, TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart, ExceptionTypeFilter
from aiogram.methods import AnswerCallbackQuery, AnswerInlineQuery
from aiogram.types import (BotCommand, BotCommandScopeChat, CallbackQuery, ErrorEvent,
                           InlineKeyboardButton, InlineKeyboardMarkup, InlineQuery, InlineQueryResultArticle,
                           InlineQueryResultsButton,
                           InputRichBlockParagraph, InputRichMessageContent, InputTextMessageContent,
                           LinkPreviewOptions, Message)

from scripts.chat_delivery import blocked_chat_id
from scripts.formatting import format_day_rich, format_day_text
from scripts.schedule_admin import ADMIN_COMMANDS, Referrals, admin_router
from scripts.lesson_timer import ActiveTimer, LessonTimers, next_countdown
from scripts.schedule_automation import Automation, TYUMEN
from scripts.config import ADMIN_IDS, BOT_TOKEN, config
from scripts.schedule_preferences import MODE_TEXT, Preferences, preferences_router

ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "database/tyumkeup.sqlite3"
TEACHERS = ROOT / "settings/tyumkeup_teachers.json"
API = config.get("KEUP_API_BASE", "http://127.0.0.1:8765").rstrip("/") + "/api/schedule"
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
LOOKALIKE_LETTERS = str.maketrans("acehkmoptxy", "асенкмортху")
GROUP_SEARCH = re.compile(r"[а-яёa-z]*\d{3,5}[а-яёa-z]*")
EXAMPLE_GROUP = "ИВМ-23-12"
BOT_USERNAME = "raspisanie_TymKEUP_bot"
FEEDBACK_CHANNEL = "https://t.me/raspisanie_keup"
MAIN_COMMANDS = (
    ("schedule", "сегодня"),
    ("tomorrow", "завтра"),
    ("groups", "расписание групп"),
    ("auditories", "расписание кабинета"),
)
EXTRA_COMMANDS = (
    ("fio", "узнать полное ФИО преподавателя"),
    ("mode", "режим отображения (текст / таблица)"),
    ("notes", "добавить заметку к паре"),
    ("timer", "включить или выключить таймер пары"),
)
COMMANDS = (("start", "помощь"), ("addgroups", "выбрать группу"), *MAIN_COMMANDS, *EXTRA_COMMANDS)
GROUPS_PAGE_SIZE = 12
router = Router()
preferences = Preferences(DATABASE)


def saved_group(user_id, group=None):
    if user_id is None:
        return None
    with closing(sqlite3.connect(DATABASE, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS selection (user INTEGER PRIMARY KEY, group_name TEXT NOT NULL)")
        if group:
            db.execute("INSERT OR REPLACE INTO selection VALUES (?, ?)", (user_id, group))
        return (db.execute("SELECT group_name FROM selection WHERE user = ?", (user_id,)).fetchone() or (None,))[0]


def saved_selections():
    with closing(sqlite3.connect(DATABASE, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS selection (user INTEGER PRIMARY KEY, group_name TEXT NOT NULL)")
        return db.execute("SELECT user, group_name FROM selection").fetchall()


async def get_schedule():
    try:
        async with ClientSession(timeout=ClientTimeout(total=5)) as session:
            async with session.get(API) as response:
                response.raise_for_status()
                return await response.json()
    except (ClientError, TimeoutError, ValueError):
        logging.warning("Не удалось получить расписание с сайта")
        return None


def normalize(value):
    return re.sub(r"[^a-zа-яё\d]", "", value.lower().translate(LOOKALIKE_LETTERS))


def match_groups(value, known_groups):
    search = normalize(value)
    if not search:
        return [], False
    names = [(name, normalize(name)) for name in known_groups]
    exact = [name for name, key in names if key == search]
    if exact:
        return exact, False
    partial = [name for name, key in names if search in key]
    if partial:
        return partial, False
    if not GROUP_SEARCH.fullmatch(search) or len(search) > 16:
        return [], False
    scored = [(SequenceMatcher(None, search, key, autojunk=False).ratio(), name) for name, key in names]
    suggestions = [name for score, name in sorted(scored, key=lambda item: (-item[0], item[1])) if score >= 0.8]
    return suggestions[:5], bool(suggestions)


@lru_cache(maxsize=1)
def teacher_names():
    return json.loads(TEACHERS.read_text(encoding="utf-8"))


def match_teachers(value):
    search = normalize(value).replace("ё", "е")
    if len(search) < 2 or not search.isalpha():
        return []
    rank = []
    for name in teacher_names():
        surname = normalize(name.split()[0]).replace("ё", "е")
        key = normalize(name).replace("ё", "е")
        if search == surname or search == key:
            similarity = 3
        elif key.startswith(search):
            similarity = 2
        elif len(search) >= 3 and search in key:
            similarity = 1
        elif len(search) >= 4:
            similarity = SequenceMatcher(None, search, surname, autojunk=False).ratio()
            if similarity < 0.74:
                continue
        else:
            continue
        rank.append((similarity, name))
    return [name for _, name in sorted(rank, key=lambda match: (-match[0], match[1]))]


def date_label(value):
    current = date.fromisoformat(value)
    return f"{current.day} {MONTHS[current.month - 1]}"


def day_index(data, key):
    if key not in {"today", "tomorrow", "upcoming"}:
        return 0 if data["days"] else None
    target = data["today"]
    if key in {"tomorrow", "upcoming"}:
        target = (date.fromisoformat(target) + timedelta(days=1)).isoformat()
    return next((i for i, day in enumerate(data["days"]) if day["date"] == target), None)


def auditories_for(day):
    rooms = {}
    for group, lessons in day["groups"].items():
        for item in lessons:
            if item["cancelled"]:
                continue
            seen = set()
            for room in item["room"].split(" / "):
                number = re.search(r"\d+[а-яa-z]?", room, re.I)
                key = normalize(number[0] if number else room)
                if key and key not in seen:
                    name = number[0] if number else room
                    info = rooms.setdefault(key, {"name": name, "lessons": []})
                    info["lessons"].append({**item, "room": group})
                    seen.add(key)
    return rooms


def render_schedule(data, selection, index, *, by_room=False, chat_id=None, mode=None, timer_now=None):
    if index is None:
        return "На эту дату расписание ещё не опубликовано.", None, False
    if index >= len(data["days"]):
        return "Публикации на эту дату больше нет. Откройте /groups.", None, False
    day = data["days"][index]
    upcoming = day["date"] > data["today"]
    if by_room:
        room = auditories_for(day).get(selection)
        name = f"Аудитория {room['name'] if room else selection}"
        lessons = room["lessons"] if room else []
    else:
        name = selection
        lessons = day["groups"].get(selection, [])
    lines = [f"{name} · {date_label(day['date'])}" + (" · ближайший день" if upcoming else " · сегодня"), ""]
    lessons = sorted(lessons, key=lambda item: (item["number"], (item.get("times") or [""])[0]))
    notes = preferences.notes_for_date(chat_id, data, selection, day["date"]) if chat_id and not by_room else {}
    notes_by_title = {}
    table_lessons = []
    for item in lessons:
        subject = "Пара отменена" if item["cancelled"] else item["subject"]
        if item["changed"] and not item["cancelled"]:
            subject += " (изменение)"
        room = "" if item["cancelled"] else item["room"]
        intervals = item.get("times") or []
        if len(intervals) == 1 and "–" in intervals[0]:
            time_start, time_end = intervals[0].split("–", 1)
        else:
            time_start, time_end = "\n".join(intervals), ""
        table_lessons.append({"number": item["number"], "name": subject,
                              "time_start": time_start, "time_end": time_end, "auditory": {"name": room}})
        if not item["cancelled"] and item["subject"] in notes:
            notes_by_title[subject] = notes[item["subject"]]
    countdown = next_countdown(lessons, day["date"], timer_now) if timer_now else None
    if countdown:
        row, label = countdown
        table_lessons[row]["countdown"] = label
    if not table_lessons:
        return "\n".join([*lines, "На эту дату нет данных о занятиях."]), None, False
    formatted = {"date": day["date"], "lessons": table_lessons}
    annotations = {day["date"]: notes_by_title}
    text = [name]
    if not day["has_document"]:
        text.append("На эту дату опубликованы только изменения.")
    text.append(format_day_text(formatted, resolved_notes=annotations, auditory_prefix="👥" if by_room else "🏫"))
    if mode is None and chat_id is not None:
        mode = preferences.mode(chat_id)
    if mode == MODE_TEXT:
        return "\n".join(text), None, bool(countdown)
    rich = format_day_rich(formatted, resolved_notes=annotations, last_column="Группа" if by_room else "Каб.")
    if not day["has_document"]:
        rich.blocks.insert(1, InputRichBlockParagraph(text="На эту дату опубликованы только изменения."))
    rich.blocks.insert(0, InputRichBlockParagraph(text=name))
    return "\n".join(text), rich, bool(countdown)


automation = Automation(DATABASE, get_schedule, render_schedule, preferences=preferences)
referrals = Referrals(automation)


timers = LessonTimers(get_schedule, render_schedule)


@router.message(Command("timer"))
async def toggle_timer(message: Message):
    chat = message.chat.id
    if preferences.toggle_timer(chat):
        await message.answer("⏳ Таймер включён. Откройте /schedule, чтобы увидеть обратный отсчёт.")
    else:
        await timers.forget(message.bot, chat)
        await message.answer("Таймер выключен.")


async def send_rendered_schedule(message, data, selection, index, *, by_room=False):
    chat = message.chat.id
    now = datetime.now(TYUMEN) if preferences.timer_enabled(chat) else None
    text, rich, countdown = render_schedule(
        data, selection, index, by_room=by_room, chat_id=chat, timer_now=now,
    )
    message_id = None
    used_rich = False
    if rich:
        try:
            sent = await message.bot.send_rich_message(
                chat_id=chat,
                message_thread_id=message.message_thread_id if message.is_topic_message else None,
                rich_message=rich,
            )
            message_id = sent.message_id
            used_rich = True
        except TelegramBadRequest as error:
            logging.warning("Не удалось отправить таблицу Telegram: %s", error.message)
        except ClientDecodeError as error:
            if not isinstance(error.data, dict) or not error.data.get("ok"):
                raise
            message_id = (error.data.get("result") or {}).get("message_id")
            if message_id is None:
                return
            used_rich = True
    if message_id is None:
        message_id = (await message.answer(text)).message_id
    if countdown:
        day = data["days"][index]["date"]
        await timers.track(
            message.bot, chat, ActiveTimer(message_id, selection, day, by_room, used_rich, data),
            lambda: preferences.timer_enabled(chat),
        )
    else:
        await timers.forget(message.bot, chat)


async def send_schedule(message, group, date_key="", user_id=None, *, allow_unlisted=False):
    if not group:
        await message.answer(f"Выберите группу через /addgroups или напишите её код, например {EXAMPLE_GROUP}.")
        return
    data = await get_schedule()
    if data is None:
        await message.answer("Сайт расписания временно недоступен. Попробуйте чуть позже.")
        return
    groups, suggestions = match_groups(group, data["groups"])
    if allow_unlisted and group not in data["groups"]:
        groups, suggestions = [group], False
    if not groups:
        if not data["groups"]:
            await message.answer("Список групп пока недоступен. Попробуйте чуть позже.")
        else:
            await message.answer(f"Не нашёл похожую группу. Попробуйте полный код, например {EXAMPLE_GROUP}, или его часть.")
        return
    if suggestions or len(groups) > 1:
        if len(groups) > 20:
            await message.answer("Нашлось больше 20 групп. Укажите больше символов или полный код группы.")
            return
        keyboard = [[InlineKeyboardButton(text=name, callback_data=f"group:{date_key}:{name}")] for name in groups]
        prompt = "Возможно, вы имели в виду одну из этих групп:" if suggestions else "Выберите группу:"
        await message.answer(prompt, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard))
        return
    saved_group(user_id, groups[0])
    if user_id is not None and (message.chat.type == "private" or automation.settings(user_id)):
        async with automation.locks[user_id]:
            automation.enable_group(user_id, groups[0], data)
    if date_key == "select":
        await message.answer(f"✅ Выбрана группа <b>{escape(groups[0])}</b>.\n/schedule — расписание на сегодня.",
                             parse_mode="HTML")
        return
    index = day_index(data, date_key)
    await send_rendered_schedule(message, data, groups[0], index)


@router.message(CommandStart())
async def start(message: Message, command: CommandObject | None = None):
    if message.chat.type == "private" and message.from_user:
        user = message.from_user.id
        if command and command.args:
            referrals.record_start(command.args.strip(), user)
        group = saved_group(user)
        if group:
            current = automation.settings(user)
            if not current or not current["notify"] or not current["autopin"]:
                data = await get_schedule()
                async with automation.locks[user]:
                    automation.enable_group(user, group, data)
    main = "\n".join(f"• /{command} — {description}" for command, description in MAIN_COMMANDS)
    extra = "\n".join(
        f"• /{command}{' <i>фамилия</i>' if command == 'fio' else ''} — {description}"
        for command, description in EXTRA_COMMANDS
    )
    text = (
        "👋 <b>Привет!</b>\n"
        "Я бот-помощник для просмотра расписания <b>ТюмКЭУП</b>.\n\n"
        "🚀 <b>Быстрый старт</b>\n"
        "1. Выберите группу — /addgroups\n"
        "2. Запросите расписание — /schedule\n\n"
        f"📚 <b>Основные команды</b>\n{main}\n\n"
        f"⚙️ <b>Дополнительно</b>\n{extra}\n\n"
        "💡 <b>Инлайн-режим</b>\n"
        "Напишите в любом чате:\n"
        f"<code>@{BOT_USERNAME} ГРУППА</code> — вставит расписание группы\n"
        f"<code>@{BOT_USERNAME} ФАМИЛИЯ</code> — найдёт преподавателя"
        f"\n\n💬 <b>Обратная связь</b>\n<a href=\"{FEEDBACK_CHANNEL}\">ТГ канал</a>"
    )
    await message.answer(text, parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True))
    if message.chat.type == "private" and message.from_user and message.from_user.id in ADMIN_IDS:
        await install_admin_menu(message.bot, message.from_user.id)


@router.inline_query()
async def inline_schedule(query: InlineQuery):
    results = []
    search = query.query.strip()
    preferred = saved_group(query.from_user.id) if not search else None
    if not search and not preferred:
        await query.answer([], cache_time=0, is_personal=True,
                           button=InlineQueryResultsButton(text="Выбрать группу", start_parameter="inline"))
        return
    names = match_teachers(search)[:8] if search else []
    if names:
        results = [InlineQueryResultArticle(
            id=f"teacher:{teacher_names().index(name)}",
            title=name,
            input_message_content=InputTextMessageContent(message_text=f"👨‍🏫 <b>{escape(name)}</b>", parse_mode="HTML"),
        ) for name in names]
        await query.answer(results, cache_time=0)
        return
    data = await get_schedule()
    warning = "Расписание временно недоступно"
    if data:
        groups = [preferred] if preferred else match_groups(search, data["groups"])[0]
        today = date.fromisoformat(data["today"])
        dates = [("Сегодня", today.isoformat()), ("Завтра", (today + timedelta(days=1)).isoformat())]
        indices = {day["date"]: index for index, day in enumerate(data["days"])}
        mode = preferences.mode(query.from_user.id)
        shown_dates = set()
        for group in groups[:8]:
            for label, day in dates:
                index = indices.get(day)
                if index is None:
                    continue
                publication = data["days"][index]
                document_groups = publication.get("document_groups", publication["groups"] if publication["has_document"] else ())
                if group not in document_groups or not publication["groups"].get(group):
                    continue
                text, rich, _ = render_schedule(data, group, index, mode=mode)
                content = InputRichMessageContent(rich_message=rich) if rich else InputTextMessageContent(message_text=text)
                results.append(InlineQueryResultArticle(
                    id=f"{day}:{group}", title=f"{label} · {group}", description=f"{date_label(day)} · расписание",
                    input_message_content=content,
                ))
                shown_dates.add(label)
        if not groups:
            warning = "Группа или преподаватель не найдены"
        elif not results:
            warning = "Для группы нет расписания на сегодня и завтра"
        elif "Сегодня" not in shown_dates:
            warning = "Для группы нет расписания на сегодня"
        else:
            warning = ""
    button = InlineQueryResultsButton(text=warning, start_parameter="inline_schedule") if warning else None
    await query.answer(results, cache_time=0, is_personal=True, button=button)


async def send_teacher_names(message: Message, names):
    if len(names) == 1:
        text = f"👨‍🏫 <b>{escape(names[0])}</b>"
    else:
        bullets = "\n".join(f"• <b>{escape(name)}</b>" for name in names[:15])
        text = "🔍 <b>Найдено несколько преподавателей</b>\n\n" + bullets
    await message.answer(text, parse_mode="HTML")


@router.message(Command("fio"))
async def fio(message: Message):
    _, *args = message.text.split(maxsplit=1)
    if not args:
        await message.answer("Укажите фамилию или часть ФИО, например /fio Абускаева.")
        return
    names = match_teachers(args[0])
    if not names:
        await message.answer("Преподаватель с такой фамилией не найден.")
        return
    await send_teacher_names(message, names)


def group_catalogue(data, page=0, *, choose_only=False):
    groups = sorted(data["groups"])
    if not groups:
        return "Список групп пока недоступен. Попробуйте чуть позже.", None
    last_page = (len(groups) - 1) // GROUPS_PAGE_SIZE
    page = max(0, min(page, last_page))
    start = page * GROUPS_PAGE_SIZE
    items = groups[start:start + GROUPS_PAGE_SIZE]
    key = "select" if choose_only else ""
    buttons = [InlineKeyboardButton(text=group, callback_data=f"group:{key}:{group}") for group in items]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    navigation = []
    action = "select" if choose_only else "view"
    if page:
        navigation.append(InlineKeyboardButton(text="←", callback_data=f"group_list:{action}:{page - 1}"))
    if page < last_page:
        navigation.append(InlineKeyboardButton(text="→", callback_data=f"group_list:{action}:{page + 1}"))
    if navigation:
        rows.append(navigation)
    text = (f"📚 <b>Группы</b> · {page + 1}/{last_page + 1}\n\n"
            f"Выберите группу или отправьте её код, например {EXAMPLE_GROUP}.")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.regexp(r"^group_list:(?:select|view):[0-9]+$"))
async def group_catalogue_page(query: CallbackQuery):
    if not isinstance(query.message, Message):
        await query.answer()
        return
    data = await get_schedule()
    if data is None:
        await query.answer("Расписание временно недоступно.", show_alert=True)
        return
    _, action, page = query.data.split(":")
    text, keyboard = group_catalogue(data, int(page), choose_only=action == "select")
    await query.answer()
    await query.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")


@router.message(Command("addgroups", "schedule", "tomorrow", "groups", "rasp", "group", "today"))
async def command(message: Message):
    command, *args = message.text.split(maxsplit=1)
    name = command.split("@")[0].lower()
    date_key = {"/schedule": "today", "/today": "today", "/tomorrow": "tomorrow", "/addgroups": "select"}.get(name, "")
    user = message.from_user.id if message.from_user else None
    if name in {"/addgroups", "/groups", "/group"} and not args:
        data = await get_schedule()
        if data is None:
            await message.answer("Сайт расписания временно недоступен.")
            return
        text, keyboard = group_catalogue(data, choose_only=name == "/addgroups")
        await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
        return
    await send_schedule(message, args[0].strip() if args else saved_group(user), date_key, user,
                        allow_unlisted=not args)


@router.message(Command("auditories"))
async def auditories(message: Message):
    _, *args = message.text.split(maxsplit=1)
    if not args:
        await message.answer("Напишите номер кабинета, например /auditories 225.")
        return
    data = await get_schedule()
    if data is None:
        await message.answer("Сайт расписания временно недоступен.")
        return
    if not data["days"]:
        await message.answer("Расписание аудиторий пока не опубликовано.")
        return
    rooms_by_day = [auditories_for(day) for day in data["days"]]
    rooms = {key: info for day in rooms_by_day for key, info in day.items()}
    text = args[0]
    number = re.search(r"\d+[а-яa-z]?", text, re.I)
    search = normalize(number[0] if number else text)
    if search in rooms:
        index = next(index for index, day in enumerate(rooms_by_day) if search in day)
        await send_rendered_schedule(message, data, search, index, by_room=True)
        return
    matches = [(key, room["name"]) for key, room in sorted(rooms.items())
               if search and (search in key or search in normalize(room["name"]))]
    if not matches:
        await message.answer("Аудитория не найдена в опубликованном расписании. Проверьте номер.")
        return
    if len(matches) > 15:
        await message.answer("Уточните номер или название аудитории.")
        return
    keys = []
    for key, name in matches:
        index = next(index for index, day in enumerate(rooms_by_day) if key in day)
        action = f"roomday:{data['days'][index]['date']}:{key}"
        if len(action.encode()) <= 64:
            keys.append([InlineKeyboardButton(text=name, callback_data=action)])
    if keys:
        await message.answer("Выберите аудиторию:", reply_markup=InlineKeyboardMarkup(inline_keyboard=keys))
    else:
        await message.answer("Введите точное название аудитории после /auditories.")


@router.callback_query(F.data.startswith("group:") | F.data.startswith("day:") | F.data.startswith("roomday:"))
async def callback(query: CallbackQuery):
    await query.answer()
    if not isinstance(query.message, Message):
        return
    action, key, group = query.data.split(":", 2)
    if action == "group":
        await send_schedule(query.message, group, key, query.from_user.id)
        return
    data = await get_schedule()
    if data is None:
        await query.message.answer("Сайт расписания временно недоступен.")
        return
    index = next((i for i, day in enumerate(data["days"]) if day["date"] == key), len(data["days"]))
    await send_rendered_schedule(query.message, data, group, index, by_room=action == "roomday")


@router.message(F.text & ~F.text.startswith("/"))
async def lookup(message: Message):
    if message.chat.type == "private" or re.fullmatch(r"[а-яёa-z-]*\s*\d{2}[- ]\d{2}[а-яa-z]?", message.text, re.I):
        names = match_teachers(message.text) if message.chat.type == "private" else []
        if names:
            await send_teacher_names(message, names)
            return
        user = message.from_user.id if message.from_user else None
        await send_schedule(message, message.text.strip(), user_id=user)


async def install_admin_menu(bot, user):
    menu = [BotCommand(command=command, description=description) for command, description in (*COMMANDS, *ADMIN_COMMANDS)]
    try:
        await bot.set_my_commands(menu, scope=BotCommandScopeChat(chat_id=user), request_timeout=8)
    except TelegramAPIError as error:
        logging.warning("Не удалось обновить меню админа %s: %s", user, error.message)


async def remove_blocked_chat(make_request, bot, method):
    try:
        return await make_request(bot, method)
    except TelegramForbiddenError as error:
        if (chat := blocked_chat_id(error)) is not None:
            with closing(sqlite3.connect(DATABASE, timeout=5)) as db, db:
                db.execute("ATTACH DATABASE ? AS automation_db", (str(automation.path),))
                db.execute("DELETE FROM selection WHERE user = ?", (chat,))
                db.execute("DELETE FROM schedule_display WHERE chat = ?", (chat,))
                db.execute("DELETE FROM schedule_timer WHERE chat = ?", (chat,))
                db.execute("DELETE FROM automation_db.schedule_automation WHERE chat = ?", (chat,))
            timers.active.pop(chat, None)
            logging.info("Недоступный чат %s удалён из подписок и настроек.", chat)
        raise


async def handle_forbidden_update(event: ErrorEvent):
    if blocked_chat_id(event.exception) is None:
        raise event.exception


async def handle_expired_query(event: ErrorEvent):
    error = event.exception
    if isinstance(error.method, (AnswerInlineQuery, AnswerCallbackQuery)):
        description = error.message.casefold()
        if "query is too old" in description or "query id is invalid" in description:
            logging.debug("Просроченный запрос Telegram пропущен.")
            return
    raise error


async def main():
    dispatcher = Dispatcher()
    dispatcher.errors.register(handle_expired_query, ExceptionTypeFilter(TelegramBadRequest))
    dispatcher.errors.register(handle_forbidden_update, ExceptionTypeFilter(TelegramForbiddenError))
    preferences.initialize()
    dispatcher.include_router(admin_router(config, BOT_USERNAME, automation, referrals, get_schedule))
    dispatcher.include_router(preferences_router(preferences, get_schedule, saved_group, automation.wake.set))
    dispatcher.include_router(router)
    async with Bot(BOT_TOKEN) as bot:
        automation.path = DATABASE.with_name(f"tyumkeup-automation-{bot.id}.sqlite3")
        automation.initialize()
        referrals.initialize()
        automation.enable_existing(saved_selections(), await get_schedule())
        bot.session.middleware.register(remove_blocked_chat)
        public_menu = [BotCommand(command=command, description=description) for command, description in COMMANDS]
        await bot.set_my_commands(public_menu)
        for user in ADMIN_IDS:
            await install_admin_menu(bot, user)
        workers = [
            asyncio.create_task(automation.run(bot)),
            asyncio.create_task(timers.run(bot)),
            asyncio.create_task(automation.watch_cache(ROOT.parent / "college-schedule-glass/.schedule-data/posts.json")),
        ]
        try:
            await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
        finally:
            for worker in workers:
                worker.cancel()
            for worker in workers:
                with suppress(asyncio.CancelledError):
                    await worker


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Бот остановлен")
