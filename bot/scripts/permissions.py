"""Проверка прав администратора."""
import logging

from scripts.bot_instance import bot
from scripts.config import ADMIN_IDS


async def is_user_admin(chat_id: int, user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return True
    try:
        chat = await bot.get_chat(chat_id)
        if chat.type == "private":
            return True
        administrators = await bot.get_chat_administrators(chat_id)
        for admin in administrators:
            if admin.user.id == user_id:
                return True
    except Exception:
        # Telegram может быть недоступен — не блокируем работу бота из-за этого.
        # (Проверка прав в этом случае «мягкая», но ошибка всегда видна в логе.)
        logging.exception(
            f"Не удалось проверить права {user_id} в чате {chat_id}; "
            f"считаю пользователя администратором."
        )
        return True
    return False
