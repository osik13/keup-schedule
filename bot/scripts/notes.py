"""Логика заметок с относительной привязкой."""
from datetime import datetime
from typing import Any, Dict, List, Optional
import logging

from scripts.storage import notes_data, save_notes_data


def _normalize_notes(chat_notes: Dict[str, Any]) -> None:
    """Конвертирует старый формат в новый (список), если нужно."""
    for lname, entry in list(chat_notes.items()):
        if isinstance(entry, dict):
            chat_notes[lname] = [{
                "note": entry.get("note", ""),
                "offset": 0,
                "base_date": entry.get("created_at", datetime.now().isoformat())[:10]
            }]
        elif not isinstance(entry, list):
            del chat_notes[lname]


def add_relative_note(chat_id: int, lesson_name: str, text: str, offset: int, base_date: str) -> bool:
    key = str(chat_id)
    chat_notes = notes_data.setdefault(key, {})
    _normalize_notes(chat_notes)

    if lesson_name not in chat_notes:
        chat_notes[lesson_name] = []

    chat_notes[lesson_name].append({
        "note": text.strip(),
        "offset": offset,
        "base_date": base_date
    })
    save_notes_data()
    return True


def remove_note_by_index(chat_id: int, lesson_name: str, index: int) -> bool:
    key = str(chat_id)
    chat_notes = notes_data.get(key, {})
    _normalize_notes(chat_notes)
    
    if lesson_name in chat_notes and 0 <= index < len(chat_notes[lesson_name]):
        chat_notes[lesson_name].pop(index)
        if not chat_notes[lesson_name]:
            del chat_notes[lesson_name]
        save_notes_data()
        return True
    return False


def resolve_all_notes(chat_id: int, schedule: List[Dict[str, Any]]) -> Dict[str, Dict[str, List[str]]]:
    """Вычисляет, на какие даты выпадают заметки с offset."""
    resolved: Dict[str, Dict[str, List[str]]] = {}
    chat_notes = notes_data.get(str(chat_id), {})
    _normalize_notes(chat_notes)
    
    if not chat_notes:
        return resolved

    lesson_dates: Dict[str, List[str]] = {}
    for day in sorted(schedule, key=lambda d: d.get("date", "")):
        date_str = day.get("date", "")
        for lesson in day.get("lessons", []):
            name = lesson.get("name", "—")
            if name not in lesson_dates:
                lesson_dates[name] = []
            if date_str not in lesson_dates[name]:
                lesson_dates[name].append(date_str)

    for lesson_name, notes_list in chat_notes.items():
        dates = lesson_dates.get(lesson_name)
        if not dates:
            continue

        for note in notes_list:
            base_date = note.get("base_date")
            offset = note.get("offset", 0)
            text = note.get("note", "")

            start_idx = -1
            for i, d in enumerate(dates):
                if d >= base_date:
                    start_idx = i
                    break

            if start_idx == -1:
                continue
                
            target_idx = start_idx + offset
            if target_idx < len(dates):
                target_date = dates[target_idx]
                if target_date not in resolved:
                    resolved[target_date] = {}
                if lesson_name not in resolved[target_date]:
                    resolved[target_date][lesson_name] = []
                resolved[target_date][lesson_name].append(text)
                
    return resolved


def list_notes_for_chat(chat_id: int) -> List[Dict[str, Any]]:
    key = str(chat_id)
    chat_notes = notes_data.get(key, {})
    _normalize_notes(chat_notes)
    result = []
    for lname, notes_list in chat_notes.items():
        for i, entry in enumerate(notes_list):
            result.append({
                "lesson_name": lname,
                "index": i,
                "note": entry.get("note", ""),
                "offset": entry.get("offset", 0)
            })
    return result