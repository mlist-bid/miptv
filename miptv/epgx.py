"""Раздел «EPG для плеера» (/epgx): XMLTV-источники панели нарезаются на маленькие файлы, чтобы плеер брал только нужное.

Что лежит на диске (data/epgx/):
  <источник>/channels.json.gz       — список каналов источника
  <источник>/epg/<id>.json.gz       — программа одного канала (по возрастанию времени)
  <источник>/meta.json              — сведения о нарезке (когда, сколько, замеры)
  state.json                        — какие источники включены, ошибки

Нарезка потоковая (iterparse), передачи на время копятся во временной SQLite-базе, а не в памяти. Новая версия собирается
в соседней папке <источник>.new и подменяется целиком, поэтому плеер никогда не видит полусобранные файлы.
Внешние EPG, наборы KIT и общий EPG панели не меняются: нарезка только читает их файлы.
"""
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import sleep, time
from urllib.parse import quote

from .epgabc import Abc, order

SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MIN_INTERVAL = 3600  # один источник не чаще раза в час (общий EPG панели меняется очень часто)
RETRY_AFTER = 1800
SETTLE = 90  # файл источника должен «отлежаться» столько секунд после записи
BATCH = 5000
MAX_NAME = 160

FIXED = (  # id источника, название, (группа extepg, файл)
    ("iptvx", "IPTVX лайт (epg_lite)", ("iptvx", "epg_lite.xml.gz")),
    ("iptvx-full", "IPTVX полный (epg)", ("iptvx", "epg.xml.gz")),
    ("iptvx-noarch", "IPTVX без архива", ("iptvx", "epg_noarch.xml.gz")),
    ("iptvx-3d", "IPTVX вчера + 2 дня (epg3)", ("iptvx", "epg3.xml.gz")),
    ("free", "IPTVX Free", ("free", "epg.xml.gz")),
    ("epgone-epg2", "EPG.one полный, прямоугольные значки (epg2)", ("epgone", "epg2.xml.gz")),
    ("epgone-epg", "EPG.one полный, квадратные значки (epg)", ("epgone", "epg.xml.gz")),
    ("epgone-ru2", "EPG.one только русские, прямоугольные (ru2)", ("epgone", "ru2.xml.gz")),
    ("epgone-ru", "EPG.one только русские, квадратные (ru)", ("epgone", "ru.xml.gz")),
)
ABC_PREFIXES = ("iptvx", "free", "epgone")  # для этих источников дополнительно делается разбивка по первой цифре/букве ID


class EpgxError(Exception):
    pass


def parse_time(text):
    """XMLTV «20261126120000 +0100» → unix-секунды (UTC). Без пояса считаем UTC."""
    text = (text or "").strip()
    moment = datetime.strptime(text[:14].ljust(14, "0"), "%Y%m%d%H%M%S")
    offset = text[14:].strip()
    delta = timedelta()
    if len(offset) >= 5 and offset[0] in "+-" and offset[1:5].isdigit():
        delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[3:5]))
        if offset[0] == "-":
            delta = -delta
    return int(moment.replace(tzinfo=timezone.utc).timestamp() - delta.total_seconds())


def file_name(channel_id):
    """Безопасное имя файла канала: urlencode; слишком длинные заменяются хэшем."""
    name = quote(channel_id, safe="")
    if not name or name.startswith(".") or len(name) > MAX_NAME:
        name = "h-" + hashlib.sha1(channel_id.encode("utf-8")).hexdigest()
    return name


def open_source(path):
    return gzip.open(path, "rb") if str(path).endswith(".gz") else open(path, "rb")


def dump_gz(path, payload):
    """Пишет JSON сжатым файлом; возвращает (размер без сжатия, размер файла)."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = gzip.compress(raw, 6, mtime=0)
    path.write_bytes(packed)
    return len(raw), len(packed)


def slice_source(source_path, target, throttle=0.0, progress=None):
    """Нарезает один XMLTV-файл в папку target. Возвращает словарь с цифрами и замерами."""
    started = time()
    target.mkdir(parents=True)
    (target / "epg").mkdir()
    work = target / "_work.db"
    database = sqlite3.connect(work)
    database.execute("PRAGMA journal_mode=OFF")
    database.execute("PRAGMA synchronous=OFF")
    database.execute("CREATE TABLE p(c TEXT, t INTEGER, e INTEGER, n TEXT, d TEXT)")
    channels, order, rows, programmes, skipped = {}, [], [], 0, 0
    total_bytes = Path(source_path).stat().st_size
    raw_file = open(source_path, "rb")

    def report(done, phase):
        if progress:
            progress(done, phase)

    def flush():
        report(raw_file.tell() / max(total_bytes, 1) * 0.65, "чтение исходного файла")
        if rows:
            database.executemany("INSERT INTO p VALUES(?,?,?,?,?)", rows)
            rows.clear()
            from .kit import lowprio
            lowprio.pace()
            if throttle:
                sleep(throttle)

    try:
        stream = gzip.GzipFile(fileobj=raw_file) if str(source_path).endswith(".gz") else raw_file
        if True:
            for _, node in ET.iterparse(stream, events=("end",)):
                if node.tag == "channel":
                    cid = node.get("id") or ""
                    if cid and cid not in channels:
                        names = [(n.text or "").strip() for n in node.findall("display-name")]
                        icon = node.find("icon")
                        channels[cid] = {"id": cid, "names": [n for n in dict.fromkeys(names) if n] or [cid],
                                         "icon": (icon.get("src") if icon is not None else "") or ""}
                        order.append(cid)
                    node.clear()
                elif node.tag == "programme":
                    cid = node.get("channel") or ""
                    try:
                        begin, end = parse_time(node.get("start")), parse_time(node.get("stop") or node.get("start"))
                    except ValueError:
                        skipped += 1
                        node.clear()
                        continue
                    title, desc = node.find("title"), node.find("desc")
                    rows.append((cid, begin, max(end, begin), (title.text or "").strip() if title is not None else "",
                                 (desc.text or "").strip() if desc is not None else ""))
                    programmes += 1
                    node.clear()
                    if len(rows) >= BATCH:
                        flush()
        flush()
        database.execute("CREATE INDEX pi ON p(c, t)")
        for cid in [row[0] for row in database.execute("SELECT DISTINCT c FROM p")]:
            if cid and cid not in channels:  # передачи есть, а описания канала нет
                channels[cid] = {"id": cid, "names": [cid], "icon": ""}
                order.append(cid)
        sizes_raw, sizes_gz, listing = [], [], []
        for number, cid in enumerate(order):
            if number % 50 == 0:
                report(0.65 + 0.35 * number / max(len(order), 1), "запись файлов каналов")
            data, last, seen = [], 0, None
            for begin, end, name, desc in database.execute("SELECT t,e,n,d FROM p WHERE c=? ORDER BY t,e", (cid,)):
                if begin == seen:
                    continue
                seen = begin
                data.append({"name": name, "time": begin, "time_to": end, "descr": desc})
                last = max(last, end)
            raw, packed = dump_gz(target / "epg" / (file_name(cid) + ".json.gz"), {"epg_data": data})
            sizes_raw.append(raw)
            sizes_gz.append(packed)
            listing.append({**channels[cid], "last": last})
            if throttle:
                sleep(throttle / 5)
        updated = int(time())
        dump_gz(target / "channels.json.gz", {"updated": updated, "channels": listing})
    finally:
        raw_file.close()
        database.close()
        work.unlink(missing_ok=True)
    report(1.0, "готово")
    count = len(order)
    meta = {"updated": updated, "channels": count, "programmes": programmes, "skipped": skipped,
            "with_programme": sum(1 for item in listing if item["last"]), "seconds": round(time() - started, 1),
            "file_raw_avg": round(sum(sizes_raw) / count) if count else 0, "file_raw_max": max(sizes_raw, default=0),
            "file_gz_avg": round(sum(sizes_gz) / count) if count else 0, "file_gz_max": max(sizes_gz, default=0),
            "bytes_gz": sum(sizes_gz), "channels_gz": (target / "channels.json.gz").stat().st_size,
            "channels_raw": len(json.dumps({"updated": updated, "channels": listing}, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))}
    return meta


class Epgx:
    def __init__(self, config, directory, sources):
        """sources() → список {"id","name","path"} с доступными исходными XMLTV-файлами."""
        self.config, self.directory, self.sources = config, Path(directory), sources
        self.directory.mkdir(parents=True, exist_ok=True)
        self.abc = Abc(self.directory.parent / "epgabc")
        self.lock, self.run_lock, self.swap_lock = threading.RLock(), threading.Lock(), threading.Lock()
        self.running, self.progress, self.progress_info = False, "", None
        self.state_path = self.directory / "state.json"
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("sources", {})
        self.cache = {}

    # ---------- состояние ----------
    def save_state(self):
        with self.lock:
            temporary = self.state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.state_path)

    def entry(self, source_id):
        return self.state["sources"].setdefault(source_id, {})

    def enabled(self, source_id):
        return bool(self.entry(source_id).get("enabled"))

    def set_enabled(self, source_id, value):
        if not SOURCE_ID.fullmatch(source_id) or source_id not in {s["id"] for s in self.sources()}:
            raise ValueError("Неизвестный источник")
        with self.lock:
            self.entry(source_id)["enabled"] = bool(value)
        self.save_state()

    def live_dir(self, source_id):
        return self.directory / source_id if SOURCE_ID.fullmatch(source_id) else None

    def meta(self, source_id):
        folder = self.live_dir(source_id)
        try:
            return json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None

    # ---------- нарезка ----------
    def build(self, source, throttle=0.02, share=(0.0, 1.0)):
        """Нарезает один источник и атомарно подменяет папку. Прежние файлы при ошибке остаются."""
        source_id = source["id"]
        live, fresh, old = self.directory / source_id, self.directory / (source_id + ".new"), self.directory / (source_id + ".old")
        for folder in (fresh, old):
            shutil.rmtree(folder, ignore_errors=True)
        stamp = Path(source["path"]).stat()
        try:
            started = time()

            def progress(done, phase):
                fraction = share[0] + (share[1] - share[0]) * done
                eta = None
                if done > 0.03:
                    eta = time() + (time() - started) * (1 - done) / done
                self.progress_info = {"id": source_id, "name": source["name"], "percent": round(fraction * 100, 1),
                                      "phase": phase, "started": started, "eta_at": eta}

            meta = slice_source(source["path"], fresh, throttle, progress)
            meta.update(src_mtime=stamp.st_mtime, src_size=stamp.st_size, src_name=source["name"])
            (fresh / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            with self.swap_lock:
                if live.exists():
                    live.rename(old)
                fresh.rename(live)
            shutil.rmtree(old, ignore_errors=True)
        except Exception:
            shutil.rmtree(fresh, ignore_errors=True)
            raise
        self.cache.clear()
        return meta

    def abc_wanted(self, source):
        return source["id"].startswith(ABC_PREFIXES)

    def abc_due(self, source, now):
        """Разбивка по буквам нужна: источник включён, файл есть, а разбивка устарела (и недавно не падала)."""
        entry = self.entry(source["id"])
        return (self.abc_wanted(source) and self.enabled(source["id"]) and Path(source["path"]).is_file()
                and not (entry.get("abc_error") and now - entry.get("abc_error_at", 0) < RETRY_AFTER) and self.abc.stale(source))

    def build_abc(self, source, share=(0.0, 1.0)):
        started = time()

        def progress(done, phase):
            fraction = share[0] + (share[1] - share[0]) * done
            self.progress_info = {"id": source["id"], "name": source["name"] + " — по буквам", "percent": round(fraction * 100, 1),
                                  "phase": phase, "started": started, "eta_at": None}

        try:
            meta = self.abc.build(source, progress)
            with self.lock:
                self.entry(source["id"]).update(abc_error=None)
            LOGGER_INFO(source["id"] + " (по буквам)", {"channels": meta["channels"], "programmes": meta["programmes"], "seconds": meta["seconds"]})
        except Exception as error:  # noqa: BLE001
            with self.lock:
                self.entry(source["id"]).update(abc_error=(str(error) or type(error).__name__)[:300], abc_error_at=time())
        self.save_state()

    def set_enabled_many(self, value, ids=None):
        count = 0
        for source in self.sources():
            if ids is not None and source["id"] not in ids:
                continue
            if value and not Path(source["path"]).is_file():
                continue
            with self.lock:
                self.entry(source["id"])["enabled"] = bool(value)
            count += 1
        self.save_state()
        return count

    def run(self, only=None, force=False, scheduled=False):
        """Запуск в фоне: все включённые источники (или один). False — уже идёт."""
        if not self.run_lock.acquire(blocking=False):
            return False
        self.running = True
        threading.Thread(target=self.work, args=(only, force, scheduled), daemon=True, name="epgx").start()
        return True

    def last_slot(self, times, now):
        """Последнее по времени «окно» из расписания («09:00», «18:30»), которое уже наступило (unix-секунды), или None."""
        from .extepg import zone
        tz = zone(self.config.get("EPG_TIMEZONE", "Europe/Berlin"))
        moment = datetime.fromtimestamp(now, tz)
        best = None
        for text in times:
            try:
                hour, minute = (int(x) for x in text.split(":"))
            except (ValueError, AttributeError):
                continue
            for back in (0, 1):
                slot = (moment - timedelta(days=back)).replace(hour=hour, minute=minute, second=0, microsecond=0)
                if slot <= moment and (best is None or slot > best):
                    best = slot
        return best.timestamp() if best else None

    def schedule(self, source_id):
        sched = self.entry(source_id).get("sched") or {}
        mode = sched.get("mode") if sched.get("mode") in ("auto", "times", "manual") else "auto"
        return {"mode": mode, "times": [t for t in sched.get("times", []) if re.fullmatch(r"\d{1,2}:\d{2}", str(t))][:6]}

    def set_schedule(self, source_id, mode, times):
        if source_id not in {s["id"] for s in self.sources()}:
            raise ValueError("Неизвестный источник")
        if mode not in ("auto", "times", "manual"):
            raise ValueError("Неизвестный режим")
        clean_times = []
        for text in times or []:
            if not re.fullmatch(r"\d{1,2}:\d{2}", str(text)) or int(str(text).split(":")[0]) > 23 or int(str(text).split(":")[1]) > 59:
                raise ValueError("Время указывайте как 09:00")
            clean_times.append("%02d:%s" % (int(str(text).split(":")[0]), str(text).split(":")[1]))
        if mode == "times" and not clean_times:
            raise ValueError("Укажите хотя бы одно время")
        with self.lock:
            self.entry(source_id)["sched"] = {"mode": mode, "times": clean_times}
        self.save_state()

    def due(self, source, now):
        entry, meta = self.entry(source["id"]), self.meta(source["id"])
        sched = self.schedule(source["id"])
        if sched["mode"] == "manual":
            return False
        if sched["mode"] == "times":
            slot = self.last_slot(sched["times"], now)
            if slot is None or (meta and meta.get("updated", 0) >= slot):
                return False
        path = Path(source["path"])
        try:
            info = path.stat()
        except OSError:
            return False
        if now - info.st_mtime < SETTLE:
            return False
        if now - entry.get("error_at", 0) < RETRY_AFTER and entry.get("error"):
            return False
        if meta and meta.get("src_mtime") == info.st_mtime and meta.get("src_size") == info.st_size:
            return False
        return not (meta and now - meta.get("updated", 0) < MIN_INTERVAL)

    def work(self, only, force, scheduled):
        try:
            from .kit import lowprio
            lowprio.enter()  # самый низкий приоритет процессора и диска: эфир каналов важнее
            now = time()
            only = None if only is None else ({only} if isinstance(only, str) else set(only))
            jobs = [s for s in self.sources() if (only is None and self.enabled(s["id"]) or (only is not None and s["id"] in only))
                    and Path(s["path"]).is_file()]
            if not force:
                jobs = [s for s in jobs if self.due(s, now)]
            for index, source in enumerate(jobs):
                self.progress = f"{index + 1}/{len(jobs)}: {source['id']}"
                try:
                    meta = self.build(source, share=(index / len(jobs), (index + 1) / len(jobs)))
                    with self.lock:
                        entry = self.entry(source["id"])
                        entry.update(at=time(), error=None, scheduled=scheduled)
                        entry.pop("error_at", None)
                    LOGGER_INFO(source["id"], meta)
                except Exception as error:  # noqa: BLE001 — один источник не должен останавливать остальные
                    with self.lock:
                        self.entry(source["id"]).update(error=(str(error) or type(error).__name__)[:300], error_at=time())
                self.save_state()
                sleep(2)
            for source in self.sources():  # разбивка по буквам: после нарезки или если файл источника сменился
                if (only is None or source["id"] in only) and self.abc_wanted(source) and Path(source["path"]).is_file() and \
                        (self.abc_due(source, time()) or (force and only is not None)):
                    self.progress = "по буквам: " + source["id"]
                    self.build_abc(source)
                    sleep(2)
        finally:
            self.running, self.progress, self.progress_info = False, "", None
            self.run_lock.release()

    def tick(self, now=None):
        """Раз в минуту: появился ли у включённого источника новый файл (после ежедневного обновления) — тогда нарезать."""
        if self.running:
            return False
        now = time() if now is None else now
        if not any(self.due(s, now) or self.abc_due(s, now) for s in self.sources() if self.enabled(s["id"])):
            return False
        return self.run(scheduled=True)

    # ---------- сведения ----------
    def summary(self, base):
        rows = []
        for source in self.sources():
            meta, entry = self.meta(source["id"]), self.state["sources"].get(source["id"], {})
            path = Path(source["path"])
            rows.append({"id": source["id"], "name": source["name"], "enabled": bool(entry.get("enabled")),
                         "source_exists": path.is_file(), "source_size": path.stat().st_size if path.is_file() else None,
                         "source_at": path.stat().st_mtime if path.is_file() else None, "meta": meta,
                         "error": entry.get("error"), "error_at": entry.get("error_at"), "sched": self.schedule(source["id"]),
                         "abc": self.abc_summary(source, base, entry),
                         "urls": {"channels": f"{base}/epgx/{source['id']}/channels.json",
                                  "view": f"{base}/epgx/view/{source['id']}/"} if meta else None})
        from .extepg import next_slot
        zone_name = self.config.get("EPG_TIMEZONE", "Europe/Berlin")
        return {"running": self.running, "progress": self.progress, "progress_info": self.progress_info,
                "next_slot": next_slot(time(), zone_name), "timezone": zone_name, "sources": rows,
                "urls": {"index": f"{base}/epgx/index.json", "view": f"{base}/epgx/view/"},
                "rules": ["каждый день сама: у каждого ВКЛЮЧЁННОГО источника нарезка запускается после того, как обновился его файл (IPTVX панель скачивает в 9:00 и 18:00 по времени панели), не чаще раза в час",
                          "наборы EPG KIT — после их сбора по расписанию набора; «own» — после пересборки EPG панели",
                          "вручную кнопкой «Нарезать сейчас»", "нарезка идёт с низким приоритетом и не трогает исходные файлы"]}

    def abc_summary(self, source, base, entry):
        if not self.abc_wanted(source):
            return None
        meta = self.abc.meta(source["id"])
        groups = (meta or {}).get("groups", {})
        return {"error": entry.get("abc_error"), "meta": meta,
                "view": f"{base}/epgx/view/{source['id']}/", "all_gz": f"{base}/epgabc/{source['id']}/all.xml.gz",
                "all_xml": f"{base}/epgabc/{source['id']}/all.xml",
                "groups": [{"key": k, **groups[k], "gz": f"{base}/epgabc/{source['id']}/{k}.xml.gz",
                            "xml": f"{base}/epgabc/{source['id']}/{k}.xml"} for k in order(groups)]}

    def index(self):
        """Содержимое /epgx/index.json: только включённые источники с готовой нарезкой."""
        rows = []
        for source in self.sources():
            meta = self.meta(source["id"])
            if meta and self.enabled(source["id"]):
                rows.append({"id": source["id"], "name": source["name"], "updated": meta["updated"],
                             "channels": meta["channels"], "size": meta.get("src_size") or 0})
        return rows

    def public_path(self, source_id, *parts):
        """Путь к файлу раздачи (только включённые источники) или None."""
        if not SOURCE_ID.fullmatch(source_id) or not self.enabled(source_id):
            return None
        return self.directory.joinpath(source_id, *parts)

    def channel_file(self, source_id, channel_id):
        return self.public_path(source_id, "epg", file_name(channel_id) + ".json.gz")

    def read_json(self, path):
        """Читает .json.gz (с кэшем по времени записи файла — для страниц просмотра)."""
        with self.swap_lock:
            info = path.stat()
        key = str(path)
        hit = self.cache.get(key)
        if hit and hit[0] == info.st_mtime_ns:
            return hit[1]
        data = json.loads(gzip.decompress(path.read_bytes()))
        if len(self.cache) > 8:
            self.cache.clear()
        self.cache[key] = (info.st_mtime_ns, data)
        return data


def LOGGER_INFO(source_id, meta):  # noqa: N802 — тонкая обёртка, чтобы не тянуть логгер в тесты
    import logging
    logging.getLogger("miptv").info("EPG для плеера: %s нарезан (%s каналов, %s передач, %s с)",
                                    source_id, meta["channels"], meta["programmes"], meta["seconds"])
