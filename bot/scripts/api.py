"""HTTP-клиент к API расписания (rasp.tktts.ru) + кэши."""
import json
import logging
import re
from time import time as _now_time
from typing import Any, Dict, List, Optional

import aiohttp

from scripts.config import OWN_API_BASE, API_CACHE_FILE, DATABASE_DIR
from scripts.utils import _CAMPUS_ALIASES

GROUPS_PER_PAGE = 8
PEOPLE_PAGE_SIZE = 8
_CACHE_TTL = 300
_SCHEDULE_CACHE_LIMIT = 500
_FAILURE_COOLDOWN = 60

KIND_TO_PROFILE_TYPE = {"teachers": "teacher", "auditories": "auditory"}
KIND_TITLES = {"teachers": "👨‍🏫 Преподаватели", "auditories": "🚪 Кабинеты"}

_CAMPUS_TAG_RE = re.compile(r"\s*\(([^)]+)\)\s*$")


# ================== ДИСКОВЫЙ КЭШ ==================

def _empty_disk_cache() -> Dict[str, Any]:
    return {
        "groups": {"data": None, "ts": 0.0},
        "teachers": {"data": None, "ts": 0.0},
        "auditories": {"data": None, "ts": 0.0},
        "schedules": {},
    }


_disk_cache: Dict[str, Any] = _empty_disk_cache()
_disk_cache_dirty = False
_last_failure_ts: Dict[str, float] = {}


def _load_disk_cache() -> None:
    global _disk_cache
    if not API_CACHE_FILE.exists():
        return
    try:
        with open(API_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return
        for k in ("groups", "teachers", "auditories"):
            entry = data.get(k)
            if isinstance(entry, dict):
                _disk_cache[k] = {
                    "data": entry.get("data"),
                    "ts": float(entry.get("ts", 0.0) or 0.0),
                }
        schedules = data.get("schedules")
        if isinstance(schedules, dict):
            clean: Dict[str, Any] = {}
            for key, entry in schedules.items():
                if isinstance(entry, dict) and "data" in entry:
                    clean[key] = {
                        "data": entry.get("data"),
                        "ts": float(entry.get("ts", 0.0) or 0.0),
                    }
            _disk_cache["schedules"] = clean
        logging.info(f"[api] кэш загружен: расписаний={len(_disk_cache['schedules'])}")
    except Exception:
        logging.exception("[api] не удалось загрузить api_cache.json")
        _disk_cache = _empty_disk_cache()


def _save_disk_cache() -> None:
    global _disk_cache_dirty
    try:
        DATABASE_DIR.mkdir(parents=True, exist_ok=True)
        schedules = _disk_cache.get("schedules") or {}
        if len(schedules) > _SCHEDULE_CACHE_LIMIT:
            items = sorted(schedules.items(), key=lambda kv: kv[1].get("ts", 0.0))
            cutoff = len(items) - _SCHEDULE_CACHE_LIMIT
            for key, _ in items[:cutoff]:
                schedules.pop(key, None)
        with open(API_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(_disk_cache, f, ensure_ascii=False)
        _disk_cache_dirty = False
    except Exception:
        logging.exception("[api] не удалось сохранить api_cache.json")


def save_api_cache() -> None:
    if _disk_cache_dirty:
        _save_disk_cache()


def _mark_dirty() -> None:
    global _disk_cache_dirty
    _disk_cache_dirty = True


_load_disk_cache()


# ================== АДАПТЕР ПОД ТВОЙ JSON ==================

def _adapt_new_schedule(raw: Any) -> Optional[List[Dict[str, Any]]]:
    if raw is None:
        return None
    if isinstance(raw, dict):
        if "lessons" not in raw:
            return None
        items = raw.get("lessons") or []
    elif isinstance(raw, list):
        items = raw
    else:
        return None

    days_map: Dict[str, Dict[int, Dict[str, Any]]] = {}

    for item in items:
        if not isinstance(item, dict):
            continue
        date = item.get("date")
        if not date:
            continue
        call = item.get("call") or {}
        number = call.get("time")
        if number is None:
            continue

        if date not in days_map:
            days_map[date] = {}
        if number not in days_map[date]:
            days_map[date][number] = {
                "number": number,
                "name": item.get("subject", "—"),
                "time_start": call.get("timeStart", ""),
                "time_end": call.get("timeEnd", ""),
                "week": item.get("week"),
                "teachers": [],
                "auditories": [],
                "subgroups": [],
                "teacher": None,   # <-- ДОБАВЛЕНО
                "auditory": None,  # <-- ДОБАВЛЕНО
            }
        lesson = days_map[date][number]

        # --- ПАРСИМ МАССИВ "teachers" ---
        teachers_list = []
        raw_teachers = item.get("teachers")
        if isinstance(raw_teachers, list):
            for t in raw_teachers:
                if isinstance(t, dict) and t.get("name"):
                    teachers_list.append({"name": t["name"]})
        elif isinstance(item.get("teacher"), dict):
            teachers_list.append({"name": item["teacher"].get("name", "")})

        # --- ПАРСИМ МАССИВ "auditories" ---
        auds_list = []
        for a in (item.get("auditories") or []):
            if isinstance(a, dict) and a.get("name"):
                auds_list.append({"name": a["name"]})

        subgroup = item.get("subgroup")

        if subgroup is not None and subgroup > 0:
            lesson["subgroups"].append({
                "number": subgroup,
                "teachers": teachers_list,
                "auditories": auds_list,
                "teacher": teachers_list[0] if teachers_list else None,     # <-- ДОБАВЛЕНО
                "auditory": auds_list[0] if auds_list else None,            # <-- ДОБАВЛЕНО
            })
        else:
            lesson["teachers"] = teachers_list
            lesson["auditories"] = auds_list
            # Дублируем первого препода и кабинет для таблицы
            lesson["teacher"] = teachers_list[0] if teachers_list else None    # <-- ДОБАВЛЕНО
            lesson["auditory"] = auds_list[0] if auds_list else None           # <-- ДОБАВЛЕНО

    result: List[Dict[str, Any]] = []
    for date in sorted(days_map.keys()):
        lessons = sorted(days_map[date].values(), key=lambda l: l["number"])
        result.append({"date": date, "lessons": lessons})
    return result


# ================== ЗАПРОСЫ ==================

async def fetch_schedule(
    profile_type: str,
    profile_id: str,
    from_date: Optional[str] = None,
    use_cache: bool = True,
) -> Optional[List[Dict[str, Any]]]:
    if profile_type == "group":
        path = f"/api/group/{profile_id}"
    elif profile_type == "teacher":
        path = f"/api/teacher/{profile_id}"
    elif profile_type == "auditory":
        path = f"/api/auditory/{profile_id}"
    else:
        return None

    url = f"{OWN_API_BASE}{path}?timetable=true"
    if from_date:
        url += f"&fromDate={from_date}"

    key = f"{profile_type}:{profile_id}"
    if from_date:
        key += f"@{from_date}"

    entry = _disk_cache["schedules"].get(key) or {}
    cached = entry.get("data")

    if use_cache:
        last_fail = _last_failure_ts.get(key, 0.0)
        if cached is not None and (_now_time() - last_fail) < _FAILURE_COOLDOWN:
            return cached

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=15) as resp:
                if resp.status != 200:
                    _last_failure_ts[key] = _now_time()
                    return cached if use_cache else None
                raw = await resp.json()
    except Exception as e:
        logging.error(f"Request to {url} failed: {e}")
        _last_failure_ts[key] = _now_time()
        return cached if use_cache else None

    adapted = _adapt_new_schedule(raw)
    if adapted is None:
        _last_failure_ts[key] = _now_time()
        return cached if use_cache else None

    _last_failure_ts.pop(key, None)
    _disk_cache["schedules"][key] = {"data": adapted, "ts": _now_time()}
    _mark_dirty()
    _save_disk_cache()
    return adapted


async def get_groups_from_api() -> Optional[List[Dict[str, str]]]:
    url = f"{OWN_API_BASE}/api/group"
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, timeout=15) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if isinstance(data, list):
                        return data
    except Exception:
        pass
    return None


async def fetch_people_list(kind: str) -> Optional[List[Dict[str, str]]]:
    endpoint_kind = "teacher" if kind == "teachers" else "auditory"
    url = f"{OWN_API_BASE}/api/{endpoint_kind}"
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, timeout=15) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if isinstance(data, list):
                        return data
    except Exception:
        pass
    return None


async def get_groups_cached(force: bool = False) -> Optional[List[Dict[str, str]]]:
    entry = _disk_cache.get("groups") or {}
    cached = entry.get("data")
    ts = float(entry.get("ts", 0.0) or 0.0)
    if not force and cached and (_now_time() - ts) < _CACHE_TTL:
        return cached
    groups = await get_groups_from_api()
    if groups:
        _disk_cache["groups"] = {"data": groups, "ts": _now_time()}
        _mark_dirty()
        _save_disk_cache()
        return groups
    return cached


async def get_people_cached(kind: str, force: bool = False) -> Optional[List[Dict[str, str]]]:
    entry = _disk_cache.get(kind) or {}
    cached = entry.get("data")
    ts = float(entry.get("ts", 0.0) or 0.0)
    if not force and cached and (_now_time() - ts) < _CACHE_TTL:
        return cached
    data = await fetch_people_list(kind)
    if data:
        _disk_cache[kind] = {"data": data, "ts": _now_time()}
        _mark_dirty()
        _save_disk_cache()
        return data
    return cached


def strip_campus_suffix(name: str) -> str:
    name = (name or "").strip()
    m = _CAMPUS_TAG_RE.search(name)
    if not m:
        return name
    tag = m.group(1).strip().upper()
    if tag in _CAMPUS_ALIASES:
        return name[:m.start()].strip()
    return name


async def resolve_profile_id(profile: dict) -> Optional[str]:
    return str(profile.get("id", ""))


async def fetch_schedule_for_profile(
    profile: dict,
    use_cache: bool = True,
) -> Optional[List[Dict[str, Any]]]:
    pid = await resolve_profile_id(profile)
    if not pid:
        return None
    return await fetch_schedule(profile["type"], pid, use_cache=use_cache)