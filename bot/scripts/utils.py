"""Утилиты: даты, хэши, корпуса, работа с расписанием."""
import hashlib
import json
import re
from datetime import datetime, time, timedelta
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

import pytz

from scripts.config import TIMEZONE

RU_DAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]

_CAMPUS_ALIASES = {"В": "В", "B": "В", "Р": "Р", "P": "Р", "М": "М", "M": "М"}
CAMPUS_TITLES = {"В": "Войновка", "Р": "Респа", "М": "Малиновского"}


def normalize_lesson_key(name: str) -> str:
    return " ".join((name or "").strip().lower().split())


def get_next_monday_date() -> str:
    tz = pytz.timezone(TIMEZONE)
    today = datetime.now(tz).date()
    days_ahead = 7 - today.weekday() if today.weekday() != 0 else 7
    return (today + timedelta(days=days_ahead)).strftime("%Y-%m-%d")


def get_next_day_date() -> str:
    tz = pytz.timezone(TIMEZONE)
    return (datetime.now(tz) + timedelta(days=1)).date().strftime("%Y-%m-%d")


def parse_time(timestr: str) -> time:
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(timestr, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"Unsupported time format: {timestr}")


def _date_for_weekday(target_wd: int, tz) -> str:
    now = datetime.now(tz)
    delta = (target_wd - now.weekday()) % 7
    return (now.date() + timedelta(days=delta)).strftime("%Y-%m-%d")


def extract_campus(name: str) -> Optional[str]:
    m = re.search(r'\(([^)]+)\)\s*$', name or "")
    if not m:
        return None
    tag = m.group(1).strip().upper()
    return _CAMPUS_ALIASES.get(tag)


def filter_by_campus(items: List[Dict[str, str]], campus: str) -> List[Dict[str, str]]:
    if not campus or campus.upper() == "ALL":
        return list(items)
    return [it for it in items if extract_campus(it.get("name", "")) == campus]


def filter_by_query(items: List[Dict[str, str]], query: str) -> List[Dict[str, str]]:
    if not query:
        return list(items)
    q = query.strip().lower()
    return [it for it in items if q in (it.get("name") or "").lower()]


def normalize_schedule_for_hash(schedule):
    try:
        days_sorted = sorted(schedule or [], key=lambda d: d.get("date", "") or "")
    except Exception:
        days_sorted = schedule or []

    def _t_names(obj) -> List[str]:
        return sorted([t.get("name", "") for t in (obj.get("teachers") or []) if isinstance(t, dict)])

    def _a_names(obj) -> List[str]:
        return sorted([a.get("name", "") for a in (obj.get("auditories") or []) if isinstance(a, dict)])

    normalized = []
    for day in days_sorted:
        lessons = day.get("lessons", []) or []
        try:
            lessons_sorted = sorted(
                lessons,
                key=lambda l: (
                    l.get("time_start", "") or "",
                    l.get("name", "") or "",
                    l.get("number") or 0,
                ),
            )
        except Exception:
            lessons_sorted = lessons

        normalized_lessons = []
        for l in lessons_sorted:
            subgroups = []
            for sg in (l.get("subgroups") or []):
                if not isinstance(sg, dict):
                    continue
                subgroups.append({
                    "number": sg.get("number"),
                    "teachers": _t_names(sg),
                    "auditories": _a_names(sg),
                })
            subgroups.sort(key=lambda s: (s.get("number") is None, s.get("number") or 0))

            normalized_lessons.append({
                "number": l.get("number"),
                "week": l.get("week"),
                "name": l.get("name", "") or "",
                "time_start": l.get("time_start", "") or "",
                "time_end": l.get("time_end", "") or "",
                "teachers": _t_names(l),
                "auditories": _a_names(l),
                "subgroups": subgroups,
            })
        normalized.append({"date": day.get("date", "") or "", "lessons": normalized_lessons})
    return normalized


def get_schedule_hash(schedule) -> str:
    if not schedule:
        return ""
    normalized = normalize_schedule_for_hash(schedule)
    schedule_str = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(schedule_str.encode("utf-8")).hexdigest()


def get_actual_day(schedule: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    today_str = now.strftime("%Y-%m-%d")

    today_day = next((d for d in schedule if d.get("date") == today_str), None)

    if today_day and today_day.get("lessons"):
        last_end_dt = None
        for lesson in today_day["lessons"]:
            try:
                end_t = parse_time(lesson.get("time_end", "23:59"))
                candidate = tz.localize(datetime.combine(now.date(), end_t))
                if last_end_dt is None or candidate > last_end_dt:
                    last_end_dt = candidate
            except Exception:
                continue
        if last_end_dt is not None and now <= last_end_dt:
            return today_day

    future_days = sorted(
        [d for d in schedule if d.get("date", "") > today_str and d.get("lessons")],
        key=lambda d: d["date"],
    )
    if future_days:
        return future_days[0]

    return today_day