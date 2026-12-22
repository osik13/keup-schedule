"""Админские утилиты — статистика по группам, реф-статистика и рассылка."""
import asyncio
import logging
from collections import Counter
from typing import Dict, List

from aiogram.types import (
    InputRichMessage,
    InputRichBlockParagraph,
    InputRichBlockTable,
    RichBlockTableCell,
)

from scripts.api import get_groups_cached
from scripts.sender import safe_send_message
from scripts.storage import refs_data, users_data


def _make_cell(text: str, *, is_header: bool = False, align: str = "left") -> RichBlockTableCell:
    return RichBlockTableCell(
        text=text or "",
        is_header=is_header,
        align=align,
        valign="middle",
    )


def _make_table(rows: List[List[RichBlockTableCell]], *, striped: bool = True) -> InputRichBlockTable:
    return InputRichBlockTable(
        cells=rows,
        is_bordered=True,
        is_striped=striped,
        is_compact=True,
    )


def count_users_by_group() -> Dict[str, int]:
    """Сколько подписанных чатов на каждой группе (по id группы)."""
    counter: Counter = Counter()
    for chat_id, profile in users_data.items():
        if not isinstance(profile, dict):
            continue
        if profile.get("type") != "group":
            continue
        gid = str(profile.get("id", ""))
        if not gid:
            continue
        counter[gid] += 1
    return dict(counter)


async def _get_group_names() -> Dict[str, str]:
    """Возвращает {group_id: name} из кэша API. Пустой dict, если API недоступен."""
    groups = await get_groups_cached()
    if not groups:
        return {}
    result: Dict[str, str] = {}
    for g in groups:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("id", ""))
        name = g.get("name")
        if gid and name:
            result[gid] = str(name)
    return result


async def build_group_stats_rich() -> InputRichMessage:
    """Статистика по группам — только название и количество чатов."""
    counts = count_users_by_group()
    if not counts:
        return InputRichMessage(
            blocks=[InputRichBlockParagraph(text="📊 Статистика по группам\n\nПока нет подписанных групп.")]
        )

    # Пытаемся получить названия групп из API
    try:
        id_to_name = await _get_group_names()
    except Exception:
        logging.exception("Не удалось получить названия групп для /stats")
        id_to_name = {}

    rows: List[List[RichBlockTableCell]] = [
        [
            _make_cell("Группа", is_header=True, align="left"),
            _make_cell("Чатов", is_header=True, align="center"),
        ]
    ]

    for gid, cnt in sorted(counts.items(), key=lambda x: (-x[1], x[0])):
        name = id_to_name.get(gid) or gid  # если имени нет — показываем ID как fallback
        rows.append([
            _make_cell(name, align="left"),
            _make_cell(str(cnt), align="center"),
        ])

    table = _make_table(rows)
    total_users = sum(counts.values())

    return InputRichMessage(
        blocks=[
            InputRichBlockParagraph(text="📊 Статистика по группам"),
            table,
            InputRichBlockParagraph(
                text=(
                    f"Всего групп: {len(counts)}\n"
                    f"Всего подписанных чатов: {len(users_data)}"
                )
            ),
        ]
    )


def build_refs_rich() -> InputRichMessage:
    """Таблица реферальных ссылок: название + количество уникальных переходов."""
    if not refs_data:
        return InputRichMessage(
            blocks=[InputRichBlockParagraph(
                text="📊 Реферальные ссылки\n\nПока ни одной. Создайте через /ref <слово>."
            )]
        )

    rows: List[List[RichBlockTableCell]] = [
        [
            _make_cell("Название", is_header=True, align="left"),
            _make_cell("Код", is_header=True, align="left"),
            _make_cell("Перешли", is_header=True, align="center"),
        ]
    ]

    total_clicks = 0
    sorted_items = sorted(
        refs_data.items(),
        key=lambda kv: (-len(kv[1].get("users", [])), kv[0]),
    )
    for code, data in sorted_items:
        users_cnt = len(data.get("users", []))
        total_clicks += users_cnt
        rows.append([
            _make_cell(str(data.get("name") or code), align="left"),
            _make_cell(code, align="left"),
            _make_cell(str(users_cnt), align="center"),
        ])

    table = _make_table(rows)

    return InputRichMessage(
        blocks=[
            InputRichBlockParagraph(text="📊 Реферальные ссылки"),
            table,
            InputRichBlockParagraph(
                text=(
                    f"Всего ссылок: {len(refs_data)}\n"
                    f"Всего уникальных переходов: {total_clicks}"
                )
            ),
        ]
    )


async def broadcast_to_all(text: str) -> Dict[str, int]:
    """Рассылка сообщения по всем подписанным чатам.
    Возвращает {'sent': N, 'failed': M}."""
    sent = 0
    failed = 0
    for chat_id_str in list(users_data.keys()):
        try:
            chat_id = int(chat_id_str)
        except (TypeError, ValueError):
            continue
        msg = await safe_send_message(chat_id, text)
        if msg:
            sent += 1
        else:
            failed += 1
        await asyncio.sleep(0.05)
    logging.info(f"Рассылка завершена: отправлено {sent}, ошибок {failed}")
    return {"sent": sent, "failed": failed}