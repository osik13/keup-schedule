"""Форматирование расписания: нативные rich-таблицы и текст."""
from datetime import datetime
from typing import Any, Dict, List, Optional

from aiogram.types import (
    InputRichMessage,
    InputRichBlockParagraph,
    InputRichBlockDetails,
    InputRichBlockTable,
    RichBlockTableCell,
    RichTextCode,
    RichTextUnion,
)

from scripts.utils import RU_DAYS

W_SUBJECT = 28

# ===== Вспомогательные функции =====

def _day_date_str(day) -> str:
    try:
        date_obj = datetime.strptime(day["date"], "%Y-%m-%d")
        return date_obj.strftime("%d.%m.%Y")
    except Exception:
        return day.get("date", "")


def _day_weekday_ru(day) -> str:
    try:
        date_obj = datetime.strptime(day["date"], "%Y-%m-%d")
        return RU_DAYS[date_obj.weekday()]
    except Exception:
        return ""


def _day_heading(day) -> str:
    return f"📅 {_day_date_str(day)} ({_day_weekday_ru(day)})"


def _wrap_words(text: str, width: int = W_SUBJECT) -> str:
    """Перенос по границам слов. Длинные слова режет принудительно."""
    if not text:
        return ""
    words = text.split()
    lines: List[str] = []
    current = ""
    for word in words:
        if not current:
            while len(word) > width:
                lines.append(word[:width])
                word = word[width:]
            current = word
        elif len(current) + 1 + len(word) <= width:
            current += " " + word
        else:
            lines.append(current)
            while len(word) > width:
                lines.append(word[:width])
                word = word[width:]
            current = word
    if current:
        lines.append(current)
    return "\n".join(lines)


def _make_cell(text: RichTextUnion, *, is_header: bool = False, align: str = "left") -> RichBlockTableCell:
    return RichBlockTableCell(
        text=text or "",
        is_header=is_header,
        align=align,
        valign="top",
    )


def _format_time_cell(ts: str, te: str) -> str:
    ts = (ts or "").strip()
    te = (te or "").strip()
    if ts and te:
        return f"{ts}\n{te}"
    if ts:
        return ts
    if te:
        return te
    return "—"


def _teacher_name(obj) -> str:
    if isinstance(obj, dict):
        return obj.get("name", "") or ""
    return ""


def _auditory_name(obj) -> str:
    if isinstance(obj, dict):
        return obj.get("name", "") or ""
    return ""


def _get_subgroups(lesson: Dict[str, Any]) -> List[Dict[str, Any]]:
    subgroups = lesson.get("subgroups")
    if isinstance(subgroups, list):
        return [sg for sg in subgroups if isinstance(sg, dict)]
    return []


# ===== Текстовая сборка (день) =====

def _build_day_text(day, chat_id=None, resolved_notes=None, *, auditory_prefix="🏫") -> str:
    lessons = day.get("lessons", []) or []
    parts = [f"📅 {_day_date_str(day)} ({_day_weekday_ru(day)})"]
    if not lessons:
        parts.append("")
        parts.append("🎉 Выходной! Пар нет.")
        return "\n".join(parts)

    date_str = day.get("date", "")
    day_notes = resolved_notes.get(date_str, {}) if resolved_notes else {}

    for idx, lesson in enumerate(lessons, start=1):
        number = lesson.get("number", idx)
        ts = lesson.get("time_start", "")
        te = lesson.get("time_end", "")
        lesson_name = lesson.get("name", "—")

        heading = f"Пара {number}."
        if countdown := lesson.get("countdown"):
            heading += f" · ⏳ {countdown}"
        block = [heading]
        if ts and te:
            block.append(f"⏰ {ts} – {te}")
        elif ts or te:
            block.append(f"⏰ {ts or te}")
        block.append(f"📖 {lesson_name}")

        subgroups = _get_subgroups(lesson)
        if subgroups:
            for sg in subgroups:
                num = sg.get("number")
                teacher = _teacher_name(sg.get("teacher"))
                auditory = _auditory_name(sg.get("auditory"))
                seg: List[str] = []
                if teacher:
                    seg.append(f"👨‍🏫 {teacher}")
                if auditory:
                    seg.append(f"{auditory_prefix} {auditory}")
                if seg:
                    prefix = f"   Подгруппа {num}: " if num is not None else "   • "
                    block.append(prefix + ", ".join(seg))
        else:
            teacher = _teacher_name(lesson.get("teacher"))
            auditory = _auditory_name(lesson.get("auditory"))
            if teacher:
                block.append(f"👨‍🏫 {teacher}")
            if auditory:
                block.append(f"{auditory_prefix} {auditory}")

        # 🔧 Вставляем заметки (в виде словаря)
        notes_for_lesson = day_notes.get(lesson_name, [])
        for note_text in notes_for_lesson:
            block.append(f"📝 {note_text}")

        parts.append("")
        parts.append("\n".join(block))

    return "\n".join(parts)


def format_day_text(day, chat_id=None, resolved_notes=None, *, auditory_prefix="🏫") -> str:
    """Текстовый режим."""
    return _build_day_text(day, chat_id, resolved_notes=resolved_notes, auditory_prefix=auditory_prefix)


# ===== Rich-таблица (день) =====

def _build_day_table_block(day, chat_id=None, resolved_notes=None, show_heading: bool = True,
                           *, last_column: str = "Каб.") -> Optional[InputRichBlockTable]:
    lessons = day.get("lessons", []) or []
    if not lessons:
        return None

    date_str = day.get("date", "")
    day_notes = resolved_notes.get(date_str, {}) if resolved_notes else {}

    rows: List[List[RichBlockTableCell]] = []

    rows.append([
        _make_cell("№", is_header=True, align="center"),
        _make_cell("Время", is_header=True, align="center"),
        _make_cell("Предмет", is_header=True, align="left"),
        _make_cell(last_column, is_header=True, align="center"),
    ])

    for idx, lesson in enumerate(lessons, start=1):
        number = lesson.get("number", idx)
        ts = lesson.get("time_start", "") or ""
        te = lesson.get("time_end", "") or ""
        time_cell_text = _format_time_cell(ts, te)
        number_cell_text: RichTextUnion = str(number)
        if countdown := lesson.get("countdown"):
            number_cell_text = [f"{number}\n", RichTextCode(text=countdown)]

        name = lesson.get("name", "—") or "—"
        
        subject_parts: List[str] = [_wrap_words(name)]
        
        subgroups = _get_subgroups(lesson)
        if subgroups:
            for sg in subgroups:
                num = sg.get("number")
                t = _teacher_name(sg.get("teacher"))
                if t:
                    prefix = f"Подгруппа {num}: " if num is not None else "• "
                    subject_parts.append(_wrap_words(prefix + t))
        else:
            t = _teacher_name(lesson.get("teacher"))
            if t:
                subject_parts.append(_wrap_words(t))

        # 🔧 Вставляем заметки (в виде словаря)
        notes_for_lesson = day_notes.get(name, [])
        for note_text in notes_for_lesson:
            subject_parts.append(_wrap_words(f"📝 {note_text}"))

        subject_text = "\n".join(subject_parts)
        auditory_text = _auditory_name(lesson.get("auditory")) or ""

        if subgroups:
            aud_lines = []
            for sg in subgroups:
                aud = _auditory_name(sg.get("auditory"))
                if aud:
                    aud_lines.append(_wrap_words(aud, width=14))
            if aud_lines:
                auditory_text = "\n".join(aud_lines)

        rows.append([
            _make_cell(number_cell_text, align="center"),
            _make_cell(time_cell_text, align="center"),
            _make_cell(subject_text, align="left"),
            _make_cell(auditory_text, align="center"),
        ])

    return InputRichBlockTable(
        cells=rows,
        is_bordered=True,
        is_striped=True,
        is_compact=True,
    )


def format_day_rich(day, chat_id=None, resolved_notes=None, *, last_column: str = "Каб.") -> InputRichMessage:
    heading = _day_heading(day)
    table = _build_day_table_block(day, chat_id, resolved_notes=resolved_notes, last_column=last_column)

    if table is None:
        return InputRichMessage(
            blocks=[
                InputRichBlockParagraph(text=heading),
                InputRichBlockParagraph(text="🎉 Выходной! Пар нет."),
            ]
        )

    return InputRichMessage(
        blocks=[
            InputRichBlockParagraph(text=heading),
            table,
        ]
    )


# ===== Неделя =====

def format_week_rich(days: List[Dict[str, Any]], title: Optional[str] = None,
                     chat_id: Optional[int] = None, resolved_notes=None) -> Optional[InputRichMessage]:
    if not days:
        return None

    blocks: List[Any] = []
    if title:
        blocks.append(InputRichBlockParagraph(text=title))

    for day in sorted(days, key=lambda d: d.get("date", "")):
        if not day.get("lessons"):
            continue

        table = _build_day_table_block(day, chat_id, resolved_notes=resolved_notes, show_heading=False)
        if table is None:
            continue

        summary = _day_heading(day)
        blocks.append(InputRichBlockDetails(
            summary=summary,
            blocks=[table],
        ))

    if not blocks or (title and len(blocks) == 1):
        return None

    return InputRichMessage(blocks=blocks)


def format_week_text(days: List[Dict[str, Any]], title: Optional[str] = None,
                     chat_id: Optional[int] = None, resolved_notes=None) -> Optional[str]:
    if not days:
        return None
    parts: List[str] = []
    if title:
        parts.append(title)
    sep = "➖➖➖➖➖➖➖➖"
    first = True
    for day in sorted(days, key=lambda d: d.get("date", "")):
        if not day.get("lessons"):
            continue
        if not first:
            parts.append(sep)
        parts.append("")
        parts.append(_build_day_text(day, chat_id, resolved_notes=resolved_notes))
        first = False
    if not parts or (title and len(parts) == 1):
        return None
    return "\n".join(parts)
