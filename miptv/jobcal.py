"""«Календарь» EPG: все плановые и событийные задачи панели по дням недели, когда была последняя, сколько шла, нагрузка, сервер.

Расписания не дублируются: календарь читает их из мест, где они живут (наборы EPG KIT, внешние EPG, автообновление кинозалов,
пересканирование каталога, источники «Сайта ЭПГ портала»), и записывает изменения обратно туда же — правка в календаре видна в EPG KIT и наоборот.
"""
import json
from datetime import datetime, timedelta
from time import time
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .kit.collect import parse_schedule_days
from .jobtrack import error_summary
from .kit.store import normalize_days, normalize_schedule_times, parse_day_times, parse_schedule_times

SERVERS = {"operator": "Оператор", "stalker": "Сталкер", "astra": "Астра", "flyus": "Флюс", "emperor": "Император"}
# Пока подключён только «Оператор»: выбор другого сервера запоминается для будущего переноса, а работу выполняет «Оператор».
ACTIVE_SERVERS = ("operator",)
DAY_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
DAY_NAMES = {1: "Понедельник", 2: "Вторник", 3: "Среда", 4: "Четверг", 5: "Пятница", 6: "Суббота", 7: "Воскресенье"}


def zone(name, fallback="Europe/Berlin"):
    try:
        return ZoneInfo(name or fallback)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def hhmm(h, m=0):
    return f"{int(h):02d}:{int(m):02d}"


def to_display(day, clock, tz, display):
    """(день недели, 'ЧЧ:ММ') во времени задачи → то же во времени панели."""
    if tz == display:
        return day, clock
    now = datetime.now(tz)
    date = now.date() + timedelta(days=(day - now.isoweekday()) % 7)
    h, m = (int(x) for x in clock.split(":"))
    moved = datetime.combine(date, datetime.min.time(), tz).replace(hour=h, minute=m).astimezone(display)
    return moved.isoweekday(), hhmm(moved.hour, moved.minute)


ADVICE = (
    (("403", "forbidden", "запрещ"), "Сайт закрыл доступ с нашего адреса: проверьте прокси для этого сайта (EPG → Настройки EPG → прокси) или добавьте адрес в список проксируемых сайтов."),
    (("404", "not found", "не найден"), "Адрес источника изменился или страницы больше нет: откройте набор (название → EPG KIT → «Источники»), проверьте ссылку, при необходимости пересканируйте каналы источника."),
    (("429", "too many", "слишком много"), "Сайт ограничивает частоту запросов: увеличьте паузу между запросами (EPG KIT → настройки сбора) или запустите позже."),
    (("timeout", "timed out", "таймаут", "не ответил"), "Сайт долго не отвечает: чаще всего помогает повтор (он выполняется сам). Если повторяется постоянно — нужен прокси ближе к сайту."),
    (("ssl", "certificate", "сертификат"), "Проблема с сертификатом сайта: проверьте его адрес в источнике; сайт мог сменить домен."),
    (("name or service", "dns", "getaddrinfo", "не удалось определить"), "Адрес сайта не находится: проверьте домен в источнике или доступность DNS сервера."),
    (("500", "502", "503", "504", "bad gateway", "unavailable"), "Ошибка на стороне самого сайта: подождите, плановый повтор сработает сам. Вручную можно запустить кнопкой ▶."),
    (("ключ", "key", "401", "unauthorized"), "Проверьте ключ доступа (для IPTVX — в EPG → Настройки EPG) и срок подписки."),
    (("connection", "refused", "reset", "соединение"), "Соединение оборвано: проверьте прокси (EPG → Настройки EPG → «Проверить») и доступность сайта."),
)


def advice(reason):
    low = (reason or "").lower()
    for words, text in ADVICE:
        if any(w in low for w in words):
            return text
    return "Откройте журнал сборов набора (стрелка ↗ у названия) — там подробности по каждому каналу; затем запустите ▶ вручную после исправления."


class Calendar:
    def __init__(self, services):
        self.s = services

    # ---------- сервер, на котором работает задача ----------
    def default_server(self):
        row = self.s.db.one("SELECT server FROM job_prefs WHERE job='*'")
        value = (row or {}).get("server") or "operator"
        return value if value in SERVERS else "operator"

    def server_of(self, job):
        row = self.s.db.one("SELECT server FROM job_prefs WHERE job=?", (job,))
        return (row or {}).get("server") or self.default_server()

    def set_server(self, job, server):
        if server not in SERVERS:
            raise HTTPException(422, "Неизвестный сервер")
        with self.s.db.write() as conn:
            if not job:          # «все задачи на этот сервер»
                conn.execute("DELETE FROM job_prefs WHERE job!='*'")
            conn.execute("INSERT INTO job_prefs(job,server) VALUES(?,?) ON CONFLICT(job) DO UPDATE SET server=excluded.server", (job or "*", server))

    # ---------- история ----------
    def last_runs(self):
        out = {}
        for row in self.s.db.all("""SELECT r.* FROM job_runs r JOIN (SELECT job, MAX(id) mid FROM job_runs WHERE finished IS NOT NULL GROUP BY job) m ON m.mid=r.id"""):
            out[row["job"]] = row
        return out

    def averages(self):
        out = {}
        for row in self.s.db.all("""SELECT job, AVG(finished-started) d, AVG(cpu_avg) c, COUNT(*) n FROM
                                    (SELECT * FROM job_runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 2000) GROUP BY job"""):
            out[row["job"]] = {"avg_duration": row["d"], "avg_cpu": row["c"], "runs": row["n"]}
        return out

    def running(self):
        return {row["job"]: row["started"] for row in self.s.db.all("SELECT job, started FROM job_runs WHERE finished IS NULL")}

    def history(self, job=None, limit=60):
        limit = max(1, min(int(limit), 300))
        if job:
            rows = self.s.db.all("SELECT * FROM job_runs WHERE job=? ORDER BY id DESC LIMIT ?", (job, limit))
        else:
            rows = self.s.db.all("SELECT * FROM job_runs ORDER BY id DESC LIMIT ?", (limit,))
        out = [self._run_view(r) for r in rows]
        if job and job.split(":")[0] in ("kit", "kitsrc"):      # запуски до появления журнала — из истории самого EPG KIT
            kind, _, ref = job.partition(":")
            column = "source_id" if kind == "kitsrc" else "pack_id"
            extra = "" if kind == "kitsrc" else " AND source_id IS NULL"
            known = [o["started"] for o in out]
            for r in self.s.kit.store.all(f"SELECT started_at,finished_at,ok,channels,programmes FROM runs WHERE {column}=?{extra} ORDER BY id DESC LIMIT ?", (int(ref), limit)):
                if not any(abs(r["started_at"] - k) < 120 for k in known):
                    out.append({"id": 0, "job": job, "title": "", "kind": "kit", "server": None, "scheduled": None, "started": r["started_at"], "finished": r["finished_at"],
                                "ok": None if r["ok"] is None else bool(r["ok"]), "note": "", "channels": r["channels"], "programmes": r["programmes"],
                                "duration": (r["finished_at"] - r["started_at"]) if r["finished_at"] else None, "cpu_avg": None, "cpu_max": None, "load1": None})
            out.sort(key=lambda o: -o["started"])
            out = out[:limit]
        return out

    @staticmethod
    def _run_view(r):
        return {"id": r["id"], "job": r["job"], "title": r["title"], "kind": r["kind"], "server": r["server"], "scheduled": bool(r["scheduled"]),
                "started": r["started"], "finished": r["finished"], "ok": None if r["ok"] is None else bool(r["ok"]), "note": r["note"],
                "duration": (r["finished"] - r["started"]) if r["finished"] else None,
                "cpu_avg": r["cpu_avg"], "cpu_max": r["cpu_max"], "load1": r["load1"],
                "channels": r.get("channels"), "programmes": r.get("programmes")}

    def _links(self, key):
        kind, _, ref = key.partition(":")
        if kind == "kit":
            return f"#epg/kit/{ref}", f"#epg/kit/{ref}/runs"
        if kind == "kitsrc":
            src = self.s.kit.store.get_source(int(ref))
            return (f"#epg/kit/{src['pack_id']}/sources", f"#epg/kit/{src['pack_id']}/runs") if src else ("#epg/kit", "")
        if kind == "ext":
            return ("#epg/epgone" if ref == "epgone" else "#epg/iptvx"), "#epg/settings"
        if kind == "epgfilms":
            return "#channel/" + ref, "#epg"
        if kind == "scan":
            return "#catalog", ""
        if kind in ("stalker", "stalkercron"):
            return "#stalker/epg", "#epg/stalker"
        return "", ""

    def center(self, key, sources=None):
        """Страница каналов источника на сайте EPG-центра: у наборов EPG KIT — /kit/view/<имя>/, у IPTVX и EPG.one — /epgx/view/<файл>/."""
        kind, _, ref = key.partition(":")
        try:
            if kind in ("kit", "kitsrc"):
                pack_id = int(ref) if kind == "kit" else (self.s.kit.store.get_source(int(ref)) or {}).get("pack_id")
                pack = self.s.kit.store.get_pack(int(pack_id)) if pack_id else None
                if pack:
                    return f"/kit/view/{pack['slug']}/"
            if kind == "ext":
                return "/epgx/view/epgone-epg2/" if ref == "epgone" else "/epgx/view/iptvx-full/"
            if kind == "stalker":
                for x in sources if sources is not None else self.stalker_sources():
                    if int(x["id"]) == int(ref) and x.get("kit_slug"):
                        return f"/kit/view/{x['kit_slug']}/"
        except Exception:  # noqa: BLE001
            pass
        return ""

    def stalker_sources(self):
        """Источники ЭПГ портала (те же данные, что на странице «EPG для Сталкер портала»); на несколько секунд запоминаем."""
        cached = getattr(self, "_st_cache", None)
        if cached and time() - cached[0] < 20:
            return cached[1]
        try:
            rows = self.s.stalker.epgsite.sources()["sources"]
        except Exception as exc:  # noqa: BLE001
            self._st_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            rows = []
        else:
            self._st_error = ""
        self._st_cache = (time(), rows)
        return rows

    # ---------- свой планировщик Stalker ----------
    @staticmethod
    def _clock(value):
        """run_time в MySQL — TIME (приходит как timedelta) или строка «HH:MM:SS»."""
        if hasattr(value, "total_seconds"):
            seconds = int(value.total_seconds())
            return f"{seconds // 3600 % 24:02d}:{seconds % 3600 // 60:02d}"
        text = str(value or "").strip()
        parts = text.split(":")
        try:
            return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
        except (ValueError, IndexError):
            return ""

    def stalker_cron(self, with_error=False):
        """Расписание самого портала (таблица admin_epg_schedule, cron каждую минуту): по источникам. Время в таблице — по Helsinki."""
        error, rows, sources, table = "", [], {}, False
        try:
            site = self.s.stalker.epgsite
            sources = {int(x["id"]): x for x in site.sources()["sources"]}
            table = site._sched_table()
            if table:
                rows = self.s.stalker.db.all("SELECT * FROM admin_epg_schedule")
        except Exception as exc:  # noqa: BLE001 — портал недоступен: остальной календарь работает
            error = f"{type(exc).__name__}: {str(exc)[:160]}"
        out = {}
        for r in rows:
            sid = int(r["source_id"])
            item = out.setdefault(sid, {"id": sid, "src": sources.get(sid), "slots": [], "times": [], "mask": 0, "last": None, "rows": 0})
            item["rows"] += 1
            clock = self._clock(r.get("run_time"))
            mask = int(r.get("weekdays") or 0)
            item["mask"] |= mask
            if clock:
                item["times"].append(clock)
            for d in range(1, 8):
                if mask & (1 << (d - 1)) and clock:
                    item["slots"].append((d, clock))
            if r.get("last_run"):
                item["last"] = str(r["last_run"])
        result = list(out.values())
        if with_error:
            return result, {"error": error, "table": table, "rows": len(rows), "sources": sources}
        return result

    def stalker_overview(self):
        """Таблица для окна «Сталкер портал»: все источники ЭПГ портала, их расписание в Stalker и когда реально обновлялись."""
        cron, info = self.stalker_cron(with_error=True)
        by_id = {c["id"]: c for c in cron}
        display = zone(self.s.config.get("EPG_TIMEZONE", "Europe/Berlin"))
        rows = []
        for sid, src in info["sources"].items():
            c = by_id.get(sid)
            week = sorted({(to_display(d, t, ZoneInfo("Europe/Helsinki"), display)) for d, t in (c["slots"] if c else [])})
            panel = src.get("schedule") or {}
            rows.append({"id": sid, "name": src.get("prefix") or src["uri"].rsplit("/", 1)[-1], "uri": src["uri"], "local": bool(src.get("local")), "disabled": bool(src.get("disabled")),
                         "channels": src.get("channels"), "updated": self.helsinki_ts(src.get("updated")) if src.get("updated") else None, "age_hours": src.get("age_hours"),
                         "state": src.get("state"), "pending": bool(src.get("pending")), "cron": [f"{DAY_SHORT[d - 1]} {t}" for d, t in week],
                         "cron_last": self.helsinki_ts(c["last"]) if c and c["last"] else None, "panel": bool(panel.get("auto")),
                         "panel_when": [f"{DAY_SHORT[d - 1]} {hhmm(h)}" for d in (panel.get("days") or []) for h in (panel.get("hours") or [])] if panel.get("auto") else [],
                         "kit_slug": src.get("kit_slug") or "", "center": self.center(f"stalker:{sid}"), "editable": bool(c and c["rows"] == 1)})
        order = {"stale": 0, "aging": 1, "unknown": 2, "fresh": 3, "disabled": 4}
        rows.sort(key=lambda r: (order.get(r["state"], 5), r["name"].lower()))
        return {"error": info["error"], "table": info["table"], "cron_rows": info["rows"], "sources": rows}

    @staticmethod
    def helsinki_ts(text):
        try:
            return datetime.fromisoformat(str(text).replace("T", " ")[:19]).replace(tzinfo=ZoneInfo("Europe/Helsinki")).timestamp()
        except ValueError:
            return None

    # ---------- перечень задач ----------
    def jobs(self):
        display = zone(self.s.config.get("EPG_TIMEZONE", "Europe/Berlin"))
        last, avg, running = self.last_runs(), self.averages(), self.running()
        out = []

        def add(job):
            key = job["key"]
            job.setdefault("tz", str(display))
            job["server"] = self.server_of(key)
            run = last.get(key)
            if run:
                job["last"] = self._run_view(run)
            else:
                job["last"] = job.pop("fallback_last", None)
            job.pop("fallback_last", None)
            job.update(avg.get(key, {"avg_duration": None, "avg_cpu": None, "runs": 0}))
            job["running_since"] = running.get(key)
            job["link"], job["link2"] = self._links(key)
            job["center"] = self.center(key, self.stalker_sources() if key.startswith("stalker:") else [])
            tz = zone(job["tz"])
            job["week"] = sorted(({"day": d, "time": c} for d, c in (to_display(d0, c0, tz, display) for d0, c0 in job.pop("slots", []))),
                                 key=lambda x: (x["day"], x["time"]))
            out.append(job)

        store = self.s.kit.store
        packs = {p["id"]: p for p in store.list_packs()}
        for pack in packs.values():
            slots, per_day = [], parse_day_times(pack.get("schedule_hours"))
            if per_day is not None:
                slots = [(d, hhmm(h, m)) for d, times in per_day.items() for h, m in times]
            else:
                slots = [(d, hhmm(h, m)) for d in sorted(parse_schedule_days(pack.get("schedule_days"))) for h, m in parse_schedule_times(pack.get("schedule_hours") or "9")]
            add({"key": f"kit:{pack['id']}", "kind": "kit", "group": "EPG KIT", "title": pack.get("title") or pack["slug"], "enabled": bool(pack.get("enabled")),
                 "tz": pack.get("tz") or "Europe/Kyiv", "slots": slots if pack.get("enabled") else [], "edit": {"type": "kit", "days": pack.get("schedule_days") or "",
                                                                                                          "times": pack.get("schedule_hours") or "9"},
                 "runnable": True, "fallback_last": ({"at": pack["last_build_at"], "started": pack["last_build_at"], "finished": pack["last_build_at"], "duration": None,
                                                      "ok": None if pack.get("last_build_ok") is None else bool(pack["last_build_ok"]), "note": "", "cpu_avg": None,
                                                      "cpu_max": None, "load1": None, "server": None} if pack.get("last_build_at") else None)})
            for src in store.list_sources(pack["id"]):
                if (src.get("schedule_days") or "").strip() or (src.get("schedule_hours") or "").strip():
                    sp = parse_day_times(src.get("schedule_hours"))
                    sl = [(d, hhmm(h, m)) for d, t in sp.items() for h, m in t] if sp is not None else \
                         [(d, hhmm(h, m)) for d in sorted(parse_schedule_days(src.get("schedule_days"))) for h, m in parse_schedule_times(src.get("schedule_hours") or pack.get("schedule_hours") or "9")]
                    add({"key": f"kitsrc:{src['id']}", "kind": "kit", "group": "EPG KIT: свой график источника", "title": f"{pack.get('title') or pack['slug']} → {src['name']}",
                         "enabled": bool(src.get("enabled")) and bool(pack.get("enabled")), "tz": pack.get("tz") or "Europe/Kyiv", "slots": sl,
                         "edit": {"type": "kitsrc", "days": src.get("schedule_days") or "", "times": src.get("schedule_hours") or pack.get("schedule_hours") or "9"}, "runnable": True})

        ext = self.s.extepg
        for group, title in (("main", "IPTVX и бесплатные EPG"), ("epgone", "EPG.ONE")):
            sch = ext.sched(group)
            add({"key": f"ext:{group}", "kind": "ext", "group": "Внешние EPG", "title": title, "enabled": sch["auto"],
                 "slots": [(d, hhmm(h)) for d in sch["days"] for h in sch["hours"]] if sch["auto"] else [],
                 "edit": {"type": "ext", "days": ",".join(map(str, sch["days"])), "times": ",".join(str(h) for h in sch["hours"]), "auto": sch["auto"]}, "runnable": True})

        names = {r["id"]: r["name"] for r in self.s.db.all("SELECT id,name FROM channels")}
        for row in self.s.db.all("SELECT channel,enabled,days,hour,last_run,last_result FROM epg_auto"):
            add({"key": f"epgfilms:{row['channel']}", "kind": "films", "group": "Кинозалы: список фильмов из EPG", "title": names.get(row["channel"], row["channel"]),
                 "enabled": bool(row["enabled"]), "slots": [(int(d), hhmm(row["hour"])) for d in row["days"] if d.isdigit()] if row["enabled"] else [],
                 "edit": {"type": "films", "days": row["days"], "times": str(row["hour"])}, "runnable": True,
                 "fallback_last": {"at": row["last_run"], "started": row["last_run"], "finished": row["last_run"], "duration": None, "ok": None, "note": row["last_result"],
                                   "cpu_avg": None, "cpu_max": None, "load1": None, "server": None} if row["last_run"] else None})

        scan = self.s.db.one("SELECT enabled,days,hour,mode,last_run,last_result FROM scan_auto WHERE id=1")
        if scan:
            add({"key": "scan", "kind": "scan", "group": "Кинозалы: каталог", "title": "Пересканирование фильмов в портале" + (" (всё заново)" if scan["mode"] == "full" else " (только новые)"),
                 "enabled": bool(scan["enabled"]), "slots": [(int(d), hhmm(scan["hour"])) for d in scan["days"] if d.isdigit()] if scan["enabled"] else [],
                 "edit": {"type": "scan", "days": scan["days"], "times": str(scan["hour"])}, "runnable": True,
                 "fallback_last": {"at": scan["last_run"], "started": scan["last_run"], "finished": scan["last_run"], "duration": None, "ok": None, "note": scan["last_result"],
                                   "cpu_avg": None, "cpu_max": None, "load1": None, "server": None} if scan["last_run"] else None})

        cron = {c["id"]: c for c in self.stalker_cron()}
        helsinki = ZoneInfo("Europe/Helsinki")
        for src in self.stalker_sources():
            sid = int(src["id"])
            sch = src.get("schedule") or {}
            slots = [(int(d), hhmm(h)) for d in (sch.get("days") or []) for h in (sch.get("hours") or [])] if sch.get("auto") else []
            if sid in cron:
                slots += [to_display(d, t, helsinki, display) for d, t in cron[sid]["slots"]]
            upd = self.helsinki_ts(src.get("updated")) if src.get("updated") else None
            tail = src["uri"].rsplit("/", 1)[-1]
            state = {"fresh": "свежий", "aging": "пора обновить", "stale": "давно не обновлялся", "disabled": "выключен в Stalker", "unknown": "нет даты"}.get(src.get("state"), "")
            add({"key": f"stalker:{sid}", "kind": "stalker", "group": "Сталкер портал", "title": f"{src.get('prefix') or sid} · {tail}" + ("" if src.get("local") else " (внешний)"),
                 "enabled": not src.get("disabled"), "slots": sorted(set(slots)), "state_text": state, "stale": src.get("state") in ("stale", "aging"),
                 "edit": {"type": "stalker", "days": ",".join(map(str, sch.get("days") or [])) if sch.get("auto") else "", "times": ",".join(str(h) for h in sch.get("hours") or []) if sch.get("auto") else "", "auto": bool(sch.get("auto"))},
                 "runnable": True, "fallback_last": {"at": upd, "started": upd, "finished": upd, "duration": None, "ok": src.get("state") != "stale", "note": state, "cpu_avg": None, "cpu_max": None,
                                                     "load1": None, "server": None} if upd else None})
        return out

    def own_epg(self):
        info = self.s.epg.info()
        return {"built_at": info.get("built_at"), "error": info.get("error") or ""}

    def _week_runs(self, start_ts, end_ts):
        out = {}
        for r in self.s.db.all("SELECT * FROM job_runs WHERE started>=? AND started<?", (start_ts, end_ts)):
            out.setdefault(r["job"], []).append({"started": r["started"], "finished": r["finished"], "ok": None if r["ok"] is None else bool(r["ok"]), "channels": r["channels"],
                                                 "programmes": r["programmes"], "cpu_avg": r["cpu_avg"], "cpu_max": r["cpu_max"], "load1": r["load1"], "server": r["server"],
                                                 "note": r["note"], "scheduled": bool(r["scheduled"]), "src": 0})

        def synth(key, started, ok, note="", channels=None, programmes=None):
            if started and start_ts <= started < end_ts:
                out.setdefault(key, []).append({"started": started, "finished": started, "ok": ok, "channels": channels, "programmes": programmes, "cpu_avg": None, "cpu_max": None,
                                                "load1": None, "server": None, "note": note, "scheduled": None, "src": 2})
        try:
            for r in self.s.kit.store.all("SELECT pack_id,source_id,started_at,finished_at,ok,channels,programmes,errors_json FROM runs WHERE started_at>=? AND started_at<?", (start_ts, end_ts)):
                key = f"kitsrc:{r['source_id']}" if r["source_id"] else f"kit:{r['pack_id']}"
                try:
                    note = error_summary(json.loads(r["errors_json"] or "[]")).lstrip(" ·")
                except ValueError:
                    note = ""
                out.setdefault(key, []).append({"started": r["started_at"], "finished": r["finished_at"], "ok": None if r["ok"] is None else bool(r["ok"]), "channels": r["channels"],
                                                "programmes": r["programmes"], "cpu_avg": None, "cpu_max": None, "load1": None, "server": None, "note": note, "scheduled": None, "src": 1})
        except Exception:  # noqa: BLE001
            pass
        try:   # внешние EPG: панель помнит только последнее скачивание каждого файла
            files = self.s.extepg.state.get("files", {})
            for key, groups in (("ext:main", ("iptvx", "free")), ("ext:epgone", ("epgone",))):
                entries = [(k, v) for k, v in files.items() if k.split("/")[0] in groups]
                at = max([v.get("at") or 0 for _, v in entries] or [0])
                errs = [f"{k}: {v.get('error')}" for k, v in entries if v.get("error") and (v.get("error_at") or 0) >= (v.get("at") or 0)]
                big = next((v for k, v in entries if k.endswith("epg.xml.gz") and v.get("at")), {})
                if errs:
                    synth(key, max([v.get("error_at") or 0 for _, v in entries]), False, "; ".join(errs)[:300])
                synth(key, at, True, "", big.get("channels"), big.get("programmes"))
        except Exception:  # noqa: BLE001
            pass
        for r in self.s.db.all("SELECT channel,last_run,last_result FROM epg_auto WHERE last_run IS NOT NULL"):
            text = r["last_result"] or ""
            synth(f"epgfilms:{r['channel']}", r["last_run"], "не удалось" not in text, text[:300])
        scan = self.s.db.one("SELECT last_run,last_result FROM scan_auto WHERE id=1")
        if scan and scan["last_run"]:
            text = scan["last_result"] or ""
            synth("scan", scan["last_run"], not any(w in text.lower() for w in ("ошиб", "сбой", "не удалось")), text[:300])
        for src in self.stalker_sources():
            upd = self.helsinki_ts(src.get("updated")) if src.get("updated") else None
            if upd:
                synth(f"stalker:{int(src['id'])}", upd, src.get("state") != "stale", "Stalker скачал файл")
        for runs in out.values():
            runs.sort(key=lambda x: (x["started"], x["src"]))
        return out

    @staticmethod
    def _match(runs, ts):
        found = [r for r in runs if ts - 600 <= r["started"] < ts + 7200]
        if not found:
            return None
        best = found[0]
        if best["src"] == 1:   # у запуска из журнала EPG KIT нет нагрузки — берём её из нашего журнала, если он тоже есть
            twin = next((r for r in found if r["src"] == 0 and abs(r["started"] - best["started"]) < 120), None)
            if twin:
                best = {**best, **{k: twin[k] for k in ("cpu_avg", "cpu_max", "load1", "server", "scheduled")}}
        return best

    def week_view(self, offset=0, jobs=None):
        display = zone(self.s.config.get("EPG_TIMEZONE", "Europe/Berlin"))
        now = datetime.now(display)
        monday = now.date() - timedelta(days=now.isoweekday() - 1) + timedelta(weeks=max(-12, min(8, int(offset))))
        start = datetime.combine(monday, datetime.min.time(), display).timestamp()
        runs = self._week_runs(start - 86400, start + 8 * 86400)
        jobs = self.jobs() if jobs is None else jobs
        first = self.s.db.one("SELECT MIN(started) t FROM job_runs")
        journal_start = (first or {}).get("t") or time()
        days = [{"day": d, "date": (monday + timedelta(days=d - 1)).isoformat(), "items": []} for d in range(1, 8)]
        for job in jobs:
            for slot in job["week"]:
                hour, minute = (int(x) for x in slot["time"].split(":"))
                at = datetime.combine(monday + timedelta(days=slot["day"] - 1), datetime.min.time(), display).replace(hour=hour, minute=minute)
                ts = at.timestamp()
                run = self._match(runs.get(job["key"], []), ts)
                if run:
                    state = "running" if run["finished"] is None else "ok" if run["ok"] else "fail"
                else:
                    has_history = job["kind"] == "kit"       # у остальных задач раньше журнала запусков нет — «не было» утверждать нельзя
                    state = "pending" if ts > now.timestamp() else "missed" if has_history or ts >= journal_start else "nodata"
                item = {"time": slot["time"], "job": job["key"], "title": job["title"], "group": job["group"], "kind": job["kind"], "state": state,
                        "server": (run or {}).get("server") or job["server"], "enabled": job["enabled"], "stale": job.get("stale", False)}
                if run:
                    item["run"] = {k: run[k] for k in ("started", "finished", "channels", "programmes", "cpu_avg", "cpu_max", "note")}
                    item["run"]["error"] = run["note"] if state == "fail" else ""
                    item["run"]["advice"] = advice(run["note"]) if state == "fail" else ""
                    item["run"]["duration"] = (run["finished"] - run["started"]) if run["finished"] else None
                days[slot["day"] - 1]["items"].append(item)
        for entry in days:
            entry["items"].sort(key=lambda x: (x["time"], x["title"]))
        return {"journal_start": journal_start, "monday": monday.isoformat(), "offset": int(offset), "days": days, "today": now.date().isoformat()}

    def snapshot(self, offset=0):
        jobs = self.jobs()
        info = {j["key"]: {k: j.get(k) for k in ("title", "group", "kind", "enabled", "tz", "server", "edit", "runnable", "event", "avg_duration", "avg_cpu", "running_since", "link", "link2", "center")}
                | {"slots": [f"{DAY_SHORT[w['day'] - 1]} {w['time']}" for w in j["week"]]} for j in jobs}
        idle = [{"job": j["key"], "title": j["title"], "group": j["group"], "enabled": j["enabled"], "kind": j["kind"], "stale": j.get("stale", False), "state_text": j.get("state_text", ""),
                 "last_at": ((j.get("last") or {}).get("started") or (j.get("last") or {}).get("at")), "center": j.get("center", ""), "link": j.get("link", "")} for j in jobs if not j["week"]]
        return {"now": time(), "tz": self.s.config.get("EPG_TIMEZONE", "Europe/Berlin"), "servers": [{"id": k, "name": v, "active": k in ACTIVE_SERVERS} for k, v in SERVERS.items()],
                "default_server": self.default_server(), "jobs": info, "idle": idle, "own_epg": self.own_epg(), "stalker_error": getattr(self, "_st_error", ""), **self.week_view(offset, jobs)}

    # ---------- запуск и правка ----------
    def run(self, key):
        kind, _, ref = key.partition(":")
        s = self.s
        if kind == "kit":
            started = s.kit.start_pack_build(int(ref), scheduled=False)
        elif kind == "kitsrc":
            started = s.kit.start_source_run(int(ref), rebuild=True)
        elif kind == "ext":
            from .extepg import MAIN_GROUPS
            started = s.extepg.run(only_groups=list(MAIN_GROUPS) if ref == "main" else ["epgone"])
        elif kind == "epgfilms":
            started = s.autoupdate.start(ref)
        elif key == "scan":
            row = s.db.one("SELECT mode FROM scan_auto WHERE id=1") or {"mode": "new"}
            started = s.scanner.start(row["mode"])
        elif kind in ("stalker", "stalkercron"):
            s.stalker.epgsite.refresh_now("календарь", int(ref))
            started = True
        else:
            raise HTTPException(404, "Неизвестная задача")
        if started is False:
            raise HTTPException(409, "Эта задача уже выполняется")
        return {"started": True}

    def set_schedule(self, key, days, times, auto=None, server=None):
        kind, _, ref = key.partition(":")
        if server:
            self.set_server(key, server)
        s = self.s
        day_list = sorted({int(d) for d in days if 1 <= int(d) <= 7})
        if kind in ("kit", "kitsrc"):
            try:
                fields = {"schedule_days": normalize_days(day_list), "schedule_hours": normalize_schedule_times(times or "", allow_empty=kind == "kitsrc")}
                if "=" in (times or ""):         # своё время на каждый день: «1=9:30|2+5=10:30,16» — дни берутся из самой записи
                    fields["schedule_days"] = normalize_days(sorted({d for d in parse_day_times(times) or {}}))
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            (s.kit.store.update_pack if kind == "kit" else s.kit.store.update_source)(int(ref), **fields)
            if kind == "kit" and auto is not None:
                s.kit.store.update_pack(int(ref), enabled=bool(auto))
        elif kind == "ext":
            hours = self._hours(times)
            s.extepg.save_sched(ref, auto=auto, hours=hours or None, days=day_list or None)
        elif kind == "epgfilms":
            hours = self._hours(times)
            with s.db.write() as conn:
                conn.execute("UPDATE epg_auto SET days=?, hour=?, enabled=COALESCE(?,enabled) WHERE channel=?",
                             ("".join(map(str, day_list)) or "1234567", hours[0] if hours else 3, None if auto is None else int(bool(auto)), ref))
        elif key == "scan":
            hours = self._hours(times)
            with s.db.write() as conn:
                conn.execute("UPDATE scan_auto SET days=?, hour=?, enabled=COALESCE(?,enabled) WHERE id=1",
                             ("".join(map(str, day_list)) or "1234567", hours[0] if hours else 5, None if auto is None else int(bool(auto))))
        elif kind == "stalkercron":
            site = s.stalker.epgsite
            rows = s.stalker.db.all("SELECT * FROM admin_epg_schedule WHERE source_id=%s", (int(ref),))
            if len(rows) != 1:
                raise HTTPException(409, "У источника в Stalker несколько строк расписания — правьте их в самом Stalker")
            parsed = parse_schedule_times(times or "", default="")
            if not parsed or not day_list:
                raise HTTPException(422, "Укажите дни и время (например 6:30)")
            clock, mask = hhmm(*parsed[0]), sum(1 << (d - 1) for d in day_list)
            s.stalker.db.execute("UPDATE admin_epg_schedule SET run_time=%s, weekdays=%s WHERE source_id=%s", (clock, mask, int(ref)))
            s.stalker.log("календарь", "update", "epgschedule", int(ref), f"Расписание ЭПГ в Stalker: {clock}, дни {day_list}", {"run_time": rows[0].get("run_time"), "weekdays": rows[0].get("weekdays")}, {"run_time": clock, "weekdays": mask})
            s.stalker.forget()
        elif kind == "stalker":
            s.stalker.epgsite.save_schedule("календарь", int(ref), True if auto is None else auto, day_list, self._hours(times))
        else:
            raise HTTPException(404, "У этой задачи нет расписания")
        return {"saved": True}

    def toggle(self, key, enabled):
        kind, _, ref = key.partition(":")
        s = self.s
        if kind == "kit":
            s.kit.store.update_pack(int(ref), enabled=bool(enabled))
        elif kind == "kitsrc":
            s.kit.store.update_source(int(ref), enabled=bool(enabled))
        elif kind == "ext":
            s.extepg.save_sched(ref, auto=bool(enabled))
        elif kind == "epgfilms":
            with s.db.write() as conn:
                conn.execute("UPDATE epg_auto SET enabled=? WHERE channel=?", (int(bool(enabled)), ref))
        elif key == "scan":
            with s.db.write() as conn:
                conn.execute("UPDATE scan_auto SET enabled=? WHERE id=1", (int(bool(enabled)),))
        elif kind == "stalker":
            raise HTTPException(409, "Источник Stalker включается и выключается на странице «EPG для Сталкер портала»")
        else:
            raise HTTPException(409, "Эту задачу выключить из календаря нельзя — правьте в самом Stalker")
        return {"saved": True}

    def stats(self, days=14):
        """Сводка для окна «Статистика»: по дням и часам, самые долгие и сбойные задачи, последние сбои с причинами, нагрузка и серверы."""
        days = max(1, min(int(days), 60))
        display = zone(self.s.config.get("EPG_TIMEZONE", "Europe/Berlin"))
        today = datetime.now(display).date()
        since = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), display).timestamp()
        store = self.s.kit.store
        packs = {p["id"]: p["title"] or p["slug"] for p in store.list_packs()}
        runs, seen = [], []     # {job,title,started,duration,ok,cpu,cpu_max,server,channels,programmes,note}
        for r in self.s.db.all("SELECT * FROM job_runs WHERE started>=? AND finished IS NOT NULL", (since,)):
            runs.append({"job": r["job"], "title": r["title"], "started": r["started"], "duration": r["finished"] - r["started"], "ok": bool(r["ok"]), "cpu": r["cpu_avg"],
                         "cpu_max": r["cpu_max"], "server": r["server"], "channels": r["channels"], "programmes": r["programmes"], "note": r["note"] or ""})
            seen.append((r["job"], r["started"]))
        for r in store.all("SELECT pack_id,source_id,started_at,finished_at,ok,channels,programmes,errors_json FROM runs WHERE started_at>=? AND finished_at IS NOT NULL", (since,)):
            key = f"kitsrc:{r['source_id']}" if r["source_id"] else f"kit:{r['pack_id']}"
            if any(j == key and abs(t - r["started_at"]) < 120 for j, t in seen):
                continue
            try:
                note = error_summary(json.loads(r["errors_json"] or "[]")).lstrip(" ·")
            except ValueError:
                note = ""
            runs.append({"job": key, "title": packs.get(r["pack_id"], key) + (" → источник" if r["source_id"] else ""), "started": r["started_at"], "duration": r["finished_at"] - r["started_at"],
                         "ok": bool(r["ok"]), "cpu": None, "cpu_max": None, "server": None, "channels": r["channels"], "programmes": r["programmes"], "note": note})
        per_day = {(today - timedelta(days=i)).isoformat(): {"ok": 0, "fail": 0, "seconds": 0.0, "programmes": 0} for i in range(days - 1, -1, -1)}
        hours, by_job, by_server = [0] * 24, {}, {}
        hours_split = [{"ok": 0, "fail": 0} for _ in range(24)]
        for r in runs:
            moment = datetime.fromtimestamp(r["started"], display)
            day = per_day.get(moment.date().isoformat())
            if day is not None:
                day["ok" if r["ok"] else "fail"] += 1
                day["seconds"] += r["duration"]
                day["programmes"] += r["programmes"] or 0
            hours[moment.hour] += 1
            hours_split[moment.hour]["ok" if r["ok"] else "fail"] += 1
            row = by_job.setdefault(r["job"], {"job": r["job"], "title": r["title"], "runs": 0, "fail": 0, "sum": 0.0, "max": 0.0, "cpu": [], "reason": "", "reason_at": 0})
            row["runs"] += 1
            row["sum"] += r["duration"]
            row["max"] = max(row["max"], r["duration"])
            if r["cpu"] is not None:
                row["cpu"].append(r["cpu"])
            if not r["ok"]:
                row["fail"] += 1
                if r["started"] >= row["reason_at"]:
                    row["reason"], row["reason_at"] = r["note"], r["started"]
            srv = by_server.setdefault(r["server"] or "operator", {"runs": 0, "seconds": 0.0, "cpu": []})
            srv["runs"] += 1
            srv["seconds"] += r["duration"]
            if r["cpu"] is not None:
                srv["cpu"].append(r["cpu"])
        table = [{"job": x["job"], "title": x["title"], "runs": x["runs"], "fail": x["fail"], "avg": x["sum"] / x["runs"], "max": x["max"], "total": x["sum"],
                  "cpu": (sum(x["cpu"]) / len(x["cpu"])) if x["cpu"] else None, "reason": x["reason"], "advice": advice(x["reason"]) if x["fail"] else ""} for x in by_job.values()]
        failures = sorted([r for r in runs if not r["ok"]], key=lambda r: -r["started"])[:30]
        total = len(runs)
        return {"days": [{"date": d, **v} for d, v in per_day.items()], "hours": hours, "hours_split": hours_split, "running": [{"job": k, "since": v} for k, v in self.running().items()], "total": total, "failed": sum(1 for r in runs if not r["ok"]),
                "seconds": sum(r["duration"] for r in runs), "busiest_hour": max(range(24), key=lambda h: hours[h]) if total else None,
                "slowest": sorted(table, key=lambda r: -r["avg"])[:10], "heaviest": sorted(table, key=lambda r: -r["total"])[:10],
                "failing": sorted([r for r in table if r["fail"]], key=lambda r: -r["fail"])[:10],
                "recent_failures": [{"job": r["job"], "title": r["title"], "at": r["started"], "duration": r["duration"], "reason": r["note"] or "причина не записана", "advice": advice(r["note"]), "link": self._links(r["job"])[0]} for r in failures],
                "servers": [{"server": k, "runs": v["runs"], "seconds": v["seconds"], "cpu": (sum(v["cpu"]) / len(v["cpu"])) if v["cpu"] else None} for k, v in by_server.items()],
                "journal_start": min([r["started"] for r in runs], default=None)}

    @staticmethod
    def _hours(times):
        out = []
        for part in str(times or "").replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                hour = int(part.split(":")[0].split(".")[0])
            except ValueError as error:
                raise HTTPException(422, f"Не понял время «{part}». Пишите так: 9 или 9:30") from error
            if not 0 <= hour <= 23:
                raise HTTPException(422, "Час от 0 до 23")
            out.append(hour)
        return sorted(set(out))


class RunInput(BaseModel):
    job: str = Field(max_length=80)


class ScheduleInput(BaseModel):
    job: str = Field(max_length=80)
    days: list[int] = Field(default_factory=list, max_length=7)
    times: str = Field(default="", max_length=200)
    auto: bool | None = None
    server: str | None = Field(default=None, max_length=20)


class EnabledInput(BaseModel):
    job: str = Field(max_length=80)
    enabled: bool


class ServerInput(BaseModel):
    job: str = Field(default="", max_length=80)
    server: str = Field(max_length=20)


def calendar_router(services, require):
    router = APIRouter(prefix="/api/admin/calendar", dependencies=[Depends(require)])
    cal = services.calendar

    @router.get("")
    def overview(week: int = 0):
        return cal.snapshot(week)

    @router.get("/history")
    def history(job: str = "", limit: int = 60):
        return {"runs": cal.history(job or None, limit)}

    @router.post("/run")
    def run(body: RunInput):
        return cal.run(body.job)

    @router.put("/schedule")
    def schedule(body: ScheduleInput):
        return cal.set_schedule(body.job, body.days, body.times, body.auto, body.server)

    @router.put("/enabled")
    def enabled(body: EnabledInput):
        return cal.toggle(body.job, body.enabled)

    @router.get("/stalker")
    def stalker_view():
        return cal.stalker_overview()

    @router.get("/stats")
    def stats(days: int = 14):
        return cal.stats(days)

    @router.put("/server")
    def server(body: ServerInput):
        cal.set_server(body.job, body.server)
        return {"saved": True}

    return router
