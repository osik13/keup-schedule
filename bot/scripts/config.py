"""Загрузка конфигурации и путей проекта."""
import json
import logging
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_DIR = BASE_DIR / "settings"
DATABASE_DIR = BASE_DIR / "database"

CONFIG_PATH = SETTINGS_DIR / "config.json"
USERS_FILE = DATABASE_DIR / "users.json"
SCHEDULE_HASH_FILE = DATABASE_DIR / "schedule_hashes.json"
NOTES_FILE = DATABASE_DIR / "notes.json"
PINNED_FILE = DATABASE_DIR / "pinned.json"
NOTIFICATIONS_FILE = DATABASE_DIR / "notifications.json"
MODES_FILE = DATABASE_DIR / "modes.json"
API_CACHE_FILE = DATABASE_DIR / "api_cache.json"
FULL_NAMES_FILE = DATABASE_DIR / "full_names.json"
REFS_FILE = DATABASE_DIR / "refs.json"

SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_DIR.mkdir(parents=True, exist_ok=True)

if not CONFIG_PATH.exists():
    logging.critical(f"Не найден файл конфигурации: {CONFIG_PATH}")
    raise SystemExit(1)

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    config = json.load(f)

BOT_TOKEN = config["BOT_TOKEN"]
TIMEZONE = config.get("TIMEZONE", "Asia/Yekaterinburg")
OWN_API_BASE = config.get("OWN_API_BASE", "https://rasp.tktts.ru")
SCHEDULE_CHANGE_NOTIFY_COOLDOWN = int(config.get("SCHEDULE_CHANGE_NOTIFY_COOLDOWN", 60))

ADMIN_IDS = [int(x) for x in config.get("ADMIN_IDS", [])]
BROADCAST_KEY = config.get("BROADCAST_KEY", "_sl_")

if not BOT_TOKEN:
    logging.critical("В settings/config.json должен быть BOT_TOKEN.")
    raise SystemExit(1)