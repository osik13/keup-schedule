"""Persisted schedule alerts and chat pins for the ТюмКЭУП bot."""
import asyncio
from collections import defaultdict
from contextlib import closing
from datetime import datetime, time, timedelta, timezone
import json
import logging
import sqlite3

from aiogram.exceptions import ClientDecodeError, TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from scripts.chat_delivery import blocked_chat_id

TYUMEN = timezone(timedelta(hours=5), "Тюмень")


def snapshot(data, group, previous=None):
    """Keep earlier rows when a partial publication only provides corrections."""
    today = data["today"]
    result = {day: rows for day, rows in (previous or {}).items() if day >= today}
    for day in data["days"]:
        lessons = day["groups"].get(group)
        if lessons is None:
            continue
        by_pair = defaultdict(list)
        for item in lessons:
            row = ["", "", True, []] if item["cancelled"] else [
                item["subject"], item["room"], False, item.get("times") or [],
            ]
            by_pair[str(item["number"])].append(row)
        updated = {number: sorted(rows) for number, rows in by_pair.items()}
        if not day["has_document"]:
            updated = {**result.get(day["date"], {}), **updated}
        result[day["date"]] = updated
    return result


def short_day(value):
    return datetime.fromisoformat(value).strftime("%d.%m")


def room_change(before, after):
    previous = before or "—"
    current = after or "—"
    prefix, _, suffix = previous.partition(" ")
    new_prefix, _, new_suffix = current.partition(" ")
    if prefix == new_prefix and suffix and new_suffix:
        current = new_suffix
    return f"{previous} → {current}"


def lesson_name(row):
    subject, room, cancelled, _ = row
    if cancelled:
        return "отменена"
    return " · ".join(filter(None, (subject, room)))


def pair_change(before, after):
    if not after:
        return "убрана из расписания"
    if all(row[2] for row in after):
        return "отменена"
    if not before or all(row[2] for row in before):
        status = "добавлена" if not before else "состоится"
        return status + " · " + " / ".join(map(lesson_name, after))
    if len(before) != 1 or len(after) != 1:
        return "обновлена · " + " / ".join(map(lesson_name, after))
    old, new = before[0], after[0]
    changes = []
    if old[0] != new[0]:
        changes.append(f"{old[0]} → {new[0]}")
    if old[1] != new[1]:
        changes.append(room_change(old[1], new[1]))
    if old[3] != new[3]:
        changes.append(f"{', '.join(old[3]) or '—'} → {', '.join(new[3]) or '—'}")
    return "; ".join(changes) or "обновлена"


def changes_since(previous, current):
    lines = []
    for day, pairs in sorted(current.items()):
        if day not in previous:
            if any(not row[2] for rows in pairs.values() for row in rows):
                lines.append(f"{short_day(day)} · опубликовано расписание")
            continue
        original = previous[day]
        for number in sorted(original.keys() | pairs.keys(), key=int):
            before, after = original.get(number, []), pairs.get(number, [])
            if before != after:
                change = pair_change(before, after)
                delimiter = " " if change in {"отменена", "убрана из расписания"} else ": "
                lines.append(f"{short_day(day)} · {number}-я пара{delimiter}{change}")
    return lines


def pin_day(data, group, now):
    """Today's active schedule until its last pair ends, then only tomorrow."""
    today = now.date().isoformat()
    tomorrow = (now.date() + timedelta(days=1)).isoformat()

    def active(day):
        if not day["has_document"]:
            return []
        return [item for item in day["groups"].get(group, []) if not item["cancelled"]]

    upcoming = None
    for index, day in enumerate(data["days"]):
        lessons = active(day)
        if not lessons:
            continue
        if day["date"] == today:
            ends = []
            for item in lessons:
                try:
                    ends.append(time.fromisoformat(item["times"][-1].split("–")[-1]))
                except (KeyError, IndexError, ValueError):
                    # An unknown bell time cannot prove the last class ended.
                    return index
            if now.time() < max(ends):
                return index
        if day["date"] == tomorrow:
            upcoming = index
    return upcoming


class Automation:
    def __init__(self, path, get_schedule, render_schedule, *, preferences=None):
        self.path = path
        self.get_schedule = get_schedule
        self.render_schedule = render_schedule
        self.preferences = preferences
        self.wake = asyncio.Event()
        self.locks = defaultdict(asyncio.Lock)
        self.message_rate_lock = asyncio.Lock()
        self.next_message = 0.0

    def initialize(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS schedule_automation (
                    chat INTEGER PRIMARY KEY,
                    group_name TEXT NOT NULL,
                    notify INTEGER NOT NULL DEFAULT 0,
                    autopin INTEGER NOT NULL DEFAULT 0,
                    snapshot TEXT,
                    pin_id INTEGER,
                    pin_active INTEGER NOT NULL DEFAULT 0,
                    pin_content TEXT
                )
            """)

    def settings(self, chat):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM schedule_automation WHERE chat = ?", (chat,)).fetchone()
            return dict(row) if row else None

    def change(self, chat, **values):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("INSERT OR IGNORE INTO schedule_automation (chat, group_name) VALUES (?, '')", (chat,))
            db.execute("UPDATE schedule_automation SET " + ", ".join(f"{key} = ?" for key in values) +
                       " WHERE chat = ?", (*values.values(), chat))

    def subscribed_chats(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return [chat for (chat,) in db.execute(
                "SELECT chat FROM schedule_automation WHERE notify OR autopin OR pin_id IS NOT NULL")]

    def recipients(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return [chat for (chat,) in db.execute(
                "SELECT chat FROM schedule_automation WHERE notify AND chat > 0 ORDER BY chat")]

    def group_counts(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return dict(db.execute("""SELECT group_name, COUNT(*) FROM schedule_automation
                                      WHERE notify AND chat > 0 GROUP BY group_name"""))

    def enable_existing(self, selections, data):
        """One-time migration of this bot's saved group selections."""
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            if db.execute("PRAGMA user_version").fetchone()[0] >= 1:
                return
            for chat, group in selections:
                if chat <= 0 or not group:
                    continue
                initial = json.dumps(snapshot(data, group), ensure_ascii=False) if data else None
                db.execute("""
                    INSERT INTO schedule_automation (chat, group_name, notify, autopin, snapshot)
                    VALUES (?, ?, 1, 1, ?)
                    ON CONFLICT(chat) DO UPDATE SET group_name=excluded.group_name, notify=1, autopin=1,
                      snapshot=CASE WHEN schedule_automation.group_name=excluded.group_name
                           THEN COALESCE(schedule_automation.snapshot, excluded.snapshot) ELSE excluded.snapshot END
                """, (chat, group, initial))
            db.execute("PRAGMA user_version = 1")

    def enable_group(self, chat, group, data):
        row = self.settings(chat)
        if row and row["group_name"] == group and row["notify"] and row["autopin"]:
            return
        initial = json.dumps(snapshot(data, group), ensure_ascii=False) if data else None
        self.change(chat, group_name=group, notify=1, autopin=1, snapshot=initial)
        self.wake.set()

    async def watch_cache(self, path):
        last = None
        while True:
            try:
                revision = path.stat().st_mtime_ns
            except OSError:
                revision = last
            if revision != last:
                last = revision
                # The API adopts the new in-memory snapshot immediately after the atomic write.
                await asyncio.sleep(.2)
                self.wake.set()
            await asyncio.sleep(.3)

    async def send_text(self, bot, chat, text):
        async def send():
            async with self.message_rate_lock:
                loop = asyncio.get_running_loop()
                await asyncio.sleep(max(0, self.next_message - loop.time()))
                self.next_message = loop.time() + .05
            return await bot.send_message(chat, text, request_timeout=12)

        try:
            return await send()
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after)
            return await send()

    async def notify_changes(self, bot, row, data):
        previous = json.loads(row["snapshot"]) if row["snapshot"] is not None else None
        current = snapshot(data, row["group_name"], previous)
        if previous is not None:
            lines = changes_since(previous, current)
            if lines:
                text = "🔔 Изменения · " + row["group_name"] + "\n\n"
                shown = lines[:14]
                text += "\n".join("• " + (line if len(line) <= 235 else line[:232] + "…") for line in shown)
                if len(lines) > len(shown):
                    text += f"\nЕщё изменений: {len(lines) - len(shown)}. Откройте /groups {row['group_name']}."
                await self.send_text(bot, row["chat"], text)
        if current != previous:
            self.change(row["chat"], snapshot=json.dumps(current, ensure_ascii=False))

    async def remove_pin(self, bot, row):
        if row["pin_id"] is None:
            return
        try:
            await bot.unpin_chat_message(row["chat"], message_id=row["pin_id"], request_timeout=12)
        except TelegramBadRequest as error:
            if not any(reason in error.message.lower() for reason in (
                "message to unpin not found", "message is not pinned", "message not found"
            )):
                raise
        self.change(row["chat"], pin_id=None, pin_content=None, pin_active=0)
        row.update(pin_id=None, pin_content=None, pin_active=0)

    async def update_pin(self, bot, row, data, now):
        index = pin_day(data, row["group_name"], now) if row["autopin"] and data else None
        if index is None:
            await self.remove_pin(bot, row)
            return
        group = row["group_name"]
        if self.preferences:
            text, rich, _ = self.render_schedule(data, group, index, chat_id=row["chat"])
        else:
            text, rich, _ = self.render_schedule(data, group, index)
        content = json.dumps(rich.model_dump(mode="json", exclude_none=True) if rich else text,
                             ensure_ascii=False, sort_keys=True)
        if row["pin_content"] != content or row["pin_id"] is None:
            payload = {"rich_message": rich} if rich else {"text": text}
            if row["pin_id"] is not None:
                try:
                    await bot.edit_message_text(chat_id=row["chat"], message_id=row["pin_id"],
                                                request_timeout=12, **payload)
                except ClientDecodeError as error:
                    if not isinstance(error.data, dict) or not error.data.get("ok"):
                        raise
                except TelegramBadRequest as error:
                    reason = error.message.lower()
                    if "message is not modified" in reason:
                        pass
                    elif any(hint in reason for hint in ("message to edit not found", "message can't be edited",
                                                         "there is no text in the message to edit")):
                        await self.remove_pin(bot, row)
                    else:
                        raise
            if row["pin_id"] is None:
                try:
                    send = bot.send_rich_message if rich else bot.send_message
                    message = await send(chat_id=row["chat"], request_timeout=12, **payload)
                    row["pin_id"] = message.message_id
                except ClientDecodeError as error:
                    result = error.data.get("result") if isinstance(error.data, dict) and error.data.get("ok") else None
                    if not isinstance(result, dict) or not result.get("message_id"):
                        raise
                    row["pin_id"] = result["message_id"]
            self.change(row["chat"], pin_id=row["pin_id"], pin_content=content)
        if not row["pin_active"]:
            await bot.pin_chat_message(row["chat"], row["pin_id"], disable_notification=True, request_timeout=12)
            self.change(row["chat"], pin_active=1)

    async def process(self, bot, chat, data, now, *, notifications=True, pins=True):
        async with self.locks[chat]:
            row = self.settings(chat)
            if not row:
                return
            if notifications and data and row["notify"]:
                try:
                    await self.notify_changes(bot, row, data)
                except TelegramForbiddenError as error:
                    if blocked_chat_id(error) is None:
                        self.change(chat, notify=0, autopin=0, pin_id=None, pin_content=None, pin_active=0)
                    return
                except TelegramBadRequest as error:
                    if "chat not found" in error.message.lower():
                        self.change(chat, notify=0, autopin=0, pin_id=None, pin_content=None, pin_active=0)
                        return
                    logging.warning("Не удалось отправить изменения в чат %s: %s", chat, error.message)
                except TelegramAPIError as error:
                    logging.warning("Не удалось отправить изменения в чат %s: %s", chat, error.message)
            if pins and (data or not row["autopin"]):
                try:
                    await self.update_pin(bot, row, data, now)
                except TelegramForbiddenError as error:
                    if blocked_chat_id(error) is None:
                        self.change(chat, notify=0, autopin=0, pin_id=None, pin_content=None, pin_active=0)
                except TelegramBadRequest as error:
                    if "chat not found" in error.message.lower():
                        self.change(chat, notify=0, autopin=0, pin_id=None, pin_content=None, pin_active=0)
                    else:
                        logging.warning("Не удалось обновить закреп в чате %s: %s", chat, error.message)
                except TelegramAPIError as error:
                    logging.warning("Не удалось обновить закреп в чате %s: %s", chat, error.message)

    async def run(self, bot):
        while True:
            self.wake.clear()
            chats = self.subscribed_chats()
            track_notes = bool(self.preferences and self.preferences.has_notes())
            if chats or track_notes:
                data = await self.get_schedule()
                now = datetime.now(TYUMEN)
                try:
                    updated = datetime.fromisoformat(data["updated"])
                    max_age = timedelta(seconds=data.get("refresh_interval", 3600), minutes=12)
                    if data["today"] != now.date().isoformat() or now - updated > max_age:
                        data = None
                except (KeyError, ValueError, TypeError):
                    data = None
                if data and track_notes:
                    self.preferences.observe(data)
                async def update(chat, *, pins):
                    try:
                        await self.process(bot, chat, data, now, notifications=not pins, pins=pins)
                    except Exception:
                        logging.exception("Ошибка обновления расписания в чате %s", chat)
                for pins in (False, True):
                    for start in range(0, len(chats), 16):
                        await asyncio.gather(*(update(chat, pins=pins) for chat in chats[start:start + 16]))
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=30)
            except TimeoutError:
                continue

