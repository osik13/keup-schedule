"""Admin commands for the ТюмКЭУП bot."""
from contextlib import closing
from datetime import datetime
from html import escape
import logging
import re
import sqlite3
from uuid import uuid4

from aiogram import F, Router
from aiogram.exceptions import ClientDecodeError, TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (InputRichBlockParagraph, InputRichBlockTable, InputRichMessage,
                           LinkPreviewOptions, Message)

from scripts.formatting import _make_cell
from scripts.schedule_automation import TYUMEN
from scripts.chat_delivery import blocked_chat_id


ADMIN_COMMANDS = (
    ("stats", "число подписчиков по группам"),
    ("ref", "создать реферальную ссылку"),
    ("allref", "статистика реферальных ссылок"),
)
REF_CODE = re.compile(r"^ref_[a-f0-9]{32}$")


class Referrals:
    def __init__(self, automation):
        self.automation = automation

    def connection(self):
        return sqlite3.connect(self.automation.path, timeout=5)

    def initialize(self):
        with closing(self.connection()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS schedule_referrals (
                    code TEXT PRIMARY KEY,
                    admin INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (admin, name)
                );
                CREATE TABLE IF NOT EXISTS schedule_ref_visits (
                    code TEXT NOT NULL,
                    user INTEGER NOT NULL,
                    started_at TEXT NOT NULL,
                    PRIMARY KEY (code, user)
                );
            """)

    def create(self, admin, name):
        code = "ref_" + uuid4().hex
        with closing(self.connection()) as db, db:
            db.execute("""
                INSERT INTO schedule_referrals VALUES (?, ?, ?, ?)
                ON CONFLICT(admin, name) DO NOTHING
            """, (code, admin, name, datetime.now(TYUMEN).isoformat(timespec="seconds")))
            return db.execute("SELECT code FROM schedule_referrals WHERE admin=? AND name=?", (admin, name)).fetchone()[0]

    def record_start(self, code, user):
        if not REF_CODE.fullmatch(code):
            return
        with closing(self.connection()) as db, db:
            db.execute("""
                INSERT OR IGNORE INTO schedule_ref_visits (code, user, started_at)
                SELECT code, ?, ? FROM schedule_referrals WHERE code=?
            """, (user, datetime.now(TYUMEN).isoformat(timespec="seconds"), code))

    def list(self):
        with closing(self.connection()) as db:
            return db.execute("""
                SELECT r.name, r.code, r.admin, r.created_at, COUNT(v.user),
                       COUNT(CASE WHEN a.notify=1 THEN 1 END)
                FROM schedule_referrals r
                LEFT JOIN schedule_ref_visits v ON v.code=r.code
                LEFT JOIN schedule_automation a ON a.chat=v.user
                GROUP BY r.code ORDER BY r.created_at DESC, r.code
            """).fetchall()


async def send_report(message, title, labels, rows):
    for start in range(0, len(rows), 30):
        chunk = rows[start:start + 30]
        cells = [[_make_cell(label, is_header=True) for label in labels]]
        cells.extend([_make_cell(str(value)) for value in row] for row in chunk)
        rich = InputRichMessage(blocks=[
            InputRichBlockParagraph(text=title),
            InputRichBlockTable(cells=cells, is_bordered=True, is_striped=True, is_compact=True),
        ])
        try:
            await message.bot.send_rich_message(chat_id=message.chat.id, rich_message=rich)
            continue
        except ClientDecodeError as error:
            if isinstance(error.data, dict) and error.data.get("ok"):
                continue
            raise
        except TelegramBadRequest:
            fallback = "\n".join(" · ".join(map(str, row)) for row in chunk)
            await message.answer(f"{title}\n\n{fallback}")


def admin_router(config, username, automation, referrals, get_schedule):
    router = Router()
    admin_ids = {int(value) for value in config["ADMIN_IDS"]}
    broadcast_key = config.get("BROADCAST_KEY") or "_sl_"

    async def authorize(message):
        if not message.from_user or message.from_user.id not in admin_ids:
            await message.answer("⛔ Недостаточно прав.")
            return False
        if message.chat.type != "private":
            await message.answer("Эта команда доступна администратору в личном чате с ботом.")
            return False
        return True

    @router.message(Command("stats"))
    async def stats(message: Message):
        if not await authorize(message):
            return
        counts = automation.group_counts()
        data = await get_schedule()
        groups = sorted(set(counts) | set(data["groups"] if data else ()))
        if not groups:
            await message.answer("Пока нет подписок на группы.")
            return
        title = f"📊 Подписчики по группам · всего {sum(counts.values())}"
        await send_report(message, title, ("ID группы", "Подписчики"), [(group, counts.get(group, 0)) for group in groups])

    @router.message(Command("ref"))
    async def ref(message: Message):
        if not await authorize(message):
            return
        _, *args = message.text.split(maxsplit=1)
        name = args[0].strip() if args else ""
        if not name or len(name) > 64:
            await message.answer("Укажите название до 64 символов, например /ref Студсовет.")
            return
        code = referrals.create(message.from_user.id, name)
        link = f"https://t.me/{username}?start={code}"
        await message.answer(f"🔗 <b>{escape(name)}</b>\n<a href=\"{link}\">{link}</a>\n\nСтатистика — /allref.",
                             parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True))

    @router.message(Command("allref"))
    async def allref(message: Message):
        if not await authorize(message):
            return
        rows = referrals.list()
        if not rows:
            await message.answer("Пока нет реферальных ссылок. Создайте первую через /ref.")
            return
        report = [(name, code, admin, datetime.fromisoformat(created).strftime("%d.%m.%Y"), visits, subscribed)
                  for name, code, admin, created, visits, subscribed in rows]
        await send_report(message, "📈 Реферальные ссылки",
                          ("Название", "ID ссылки", "Админ", "Создана", "Запуски", "Подписаны"), report)

    @router.message(F.text.regexp(r"^\s*" + re.escape(broadcast_key) + r"(?:\s|$)"))
    async def broadcast(message: Message):
        if not await authorize(message):
            return
        payload = message.text.strip()[len(broadcast_key):].strip()
        chats = automation.recipients()
        if not payload:
            await message.answer(f"✅ Тест рассылки. Получателей: {len(chats)}.\n"
                                 f"{broadcast_key} текст — отправить сообщение подписчикам.")
            return
        if len(payload) > 4096:
            await message.answer("Текст рассылки может содержать до 4096 символов.")
            return
        sent = 0
        for chat in chats:
            try:
                await automation.send_text(message.bot, chat, payload)
                sent += 1
            except TelegramAPIError as error:
                if blocked_chat_id(error) is None:
                    logging.warning("Не удалось отправить рассылку в чат %s: %s", chat, error.message)
        await message.answer(f"✅ Рассылка завершена.\nОтправлено: {sent}.\nОшибок: {len(chats) - sent}.")

    return router

