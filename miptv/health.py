"""Постоянные замеры «Оператора»: нагрузка, процессор, связь со «Сталкером», сколько каналов зависло.

Раньше истории нагрузки не было (sar не установлен), и ночные сбои объяснить было нечем. Теперь раз в 30 секунд в базу пишется
срез, а по каждому часу видно: сколько было сбоев и что при этом происходило с нагрузкой и связью. Хранится 30 суток.
Только чтение системы; на серверах ничего не меняется.
"""
import logging
import os
import socket
from time import monotonic, time

from .media import WORKERS

LOG = logging.getLogger(__name__)
INTERVAL = 30
KEEP_SECONDS = 30 * 86400
STALE_SECONDS = 20       # плейлист канала не обновлялся дольше — канал «стоит»


def read_cpu(path="/proc/stat"):
    try:
        with open(path) as f:
            parts = [int(x) for x in f.readline().split()[1:9]]
    except (OSError, ValueError):
        return None
    return parts  # user nice system idle iowait irq softirq steal


def cpu_shares(before, after):
    if not before or not after:
        return None, None, None
    delta = [b - a for a, b in zip(before, after)]
    total = sum(delta)
    if total <= 0:
        return None, None, None
    return delta[3] * 100 / total, delta[4] * 100 / total, delta[7] * 100 / total


def link_ms(host, port, timeout=3.0):
    began = monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError:
        return None
    return (monotonic() - began) * 1000


def ffmpeg_count(proc="/proc"):
    total = 0
    try:
        for name in os.listdir(proc):
            if name.isdigit():
                try:
                    with open(f"{proc}/{name}/comm") as f:
                        total += f.read().strip() == "ffmpeg"
                except OSError:
                    pass
    except OSError:
        return None
    return total


class Health:
    def __init__(self, database, config, engine=None):
        self.db, self.config, self.engine = database, config, engine
        self.before = None
        self.last = None       # монотонное время прошлого замера: если замер опоздал — сама панель/сервер замирали

    def channels(self):
        playing = stale = 0
        runners = getattr(self.engine, "channels", None) or {}
        for runner in list(runners.values()):
            if runner.state != "playing":
                continue
            playing += 1
            try:
                age = time() - (self.config.root / "hls" / runner.id / "index.m3u8").stat().st_mtime
            except OSError:
                age = 999
            stale += age > STALE_SECONDS
        return playing, stale

    def sample(self, now=None):
        now = int(time() if now is None else now) // INTERVAL * INTERVAL
        after = read_cpu()
        idle, wait, steal = cpu_shares(self.before, after)
        self.before = after
        try:
            load1 = os.getloadavg()[0]
        except OSError:
            load1 = None
        free = None
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        free = int(line.split()[1]) / 1024
                        break
        except (OSError, ValueError):
            pass
        spec = WORKERS["stalker"]
        ms = link_ms(spec["host"], int(spec["port"]))
        playing, stale = self.channels()
        tick = monotonic()
        lag = max(0.0, tick - self.last - INTERVAL) if self.last is not None else 0.0
        self.last = tick
        with self.db.write() as conn:
            conn.execute("INSERT OR REPLACE INTO health_samples(at,load1,cpu_idle,iowait,steal,mem_free,link_ms,playing,stale,procs,lag) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (now, load1, idle, wait, steal, free, ms, playing, stale, ffmpeg_count(), lag))
            conn.execute("DELETE FROM health_samples WHERE at<?", (now - KEEP_SECONDS,))


def report(db, days=7, now=None):
    """По часам: сбои (incidents) рядом с замерами нагрузки и связи; сверху — самые тяжёлые часы."""
    now = time() if now is None else now
    since = int(now) - days * 86400
    hours = {}
    for r in db.all("SELECT at,load1,cpu_idle,iowait,steal,link_ms,playing,stale,lag FROM health_samples WHERE at>? ORDER BY at", (since,)):
        key = int(r["at"]) // 3600 * 3600
        h = hours.setdefault(key, {"hour": key, "samples": 0, "load": [], "idle": [], "wait": [], "steal": [], "link": [], "link_lost": 0,
                                   "stale_max": 0, "lag_max": 0, "playing": 0, "incidents": 0, "films": 0, "mux": 0, "kinds": {}})
        h["samples"] += 1
        for name, col in (("load", "load1"), ("idle", "cpu_idle"), ("wait", "iowait"), ("steal", "steal")):
            if r[col] is not None:
                h[name].append(r[col])
        if r["link_ms"] is None:
            h["link_lost"] += 1
        else:
            h["link"].append(r["link_ms"])
        h["stale_max"] = max(h["stale_max"], r["stale"] or 0)
        h["lag_max"] = max(h["lag_max"], r["lag"] or 0)
        h["playing"] = max(h["playing"], r["playing"] or 0)
    for r in db.all("SELECT at,kind FROM incidents WHERE kind!='restart' AND at>?", (since,)):
        key = int(r["at"]) // 3600 * 3600
        h = hours.setdefault(key, {"hour": key, "samples": 0, "load": [], "idle": [], "wait": [], "steal": [], "link": [], "link_lost": 0,
                                   "stale_max": 0, "lag_max": 0, "playing": 0, "incidents": 0, "films": 0, "mux": 0, "kinds": {}})
        h["incidents"] += 1
        h["mux"] += r["kind"] == "mux"
        h["kinds"][r["kind"]] = h["kinds"].get(r["kind"], 0) + 1
    rows = []
    for key in sorted(hours, reverse=True):
        h = hours[key]
        avg = lambda xs: sum(xs) / len(xs) if xs else None
        rows.append({"hour": key, "incidents": h["incidents"], "mux": h["mux"], "kinds": h["kinds"], "samples": h["samples"],
                     "load_avg": avg(h["load"]), "load_max": max(h["load"]) if h["load"] else None,
                     "idle_min": min(h["idle"]) if h["idle"] else None, "wait_max": max(h["wait"]) if h["wait"] else None,
                     "steal_max": max(h["steal"]) if h["steal"] else None,
                     "link_avg": avg(h["link"]), "link_max": max(h["link"]) if h["link"] else None, "link_lost": h["link_lost"],
                     "stale_max": h["stale_max"], "lag_max": h["lag_max"], "playing": h["playing"]})
    return {"hours": rows, "verdict": verdict(rows), "since": since,
            "total": db.one("SELECT COUNT(*) AS n FROM health_samples")["n"]}


def verdict(rows):
    """Короткий вывод простыми словами: что совпадает со сбоями — связь, процессор или ничего (тогда виноваты файлы)."""
    bad = [r for r in rows if r["incidents"] >= 3 and r["samples"] >= 10]
    if not bad:
        return "Часов с заметными сбоями и замерами пока нет — вывод появится, когда накопятся данные (замеры идут каждые 30 секунд)."
    froze = [r for r in bad if (r["lag_max"] or 0) >= 20]
    lost = [r for r in bad if r not in froze and (r["link_lost"] >= 1 or (r["link_max"] or 0) > 500)]
    busy = [r for r in bad if (r["idle_min"] is not None and r["idle_min"] < 5) or (r["wait_max"] or 0) > 30 or (r["steal_max"] or 0) > 10]
    rest = [r for r in bad if r not in lost and r not in busy and r not in froze]
    parts = [f"Часов со сбоями (3 и больше): {len(bad)}."]
    if froze:
        parts.append(f"В {len(froze)} из них сама панель/«Оператор» замирали на 20 секунд и дольше (замер опоздал) — это не связь и не файлы, а зависание на «Операторе».")
    if lost:
        parts.append(f"В {len(lost)} из них пропадала или тормозила связь с «Сталкером» — вероятная причина: сеть между серверами.")
    if busy:
        parts.append(f"В {len(busy)} из них «Оператор» упирался в процессор/диск или хостер забирал время процессора.")
    if rest:
        parts.append(f"В {len(rest)} из них связь и нагрузка были в норме — тогда виноваты отдельные файлы фильмов (см. «Битые фильмы»).")
    return " ".join(parts)


BUCKET = 600  # график: одно деление — 10 минут


def timeline(db, days=1, now=None):
    """Для графика: по 10-минутным отрезкам — сбои, нагрузка «Оператора», процессор «Сталкера», связь, замирания."""
    now = time() if now is None else now
    since = int(now) // BUCKET * BUCKET - days * 86400
    out = {}
    blank = lambda t: {"t": t, "inc": 0, "mux": 0, "load": None, "idle": None, "link": None, "lost": 0, "stale": 0, "lag": 0, "scpu": None, "n": 0}
    for r in db.all("SELECT at,load1,cpu_idle,link_ms,stale,lag FROM health_samples WHERE at>=? ORDER BY at", (since,)):
        b = out.setdefault(int(r["at"]) // BUCKET * BUCKET, blank(int(r["at"]) // BUCKET * BUCKET))
        b["n"] += 1
        if r["load1"] is not None:
            b["load"] = max(b["load"] or 0, r["load1"])
        if r["cpu_idle"] is not None:
            b["idle"] = min(100 if b["idle"] is None else b["idle"], r["cpu_idle"])
        if r["link_ms"] is None:
            b["lost"] += 1
        else:
            b["link"] = max(b["link"] or 0, r["link_ms"])
        b["stale"] = max(b["stale"], r["stale"] or 0)
        b["lag"] = max(b["lag"], r["lag"] or 0)
    for r in db.all("SELECT at,kind FROM incidents WHERE kind!='restart' AND at>=?", (since,)):
        b = out.setdefault(int(r["at"]) // BUCKET * BUCKET, blank(int(r["at"]) // BUCKET * BUCKET))
        b["inc"] += 1
        b["mux"] += r["kind"] == "mux"
    for r in db.all("SELECT at,cpu FROM stalker_samples WHERE at>=? ORDER BY at", (since,)):
        b = out.setdefault(int(r["at"]) // BUCKET * BUCKET, blank(int(r["at"]) // BUCKET * BUCKET))
        if r["cpu"] is not None:
            b["scpu"] = max(b["scpu"] or 0, r["cpu"])
    return {"since": since, "now": int(now), "bucket": BUCKET, "points": [out[k] for k in sorted(out)]}


def incidents(db, days=1, kind="", channel="", limit=300, now=None):
    now = time() if now is None else now
    where, args = ["at>?"], [now - days * 86400]
    if kind:
        where.append("kind=?")
        args.append(kind)
    if channel:
        where.append("channel=?")
        args.append(channel)
    rows = db.all("SELECT at,channel,film_id,title,kind,minute,code,detail FROM incidents WHERE " + " AND ".join(where)
                  + " ORDER BY at DESC LIMIT ?", (*args, max(1, min(limit, 1000))))
    counts = db.all("SELECT kind,COUNT(*) AS n FROM incidents WHERE at>? GROUP BY kind ORDER BY n DESC", (now - days * 86400,))
    channels = [r["channel"] for r in db.all("SELECT DISTINCT channel FROM incidents WHERE at>? ORDER BY channel", (now - days * 86400,))]
    return {"rows": rows, "counts": counts, "channels": channels}


def collect_info(db, config):
    """Что именно панель замеряет и пишет, как часто, сколько хранит и сколько записей накопилось."""
    from . import broken, engine
    spec = WORKERS["stalker"]

    def stat(table, column="at"):
        row = db.one(f"SELECT COUNT(*) AS n, MIN({column}) AS a, MAX({column}) AS b FROM {table}") or {}
        return {"rows": row.get("n", 0), "first": row.get("a"), "last": row.get("b")}

    items = [
        {"name": "Замеры «Оператора»", "table": "health_samples", "every": "каждые 30 секунд", "keep": "30 суток",
         "reads": "нагрузка (load), свободный/занятый процессор, ожидание диска, время, которое забирает хостер, свободная память, "
                  "число процессов ffmpeg, сколько каналов играет и сколько стоит (плейлист не обновлялся > 20 с), опоздание самого замера "
                  "(если панель или сервер замирали)", **stat("health_samples")},
        {"name": f"Связь со «Сталкером» ({spec['host']}:{spec['port']})", "table": "health_samples.link_ms", "every": "в каждом замере (30 с)",
         "keep": "30 суток", "reads": "время установки TCP-соединения с ssh «Сталкера» (мс); пусто — соединение не прошло за 3 секунды",
         **stat("health_samples")},
        {"name": "Замеры «Сталкера»", "table": "stalker_samples", "every": "раз в минуту", "keep": "7 суток",
         "reads": "онлайн абонентов портала, процессор, нагрузка, память, сеть сервера «Сталкер»", **stat("stalker_samples")},
        {"name": "Журнал сбоев (вечный)", "table": "incidents", "every": "при каждом сбое", "keep": "180 суток",
         "reads": "время, канал, фильм, вид сбоя (" + ", ".join(broken.KINDS.values()) + "), минута фильма, код ffmpeg, хвост журнала ffmpeg",
         **stat("incidents")},
        {"name": "Битые фильмы", "table": "bad_films", "every": "при каждом сбое фильма пересчитывается",
         "keep": "пока оператор не вернёт фильм", "reads": "фильм, причина, число сбоев, место сбоя, статус", **stat("bad_films", "last_at")},
        {"name": "Журнал каналов", "table": "channel_log", "every": "при каждом событии канала", "keep": "72 часа (до 3000 записей на канал)",
         "reads": "всё, что канал пишет сам: фильм в эфире, повторы, пропуски, ошибки", **stat("channel_log")},
    ]
    return {
        "items": items,
        "rules": [
            f"Фильм зависшим считается, если плейлист канала не обновлялся {engine.STALL_SECONDS} секунд.",
            f"После сбоя панель продолжает фильм с того же места до {engine.RETRIES} раз, пауза {engine.RETRY_PAUSE} секунд.",
            f"Фильм попадает в «Битые», если 3+ сбоя в пределах {broken.SAME_PLACE} минут одного места за 7 дней, "
            "либо пропущен после повторов, либо не принимается мультиплексором, либо дважды не открылся, либо 5+ сбоев в разных местах.",
            "Общие обрывы мультиплексора (несколько каналов сразу) записываются, но виной фильма не считаются.",
            "Час считается «со сбоями» от 3 сбоев; в выводе «Связь и нагрузка» он относится к замиранию панели (замер опоздал на 20 с+), "
            "потере/тормозам связи (>500 мс или соединение не прошло), перегрузке (процессор свободен <5%, диск >30%, хостер >10%) или к самим файлам.",
        ],
    }
