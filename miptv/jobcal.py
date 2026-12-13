"""«Календарь» EPG: все плановые и событийные задачи панели по дням недели, когда была последняя, сколько шла, нагрузка, сервер.

Расписания не дублируются: календарь читает их из мест, где они живут (наборы EPG KIT, внешние EPG, автообновление кинозалов,
пересканирование каталога, источники «Сайта ЭПГ портала»), и записывает изменения обратно туда же — правка в календаре видна в EPG KIT и наоборот.
"""
from datetime import datetime, timedelta
from time import time
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .kit.collect import parse_schedule_days
from .kit.store import normalize_days, normalize_schedule_times, parse_day_times, parse_schedule_times

SERVERS = {"operator": "Оператор", "emperor": "Император"}      # «Император» появится позже; пока всё выполняет «Оператор»
ACTIVE_SERVERS = ("operator",)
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
        return [self._run_view(r) for r in rows]

    @staticmethod
    def _run_view(r):
        return {"id": r["id"], "job": r["job"], "title": r["title"], "kind": r["kind"], "server": r["server"], "scheduled": bool(r["scheduled"]),
                "started": r["started"], "finished": r["finished"], "ok": None if r["ok"] is None else bool(r["ok"]), "note": r["note"],
                "duration": (r["finished"] - r["started"]) if r["finished"] else None,
                "cpu_avg": r["cpu_avg"], "cpu_max": r["cpu_max"], "load1": r["load1"]}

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

        try:
            epgsite = self.s.stalker.epgsite
            for src in epgsite.sources()["sources"]:
                sch = src.get("schedule") or {}
                if sch.get("auto"):
                    add({"key": f"stalker:{int(src['id'])}", "kind": "stalker", "group": "Сталкер: источники ЭПГ портала", "title": f"{src.get('prefix') or src['id']} · {src['uri'].rsplit('/', 1)[-1]}",
                         "enabled": True, "slots": [(int(d), hhmm(h)) for d in sch.get("days") or [] for h in sch.get("hours") or []],
                         "edit": {"type": "stalker", "days": ",".join(map(str, sch.get("days") or [])), "times": ",".join(str(h) for h in sch.get("hours") or []), "auto": True},
                         "runnable": True, "fallback_last": {"at": sch.get("last"), "started": sch.get("last"), "finished": sch.get("last"), "duration": None, "ok": None,
                                                             "note": "", "cpu_avg": None, "cpu_max": None, "load1": None, "server": None} if sch.get("last") else None})
        except Exception:  # noqa: BLE001 — Stalker недоступен: календарь остальных задач всё равно показываем
            pass

        info = self.s.epg.info()
        add({"key": "own", "kind": "event", "group": "Событийные", "title": "Пересборка общего EPG панели (наши каналы)", "enabled": True, "slots": [], "event": "после изменения очередей каналов",
             "runnable": True, "fallback_last": {"at": info.get("built_at"), "started": info.get("built_at"), "finished": info.get("built_at"), "duration": None, "ok": not info.get("error"),
                                                 "note": info.get("error") or "", "cpu_avg": None, "cpu_max": None, "load1": None, "server": None} if info.get("built_at") else None})
        return out

    def week(self, jobs=None):
        jobs = self.jobs() if jobs is None else jobs
        days = {d: [] for d in range(1, 8)}
        for job in jobs:
            for slot in job["week"]:
                days[slot["day"]].append({"time": slot["time"], "job": job["key"], "title": job["title"], "kind": job["kind"], "group": job["group"],
                                          "server": job["server"], "last": job.get("last"), "avg_duration": job.get("avg_duration"), "running": bool(job.get("running_since"))})
        for items in days.values():
            items.sort(key=lambda x: (x["time"], x["title"]))
        return days

    def snapshot(self):
        jobs = self.jobs()
        return {"now": time(), "tz": self.s.config.get("EPG_TIMEZONE", "Europe/Berlin"), "day_names": DAY_NAMES, "servers": [{"id": k, "name": v, "active": k in ACTIVE_SERVERS} for k, v in SERVERS.items()],
                "default_server": self.default_server(), "jobs": jobs, "week": self.week(jobs)}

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
        elif kind == "stalker":
            s.stalker.epgsite.refresh_now("календарь", int(ref))
            started = True
        elif key == "own":
            s.epg.request(s.schedule)
            started = True
        else:
            raise HTTPException(404, "Неизвестная задача")
        if started is False:
            raise HTTPException(409, "Эта задача уже выполняется")
        return {"started": True}

    def set_schedule(self, key, days, times, auto=None):
        kind, _, ref = key.partition(":")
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
        elif kind == "stalker":
            s.stalker.epgsite.save_schedule("календарь", int(ref), True if auto is None else auto, day_list, self._hours(times))
        else:
            raise HTTPException(404, "У этой задачи нет расписания")
        return {"saved": True}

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


class ServerInput(BaseModel):
    job: str = Field(default="", max_length=80)
    server: str = Field(max_length=20)


def calendar_router(services, require):
    router = APIRouter(prefix="/api/admin/calendar", dependencies=[Depends(require)])
    cal = services.calendar

    @router.get("")
    def overview():
        return cal.snapshot()

    @router.get("/history")
    def history(job: str = "", limit: int = 60):
        return {"runs": cal.history(job or None, limit)}

    @router.post("/run")
    def run(body: RunInput):
        return cal.run(body.job)

    @router.put("/schedule")
    def schedule(body: ScheduleInput):
        return cal.set_schedule(body.job, body.days, body.times, body.auto)

    @router.put("/server")
    def server(body: ServerInput):
        cal.set_server(body.job, body.server)
        return {"saved": True}

    return router
