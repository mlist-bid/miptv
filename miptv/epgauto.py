"""Автообновление списка фильмов канала из привязанных EPG-источников.

Раз в выбранные дни в выбранный час (по умолчанию понедельник, 03:00, часовой пояс EPG_TIMEZONE) EPG каждого привязанного источника
скачивается заново (отдельным процессом с низким приоритетом), новые фильмы, которые однозначно нашлись в каталоге,
дописываются в конец канала. Неоднозначные и ненайденные не добавляются, их число пишется в результат.
"""
import logging
from datetime import datetime
from threading import Lock, Thread
from time import time
from zoneinfo import ZoneInfo

from . import epgimport, jobtrack

LOG = logging.getLogger("miptv.epgauto")
DAYS = "1234567"


def add_channel_films(services, channel_id, film_ids):
    """Дописывает фильмы в конец канала (как «Добавить в канал»), сбрасывает автозаполненную очередь, обновляет EPG."""
    db = services.db
    added = 0
    with db.write() as conn:
        start = conn.execute("SELECT COALESCE(MAX(position),0) FROM channel_films WHERE channel=?", (channel_id,)).fetchone()[0]
        for film_id in film_ids:
            if not conn.execute("SELECT 1 FROM films WHERE id=? AND missing=0", (film_id,)).fetchone():
                continue
            start += 1
            added += conn.execute("INSERT OR IGNORE INTO channel_films(channel,film_id,position) VALUES(?,?,?)",
                                  (channel_id, film_id, start)).rowcount
        if added:
            services.schedule.invalidate_auto(channel_id, conn, "добавлены фильмы из источника EPG")
    if added:
        services.epg.request(services.schedule)
    return added


class AutoUpdate:
    def __init__(self, services):
        self.s = services
        self.running = set()
        self.lock = Lock()

    def due(self, now=None):
        zone = ZoneInfo(self.s.config.get("EPG_TIMEZONE", "Europe/Berlin") or "Europe/Berlin")
        local = datetime.fromtimestamp(now or time(), zone)
        result = []
        for row in self.s.db.all("SELECT channel,days,hour,last_run FROM epg_auto WHERE enabled=1"):
            if str(local.isoweekday()) not in row["days"] or local.hour < row["hour"]:
                continue
            if row["last_run"] and datetime.fromtimestamp(row["last_run"], zone).date() == local.date():
                continue
            result.append(row["channel"])
        return result

    def run_channel(self, channel_id, refetch=True):
        """Одно обновление канала. Возвращает текст результата (он же пишется в журнал канала)."""
        db, importer = self.s.db, self.s.importer
        links = db.all("""SELECT l.source,l.epg_channel,l.epg_name,s.url FROM epg_links l JOIN epg_sources s ON s.id=l.source
                          WHERE l.channel=?""", (channel_id,))
        if not links:
            return "Нет привязанных источников EPG"
        have = {row["film_id"] for row in db.all("SELECT film_id FROM channel_films WHERE channel=?", (channel_id,))}
        new, seen, ambiguous, missing, errors, loaded, counts = [], set(), 0, 0, [], {}, {}
        for link in links:
            try:
                if link["url"] not in loaded:
                    loaded[link["url"]] = importer.fetch(link["url"]) if refetch else link["source"]
                source = loaded[link["url"]]
            except epgimport.ImportError_ as exc:
                errors.append(f"{link['url'][:50]}: {exc}")
                continue
            mine = 0
            for item in epgimport.match(db, source, link["epg_channel"]):
                if item["status"] == "found":
                    film_id = item["candidates"][0]["id"]
                    if film_id not in have and film_id not in seen:
                        seen.add(film_id)
                        new.append(film_id)
                        mine += 1
                elif item["status"] in {"ambiguous", "similar"}:
                    ambiguous += 1
                else:
                    missing += 1
            counts[(link["source"], link["epg_channel"])] = mine
        added = add_channel_films(self.s, channel_id, new) if new else 0
        now = time()
        with db.write() as conn:
            for (source, epg_channel), n in counts.items():
                conn.execute("UPDATE epg_links SET checked=?,added=added+?,last_added=CASE WHEN ?>0 THEN ? ELSE last_added END "
                             "WHERE channel=? AND source=? AND epg_channel=?", (now, n, n, now, channel_id, source, epg_channel))
        text = f"Автообновление из EPG: добавлено {added}, не найдено в базе {missing}, неоднозначных {ambiguous}" + (" · ошибки: " + "; ".join(errors) if errors else "")
        return text

    def execute(self, channel_id, refetch=True):
        with self.lock:
            if channel_id in self.running:
                return False
            self.running.add(channel_id)
        try:
            with jobtrack.track(f"epgfilms:{channel_id}", f"Список фильмов канала из EPG: {channel_id}", "films") as jt:
                text = self.run_channel(channel_id, refetch)
                jt.note = text[:300]
                jt.ok = "не удалось" not in text and "ошибки" not in text
        except Exception as exc:
            LOG.exception("Автообновление EPG")
            text = "Автообновление из EPG не удалось (" + type(exc).__name__ + ")"
        finally:
            with self.lock:
                self.running.discard(channel_id)
        now = time()
        with self.s.db.write() as conn:
            conn.execute("UPDATE epg_auto SET last_run=?,last_result=? WHERE channel=?", (now, text[:600], channel_id))
            conn.execute("INSERT INTO channel_log(channel,at,message) VALUES(?,?,?)", (channel_id, now, text[:600]))
        return True

    def start(self, channel_id, refetch=True):
        """Запуск «сейчас» из панели (в фоне). refetch=False: взять уже скачанный источник, не качать заново."""
        if channel_id in self.running:
            return False
        Thread(target=self.execute, args=(channel_id, refetch), daemon=True, name="epg-auto-now").start()
        return True

    def tick(self):
        for channel_id in self.due():
            self.execute(channel_id)
        self.scan_tick()

    def scan_due(self, now=None):
        row = self.s.db.one("SELECT enabled,days,hour,last_run FROM scan_auto WHERE id=1")
        if not row or not row["enabled"]:
            return False
        zone = ZoneInfo(self.s.config.get("EPG_TIMEZONE", "Europe/Berlin") or "Europe/Berlin")
        local = datetime.fromtimestamp(now or time(), zone)
        if str(local.isoweekday()) not in row["days"] or local.hour < row["hour"]:
            return False
        return not (row["last_run"] and datetime.fromtimestamp(row["last_run"], zone).date() == local.date())

    def scan_tick(self, now=None):
        """Автопересканирование портала в выбранные дни и час. Если сейчас идёт другая задача каталога — подождёт следующей проверки (раз в 5 минут)."""
        if not self.scan_due(now):
            return False
        mode = self.s.db.one("SELECT mode FROM scan_auto WHERE id=1")["mode"]
        if not self.s.scanner.start(mode):
            return False
        text = {"new": "только новые фильмы", "full": "всё заново"}.get(mode, mode)
        with self.s.db.write() as conn:
            conn.execute("UPDATE scan_auto SET last_run=?,last_result=? WHERE id=1", (time(), "Запущено автоматически: " + text))
        return True
