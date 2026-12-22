"""Админские хендлеры: /stats, /check, /subs, /ref, /allref и секретная рассылка."""
import logging
import re
from datetime import datetime
from io import BytesIO

from aiogram import F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import BufferedInputFile

from scripts.admin_tools import (
    broadcast_to_all, build_group_stats_rich, build_refs_rich,
)
from scripts.api import fetch_schedule_for_profile
from scripts.bot_instance import bot, dp
from scripts.config import ADMIN_IDS, BROADCAST_KEY
from scripts.permissions import is_user_admin
from scripts.storage import (
    refs_data, save_hashes, save_refs, schedule_hashes, users_data,
)
from scripts.utils import get_schedule_hash


@dp.message(Command("stats"))
async def cmd_stats(message: types.Message):
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Недостаточно прав.")
        return
    rich = await build_group_stats_rich()
    try:
        await bot.send_rich_message(chat_id=message.chat.id, rich_message=rich)
    except TelegramBadRequest as e:
        logging.exception(f"/stats: не удалось отправить: {e}")
        await message.answer("❌ Не удалось отправить статистику.")


@dp.message(Command("subs"))
async def cmd_subs(message: types.Message):
    """Показывает, в каких чатах бот подписан на профиль."""
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Недостаточно прав.")
        return

    if not users_data:
        await message.answer("Нет подписок.")
        return

    lines = ["<b>Куда бот шлёт уведомления:</b>"]
    for cid, p in users_data.items():
        lines.append(f"Чат <code>{cid}</code> → {p['type']}/{p['id']}")

    await message.answer("\n".join(lines))


@dp.message(Command("check"))
async def cmd_check(message: types.Message):
    """
    /check               — текущий профиль чата
    /check group:61      — указанный профиль
    Сравнивает с schedule_hashes и принудительно обновляет.
    """
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Недостаточно прав.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        chat_id_str = str(message.chat.id)
        if chat_id_str not in users_data:
            await message.answer(
                "❌ Укажите профиль: `/check group:61` или сохраните профиль в чате."
            )
            return
        profile = users_data[chat_id_str]
    else:
        arg = parts[1].strip()
        if ":" not in arg:
            await message.answer("❌ Формат: `/check group:61`")
            return
        ptype, pid = arg.split(":", 1)
        profile = {"type": ptype, "id": pid}

    # use_cache=False: принудительно идем на сайт
    schedule = await fetch_schedule_for_profile(profile, use_cache=False)
    if schedule is None:
        await message.answer("❌ API недоступен.")
        return

    key = f"{profile['type']}/{profile['id']}"
    cur_hash = get_schedule_hash(schedule)
    prev_hash = schedule_hashes.get(key)
    days = len(schedule)
    lessons = sum(len(d.get("lessons", [])) for d in schedule)

    if prev_hash is None:
        schedule_hashes[key] = cur_hash
        save_hashes()
        await message.answer(
            f"🛰️ АПИ доступен: {days} дн., {lessons} пар.\n"
            f"✅ Первая проверка, хэш сохранён.\n"
            f"Профиль: {key}"
        )
        return

    if cur_hash == prev_hash:
        await message.answer(
            f"🛰️ АПИ доступен: {days} дн., {lessons} пар.\n"
            f"✅ Изменений нет.\n"
            f"Профиль: {key}"
        )
        return

    # Есть изменение!
    schedule_hashes[key] = cur_hash
    save_hashes()

    await message.answer(
        f"🛰️ АПИ доступен: {days} дн., {lessons} пар.\n"
        f"🔄 РАСПИСАНИЕ ИЗМЕНИЛОСЬ!\n"
        f"Было: `{prev_hash[:8]}` → Стало: `{cur_hash[:8]}`\n"
        f"Профиль: {key}"
    )

    # Рассылаем остальным (если это группа)
    if profile.get("type") == "group":
        sent_to = []
        for cid, p in list(users_data.items()):
            if f"{p.get('type')}/{p.get('id')}" == key and str(cid) != str(message.chat.id):
                try:
                    await bot.send_message(int(cid), "🔄 Расписание изменилось!")
                    sent_to.append(cid)
                except Exception:
                    pass

        if sent_to:
            await message.answer(f"Уведомление отправлено в чаты: `{', '.join(sent_to)}`")


# ---------- Реферальные ссылки ----------

REF_CODE_RE = re.compile(r"[^a-zA-Z0-9_-]")


@dp.message(Command("ref"))
async def cmd_ref(message: types.Message):
    """Создаёт (или показывает) реферальную ссылку с QR-кодом."""
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Недостаточно прав.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "📝 <b>Использование:</b> <code>/ref &lt;название&gt;</code>\n\n"
            "Примеры:\n"
            "• <code>/ref иван</code>\n"
            "• <code>/ref канал_ис21</code>\n\n"
            "Будет создана ссылка вида\n"
            "<code>https://t.me/&lt;бот&gt;?start=&lt;код&gt;</code>\n"
            "и QR-код для неё.\n\n"
            "Все рефки: /allref"
        )
        return

    raw_name = parts[1].strip()
    if len(raw_name) > 64:
        await message.answer("❌ Название слишком длинное (макс. 64 символа).")
        return

    ref_code = REF_CODE_RE.sub("_", raw_name)
    if not ref_code or ref_code.strip("_") == "":
        await message.answer("❌ Некорректное название — используйте буквы/цифры/_-.")
        return
    if len(ref_code) > 64:
        ref_code = ref_code[:64]

    is_new = ref_code not in refs_data
    if is_new:
        refs_data[ref_code] = {
            "name": raw_name,
            "users": [],
            "created_at": datetime.now().isoformat(),
        }
        save_refs()
        logging.info(f"[ref] создана '{ref_code}' (name={raw_name!r})")
    else:
        # На случай старого формата без поля users
        refs_data[ref_code].setdefault("users", [])
        refs_data[ref_code].setdefault("name", raw_name)

    try:
        me = await bot.get_me()
        bot_username = me.username or ""
    except Exception:
        bot_username = ""

    if bot_username:
        link = f"https://t.me/{bot_username}?start={ref_code}"
    else:
        link = f"(не удалось получить username бота) ?start={ref_code}"

    count = len(refs_data[ref_code].get("users", []))
    caption = (
        f"{'✅ Создана' if is_new else 'ℹ️ Уже существует'} реферальная ссылка\n\n"
        f"📛 Название: <b>{raw_name}</b>\n"
        f"🔑 Код: <code>{ref_code}</code>\n"
        f"🔗 Ссылка: {link}\n"
        f"👥 Уникальных переходов: <b>{count}</b>"
    )

    # --- QR-код ---
    if bot_username:
        try:
            import qrcode
            qr = qrcode.QRCode(box_size=8, border=2)
            qr.add_data(link)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buf = BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            photo = BufferedInputFile(buf.getvalue(), filename=f"qr_{ref_code}.png")
            await message.answer_photo(photo, caption=caption)
            return
        except Exception:
            logging.exception(f"[ref] не удалось сгенерировать QR для {ref_code}")

    await message.answer(caption + "\n\n⚠️ QR-код не сгенерирован (проверьте лог).")


@dp.message(Command("allref"))
async def cmd_all_ref(message: types.Message):
    """Показывает таблицу всех реферальных ссылок."""
    if not await is_user_admin(message.chat.id, message.from_user.id):
        await message.answer("⛔ Недостаточно прав.")
        return

    rich = build_refs_rich()
    try:
        await bot.send_rich_message(chat_id=message.chat.id, rich_message=rich)
        return
    except Exception:
        logging.exception("/allref: не удалось отправить rich — фолбэк в текст")

    # Фолбэк: обычный текст
    if not refs_data:
        await message.answer("📊 Реферальных ссылок пока нет.")
        return
    lines = ["📊 <b>Реферальные ссылки:</b>\n"]
    sorted_items = sorted(
        refs_data.items(),
        key=lambda kv: (-len(kv[1].get("users", [])), kv[0]),
    )
    for code, data in sorted_items:
        lines.append(
            f"• <b>{data.get('name') or code}</b> "
            f"(<code>{code}</code>) — {len(data.get('users', []))} чел."
        )
    await message.answer("\n".join(lines))


# ---------- Секретная рассылка ----------
def _is_secret_broadcast(message: types.Message) -> bool:
    if message.from_user is None:
        return False
    if not ADMIN_IDS:
        return False
    if message.from_user.id not in ADMIN_IDS:
        return False
    text = (message.text or "").strip()
    if not text:
        return False
    return text.startswith(BROADCAST_KEY)


@dp.message(_is_secret_broadcast, F.text)
async def secret_broadcast(message: types.Message):
    text = (message.text or "").strip()
    payload = text[len(BROADCAST_KEY):].strip()
    if not payload:
        return
    logging.info(f"Секретная рассылка от {message.from_user.id}: {payload[:60]!r}")
    result = await broadcast_to_all(payload)
    try:
        await message.answer(
            f"✅ Рассылка завершена.\n"
            f"Отправлено: <b>{result['sent']}</b>\n"
            f"Ошибок: <b>{result['failed']}</b>"
        )
    except Exception:
        pass