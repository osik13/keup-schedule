"""Точка входа. Запускает polling и фоновый updates_loop."""
import asyncio
import logging
from time import monotonic

from scripts.api import fetch_schedule_for_profile, save_api_cache
from scripts.bot_instance import bot, dp
from scripts.config import SCHEDULE_CHANGE_NOTIFY_COOLDOWN, TIMEZONE
from scripts.sender import is_chat_gone, safe_send_message, update_pinned_schedule
from scripts.storage import (
    drop_chat, schedule_hashes, save_hashes, save_modes, save_notes_data,
    save_notifications, save_pinned, save_refs, save_users, users_data,
)
from scripts.utils import get_schedule_hash

import handlers  # noqa: F401


_last_change_notify: dict = {}


async def cleanup_dead_chats():
    logging.info("Запущена фоновая проверка недоступных чатов...")
    dead = []
    sem = asyncio.Semaphore(10)

    async def check_chat(chat_id_str):
        async with sem:
            try:
                await bot.get_chat(int(chat_id_str))
            except Exception as e:
                if is_chat_gone(e):
                    dead.append(chat_id_str)
                else:
                    logging.warning(f"Не удалось проверить чат {chat_id_str}: {e}")

    tasks = [check_chat(cid) for cid in list(users_data.keys())]
    await asyncio.gather(*tasks)

    for chat_id_str in dead:
        drop_chat(int(chat_id_str))

    if dead:
        logging.warning(f"Удалено недоступных чатов при старте: {len(dead)}")
    else:
        logging.info("Все чаты доступны.")


async def updates_loop(stop_event: asyncio.Event):
    """Проверка изменений расписания. ТОЛЬКО ДЛЯ ГРУПП!"""
    interval = 30 * 60  # 30 минут
    logging.info(f"Запущен updates_loop (интервал {interval // 60} мин). Уведомления только для групп!")
    await asyncio.sleep(10)

    while not stop_event.is_set():
        try:
            profiles = {}
            for chat_id_str, profile in list(users_data.items()):
                # ФИЛЬТР: уведомления только для групп!
                if profile.get("type") != "group":
                    continue

                key = f"{profile['type']}/{profile['id']}"
                if key not in profiles:
                    profiles[key] = {"profile": profile, "chats": []}
                profiles[key]["chats"].append(chat_id_str)

            logging.info(f"[updates_loop] старт итерации, профилей={len(profiles)}")

            for profile_key, data in profiles.items():
                profile = data["profile"]
                chats = data["chats"]

                # use_cache=False: всегда свежие данные, чтобы точно заметить изменение
                schedule = await fetch_schedule_for_profile(profile, use_cache=False)
                if not schedule:
                    continue

                cur_hash = get_schedule_hash(schedule)
                prev_hash = schedule_hashes.get(profile_key)
                changed = bool(prev_hash and cur_hash != prev_hash)

                if changed:
                    logging.info(f"[updates_loop] {profile_key}: ИЗМЕНЕНО {prev_hash[:8]} → {cur_hash[:8]}")
                    now_mono = monotonic()
                    for chat_id_str in chats:
                        notify_key = f"{profile_key}:{chat_id_str}"
                        last_notify = _last_change_notify.get(notify_key, 0.0)
                        if now_mono - last_notify >= SCHEDULE_CHANGE_NOTIFY_COOLDOWN:
                            msg = await safe_send_message(int(chat_id_str), "🔄 Расписание изменилось!")
                            if msg:
                                _last_change_notify[notify_key] = now_mono
                                logging.info(f"[updates_loop] уведомление → {chat_id_str}")
                            else:
                                logging.error(f"[updates_loop] НЕ отправлено → {chat_id_str}")

                schedule_hashes[profile_key] = cur_hash

                for chat_id_str in chats:
                    if chat_id_str in users_data:
                        await update_pinned_schedule(int(chat_id_str), profile)

            save_hashes()
            save_notifications()
        except Exception:
            logging.exception("Ошибка в updates_loop")
        await asyncio.sleep(interval)


async def main():
    stop_event = asyncio.Event()

    logging.info(f"Бот запущен. Часовой пояс: {TIMEZONE}.")
    logging.info(f"Подписано чатов: {len(users_data)}")

    cleanup_task = asyncio.create_task(cleanup_dead_chats())
    updates_task = asyncio.create_task(updates_loop(stop_event))

    tasks = [cleanup_task, updates_task]

    try:
        try:
            await bot.delete_webhook(drop_pending_updates=False)
        except Exception:
            logging.exception("Не удалось снять webhook (не критично).")

        await dp.start_polling(bot, skip_updates=True)
    except Exception:
        logging.exception("Ошибка в polling'е.")
    finally:
        logging.info("Инициализация завершения фоновых задач...")
        stop_event.set()
        for t in tasks:
            t.cancel()
        await asyncio.sleep(1)

        try:
            save_users()
            save_hashes()
            save_notes_data()
            save_pinned()
            save_notifications()
            save_modes()
            save_api_cache()
            save_refs()
        except Exception:
            logging.exception("Ошибка при сохранении данных.")
        try:
            await bot.session.close()
        except Exception:
            try:
                await bot.close()
            except Exception:
                pass
        logging.info("Бот корректно завершил работу.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Бот остановлен (KeyboardInterrupt).")
    except Exception:
        logging.exception("Неожиданная ошибка при старте.")