"""Снимки расписания и обнаружение изменений.

Снимок — это {дата: хэш содержимого дня}. Хранится в database/schedule_snapshots.json.
Сравнение вынесено в scripts.utils, здесь — работа с хранилищем и логирование.

Важно: снимок обновляется сразу после успешной загрузки, даже если уведомление
пока отложено кулдауном. Само уведомление кладётся в очередь (scripts.notifications),
поэтому правка не теряется.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Optional

import pytz

from scripts.config import TIMEZONE
from scripts.storage import save_snapshots, schedule_snapshots
from scripts.utils import (
    ScheduleDiff, diff_day_hashes_detailed, get_day_hashes,
)


@dataclass
class ObserveResult:
    """Что дал очередной снимок расписания."""

    profile_key: str
    first_run: bool = False
    no_data: bool = False
    days: int = 0
    diff: ScheduleDiff = field(default_factory=ScheduleDiff)

    @property
    def has_changes(self) -> bool:
        return self.diff.has_changes

    @property
    def changed_dates(self):
        return self.diff.changed_dates


def today_str() -> str:
    return datetime.now(pytz.timezone(TIMEZONE)).strftime("%Y-%m-%d")


def move_snapshot(old_key: str, new_key: str) -> None:
    """Переносит снимок при смене ID профиля, чтобы не потерять историю."""
    if old_key == new_key:
        return
    old = schedule_snapshots.pop(old_key, None)
    if old is None:
        return
    schedule_snapshots[new_key] = old
    save_snapshots()
    logging.info(f"[monitor] снимок перенесён: {old_key} → {new_key}")


def observe_schedule(
    profile_key: str,
    schedule: Any,
    today: Optional[str] = None,
) -> ObserveResult:
    """Сравнивает свежее расписание со снимком и обновляет снимок.

    Возвращает результат сравнения. Первый снимок и пустой ответ уведомлений
    не порождают.
    """
    if not schedule:
        # Пустой список — валидный ответ «пар нет», но затирать снимок нельзя:
        # иначе при следующем непустом ответе потеряется факт удаления пар.
        logging.info(f"[monitor] {profile_key}: пустое расписание, снимок не меняю")
        return ObserveResult(profile_key=profile_key, no_data=True)

    new_hashes = get_day_hashes(schedule)
    if not new_hashes:
        logging.warning(f"[monitor] {profile_key}: в расписании нет валидных дат")
        return ObserveResult(profile_key=profile_key, no_data=True)

    today = today or today_str()
    last_day = max(new_hashes)
    if last_day < today:
        # Частая причина «бот не присылает уведомления»: часы машины или
        # ответ API оказались в прошлом. Явно пишем это в лог.
        logging.warning(
            f"[monitor] {profile_key}: всё расписание в прошлом "
            f"(последний день {last_day}, сегодня {today}) — "
            f"проверьте часы сервера и параметр fromDate"
        )

    old_hashes = schedule_snapshots.get(profile_key)
    result = ObserveResult(profile_key=profile_key, days=len(new_hashes))

    if old_hashes is None:
        schedule_snapshots[profile_key] = new_hashes
        save_snapshots()
        result.first_run = True
        logging.info(
            f"[monitor] {profile_key}: первичный снимок "
            f"({len(new_hashes)} дн.) — уведомлений нет"
        )
        return result

    if old_hashes == new_hashes:
        logging.debug(f"[monitor] {profile_key}: изменений нет")
        return result

    old_dates = set(old_hashes)
    new_dates = set(new_hashes)
    if not (old_dates & new_dates):
        logging.info(
            f"[monitor] {profile_key}: окно выдачи сменилось целиком "
            f"({min(old_dates)}..{max(old_dates)} → "
            f"{min(new_dates)}..{max(new_dates)}), это не правка — "
            f"уведомление не отправляю"
        )

    diff = diff_day_hashes_detailed(old_hashes, new_hashes, today)
    result.diff = diff

    # Снимок обновляем всегда, когда содержимое изменилось: даже если правка
    # касается только прошедших дней, повторно сравнивать её не нужно.
    schedule_snapshots[profile_key] = new_hashes
    save_snapshots()

    if diff.has_changes:
        logging.warning(
            f"[monitor] {profile_key}: изменения расписания — {diff.summary()}"
        )
    else:
        logging.info(
            f"[monitor] {profile_key}: хэши изменились, но затронуты только "
            f"прошедшие/вышедшие из окна дни — уведомление не нужно"
        )

    return result
