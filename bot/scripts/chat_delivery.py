"""Распознавание подтверждённой блокировки бота в личном чате."""
from aiogram.exceptions import TelegramForbiddenError


def blocked_chat_id(error):
    if not isinstance(error, TelegramForbiddenError):
        return None
    if "bot was blocked by the user" not in error.message.casefold():
        return None
    chat = getattr(error.method, "chat_id", None)
    return chat if isinstance(chat, int) and chat > 0 else None
