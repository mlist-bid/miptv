import os
import threading
import gzip
import re
from datetime import UTC, datetime, timedelta, timezone
from threading import Lock, Timer
from time import time
from xml.etree.ElementTree import Element, SubElement, tostring

from .naming import epg_name
from .schedule import programme

MIN_GAP = 120  # секунд между пересборками EPG по событию

ILLEGAL_XML = re.compile(r"[^\x09\x0a\x0d\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


def timestamp(value):
    return datetime.fromtimestamp(value, UTC).strftime("%Y%m%d%H%M%S +0000")


def text(parent, tag, value):
    SubElement(parent, tag, {"lang": "ru"}).text = ILLEGAL_XML.sub("", value)


EPG_DAYS = 14


def xmltv(database, now=None, compressed=False, channel_id=None, only_running=False):
    """XMLTV на 14 суток вперёд (и сутки назад). channel_id — один канал; only_running — только запущенные (общий файл)."""
    now = time() if now is None else now
    root = Element("tv", {"generator-info-name": "miptv"})
    sql = "SELECT id,name,slug,epg_id FROM channels WHERE (? IS NULL OR id=?)" + (" AND desired=1" if only_running else "") + " ORDER BY position,id"
    wanted = {}
    for row in database.all(sql, (channel_id, channel_id)):
        wanted[row["id"]] = epg_name(row)
        channel = SubElement(root, "channel", id=wanted[row["id"]])
        text(channel, "display-name", row["name"])
    for row in programme(database, now, channel_id):
        if row["channel"] not in wanted or row["starts"] > now + EPG_DAYS * 86400:
            continue
        start, end = timestamp(row["starts"]), timestamp(row["ends"])
        if start == end:
            continue
        item = SubElement(root, "programme", start=start, stop=end, channel=wanted[row["channel"]])
        text(item, "title", row["title"])
        if row["original_title"] and row["original_title"] != row["title"]:
            SubElement(item, "title").text = ILLEGAL_XML.sub("", row["original_title"])
        description = ", ".join(p for p in [str(row["year"] or ""), row["genres"]] if p)
        text(item, "desc", description or row["title"])
        for genre in (row["genres"] or "Кино").split(", "):
            text(item, "category", genre)
    payload = tostring(root, encoding="utf-8", xml_declaration=True)
    return gzip.compress(payload, mtime=0) if compressed else payload


def same_file(target, data):
    """Файл уже лежит на диске с тем же содержимым (сравниваем размер, потом байты)."""
    try:
        return target.stat().st_size == len(data) and target.read_bytes() == data
    except OSError:
        return False


class EpgSnapshot:
    """Опубликованный EPG: готовые файлы (xml и xml.gz) для всех запущенных каналов и для каждого канала отдельно.
    Пересобирается по воскресеньям в 21:00, при изменении каналов и по кнопке — между этим файл не меняется."""

    def __init__(self, database, directory):
        self.db, self.directory = database, directory
        directory.mkdir(parents=True, exist_ok=True)
        self.built_at, self.error = None, None
        self.pending, self.lock = None, Lock()
        self.last_done = 0.0
        self.written, self.skipped = 0, 0   # сколько файлов записано / пропущено (не изменились) при последней пересборке
        self.running = False
        self.started, self.done, self.total = 0.0, 0, 0   # для индикатора «Сейчас обновляется»
        self.on_built = None     # подменяется: EPG пересобран — сообщить Stalker

    def request(self, schedule=None, delay=3.0):
        """Пересборка по событию (изменился канал, расписание, сбой): подряд идущие события сливаются в одну пересборку."""
        with self.lock:
            if self.pending:
                self.pending.cancel()
            # Не чаще одной пересборки в MIN_GAP секунд: полная пересборка (расписание всех каналов + ~80 файлов) нагружает процесс,
            # а при каждом сбое/перезапуске канала она запускалась снова и тормозила все каналы (26.11, нагрузка 20 на 4 ядрах)
            delay = max(delay, self.last_done + MIN_GAP - time())
            self.pending = Timer(delay, self.run_pending, args=(schedule,))
            self.pending.daemon = True
            self.pending.start()

    def run_pending(self, schedule):
        try:
            try:  # фоновая сборка EPG — с низким приоритетом (только этот поток), чтобы не мешать каналам
                os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 15)
            except (AttributeError, OSError):
                pass
            self.running = True
            self.started, self.done, self.total = time(), 0, 0
            self.rebuild(schedule)
        except Exception as exc:  # noqa: BLE001 — EPG не должен ломать каналы
            self.error = f"{type(exc).__name__}: {exc}"[:200]
        finally:
            self.running = False

    def path(self, name, compressed):
        return self.directory / (name + (".xml.gz" if compressed else ".xml"))

    def rebuild(self, schedule=None):
        now = time()
        if schedule:
            for row in self.db.all("SELECT id FROM channels"):
                schedule.fill(row["id"])
        names = [(None, "all", True)] + [(row["id"], row["id"], False) for row in self.db.all("SELECT id FROM channels")]
        keep = set()
        self.total, self.done = len(names), 0
        self.written, self.skipped = 0, 0
        for channel_id, name, running in names:
            self.done += 1
            plain = xmltv(self.db, now, False, channel_id, running)     # XML собираем один раз, gz — из него (раньше собирали дважды)
            for compressed in (False, True):
                data = gzip.compress(plain, mtime=0) if compressed else plain
                target = self.path(name, compressed)
                keep.add(target.name)
                if same_file(target, data):
                    self.skipped += 1       # файл не изменился — не пишем на диск (ночью пересборка давала ожидание диска 50%+)
                    continue
                temporary = target.with_suffix(target.suffix + ".tmp")
                temporary.write_bytes(data)
                temporary.replace(target)
                self.written += 1
        for old in self.directory.glob("*.xml*"):
            if old.name not in keep:
                old.unlink(missing_ok=True)
        self.built_at, self.error = now, None
        self.last_done = time()
        if self.on_built and self.written:     # Stalker просим перечитать только когда файл действительно изменился
            try:
                self.on_built()
            except Exception:  # noqa: BLE001 — Stalker не должен мешать сборке EPG
                pass
        return now

    def read(self, name, compressed):
        target = self.path(name, compressed)
        if not target.is_file():
            self.rebuild()
        return target.read_bytes() if target.is_file() else None

    def info(self):
        """Когда собран общий EPG и EPG каждого канала (время файлов), и последняя ошибка пересборки, если была."""
        target = self.path("all", False)
        channels = {}
        for item in self.directory.glob("*.xml"):
            if item.stem != "all":
                channels[item.stem] = item.stat().st_mtime
        return {"built_at": self.built_at or (target.stat().st_mtime if target.is_file() else None),
                "all_at": target.stat().st_mtime if target.is_file() else None, "channels": channels, "error": self.error}


def zone(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 — нет базы часовых поясов в системе
        return timezone(timedelta(hours=1))


def last_weekly_slot(now, tzname="Europe/Berlin", weekday=6, hour=21):
    """Последнее воскресенье 21:00 по указанному часовому поясу, которое уже наступило (секунды Unix)."""
    local = datetime.fromtimestamp(now, zone(tzname))
    slot = local.replace(hour=hour, minute=0, second=0, microsecond=0) - timedelta(days=(local.weekday() - weekday) % 7)
    if slot > local:
        slot -= timedelta(days=7)
    return slot.timestamp()


def next_weekly_slot(now, tzname="Europe/Berlin", weekday=6, hour=21):
    return last_weekly_slot(now, tzname, weekday, hour) + 7 * 86400
