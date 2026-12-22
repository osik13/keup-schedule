"""Загрузка расписания из ВК, разбор документов и локальный кэш."""
from datetime import date, datetime, timedelta, timezone
import io
import json
import logging
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".schedule-data"
SYNC_STATE = DATA / "vk-sync.json"
VK_CHECK_INTERVAL = 3600
VK = "https://vk.ru/rasp_chpou"
GROUP_ID = -221556051
TZ = timezone(timedelta(hours=5), "Екатеринбург")
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
DASHES = str.maketrans("–—‑−", "----")
GROUP_CODE = r"\d{2}-\d{2}[А-ЯA-Z]?"
PERIOD = r"(\d{1,2})\s*[пp]\.?"
CHANGE = re.compile(rf"([А-ЯЁA-Z]{{1,12}})\s*-?\s*({GROUP_CODE})\s+{PERIOD}\s*[-:]?\s*(.+)", re.I)
ROOM = re.compile(r"(?:\s+|^)((?:каб|лаб|ауд|к/л)\.?\s*.+|с\s*/\s*з\b.*)$", re.I)
CANCEL = re.compile(r"^(?:(?:пары|занятия)\s+)?(?:не\s+будет|отмен[аеё]н[аы]?|отмена)\b", re.I)
DATE_NAME = re.compile(r"(?<!\d)(\d{1,2})[._-](\d{1,2})[._-](20\d{2})(?!\d)")
DATE_TEXT = re.compile(r"(\d{1,2})\s+(" + "|".join(MONTHS) + r")(?:\s+(20\d{2}))?", re.I)


def local_day():
    return datetime.now(TZ).date()


def read_url(url, limit):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ru"})
    with urlopen(request, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Ответ VK превышает допустимый размер")
    return data


def wall_posts(html):
    marker = re.search(r"window\.cur\.apiPrefetchCache\s*=\s*", html)
    if marker:
        entries, _ = json.JSONDecoder().raw_decode(html[marker.end():])
        for entry in entries:
            if entry.get("method") == "wall.get":
                posts = entry.get("response", {}).get("items")
                if isinstance(posts, list) and all(p.get("owner_id") == GROUP_ID for p in posts):
                    return posts
    raise ValueError("VK не вернул публичные записи сообщества")


def publication_date(value, published):
    match = DATE_TEXT.search(value)
    if not match:
        return None
    day, month, year = match.groups()
    month = MONTHS.index(month.lower()) + 1
    years = [int(year)] if year else range(published.year - 1, published.year + 2)
    candidates = []
    for candidate in years:
        try:
            candidates.append(date(candidate, month, int(day)))
        except ValueError:
            continue
    return min(candidates, key=lambda dt: abs(dt - published)).isoformat() if candidates else None


def normalize_group(prefix, code):
    return prefix.upper() + "-" + code[:5] + code[5:].lower().replace("a", "а").replace("b", "б")


def clean(value):
    return " ".join(value.translate(DASHES).split())


def lesson(number, subject, room="", changed=False):
    return {"number": int(number), "subject": subject, "room": room,
            "changed": changed, "cancelled": bool(CANCEL.match(subject))}


def parse_docx(data, expected):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.getinfo("word/document.xml")
        if info.file_size > 8_000_000:
            raise ValueError("Таблица DOCX слишком большая")
        root = ET.fromstring(archive.read(info))

    def cell_text(cell):
        return clean(" ".join("".join(node.text or "" for node in p.findall(".//w:t", WORD_NS))
                              for p in cell.findall("w:p", WORD_NS)))

    groups = {}
    for table in root.findall(".//w:tbl", WORD_NS):
        prefix = group = None
        for row in table.findall("w:tr", WORD_NS):
            cells = [cell_text(c) for c in row.findall("w:tc", WORD_NS)]
            if len(cells) < 5:
                if expected and expected != publication_date(" ".join(cells), date.fromisoformat(expected)):
                    if DATE_TEXT.search(" ".join(cells)):
                        raise ValueError(f"Дата в заголовке DOCX отличается от {expected}")
                continue
            prefix_cell, code, period, subject, *rooms = cells[-5:]
            if prefix_cell and re.fullmatch(r"[А-ЯЁA-Z]{1,12}", prefix_cell, re.I):
                prefix = prefix_cell
            if re.fullmatch(GROUP_CODE, code, re.I) and prefix:
                group = normalize_group(prefix, code)
            else:
                full_group = re.fullmatch(rf"([А-ЯЁA-Z]{{1,12}})\s*-?\s*({GROUP_CODE})", code, re.I)
                if full_group:
                    group = normalize_group(*full_group.groups())
                elif code:
                    group = None
            pair = re.fullmatch(PERIOD, period, re.I)
            if group and pair and subject:
                groups.setdefault(group, []).append(lesson(pair[1], subject, " / ".join(filter(None, rooms))))
    if not groups:
        raise ValueError("В DOCX не найдены пары для групп")
    return groups


def parse_changes(text, published):
    lines = [clean(line) for line in text.splitlines() if clean(line)]
    if not lines or not re.match(r"^(?:изменения|замены)\b", lines[0], re.I):
        return None, {}
    day = publication_date(lines[0], published)
    groups = {}
    for line in lines[1:]:
        match = CHANGE.fullmatch(line.lstrip("-• "))
        if not match:
            logging.warning("Не распознана строка изменения для %s: %s", day, line)
            continue
        prefix, code, number, description = match.groups()
        room = ROOM.search(description)
        subject = description[:room.start()].strip() if room else description
        groups.setdefault(normalize_group(prefix, code), []).append(
            lesson(number, subject or "Изменение кабинета", room[1] if room else "", changed=True))
    return day, groups


def lesson_times(day, group, number):
    """Official ТюмКЭУП bell schedule for the 2026/27 academic year."""
    if not date(2026, 9, 1) <= day < date(2027, 9, 1) or day.weekday() == 6:
        return []
    weekday = day.weekday()
    if 4 <= number <= 6:
        slots = ["14:10–15:40", "16:10–17:40", "17:50–19:20"] if weekday <= 2 else [
            "13:30–15:00", "15:30–17:00", "17:10–18:40"]
        return [slots[number - 4]]
    if number == 1:
        return ["08:00–09:30"]
    course = 27 - int(group.rsplit("-", 2)[-2])
    if number == 2:
        return {1: ["10:10–11:40"], 2: ["09:40–10:10", "10:40–11:40"],
                3: ["09:40–11:10"], 4: ["09:40–11:10"]}.get(course, [])
    if number == 3 and 1 <= course <= 4:
        return ["11:40–13:10" if course >= 3 and weekday >= 2 else "11:50–13:20"]
    return []


def doc_url(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {"vk.com", "vk.ru"}:
        raise ValueError("Неизвестный адрес документа VK")
    if not re.fullmatch(r"/doc-?\d+_\d+", parts.path):
        raise ValueError("Неизвестный путь документа VK")
    return urlunsplit(("https", "vk.ru", parts.path, parts.query, ""))


def load_post(post, previous, cutoff):
    published = datetime.fromtimestamp(post["date"], TZ).date()
    text = post.get("text", "")
    base_day = publication_date(text, published)
    doc_ids = []
    docs = {}
    for attachment in post.get("attachments", []):
        doc = attachment.get("doc", {})
        if doc.get("ext", "").lower() != "docx":
            continue
        title_date = DATE_NAME.search(doc.get("title", ""))
        day = (date(int(title_date[3]), int(title_date[2]), int(title_date[1])).isoformat()
               if title_date else base_day)
        if not day or day < cutoff:
            continue
        ident = f"{doc['owner_id']}_{doc['id']}"
        doc_ids.append(ident)
        cached = previous.get("docs", {}).get(ident)
        if cached and cached["date"] == day:
            docs[ident] = cached
        else:
            url = doc_url(doc["url"])
            docs[ident] = {"date": day, "groups": parse_docx(read_url(url, 4_000_000), day)}
    change_day, changes = parse_changes(text, published)
    return {"docs": docs, "doc_ids": doc_ids, "change_day": change_day, "changes": changes,
            "published": post["date"]}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


class Schedule:
    def __init__(self):
        try:
            self.posts = json.loads((DATA / "posts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.posts = {}
        try:
            self.sync_state = json.loads(SYNC_STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.sync_state = {}
        self.last_sync = self.sync_state.get("last_success")
        self.interval = VK_CHECK_INTERVAL

    def refresh_if_due(self):
        now = datetime.now(TZ)
        last_attempt = self.sync_state.get("last_attempt")
        if last_attempt:
            elapsed = (now - datetime.fromisoformat(last_attempt)).total_seconds()
            if 0 <= elapsed < self.interval:
                return self.interval - elapsed

        self.sync_state["last_attempt"] = now.isoformat()
        write_json(SYNC_STATE, self.sync_state)
        try:
            self.refresh()
        except Exception:
            logging.exception("Ошибка обновления расписания из ВК")
        else:
            self.sync_state["last_success"] = self.last_sync
            write_json(SYNC_STATE, self.sync_state)
        return max(0, self.interval - (datetime.now(TZ) - now).total_seconds())

    def refresh(self):
        items = wall_posts(read_url(VK, 4_000_000).decode("utf-8"))
        cutoff = (local_day() - timedelta(days=14)).isoformat()
        found = {str(post["id"]) for post in items}
        lowest = min(map(int, found), default=0)
        posts = {key: value for key, value in self.posts.items()
                 if (int(key) < lowest or key in found)
                 and (any(doc["date"] >= cutoff for doc in value["docs"].values())
                      or (value["change_day"] or "") >= cutoff)}
        failures = []
        for post in items:
            key = str(post["id"])
            try:
                entry = load_post(post, posts.get(key, {}), cutoff)
                if entry["docs"] or entry["changes"]:
                    posts[key] = entry
                else:
                    posts.pop(key, None)
            except Exception:
                logging.exception("Ошибка разбора записи VK %s", key)
                failures.append(key)
        if posts != self.posts:
            write_json(DATA / "posts.json", posts)
            self.posts = posts
        if failures:
            raise ValueError("Не обработаны записи VK " + ", ".join(failures))
        self.last_sync = datetime.now(TZ).isoformat(timespec="seconds")
        logging.info("Проверено записей VK: %s. Сохранено записей: %s", len(items), len(posts))

    def public(self, today=None):
        today = (today or local_day()).isoformat()
        days = {}
        all_groups = set()
        posts = sorted(self.posts.items(), key=lambda entry: (entry[1]["published"], int(entry[0])))
        for _, post in posts:
            documents = {}
            for ident in post["doc_ids"]:
                doc = post["docs"][ident]
                all_groups.update(doc["groups"])
                combined = documents.setdefault(doc["date"], {})
                for group, lessons in doc["groups"].items():
                    combined.setdefault(group, []).extend(lessons)
            for day, groups in documents.items():
                days[day] = {"groups": groups, "has_document": True, "document_groups": sorted(groups)}
            day = post["change_day"]
            if day and post["changes"]:
                entry = days.setdefault(day, {"groups": {}, "has_document": False, "document_groups": []})
                for group, changes in post["changes"].items():
                    all_groups.add(group)
                    lessons = entry["groups"].get(group, [])
                    for change in changes:
                        same_period = [item for item in lessons if item["number"] == change["number"]]
                        updated = change
                        if change["subject"] == "Изменение кабинета" and same_period:
                            updated = {**change, "subject": same_period[0]["subject"]}
                        lessons = [item for item in lessons if item["number"] != change["number"]] + [updated]
                    entry["groups"][group] = sorted(lessons, key=lambda item: item["number"])
        dates = [day for day in sorted(days) if day >= today][:2]
        for day in dates:
            current = date.fromisoformat(day)
            for group, lessons in days[day]["groups"].items():
                days[day]["groups"][group] = [
                    {**item, "times": lesson_times(current, group, item["number"])} for item in lessons
                ]
        return {"today": today, "updated": self.last_sync, "groups": sorted(all_groups),
                "refresh_interval": self.interval,
                "days": [{"date": day, **days[day]} for day in dates]}
