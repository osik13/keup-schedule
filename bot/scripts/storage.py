"""JSON-хранилище и все глобальные структуры данных."""
import json
import logging
from pathlib import Path
from typing import Any, Dict

from scripts.config import (
    USERS_FILE, SCHEDULE_HASH_FILE, NOTES_FILE, PINNED_FILE,
    NOTIFICATIONS_FILE, MODES_FILE, FULL_NAMES_FILE, REFS_FILE,
)


def _ensure_json_file(path: Path, default: Any):
    if not path.exists():
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(default, f, ensure_ascii=False, indent=2)
            logging.info(f"Создан новый файл: {path}")
        except Exception:
            logging.exception(f"Не удалось создать файл {path}")


for _p, _d in (
    (USERS_FILE, {}),
    (SCHEDULE_HASH_FILE, {}),
    (NOTES_FILE, {}),
    (PINNED_FILE, {}),
    (NOTIFICATIONS_FILE, {}),
    (MODES_FILE, {}),
    (FULL_NAMES_FILE, {}),
    (REFS_FILE, {}),
):
    _ensure_json_file(_p, _d)


def load_json(path: Path, default: Any):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        logging.exception(f"Ошибка загрузки {path}, дефолт.")
        return default


def save_json_safely(path: Path, data: Any):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        logging.exception(f"Не удалось сохранить {path}.")


users_data: Dict[str, Dict[str, str]] = load_json(USERS_FILE, {})
notes_data: Dict[str, Dict[str, Dict[str, Any]]] = load_json(NOTES_FILE, {})
pinned_data: Dict[str, Dict[str, Any]] = load_json(PINNED_FILE, {})
notifications_data: Dict[str, Dict[str, str]] = load_json(NOTIFICATIONS_FILE, {})
modes_data: Dict[str, str] = load_json(MODES_FILE, {})
schedule_hashes: Dict[str, str] = load_json(SCHEDULE_HASH_FILE, {})
full_names_data: Dict[str, str] = load_json(FULL_NAMES_FILE, {})
refs_data: Dict[str, Dict[str, Any]] = load_json(REFS_FILE, {})


def save_users():
    save_json_safely(USERS_FILE, users_data)


def save_hashes():
    save_json_safely(SCHEDULE_HASH_FILE, schedule_hashes)


def save_notes_data():
    save_json_safely(NOTES_FILE, notes_data)


def save_pinned():
    save_json_safely(PINNED_FILE, pinned_data)


def save_notifications():
    save_json_safely(NOTIFICATIONS_FILE, notifications_data)


def save_modes():
    save_json_safely(MODES_FILE, modes_data)


def save_full_names():
    save_json_safely(FULL_NAMES_FILE, full_names_data)


def save_refs():
    save_json_safely(REFS_FILE, refs_data)


def drop_chat(chat_id: int):
    key = str(chat_id)
    changed = False
    if key in users_data:
        users_data.pop(key, None)
        changed = True
    if key in pinned_data:
        pinned_data.pop(key, None)
        changed = True
    if key in notifications_data:
        notifications_data.pop(key, None)
        changed = True
    if key in modes_data:
        modes_data.pop(key, None)
        changed = True
    if changed:
        save_users()
        save_pinned()
        save_notifications()
        save_modes()
        logging.warning(f"Чат {chat_id} удалён из хранилищ (недоступен).")