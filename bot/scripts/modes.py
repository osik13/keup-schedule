"""Режим отображения расписания: текст / таблица."""
from scripts.storage import modes_data, save_modes

MODE_TEXT = "text"
MODE_TABLE = "table"
DEFAULT_MODE = MODE_TABLE


def get_mode(chat_id: int) -> str:
    return modes_data.get(str(chat_id), DEFAULT_MODE)


def set_mode(chat_id: int, mode: str):
    modes_data[str(chat_id)] = mode
    save_modes()


def clear_mode(chat_id: int):
    if str(chat_id) in modes_data:
        modes_data.pop(str(chat_id), None)
        save_modes()