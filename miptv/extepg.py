"""Раздел «EPG»: внешние программы передач, которые панель забирает сама и раздаёт со своего адреса.

* IPTVX (подписка) — личный ключ работает только с одного IP, поэтому качает только панель (раз в день в 9:00 и 18:00),
  а оператор подключает в Stalker/плейлист адреса панели: /iptvx/epg.xml.gz и т. д.
* IPTVX Free — бесплатный общий файл, адрес панели /iptvx/free/epg.xml.gz.
* mlist_epg.xml.gz на сервере Stalker — панель только смотрит его заголовки (когда файл перезаписан), ничего не качает и не меняет.

Скачивание идёт потоком на диск с низким приоритетом, по одному файлу и с паузой — нагрузки на эфир нет. Битый или обрезанный файл
не заменяет прежний: он проверяется (gzip целиком, XML закрыт тегом </tv>, JSON читается) и только потом кладётся на место.
"""
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import json
import os
import re
import socket
import threading
from pathlib import Path
from . import jobtrack
from time import sleep, time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zlib

HOSTS = ("epgx.net", "iptvx.one", "doas.top")
KEY = re.compile(r"[A-Za-z0-9_-]{4,64}")
MAIN_GROUPS = ("iptvx", "free")
SLOT_HOURS = (9, 18)  # по часовому поясу EPG_TIMEZONE панели
RETRY_AFTER = 1800  # если за слот что-то не скачалось — повтор через 30 минут
MAX_ATTEMPTS = 6
PAUSE = 1.5  # секунд между файлами
RETRY_PAUSE = 180  # пауза перед повторной попыткой упавших файлов (умножается на номер попытки)
MAX_BYTES = 400 * 1024 * 1024
MAX_SECONDS = 600
MLIST_URL = "http://miptv.in.ua/xmlt/mlist_epg.xml.gz"   # старый файл на Stalker — оператор от него ушёл, оставлен как запасной
MLIST_ACTIVE = "https://mlist.bid/epg-output/active.json"  # там указан текущий адрес общего гида (имя файла guide-….xml.gz меняется)
FREE_URL = "https://epgx.net/epg.xml.gz"
FREE_PAGE = "https://epg.iptvx.one/?p=all"
SITE_DATE = re.compile(r"Последнее обновление файла EPG:\s*(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})")
GROUPS = {
    "iptvx": {
        "title": "IPTVX (подписка)",
        "files": {
            "epg.xml.gz": "Полный файл EPG: обновление 2–4 раза в день, архив на 7 дней, описания, картинки",
            "epg_lite.xml.gz": "Лайт-версия: без описаний и картинок",
            "epg_noarch.xml.gz": "Без архива до понедельника, с описаниями и картинками",
            "epg3.xml.gz": "Вчера и два дня вперёд, с описаниями и картинками",
            "epg2.xml": "Несжатый файл на сегодня–завтра, с описаниями и картинками",
            "status.json": "Статус подписки и время последнего обновления EPG у IPTVX (JSON)",
        },
    },
    "free": {"title": "IPTVX Free", "files": {"epg.xml.gz": "Бесплатный общий EPG IPTVX"}},
    "epgone": {
        "title": "EPG.one (бесплатно, ключ не нужен)",
        "files": {
            "epg2.xml.gz": "Максимальный набор каналов, прямоугольные значки с прозрачным фоном",
            "epg.xml.gz": "Максимальный набор каналов, квадратные значки с тёмным фоном",
            "pp.xml.gz": "Специальная сборка для Perfect Player и ProgTV",
            "epg2.xml": "Упрощённый: только сегодня, без описаний, прямоугольные значки",
            "epg.xml": "Упрощённый: только сегодня, без описаний, квадратные значки",
            "ru2.xml.gz": "Только русскоязычные каналы, прямоугольные значки",
            "ru.xml.gz": "Только русскоязычные каналы, квадратные значки",
            "rupp.xml.gz": "Только русскоязычные каналы, сборка для Perfect Player и ProgTV",
        },
    },
}
EPGONE_URL = "http://epg.one/"
MEDIA = {".gz": "application/gzip", ".xml": "application/xml", ".json": "application/json"}


class ExtEpgError(Exception):
    pass


def zone(name):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return ZoneInfo("Europe/Berlin")


def last_slot(now, tzname="Europe/Berlin", hours=SLOT_HOURS, days=None):
    """Последний уже наступивший слот обновления (по умолчанию 9:00/18:00 каждый день, часовой пояс панели), секунды Unix.
    days — номера дней недели 1..7 (пн..вс), в которые разрешено обновление."""
    tz = zone(tzname)
    local = datetime.fromtimestamp(now, tz)
    slots = [datetime.combine(local.date() + timedelta(days=day), datetime.min.time(), tz).replace(hour=hour)
             for day in range(-8, 1) for hour in hours]
    slots = [slot for slot in slots if slot <= local and (not days or slot.isoweekday() in days)]
    return max(slots).timestamp() if slots else 0


def next_slot(now, tzname="Europe/Berlin", hours=SLOT_HOURS, days=None):
    tz = zone(tzname)
    local = datetime.fromtimestamp(now, tz)
    slots = [datetime.combine(local.date() + timedelta(days=day), datetime.min.time(), tz).replace(hour=hour)
             for day in range(0, 9) for hour in hours]
    slots = [slot for slot in slots if slot > local and (not days or slot.isoweekday() in days)]
    return min(slots).timestamp() if slots else 0


def verify(path, name):
    """Файл целый и похож на EPG. Возвращает {"channels", "programmes"} (для gz/xml) или {} (для json)."""
    if name.endswith(".json"):
        json.loads(path.read_text(encoding="utf-8"))
        return {}
    gzipped = name.endswith(".gz")
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzipped else None
    tail, head, channels, programmes = b"", b"", 0, 0
    with path.open("rb") as source:
        while True:
            chunk = source.read(262144)
            if not chunk:
                break
            data = stream.decompress(chunk) if stream else chunk
            if stream and stream.unused_data:
                raise ExtEpgError("после конца архива есть лишние данные")
            if len(head) < 400:
                head = (head + data)[:400]
            channels += data.count(b"<channel ")
            programmes += data.count(b"<programme ")
            tail = (tail + data)[-64:]
    if stream and not stream.eof:
        raise ExtEpgError("архив обрезан: скачано не до конца")
    if b"<tv" not in head:
        raise ExtEpgError("это не XMLTV (нет тега tv)")
    if not tail.rstrip().endswith(b"</tv>"):
        raise ExtEpgError("файл обрезан: нет закрывающего </tv>")
    return {"channels": channels, "programmes": programmes}


class ExtEpg:
    def __init__(self, config, directory, opener=urlopen):
        self.config, self.directory, self.opener = config, Path(directory), opener
        self.fleet = None  # заполняет server.py: нужен для скачивания через другой сервер
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock, self.run_lock = threading.RLock(), threading.Lock()
        self.running, self.progress = False, ""
        self.state_path = self.directory / "state.json"
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("files", {})

    # ---------- настройки ----------
    @property
    def key(self):
        return self.config.get("IPTVX_KEY").strip()

    def hosts(self):
        out = []
        for host in (self.config.get("IPTVX_HOST", "epgx.net"), self.config.get("IPTVX_FALLBACK", "iptvx.one")):
            if host in HOSTS and host not in out:
                out.append(host)
        return out

    def save_settings(self, key=None, host=None, fallback=None):
        values = {}
        if key is not None:
            key = key.strip()
            if not KEY.fullmatch(key):
                raise ValueError("Ключ: 4–64 символа, только латинские буквы, цифры, _ и -")
            values["IPTVX_KEY"] = key
        if host is not None:
            if host not in HOSTS:
                raise ValueError("Неизвестный основной сервер")
            values["IPTVX_HOST"] = host
        if fallback is not None:
            if fallback != "none" and fallback not in HOSTS:
                raise ValueError("Неизвестный запасной сервер")
            values["IPTVX_FALLBACK"] = fallback
        if values:
            self.config.update(values)

    # ---------- файлы ----------
    def path(self, group, name):
        if name not in GROUPS.get(group, {}).get("files", {}):
            return None
        return self.directory / group / name

    def redact(self, text):
        key = self.key
        return text.replace(key, "***") if key else text

    def save_state(self):
        with self.lock:
            temporary = self.state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.state_path)

    def download(self, url, target, name):
        request = Request(url, headers={"User-Agent": "miptv-panel/1.103", "Accept-Encoding": "identity"})
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(target.suffix + ".part")
        started = time()
        via, note = self.via(url), ""
        try:
            if via:
                try:
                    from .kit.throttle import pace
                    size = self.fleet.ssh_stream(via, "fetch " + url, part, MAX_BYTES, started + MAX_SECONDS, pace)
                    meta = {"modified": None, "via": via["title"]}
                    meta.update(verify(part, name), size=size)
                    part.replace(target)
                    return meta
                except Exception as error:  # noqa: BLE001 — сервер недоступен: качаем напрямую с панели
                    note = f"через сервер «{via['title']}» не вышло ({self.redact(str(error))[:100]}), скачано напрямую"
                    part.unlink(missing_ok=True)
                    started = time()
            with self.opener(request, timeout=30) as response:
                meta = {"modified": response.headers.get("Last-Modified"), "via_note": note}
                size = 0
                from .kit.throttle import pace
                with part.open("wb") as out:
                    while True:
                        chunk = response.read(65536)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise ExtEpgError("файл больше 400 МБ")
                        if time() - started > MAX_SECONDS:
                            raise ExtEpgError("загрузка идёт дольше 10 минут")
                        out.write(chunk)
                        pace(len(chunk))  # общий ограничитель скорости (панель → Сервер → Скорость канала)
            if not size:
                raise ExtEpgError("пустой ответ")
            meta.update(verify(part, name), size=size)
            part.replace(target)
            return meta
        finally:
            part.unlink(missing_ok=True)

    def via(self, url):
        """Сервер, через который качаем (настройка EXTEPG_VIA: operator / astra / flyus); None — напрямую с панели."""
        from .fleet import BY_ID
        spec = BY_ID.get(self.config.get("EXTEPG_VIA", "operator"))
        if not spec or spec["kind"] != "ssh" or self.fleet is None or (self.key and self.key in url):
            return None  # ссылки с ключом подписки не отправляем на чужие серверы
        return spec

    def explain(self, error):
        if isinstance(error, HTTPError):
            hint = {401: " (ключ не принят)", 403: " (ключ не принят с этого IP или подписка закончилась)", 404: " (файла нет на этом сервере)"}
            return f"HTTP {error.code}{hint.get(error.code, '')}"
        if isinstance(error, (socket.timeout, TimeoutError)):
            return "нет ответа (время вышло)"
        if isinstance(error, URLError):
            return "нет соединения: " + str(error.reason)
        return str(error) or type(error).__name__

    def refresh_file(self, group, name, dead=None):
        """Скачивает один файл: сначала основной сервер, при неудаче — запасной. Прежний файл при ошибке остаётся."""
        key, target = f"{group}/{name}", self.path(group, name)
        dead = set() if dead is None else dead
        attempts = []
        if group == "iptvx":
            if not self.key:
                attempts.append("ключ не задан")
            hosts = [h for h in self.hosts() if h not in dead] if self.key else []
            urls = [(h, f"https://{h}/x/{self.key}/{name}") for h in hosts]
        elif group == "epgone":
            urls = [("epg.one", EPGONE_URL + name)]
        else:
            urls = [("epgx.net", FREE_URL)]
        result = None
        for host, url in urls:
            try:
                result = {**self.download(url, target, name), "host": host}
                break
            except Exception as error:  # noqa: BLE001 — одна неудача не должна останавливать остальные файлы
                attempts.append(f"{host}: {self.redact(self.explain(error))}")
                if not isinstance(error, HTTPError):
                    dead.add(host)
        with self.lock:
            entry = self.state["files"].setdefault(key, {})
            if result:
                entry.update(at=time(), host=result["host"], size=result["size"], modified=result.get("modified"),
                             channels=result.get("channels"), programmes=result.get("programmes"), error=None, fallback=bool(attempts), via=result.get("via") or "")
                if attempts:
                    entry["note"] = "основной сервер не ответил: " + "; ".join(attempts)
                elif result.get("via_note"):
                    entry["note"] = result["via_note"]
                else:
                    entry.pop("note", None)
            else:
                entry.update(error="; ".join(attempts) or "не удалось скачать", error_at=time())
        self.save_state()
        return result is not None

    def run(self, group=None, name=None, scheduled=False, only_groups=None):
        """Запускает обновление в фоне. group=None — всё (подписка, если задан ключ, и Free). False — уже идёт."""
        if not self.run_lock.acquire(blocking=False):
            return False
        self.running = True
        thread = threading.Thread(target=self.work, args=(group, name, scheduled, only_groups), daemon=True, name="extepg")
        thread.start()
        return True

    def work(self, group, name, scheduled, only_groups=None):
        try:
            from .kit import lowprio
            lowprio.enter()  # самый низкий приоритет процессора и диска: эфир каналов важнее
            jobs = []
            for g, info in GROUPS.items():
                if group not in (None, g) or (g == "iptvx" and group is None and not self.key) or (only_groups and g not in only_groups):
                    continue
                for n in info["files"]:
                    if name in (None, n):
                        jobs.append((g, n))
            dead, ok = set(), True
            key = "ext:epgone" if (group == "epgone" or tuple(only_groups or ()) == ("epgone",)) else "ext:main"
            title = "EPG.ONE" if key == "ext:epgone" else "IPTVX и бесплатные EPG"
            with jobtrack.track(key, title, "ext", scheduled) as jt:
                failed = []
                for index, (g, n) in enumerate(jobs):
                    self.progress = f"{index + 1}/{len(jobs)}: {g}/{n}"
                    if not self.refresh_file(g, n, dead):
                        failed.append((g, n))
                    if index + 1 < len(jobs):
                        sleep(PAUSE)
                attempts = 1
                while failed and attempts < 3:        # сбой скачивания: ещё две попытки только по упавшим файлам (через 3 и 6 минут)
                    sleep(RETRY_PAUSE * attempts)
                    attempts += 1
                    dead.clear()
                    failed = [(g, n) for g, n in failed if not self.refresh_file(g, n, dead)]
                ok = not failed
                reasons = "; ".join(f"{g}/{n}: {(self.state['files'].get(f'{g}/{n}') or {}).get('error') or 'не скачался'}" for g, n in failed)
                jt.ok, jt.note = bool(ok), f"файлов {len(jobs)}, попыток {attempts}" + ("" if ok else " · не скачались: " + reasons[:300])
                jt.channels = sum(int((self.state["files"].get(f"{g}/{n}") or {}).get("channels") or 0) for g, n in jobs if n == "epg.xml.gz") or None
                jt.programmes = sum(int((self.state["files"].get(f"{g}/{n}") or {}).get("programmes") or 0) for g, n in jobs if n == "epg.xml.gz") or None
            with self.lock:
                self.state["last_run"] = {"at": time(), "ok": ok, "scheduled": scheduled, "files": len(jobs)}
                if scheduled:
                    self.state.setdefault("slot_" + only_groups[0] if only_groups and only_groups != MAIN_GROUPS else "slot", {})["done"] = ok
            self.save_state()
        except Exception as error:  # noqa: BLE001
            with self.lock:
                self.state["last_run"] = {"at": time(), "ok": False, "scheduled": scheduled, "error": self.redact(str(error))[:200]}
            self.save_state()
        finally:
            self.running, self.progress = False, ""
            self.run_lock.release()

    def tick(self, now=None):
        """Раз в минуту: пора ли скачать по расписанию (9:00 и 18:00). После перезапуска панели пропущенный слот нагоняется."""
        now = time() if now is None else now
        if self.running:
            return False
        self.tick_mlist(now)
        started = self.tick_group(now, "slot", MAIN_GROUPS, self.sched("main"))
        if not started and not self.running:
            started = self.tick_group(now, "slot_epgone", ("epgone",), self.sched("epgone"))
        return started

    def tick_mlist(self, now):
        """Раз в час смотрим заголовки mlist_epg.xml.gz на Stalker; изменился (или копии ещё нет) — забираем копию для EPG-центра."""
        copy = self.state.get("mlist_copy") or {}
        if now - copy.get("at", 0) < 3600 and self.mlist_path().is_file() and copy.get("url"):
            return
        try:
            url = self.mlist_url()
            head = self.head(url)
        except Exception:  # noqa: BLE001
            self.state["mlist_copy"] = {**copy, "at": now}
            return
        if not self.mlist_path().is_file() or url != copy.get("url") or head.get("modified") != copy.get("modified") or head.get("size") != copy.get("size"):
            self.fetch_mlist()
        else:
            self.state["mlist_copy"] = {**copy, "at": now}

    def tick_group(self, now, slot_key, groups, plan):
        """Слот расписания для набора групп: у каждого свои часы и дни, своя пауза."""
        if not plan["auto"]:
            return False
        slot = last_slot(now, self.config.get("EPG_TIMEZONE", "Europe/Berlin"), tuple(plan["hours"]), plan["days"])
        if not slot:
            return False
        with self.lock:
            info = self.state.setdefault(slot_key, {})
            if info.get("at") != slot:
                info.clear()
                info.update(at=slot, attempts=0, done=False, last=0)
            if info["done"] or info["attempts"] >= MAX_ATTEMPTS or now - info["last"] < RETRY_AFTER:
                return False
            info["attempts"] += 1
            info["last"] = now
        self.save_state()
        return self.run(scheduled=True, only_groups=groups)

    # ---------- расписание и включение (по группам) ----------
    def sched(self, group):
        """Настройки группы: auto — скачивать по расписанию (пауза = False), serve — раздавать файлы, hours — часы, days — дни (1=пн … 7=вс)."""
        saved = (self.state.get("sched") or {}).get(group) or {}
        hours = [h for h in saved.get("hours", SLOT_HOURS) if isinstance(h, int) and 0 <= h <= 23] or list(SLOT_HOURS)
        days = [d for d in saved.get("days", range(1, 8)) if isinstance(d, int) and 1 <= d <= 7] or list(range(1, 8))
        return {"auto": bool(saved.get("auto", True)), "serve": bool(saved.get("serve", True)),
                "hours": sorted(set(hours)), "days": sorted(set(days))}

    def save_sched(self, group, auto=None, serve=None, hours=None, days=None):
        if group not in ("main", "epgone"):
            raise ValueError("Неизвестная группа")
        current = self.sched(group)
        if auto is not None:
            current["auto"] = bool(auto)
        if serve is not None:
            current["serve"] = bool(serve)
        if hours is not None:
            clean = sorted({int(h) for h in hours if str(h).lstrip("-").isdigit() and 0 <= int(h) <= 23})
            if not clean:
                raise ValueError("Выберите хотя бы один час")
            current["hours"] = clean[:6]
        if days is not None:
            clean = sorted({int(d) for d in days if str(d).isdigit() and 1 <= int(d) <= 7})
            if not clean:
                raise ValueError("Выберите хотя бы один день недели")
            current["days"] = clean
        with self.lock:
            self.state.setdefault("sched", {})[group] = current
            self.state.pop("slot_epgone" if group == "epgone" else "slot", None)
        self.save_state()
        return current

    # ---------- сведения для панели ----------
    def files(self, base):
        out = {}
        for group, info in GROUPS.items():
            rows = []
            for name, text in info["files"].items():
                entry = self.state["files"].get(f"{group}/{name}", {})
                target = self.path(group, name)
                rows.append({"name": name, "text": text, "url": f"{base}/{'epgone' if group == 'epgone' else 'iptvx'}/{'free/' if group == 'free' else ''}{name}",
                             "exists": target.is_file(), **{k: entry.get(k) for k in
                             ("at", "host", "size", "modified", "channels", "programmes", "error", "error_at", "note", "fallback", "via")}})
            out[group] = {"title": info["title"], "files": rows}
        return out

    def status_json(self):
        target = self.path("iptvx", "status.json")
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None

    def summary(self, base):
        zone_name = self.config.get("EPG_TIMEZONE", "Europe/Berlin")
        key = self.key
        return {"key_set": bool(key), "key_hint": (key[:2] + "•••" + key[-1:]) if len(key) > 4 else ("•" * len(key)),
                "host": self.config.get("IPTVX_HOST", "epgx.net"), "fallback": self.config.get("IPTVX_FALLBACK", "iptvx.one"),
                "hosts": list(HOSTS), "via": self.config.get("EXTEPG_VIA", "operator"), "running": self.running, "progress": self.progress,
                "groups": self.files(base), "status": self.status_json(), "last_run": self.state.get("last_run"),
                "slot": self.state.get("slot"), "next_at": next_slot(time(), zone_name), "timezone": zone_name,
                "epgone": {**self.sched("epgone"), "next_at": next_slot(time(), zone_name, tuple(self.sched("epgone")["hours"]), self.sched("epgone")["days"]),
                          "slot": self.state.get("slot_epgone")},
                "schedule": "каждый день в %s (часовой пояс %s)" % (" и ".join(f"{h}:00" for h in SLOT_HOURS), zone_name)}

    # ---------- проверки ----------
    def head(self, url):
        """Заголовки файла без скачивания: когда перезаписан, размер."""
        request = Request(url, method="HEAD", headers={"User-Agent": "miptv-panel/1.103"})
        try:
            response = self.opener(request, timeout=15)
        except HTTPError as error:
            if error.code not in (405, 501):
                raise
            response = self.opener(Request(url, headers={"User-Agent": "miptv-panel/1.103"}), timeout=15)
        with response:
            modified = response.headers.get("Last-Modified")
            return {"modified": parsedate_to_datetime(modified).timestamp() if modified else None,
                    "size": int(response.headers.get("Content-Length") or 0) or None, "etag": response.headers.get("ETag")}

    def mlist_url(self):
        """Адрес общего гида mlist.bid: его называет active.json (имя файла меняется при каждой сборке). Не ответил — прежний адрес."""
        try:
            with self.opener(Request(MLIST_ACTIVE, headers={"User-Agent": "miptv-panel/1.103"}), timeout=15) as response:
                url = json.loads(response.read(65536).decode("utf-8")).get("url", "")
            if re.fullmatch(r"https://mlist\.bid/epg-output/guide(?:-[a-f0-9]{24})?\.xml\.gz", url):
                self.state["mlist_url"] = url
        except Exception:  # noqa: BLE001
            pass
        return self.state.get("mlist_url") or MLIST_URL

    def mlist_path(self):
        return self.directory / "mlist" / "mlist_epg.xml.gz"

    def check_mlist(self):
        url = self.mlist_url()
        result = {"url": url, "checked_at": time()}
        try:
            result.update(self.head(url), ok=True)
        except Exception as error:  # noqa: BLE001
            result.update(ok=False, error=self.explain(error))
        result["copy"] = self.state.get("mlist_copy")
        return result

    def fetch_mlist(self):
        """Копия mlist_epg.xml.gz с сервера Stalker (только чтение по HTTP) — для просмотра в EPG-центре. Прежняя копия заменяется после проверки."""
        target = self.mlist_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".part")
        url = self.mlist_url()
        try:
            size = 0
            with self.opener(Request(url, headers={"User-Agent": "miptv-panel/1.103"}), timeout=60) as response, tmp.open("wb") as out:
                modified = response.headers.get("Last-Modified")
                while chunk := response.read(262144):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ExtEpgError("файл слишком большой")
                    out.write(chunk)
            info = verify(tmp, "mlist_epg.xml.gz")
            tmp.replace(target)
            self.state["mlist_copy"] = {"at": time(), "ok": True, "size": size, "url": url, **info,
                                        "modified": parsedate_to_datetime(modified).timestamp() if modified else None}
        except Exception as error:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            self.state["mlist_copy"] = {**(self.state.get("mlist_copy") or {}), "at": time(), "ok": False, "error": self.explain(error)}
        self.save_state()
        return self.state["mlist_copy"]

    def check_site(self):
        """Дата «Последнее обновление файла EPG» на бесплатной странице epg.iptvx.one (время московское)."""
        result = {"url": FREE_PAGE, "checked_at": time()}
        try:
            with self.opener(Request(FREE_PAGE, headers={"User-Agent": "miptv-panel/1.103"}), timeout=20) as response:
                page = response.read(400000).decode("utf-8", "replace")
            found = SITE_DATE.search(page)
            if not found:
                raise ExtEpgError("на странице не найдена строка «Последнее обновление файла EPG»")
            day, month, year, hour, minute = map(int, found.groups())
            moment = datetime(year, month, day, hour, minute, tzinfo=zone("Europe/Moscow"))
            result.update(ok=True, site_at=moment.timestamp())
        except Exception as error:  # noqa: BLE001
            result.update(ok=False, error=self.explain(error))
        entry = self.state["files"].get("free/epg.xml.gz", {})
        result["ours_at"], result["ours_modified"] = entry.get("at"), entry.get("modified")
        if result.get("ok") and entry.get("at"):
            result["fresh"] = entry["at"] >= result["site_at"]
        return result
