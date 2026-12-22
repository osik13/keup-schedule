"""Интерактивные заметки через FSM."""
import logging
from datetime import datetime
from aiogram import F, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.filters import Command

from scripts.bot_instance import dp
from scripts.api import fetch_schedule_for_profile
from scripts.storage import users_data
from scripts.notes import (
    add_relative_note, remove_note_by_index, list_notes_for_chat
)

class NoteFSM(StatesGroup):
    waiting_for_offset = State()
    waiting_for_text = State()

@dp.message(Command("notes"))
async def cmd_notes(message: types.Message):
    notes = list_notes_for_chat(message.chat.id)
    
    if not notes:
        text = "📝 У вас пока нет заметок.\n\nНажмите кнопку ниже, чтобы добавить."
    else:
        lines = ["📝 <b>Ваши заметки:</b>\n"]
        for n in notes:
            offset_str = f" (через {n['offset']} пар)" if n['offset'] > 0 else ""
            lines.append(f"• <b>{n['lesson_name']}</b>{offset_str}:\n  <i>{n['note']}</i>")
        text = "\n".join(lines)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить заметку", callback_data="note_add_start")],
    ])
    if notes:
        kb.inline_keyboard.append([InlineKeyboardButton(text="🗑 Удалить заметку", callback_data="note_del_start")])

    await message.answer(text, reply_markup=kb)

@dp.callback_query(F.data == "note_add_start")
async def note_add_start(callback: types.CallbackQuery, state: FSMContext):
    chat_id = callback.message.chat.id
    profile = users_data.get(str(chat_id))
    if not profile:
        await callback.answer("Сначала выберите профиль (/groups)", show_alert=True)
        return

    schedule = await fetch_schedule_for_profile(profile)
    if not schedule:
        await callback.answer("Не удалось загрузить расписание", show_alert=True)
        return

    subjects = set()
    for day in schedule:
        for lesson in day.get("lessons", []):
            name = lesson.get("name")
            if name: subjects.add(name)
            
    subjects_list = sorted(list(subjects))

    if not subjects_list:
        await callback.answer("В расписании нет предметов", show_alert=True)
        return

    await state.update_data(subjects=subjects_list)

    buttons = []
    for i, subj in enumerate(subjects_list):
        buttons.append([InlineKeyboardButton(text=subj, callback_data=f"note_subj_idx_{i}")])
    
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data="note_cancel")])
    
    await callback.message.edit_text(
        "Выберите предмет для заметки:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("note_subj_idx_"))
async def note_subj_selected(callback: types.CallbackQuery, state: FSMContext):
    idx = int(callback.data.split("_")[-1])
    
    data = await state.get_data()
    subjects = data.get("subjects", [])
    
    if idx < 0 or idx >= len(subjects):
        await callback.answer("Ошибка, предмет не найден", show_alert=True)
        return
        
    lesson_name = subjects[idx]
    await state.update_data(lesson_name=lesson_name)
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="На эту пару", callback_data="note_off_0")],
        [
            InlineKeyboardButton(text="Через 1", callback_data="note_off_1"),
            InlineKeyboardButton(text="Через 2", callback_data="note_off_2"),
            InlineKeyboardButton(text="Через 3", callback_data="note_off_3"),
        ],
        [InlineKeyboardButton(text="✏️ Другое число...", callback_data="note_off_custom")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="note_cancel")]
    ])
    
    await callback.message.edit_text(
        f"Предмет: <b>{lesson_name}</b>\n\nКогда напомнить?",
        reply_markup=kb
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("note_off_") & ~F.data.startswith("note_off_custom"))
async def note_offset_selected(callback: types.CallbackQuery, state: FSMContext):
    offset = int(callback.data.split("_")[-1])
    await state.update_data(offset=offset)
    
    data = await state.get_data()
    lesson_name = data.get("lesson_name")
    
    offset_str = "на эту пару" if offset == 0 else f"через {offset} пар"
    await callback.message.edit_text(
        f"Предмет: <b>{lesson_name}</b>\n"
        f"Напоминание: {offset_str}\n\n"
        f"Введите текст заметки:"
    )
    await state.set_state(NoteFSM.waiting_for_text)
    await callback.answer()

@dp.callback_query(F.data == "note_off_custom")
async def note_offset_custom(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(NoteFSM.waiting_for_offset)
    
    data = await state.get_data()
    lesson_name = data.get("lesson_name")
    
    await callback.message.edit_text(
        f"Предмет: <b>{lesson_name}</b>\n\n"
        f"Введите число: через сколько пар напомнить?\n"
        f"(Например, <code>5</code> или <code>10</code>)"
    )
    await callback.answer()

@dp.message(NoteFSM.waiting_for_offset, F.text)
async def note_offset_entered(message: types.Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdigit():
        await message.answer("❌ Пожалуйста, введите целое число (например, 5).")
        return
    
    offset = int(text)
    if offset < 0 or offset > 100:
        await message.answer("❌ Число должно быть от 0 до 100.")
        return

    await state.update_data(offset=offset)
    await state.set_state(NoteFSM.waiting_for_text)
    
    data = await state.get_data()
    lesson_name = data.get("lesson_name")
    offset_str = "на эту пару" if offset == 0 else f"через {offset} пар"
    
    await message.answer(
        f"Предмет: <b>{lesson_name}</b>\n"
        f"Напоминание: {offset_str}\n\n"
        f"Введите текст заметки:"
    )

@dp.message(NoteFSM.waiting_for_text, F.text)
async def note_text_entered(message: types.Message, state: FSMContext):
    data = await state.get_data()
    lesson_name = data.get("lesson_name")
    offset = data.get("offset", 0)
    
    text = message.text.strip()
    if len(text) > 200:
        text = text[:200] + "..."
        
    today = datetime.now().strftime("%Y-%m-%d")
    
    add_relative_note(
        chat_id=message.chat.id,
        lesson_name=lesson_name,
        text=text,
        offset=offset,
        base_date=today
    )
    
    await state.clear()
    await message.answer(
        f"✅ Заметка добавлена!\n"
        f"Предмет: <b>{lesson_name}</b>\n"
        f"Текст: <i>{text}</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📝 К списку заметок", callback_data="note_list_back")]
        ])
    )

@dp.callback_query(F.data == "note_cancel")
async def note_cancel(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.delete()
    await callback.answer("Отменено")

@dp.callback_query(F.data == "note_list_back")
async def note_list_back(callback: types.CallbackQuery):
    notes = list_notes_for_chat(callback.message.chat.id)
    lines = ["📝 <b>Ваши заметки:</b>\n"]
    if not notes:
        lines.append("Пока пусто.")
    else:
        for n in notes:
            offset_str = f" (через {n['offset']} пар)" if n['offset'] > 0 else ""
            lines.append(f"• <b>{n['lesson_name']}</b>{offset_str}:\n  <i>{n['note']}</i>")
            
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить заметку", callback_data="note_add_start")],
    ])
    if notes:
        kb.inline_keyboard.append([InlineKeyboardButton(text="🗑 Удалить заметку", callback_data="note_del_start")])

    await callback.message.edit_text("\n".join(lines), reply_markup=kb)
    await callback.answer()

@dp.callback_query(F.data == "note_del_start")
async def note_del_start(callback: types.CallbackQuery):
    notes = list_notes_for_chat(callback.message.chat.id)
    if not notes:
        await callback.answer("Нет заметок", show_alert=True)
        return

    buttons = []
    for i, n in enumerate(notes):
        label = f"❌ {n['lesson_name']}: {n['note'][:15]}..."
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"note_del_{i}")])
        
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="note_list_back")])

    await callback.message.edit_text(
        "Выберите заметку для удаления:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("note_del_"))
async def note_del_confirm(callback: types.CallbackQuery):
    notes = list_notes_for_chat(callback.message.chat.id)
    idx = int(callback.data.split("_")[-1])
    
    if 0 <= idx < len(notes):
        note = notes[idx]
        remove_note_by_index(callback.message.chat.id, note["lesson_name"], note["index"])
        await callback.answer("✅ Заметка удалена")
        await note_list_back(callback)
    else:
        await callback.answer("Ошибка, заметка не найдена", show_alert=True)