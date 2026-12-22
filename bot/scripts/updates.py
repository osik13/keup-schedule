"""Актуализация расписания: загрузка, сравнение со снимком, уведомления.

Единая точка, которую используют и фоновый цикл (bot.updates_loop), и
хендлеры по запросу пользователя. За счёт этого кэш обновляется не только
по таймеру: любой запрос расписания сразу тянет свежие данные, сравнивает
их со снимком и, если что-то изменилось, рассылает уведомления.

`fetch_schedule` возвращает None при ошибке API и [] при валидном пустом
ответе. Здесь эти случаи различаются.
"""
import logging
from typing import Any, Dict, List, Optional, Tuple

from scripts.api import fetch_schedule, resolve_profile_id
from scripts.monitor import ObserveResult, move_snapshot, observe_schedule
from scripts.notifications import flush_pending, notify_change
from scripts.storage import save_users, users_data


PROFILE_TYPES = ("group", "teacher", "auditory")


def snapshot_key(profile_type: str, profile_id: Any) -> str:
    return f"{profile_type}/{profile_id}"


def chats_for_profile(profile_type: str, profile_id: Any) -> List[int]:
    """Все чаты, подписанные на профиль."""
    target_id = str(profile_id)
    result: List[int] = []
    for chat_key, entry in list(users_data.items()):
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != profile_type:
            continue
        if str(entry.get("id")) != target_id:
            continue
        try:
            result.append(int(chat_key))
        except (TypeError, ValueError):
            continue
    return result


def _apply_resolved_id(
    profile: Dict[str, Any],
    profile_type: str,
    saved_id: str,
    resolved_id: str,
) -> None:
    """Обновляет ID профиля во всех чатах и переносит снимок."""
    if resolved_id == saved_id:
        profile["id"] = resolved_id
        return

    old_key = snapshot_key(profile_type, saved_id)
    new_key = snapshot_key(profile_type, resolved_id)
    logging.info(
        f"[updates] {old_key}: ID изменился {saved_id} → {resolved_id}, "
        f"переношу снимок"
    )
    move_snapshot(old_key, new_key)
    try:
        from scripts.notes import move_occurrences
        move_occurrences(old_key, new_key)
    except Exception:
        logging.exception("[updates] не удалось перенести накопленные пары")

    updated = 0
    for entry in users_data.values():
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != profile_type:
            continue
        if str(entry.get("id")) != saved_id:
            continue
        entry["id"] = resolved_id
        updated += 1
    profile["id"] = resolved_id
    if updated:
        save_users()
    logging.info(f"[updates] {new_key}: обновлён ID у {updated} чат(ов)")


async def _refresh(
    profile: Dict[str, Any],
    *,
    force: bool,
    max_age: Optional[float],
    source_chat: Optional[int],
    reason: str,
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[ObserveResult], Optional[str]]:
    """Общая реализация refresh_profile/check_profile_now."""
    if not isinstance(profile, dict):
        logging.warning(f"[updates] некорректный профиль: {profile!r}")
        return None, None, None

    profile_type = profile.get("type")
    saved_id = str(profile.get("id") or "")
    if profile_type not in PROFILE_TYPES or not saved_id:
        logging.warning(f"[updates] некорректный профиль: {profile!r}")
        return None, None, None

    try:
        resolved_id = await resolve_profile_id(profile)
    except Exception:
        logging.exception(
            f"[updates] {profile_type}/{saved_id}: ошибка поиска ID в API"
        )
        return None, None, None
    if not resolved_id:
        logging.warning(
            f"[updates] {profile_type}/{saved_id} не найден в API, пропускаю"
        )
        return None, None, None
    resolved_id = str(resolved_id)

    _apply_resolved_id(profile, profile_type, saved_id, resolved_id)
    key = snapshot_key(profile_type, resolved_id)

    schedule = await fetch_schedule(
        profile_type,
        resolved_id,
        force=force,
        max_age=max_age,
        reason=reason,
    )

    chat_ids = chats_for_profile(profile_type, resolved_id)
    if schedule is None:
        logging.warning(
            f"[updates] {key}: расписание не получено ({reason or 'без причины'})"
        )
        # Даже если API недоступен, отложенные уведомления стоит дослать.
        await flush_pending(chat_ids)
        return None, None, key

    # Копим пары предметов: заметки «через N пар» должны считать и те пары,
    # которые уже вышли из окна выдачи API.
    try:
        from scripts.notes import remember_schedule_slots
        remember_schedule_slots(key, schedule)
    except Exception:
        logging.exception(f"[updates] {key}: не удалось запомнить пары предметов")

    result = observe_schedule(key, schedule)

    if result.has_changes:
        logging.warning(
            f"[updates] {key}: источник={reason or '—'}, "
            f"чатов подписано={len(chat_ids)}, изменения: {result.diff.summary()}"
        )
        await notify_change(
            chat_ids,
            result.changed_dates,
            profile_key=key,
            exclude_chat=source_chat,
        )
    else:
        # Правок нет, но могли остаться уведомления с прошлого прохода.
        await flush_pending(chat_ids)

    return schedule, result, key


async def refresh_profile(
    profile: Dict[str, Any],
    *,
    force: bool = False,
    max_age: Optional[float] = None,
    source_chat: Optional[int] = None,
    reason: str = "",
) -> Optional[List[Dict[str, Any]]]:
    """Загружает свежее расписание профиля и рассылает уведомления об изменениях.

    force=True — обновить кэш прямо сейчас (запрос пользователя).
    max_age — не ходить в API, если кэш моложе N секунд (для необязательных
    фоновых чтений вроде инлайн-режима).
    source_chat — чат, инициировавший запрос: ему отдельное уведомление не шлём.
    """
    schedule, _, _ = await _refresh(
        profile,
        force=force,
        max_age=max_age,
        source_chat=source_chat,
        reason=reason,
    )
    return schedule


async def check_profile_now(
    profile: Dict[str, Any],
    *,
    source_chat: Optional[int] = None,
    reason: str = "проверка",
) -> Dict[str, Any]:
    """Принудительная проверка (для админской команды /check).

    Возвращает подробности: расписание, результат сравнения со снимком и
    количество дней/пар.
    """
    schedule, result, key = await _refresh(
        profile,
        force=True,
        max_age=None,
        source_chat=source_chat,
        reason=reason,
    )
    if schedule is None:
        return {"ok": False, "profile_key": key, "result": result}

    lessons = 0
    for day in schedule:
        if isinstance(day, dict):
            day_lessons = day.get("lessons")
            if isinstance(day_lessons, list):
                lessons += len(day_lessons)

    return {
        "ok": True,
        "profile_key": key,
        "result": result,
        "schedule": schedule,
        "days": len(schedule),
        "lessons": lessons,
    }
