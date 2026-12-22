"""Автоудаление сервисных сообщений Telegram.

Когда бот закрепляет расписание, Telegram создаёт в чате сервисное
сообщение «X закрепил(а) сообщение». Оно приходит нам как Message
с непустым полем `pinned_message`. Удаляем его, чтобы чат не засорялся.

Бот должен иметь право «Удалять сообщения» в группе.
"""
import logging

from aiogram import F, types

from scripts.bot_instance import dp


@dp.message(F.pinned_message)
async def cleanup_pin_service(message: types.Message):
    """Удаляем сервисные сообщения о закрепе."""
    try:
        await message.delete()
        logging.debug(
            f"Удалено сервисное сообщение о закрепе в чате {message.chat.id}"
        )
    except Exception as e:
        # Если нет прав — молча пропускаем (в личке таких сообщений нет).
        logging.debug(
            f"Не удалось удалить сервисное сообщение о закрепе "
            f"в чате {message.chat.id}: {e}"
        )