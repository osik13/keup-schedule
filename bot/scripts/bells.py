"""Расписание звонков по корпусам. Автоопределение корпуса по именам из API.

Кэш корпусов сохраняется в database/campus_cache.json, чтобы после рестарта
бота не определять корпус каждой группы заново.
"""
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from scripts.config import SETTINGS_DIR, DATABASE_DIR
from scripts.utils import extract_campus


BELLS_FILE = SETTINGS_DIR / "bells.json"
CAMPUS_CACHE_FILE = DATABASE_DIR / "campus_cache.json"

_bells: Optional[Dict[str, Any]] = None
_campus_cache: Dict[str, Optional[str]] = {}
_campus_cache_dirty = False


# ===== Загрузка / сохранение кэша корпусов =====

def _load_campus_cache() -> None:
    global _campus_cache
    if not CAMPUS_CACHE_FILE.exists():
        _campus_cache = {}
        return
    try:
        with open(CAMPUS_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _campus_cache = data
            logging.info(f"[bells] кэш корпусов загружен: {len(_campus_cache)} записей")
        else:
            _campus_cache = {}
    except Exception:
        logging.exception("[bells] не удалось загрузить campus_cache.json")
        _campus_cache = {}


def _save_campus_cache() -> None:
    global _campus_cache_dirty
    if not _campus_cache_dirty:
        return
    try:
        DATABASE_DIR.mkdir(parents=True, exist_ok=True)
        with open(CAMPUS_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(_campus_cache, f, ensure_ascii=False, indent=2)
        _campus_cache_dirty = False
        logging.debug(f"[bells] кэш корпусов сохранён: {len(_campus_cache)} записей")
    except Exception:
        logging.exception("[bells] не удалось сохранить campus_cache.json")


# ===== Загрузка расписания звонков =====

def load_bells() -> None:
    """Загружает bells.json и кэш корпусов один раз."""
    global _bells
    if _bells is not None:
        return

    if not BELLS_FILE.exists():
        logging.warning(f"[bells] файл не найден: {BELLS_FILE}")
        _bells = {}
    else:
        try:
            with open(BELLS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            _bells = data.get("bells", {}) or {}
            logging.info(f"[bells] загружено: корпуса={list(_bells.keys())}")
        except Exception:
            logging.exception("[bells] ошибка загрузки bells.json")
            _bells = {}

    _load_campus_cache()


def reload_bells() -> None:
    """Принудительно перечитать bells.json (без сброса кэша корпусов)."""
    global _bells
    _bells = None
    load_bells()


# ===== Вспомогательные =====

def _find_day_bells(campus_bells: Dict[str, Any], wd: int) -> Optional[Dict[str, Any]]:
    """Сначала точное совпадение ("0", "5"), потом диапазон ("1-4")."""
    if str(wd) in campus_bells:
        return campus_bells[str(wd)]
    for key, val in campus_bells.items():
        if "-" in key:
            try:
                a, b = key.split("-", 1)
                if int(a) <= wd <= int(b):
                    return val
            except ValueError:
                continue
    return None


def _campus_of(obj) -> Optional[str]:
    """Корпус из поля вида {"name": "..."} или просто строки."""
    if isinstance(obj, dict):
        return extract_campus(obj.get("name", ""))
    if isinstance(obj, str):
        return extract_campus(obj)
    return None


def _extract_from_schedule(schedule: List[Dict[str, Any]]) -> Optional[str]:
    """Вытаскивает корпус из аудиторий/преподавателей в расписании."""
    for day in schedule:
        for lesson in day.get("lessons", []) or []:
            campus = _campus_of(lesson.get("auditory")) or _campus_of(lesson.get("teacher"))
            if campus:
                return campus
            for sg in lesson.get("subgroups", []) or []:
                if not isinstance(sg, dict):
                    continue
                campus = _campus_of(sg.get("auditory")) or _campus_of(sg.get("teacher"))
                if campus:
                    return campus
    return None


async def _extract_from_profile_name(profile_type: str, profile_id: str) -> Optional[str]:
    """Если в расписании корпуса нет — пробуем по имени самого профиля."""
    from scripts.api import get_groups_cached, get_people_cached
    try:
        if profile_type == "group":
            items = await get_groups_cached()
        elif profile_type == "teacher":
            items = await get_people_cached("teachers")
        elif profile_type == "auditory":
            items = await get_people_cached("auditories")
        else:
            return None
        for it in items or []:
            if str(it.get("id")) == str(profile_id):
                return extract_campus(it.get("name", "") or "")
    except Exception:
        logging.exception(f"[bells] не удалось получить имя {profile_type}:{profile_id}")
    return None


# ===== Основное =====

async def detect_campus(
    schedule: List[Dict[str, Any]],
    profile_type: str,
    profile_id: str,
) -> Optional[str]:
    """
    Определяет корпус. Сначала из расписания, потом из имени профиля.
    Результат кэшируется в памяти + сохраняется в файл.
    """
    global _campus_cache_dirty
    load_bells()

    key = f"{profile_type}:{profile_id}"
    cached = _campus_cache.get(key)
    if cached:
        return cached

    campus = _extract_from_schedule(schedule)
    if not campus:
        campus = await _extract_from_profile_name(profile_type, profile_id)

    if campus:
        # Кэшируем только успешный результат: иначе «не определили» залипнет
        # навсегда (например, если первое расписание пришло пустым).
        _campus_cache[key] = campus
        _campus_cache_dirty = True
        _save_campus_cache()
        logging.debug(f"[bells] {key} → корпус {campus}")
    else:
        logging.debug(f"[bells] {key} → корпус не определён")
    return campus


def apply_bells(schedule: List[Dict[str, Any]], campus_bells: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Подменяет time_start/time_end в парах. Возвращает новый список."""
    if not campus_bells:
        return schedule

    result: List[Dict[str, Any]] = []
    for day in schedule:
        try:
            wd = datetime.strptime(day.get("date", ""), "%Y-%m-%d").weekday()
        except Exception:
            result.append(day)
            continue

        day_bells = _find_day_bells(campus_bells, wd)
        if not day_bells:
            result.append(day)
            continue

        new_lessons: List[Dict[str, Any]] = []
        for lesson in day.get("lessons", []) or []:
            new_lesson = dict(lesson)
            number = str(lesson.get("number", "") or "").strip()
            pair_times = day_bells.get(number)
            if isinstance(pair_times, list) and len(pair_times) == 2:
                new_lesson["time_start"] = pair_times[0]
                new_lesson["time_end"] = pair_times[1]
            new_lessons.append(new_lesson)

        result.append({**day, "lessons": new_lessons})
    return result


async def apply_bells_for_profile(
    schedule: List[Dict[str, Any]],
    profile_type: str,
    profile_id: str,
) -> List[Dict[str, Any]]:
    """Обёртка: определяет корпус и подменяет времена пар."""
    try:
        campus = await detect_campus(schedule, profile_type, profile_id)
        if not campus:
            return schedule
        load_bells()
        campus_bells = (_bells or {}).get(campus)
        if not campus_bells:
            logging.debug(f"[bells] нет расписания звонков для корпуса {campus}")
            return schedule
        return apply_bells(schedule, campus_bells)
    except Exception:
        logging.exception("[bells] apply_bells_for_profile failed")
        return schedule