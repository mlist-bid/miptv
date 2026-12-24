"""Дубли программы в Stalker: после пересборки EPG панели старые строки (с прежним временем) в таблице epg портала остаются.

Stalker при импорте ключует программу по каналу и времени начала: фильм сдвинулся на минуту (пропуск, сбой, перенос) — в его
таблице остаются и старая строка, и новая, и на канале «Трансформеры 01:12 / 01:13 / 01:14». Этот модуль:
  * после пересборки EPG просит Stalker перечитать файл панели (не чаще раза в REFRESH_EVERY секунд);
  * затем удаляет в таблице epg каналов панели строки, которых нет в нынешнем EPG панели.
Перед удалением снимается резервная копия базы (общая защита StalkerBackup) и сохраняется файл с удалёнными строками — откат одной командой.
Трогаются только каналы, чей xmltv_id начинается с префикса источника «…/epg.xml» самой панели, и только за период, который покрывает EPG панели.
"""
import gzip
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, Timer
from time import time
from urllib.parse import urlsplit

from .epg import EPG_DAYS
from .naming import epg_name
from .schedule import programme

LOG = logging.getLogger(__name__)
REFRESH_EVERY = 20 * 60     # не просим Stalker перечитать файл чаще
REFRESH_DELAY = 180         # после пересборки EPG ждём (события сливаются), потом просим
CLEAN_DELAY = 300           # после просьбы ждём, пока Stalker скачает файл, потом чистим
HORIZON = 24 * 3600         # за программой на сутки вперёд следим: изменилась — просим Stalker перечитать файл
DRIFT = 180                 # сдвиг начала фильма до 3 минут изменением не считаем
MAX_AGE = 12 * 3600         # даже без изменений просим раз в 12 часов: программа должна продлеваться вперёд
MIN_MATCH = 0.7             # доля текущих передач, найденных в Stalker: ниже — не чистим (время/каналы не сходятся)


class EpgSync:
    def __init__(self, services):
        self.s = services
        self.lock, self.timers = Lock(), {}
        self.last_refresh = 0.0
        self.sent, self.sent_at = None, 0.0     # программа, которую Stalker прочитал в прошлый раз
        self.last = {}      # итог последней проверки/чистки для панели

    # ---------- какие каналы и передачи сравниваем ----------
    def local_prefixes(self):
        """Префиксы источников Stalker, которые берут общий EPG самой панели. Проверяется и адрес сервера: чужие
        …/epg.xml (Astra, Fresh, light, vantage) раньше принимались за свой файл и перечитывались каждые 20 минут."""
        own = (urlsplit(self.s.config.get("PUBLIC_URL", "")).hostname or "").lower()
        out = []
        for row in self.s.stalker.db.all("SELECT id, uri, id_prefix FROM epg_setting"):
            uri = (row["uri"] or "").lstrip("-")
            parts = urlsplit(uri)
            if (row["id_prefix"] or "") and own and (parts.hostname or "").lower() == own and parts.path in ("/epg.xml", "/epg.xml.gz"):
                out.append({"id": row["id"], "prefix": row["id_prefix"]})
        return out

    def current(self, now):
        """{epg_name канала: {начало (UTC, сек), ...}} из расписания панели — то же, что попадает в epg.xml."""
        wanted = {}
        for row in self.s.db.all("SELECT id,name,slug,epg_id FROM channels WHERE desired=1"):
            wanted[row["id"]] = epg_name(row)
        result = {name: set() for name in wanted.values()}
        for row in programme(self.s.db, now, None):
            if row["channel"] in wanted and row["starts"] <= now + EPG_DAYS * 86400 and int(row["starts"]) != int(row["ends"]):
                result[wanted[row["channel"]]].add(int(row["starts"]))
        return result

    def offset(self):
        """Сдвиг времени базы Stalker от UTC, секунд (время в таблице epg хранится по часам сервера Stalker)."""
        return int(self.s.stalker.db.value("SELECT TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(), NOW())") or 0)

    def scan(self):
        """Ищем лишние строки (ничего не меняем). Возвращает итог и id строк для удаления."""
        db, now = self.s.stalker.db, time()
        prefixes = self.local_prefixes()
        if not prefixes:
            return {"ok": False, "why": "В Stalker нет источника ЭПГ с адресом …/epg.xml панели — чистить нечего", "stale": [], "channels": []}
        offset, current = self.offset(), self.current(now)
        stale, report, matched, total = [], [], 0, 0
        for pref in prefixes:
            items = db.all("SELECT id, name, xmltv_id FROM itv WHERE xmltv_id LIKE %s", (pref["prefix"] + "%",))
            for item in items:
                key = item["xmltv_id"][len(pref["prefix"]):]
                starts = current.get(key)
                if not starts:
                    continue
                low = min(starts)
                rows = db.all("SELECT id, `time` AS t, name FROM epg WHERE ch_id=%s AND `time` >= %s", (item["id"], datetime.fromtimestamp(low + offset, UTC).strftime("%Y-%m-%d %H:%M:%S")))
                extra, have = [], set()
                for r in rows:
                    stamp = self._epoch(r["t"], offset)
                    if stamp in starts:
                        have.add(stamp)
                    else:
                        extra.append((r["id"], stamp, r["name"]))
                in_window = {x for x in starts if x >= low}
                matched += len(have)
                total += len(in_window)
                if extra:
                    stale += [e[0] for e in extra]
                    report.append({"channel": item["name"], "extra": len(extra),
                                   "sample": [f"{datetime.fromtimestamp(e[1] + offset, UTC).strftime('%H:%M')} {str(e[2])[:40]}" for e in extra[:3]]})
        ratio = matched / total if total else 0
        ok = ratio >= MIN_MATCH
        result = {"ok": ok, "stale": stale, "channels": sorted(report, key=lambda x: -x["extra"]), "matched": matched, "total": total,
                  "ratio": round(ratio, 2), "extra": len(stale), "at": now,
                  "why": "" if ok else f"Время передач в Stalker совпало с EPG панели только в {ratio:.0%} случаев (нужно ≥{MIN_MATCH:.0%}) — "
                                       "не чищу, чтобы не удалить лишнего; перечитайте источник в Stalker и проверьте снова"}
        self.last = {k: v for k, v in result.items() if k != "stale"}
        return result

    @staticmethod
    def _epoch(value, offset):
        """Время из таблицы Stalker (по его часам) → UTC-секунды."""
        if isinstance(value, str):
            value = datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
        import calendar
        return calendar.timegm(value.timetuple()) - offset

    def clean(self, who="авто"):
        """Удаляем лишние строки; перед этим база портала копируется (защита StalkerBackup), удалённое сохраняется в файл."""
        data = self.scan()
        if not data["ok"] or not data["stale"]:
            return {k: v for k, v in data.items() if k != "stale"} | {"deleted": 0}
        db = self.s.stalker.db
        ids = data["stale"]
        rows = []
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows += db.all("SELECT * FROM epg WHERE id IN (%s)" % ",".join(["%s"] * len(chunk)), tuple(chunk))
        folder = Path(self.s.config.root) / "data/stalker-epg-clean"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (datetime.now().strftime("%Y%m%d-%H%M%S") + ".json.gz")
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            json.dump({"who": who, "rows": rows}, handle, ensure_ascii=False, default=str)
        for old in sorted(folder.glob("*.json.gz"))[:-30]:
            old.unlink(missing_ok=True)
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            db.execute("DELETE FROM epg WHERE id IN (%s)" % ",".join(["%s"] * len(chunk)), tuple(chunk))
        self.s.stalker.forget()
        LOG.info("Stalker: удалено %d лишних строк программы (копия в %s)", len(ids), path.name)
        out = {k: v for k, v in data.items() if k != "stale"} | {"deleted": len(ids), "backup": path.name}
        self.last = out
        return out

    # ---------- по событию ----------
    def programmes(self, now):
        """{канал: [(начало, название), ...]} — для сравнения с тем, что Stalker уже прочитал."""
        wanted = {row["id"] for row in self.s.db.all("SELECT id FROM channels WHERE desired=1")}
        out = {channel: [] for channel in wanted}
        for row in programme(self.s.db, now, None):
            if row["channel"] in wanted and int(row["starts"]) != int(row["ends"]):
                out[row["channel"]].append((int(row["starts"]), row["title"]))
        return out

    def changed(self, fresh, now):
        """Изменилась ли программа на ближайшие сутки. Файл EPG меняется при каждой сборке (прошедшие передачи уходят, хвост
        дополняется), поэтому раньше Stalker перечитывал ShowTime каждые 20 минут, хотя программа была та же."""
        if self.sent is None or now - self.sent_at > MAX_AGE or set(fresh) != set(self.sent):
            return True
        def near(items):
            return [i for i in items if now < i[0] < now + HORIZON]
        def missing(items, among):
            return any(not any(title == t and abs(start - s) <= DRIFT for s, t in among) for start, title in items)
        return any(missing(near(items), self.sent[ch]) or missing(near(self.sent[ch]), items) for ch, items in fresh.items())

    def request(self):
        """EPG панели пересобран: просим Stalker перечитать файл (не чаще REFRESH_EVERY), затем чистим дубли."""
        with self.lock:
            if "refresh" in self.timers:
                return
            wait = max(REFRESH_DELAY, self.last_refresh + REFRESH_EVERY - time())
            timer = self.timers["refresh"] = Timer(wait, self._refresh)
            timer.daemon = True
            timer.start()

    def _refresh(self):
        with self.lock:
            self.timers.pop("refresh", None)
        try:
            if not self.s.stalker.db.configured or not self.s.stalker.epgsite.write_enabled():
                return
            now = time()
            fresh = self.programmes(now)
            if not self.changed(fresh, now):
                return
            self.last_refresh = now
            for src in self.local_prefixes():
                self.s.stalker.epgsite.refresh_now("авто: EPG пересобран", src["id"])
            self.sent, self.sent_at = fresh, now
        except Exception as exc:  # noqa: BLE001 — Stalker недоступен: эфир не страдает
            LOG.warning("EPG→Stalker: не удалось попросить обновление (%s)", type(exc).__name__)
        timer = Timer(CLEAN_DELAY, self._clean)
        timer.daemon = True
        timer.start()

    def _clean(self):
        try:
            self.clean("авто после пересборки EPG")
        except Exception as exc:  # noqa: BLE001
            LOG.warning("EPG→Stalker: чистка дублей не удалась (%s)", type(exc).__name__)
