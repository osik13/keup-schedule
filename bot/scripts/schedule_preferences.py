"""Chat display preferences and lesson notes for the ТюмКЭУП bot."""
from collections import defaultdict
from contextlib import closing
from html import escape
import json
from math import ceil
import sqlite3

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

MODE_TEXT = "text"
MODE_TABLE = "table"
PAGE_SIZE = 8


class Preferences:
    def __init__(self, path):
        self.path = path

    def initialize(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS schedule_display (
                    chat INTEGER PRIMARY KEY,
                    mode TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schedule_timer (
                    chat INTEGER PRIMARY KEY,
                    enabled INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schedule_notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat INTEGER NOT NULL,
                    group_name TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    base_date TEXT NOT NULL,
                    pair_offset INTEGER NOT NULL,
                    note TEXT NOT NULL,
                    dates TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS schedule_notes_chat ON schedule_notes (chat);
            """)

    def mode(self, chat):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            row = db.execute("SELECT mode FROM schedule_display WHERE chat = ?", (chat,)).fetchone()
        return row[0] if row else MODE_TABLE

    def set_mode(self, chat, mode):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("INSERT OR REPLACE INTO schedule_display VALUES (?, ?)", (chat, mode))

    def timer_enabled(self, chat):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            row = db.execute("SELECT enabled FROM schedule_timer WHERE chat = ?", (chat,)).fetchone()
        return bool(row and row[0])

    def toggle_timer(self, chat):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            return bool(db.execute("""
                INSERT INTO schedule_timer (chat, enabled) VALUES (?, 1)
                ON CONFLICT(chat) DO UPDATE SET enabled = 1 - enabled
                RETURNING enabled
            """, (chat,)).fetchone()[0])

    def notes(self, chat):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT * FROM schedule_notes WHERE chat = ? ORDER BY id DESC", (chat,))]

    def has_notes(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return db.execute("SELECT 1 FROM schedule_notes LIMIT 1").fetchone() is not None

    def add(self, chat, group, subject, base_date, offset, note):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("""INSERT INTO schedule_notes (chat, group_name, subject, base_date, pair_offset, note)
                          VALUES (?, ?, ?, ?, ?, ?)""", (chat, group, subject, base_date, offset, note))

    def delete(self, chat, ident):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            return bool(db.execute("DELETE FROM schedule_notes WHERE chat = ? AND id = ?", (chat, ident)).rowcount)

    def observe(self, data, chat=None):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM schedule_notes") if chat is None else db.execute(
                "SELECT * FROM schedule_notes WHERE chat = ?", (chat,))
            days = data["days"]
            for row in rows.fetchall():
                original = json.loads(row["dates"])
                offset = row["pair_offset"]
                if len(original) > offset and original[offset] < data["today"]:
                    continue
                dates = set(original)
                for day in days:
                    when = day["date"]
                    lessons = day["groups"].get(row["group_name"])
                    if when < row["base_date"] or lessons is None:
                        continue
                    if any(item["subject"] == row["subject"] and not item["cancelled"] for item in lessons):
                        dates.add(when)
                    elif day["has_document"]:
                        dates.discard(when)
                updated = sorted(dates)
                if updated != original:
                    db.execute("UPDATE schedule_notes SET dates = ? WHERE id = ?",
                               (json.dumps(updated), row["id"]))

    def notes_for_date(self, chat, data, group, day):
        self.observe(data, chat=chat)
        result = defaultdict(list)
        for note in self.notes(chat):
            dates = json.loads(note["dates"])
            offset = note["pair_offset"]
            if note["group_name"] == group and len(dates) > offset and dates[offset] == day:
                result[note["subject"]].append(note["note"])
        return result


class NoteFlow(StatesGroup):
    subject = State()
    choose_date = State()
    custom_offset = State()
    text = State()


def keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=action) for text, action in row] for row in rows
    ])


def mode_menu(current):
    label = "📄 текст" if current == MODE_TEXT else "📊 таблица"
    text = f"⚙️ <b>Режим отображения расписания</b>\nТекущий: <b>{label}</b>\n\nВыберите режим:"
    return text, keyboard(
        (("✅ 📄 Текст" if current == MODE_TEXT else "📄 Текст", "view:text"),
         ("✅ 📊 Таблица" if current == MODE_TABLE else "📊 Таблица", "view:table")),
        (("Закрыть", "view:close"),),
    )


def note_menu(notes, page=0, *, deleting=False):
    pages = max(1, ceil(len(notes) / PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    entries = notes[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    rows = []
    if deleting:
        text = "Выберите заметку для удаления:"
        rows.extend([(f"🗑 {note['subject'][:26]} · {note['note'][:23]}", f"tn:delete:{note['id']}"),]
                    for note in entries)
        rows.append((("⬅️ Назад", f"tn:list:{page}"),))
    elif notes:
        parts = ["📝 <b>Ваши заметки</b>", ""]
        for note in entries:
            offset = note["pair_offset"]
            when = "на ближайшую пару" if offset == 0 else f"пропустить занятий: {offset}"
            parts.append(f"• <b>{escape(note['subject'])}</b> · {escape(note['group_name'])} ({when})\n"
                         f"  <i>{escape(note['note'])}</i>")
        text = "\n".join(parts)
    else:
        text = "📝 У вас пока нет заметок.\n\nНажмите кнопку ниже, чтобы добавить."
    if not deleting:
        rows.append((("➕ Добавить заметку", "tn:add"),))
        if notes:
            rows.append((("🗑 Удалить заметку", f"tn:delete_menu:{page}"),))
    if pages > 1:
        action = "delete_menu" if deleting else "list"
        nav = []
        if page:
            nav.append(("←", f"tn:{action}:{page - 1}"))
        if page + 1 < pages:
            nav.append(("→", f"tn:{action}:{page + 1}"))
        rows.append(nav)
        text += f"\n\nСтраница {page + 1} из {pages}"
    return text, keyboard(*rows)


def preferences_router(preferences, get_schedule, selected_group, wake):
    router = Router()
    cancel = (("❌ Отмена", "tn:cancel"),)

    @router.message(Command("mode"))
    async def mode(message: Message):
        text, keys = mode_menu(preferences.mode(message.chat.id))
        await message.answer(text, reply_markup=keys, parse_mode="HTML")

    @router.callback_query(F.data.in_({"view:text", "view:table", "view:close"}))
    async def change_mode(query: CallbackQuery):
        if not isinstance(query.message, Message):
            await query.answer()
            return
        selected = query.data.split(":")[1]
        if selected == "close":
            await query.message.delete()
            await query.answer()
            return
        preferences.set_mode(query.message.chat.id, selected)
        wake()
        label = "текст" if selected == MODE_TEXT else "таблица"
        await query.message.edit_text(f"✅ Режим отображения: <b>{label}</b>.\nПоменять можно командой /mode.",
                                      parse_mode="HTML")
        await query.answer(f"Режим: {label}")

    @router.message(Command("notes"))
    async def notes(message: Message, state: FSMContext):
        await state.clear()
        text, keys = note_menu(preferences.notes(message.chat.id))
        await message.answer(text, reply_markup=keys, parse_mode="HTML")

    @router.callback_query(F.data.regexp(r"^tn:(?:list|delete_menu|delete):[0-9]+$"))
    async def notes_menu(query: CallbackQuery, state: FSMContext):
        if not isinstance(query.message, Message):
            await query.answer()
            return
        await state.clear()
        _, action, number = query.data.split(":")
        page = int(number)
        chat = query.message.chat.id
        if action == "delete":
            removed = preferences.delete(chat, page)
            if removed:
                wake()
            await query.answer("✅ Заметка удалена" if removed else "Заметка уже удалена")
            page = 0
        else:
            await query.answer()
        text, keys = note_menu(preferences.notes(chat), page, deleting=action == "delete_menu")
        await query.message.edit_text(text, reply_markup=keys, parse_mode="HTML")

    @router.callback_query(F.data == "tn:add")
    async def add_note(query: CallbackQuery, state: FSMContext):
        if not isinstance(query.message, Message):
            await query.answer()
            return
        group = selected_group(query.from_user.id)
        if not group:
            await query.answer("Сначала выберите группу через /addgroups.", show_alert=True)
            return
        data = await get_schedule()
        if data is None:
            await query.answer("Расписание временно недоступно.", show_alert=True)
            return
        subjects = sorted({item["subject"] for day in data["days"] for item in day["groups"].get(group, [])
                           if not item["cancelled"]})
        if not subjects:
            await query.answer("Для этой группы пока нет опубликованных предметов.", show_alert=True)
            return
        await state.clear()
        await state.set_state(NoteFlow.subject)
        await state.update_data(group=group, subjects=subjects, prompt_id=query.message.message_id)
        keys = keyboard(*[((subject[:60], f"tn:subject:{index}"),) for index, subject in enumerate(subjects)], cancel)
        await query.message.edit_text("Выберите предмет для заметки:", reply_markup=keys)
        await query.answer()

    @router.callback_query(NoteFlow.subject, F.data.regexp(r"^tn:subject:[0-9]+$"))
    async def choose_subject(query: CallbackQuery, state: FSMContext):
        current = await state.get_data()
        index = int(query.data.rsplit(":", 1)[1])
        if not isinstance(query.message, Message) or query.message.message_id != current.get("prompt_id"):
            await query.answer("Эта кнопка устарела. Откройте /notes.")
            return
        if not 0 <= index < len(current["subjects"]):
            await query.answer("Предмет не найден.")
            return
        subject = current["subjects"][index]
        await state.update_data(subject=subject)
        await state.set_state(NoteFlow.choose_date)
        keys = keyboard(
            (("На ближайшую пару", "tn:offset:0"),),
            tuple((f"Через {i}", f"tn:offset:{i}") for i in range(1, 4)),
            (("✏️ Другое число…", "tn:offset:custom"),), cancel,
        )
        await query.message.edit_text(f"Предмет: <b>{escape(subject)}</b>\n\nНа какой паре показать заметку?",
                                      reply_markup=keys, parse_mode="HTML")
        await query.answer()

    @router.callback_query(NoteFlow.choose_date, F.data.regexp(r"^tn:offset:(?:[0-3]|custom)$"))
    async def choose_offset(query: CallbackQuery, state: FSMContext):
        current = await state.get_data()
        if not isinstance(query.message, Message) or query.message.message_id != current.get("prompt_id"):
            await query.answer("Эта кнопка устарела. Откройте /notes.")
            return
        offset = query.data.rsplit(":", 1)[1]
        if offset == "custom":
            await state.set_state(NoteFlow.custom_offset)
            text = "Введите число от 0 до 100. Например, 5 — показать заметку через пять занятий по этому предмету."
        else:
            await state.update_data(offset=int(offset))
            await state.set_state(NoteFlow.text)
            text = "Введите текст заметки (до 200 символов):"
        await query.message.edit_text(text, reply_markup=keyboard(cancel))
        await query.answer()

    @router.message(NoteFlow.custom_offset, F.text & ~F.text.startswith("/"))
    async def enter_offset(message: Message, state: FSMContext):
        value = message.text.strip()
        if not value.isascii() or not value.isdecimal() or len(value) > 3 or int(value) > 100:
            await message.answer("Введите целое число от 0 до 100.")
            return
        await state.update_data(offset=int(value))
        await state.set_state(NoteFlow.text)
        await message.answer("Введите текст заметки (до 200 символов):", reply_markup=keyboard(cancel))

    @router.message(NoteFlow.text, F.text & ~F.text.startswith("/"))
    async def save_note(message: Message, state: FSMContext):
        note = message.text.strip()
        if not note or len(note) > 200:
            await message.answer("Заметка должна содержать от 1 до 200 символов.")
            return
        current = await state.get_data()
        data = await get_schedule()
        if not data:
            await message.answer("Расписание временно недоступно. Отправьте текст заметки ещё раз чуть позже.")
            return
        preferences.add(message.chat.id, current["group"], current["subject"], data["today"], current["offset"], note)
        preferences.observe(data, chat=message.chat.id)
        wake()
        await state.clear()
        await message.answer(f"✅ Заметка добавлена\nПредмет: <b>{escape(current['subject'])}</b>\n"
                             f"Текст: <i>{escape(note)}</i>", parse_mode="HTML",
                             reply_markup=keyboard((("📝 К списку заметок", "tn:list:0"),)))

    @router.callback_query(F.data == "tn:cancel")
    async def cancel_note(query: CallbackQuery, state: FSMContext):
        await state.clear()
        if isinstance(query.message, Message):
            await query.message.edit_text("Заметка отменена.", reply_markup=keyboard((("📝 К списку заметок", "tn:list:0"),)))
        await query.answer()

    @router.callback_query(F.data.startswith("tn:"))
    async def stale_note(query: CallbackQuery):
        await query.answer("Эта кнопка устарела. Откройте /notes.")

    return router

