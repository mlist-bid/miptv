"""Мониторинг наших серверов в разделе «Сервер»: Оператор (сама панель), Сталкер, Астра, Флюс.

Только чтение. Оператор читается напрямую, «Сталкер» — из статистики, которую уже собирает служба miptv-stalker (ничего нового на нём
не ставится), «Астра» и «Флюс» — по ssh ключом панели с принудительной командой (на тех серверах разрешён только наш отчёт, из
адреса «Оператора»; файлов на них не создаётся). Частые замеры (раз в 5 с) идут, только пока раздел открыт, иначе раз в минуту.
"""
import base64
import json
import logging
import subprocess
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock, Thread
from time import monotonic, time

from . import fleet_agent

LOG = logging.getLogger("miptv.fleet")
OPERATOR_IP = "194.26.203.2"
SERVERS = (
    {"id": "operator", "title": "Оператор", "role": "панель и эфир", "kind": "local", "host": OPERATOR_IP},
    {"id": "stalker", "title": "Сталкер", "role": "портал Stalker", "kind": "stats", "host": "5.9.79.186"},
    {"id": "astra", "title": "Астра", "role": "Flussonic / Astra, Украина", "kind": "ssh", "host": "195.234.6.155", "port": "8439"},
    {"id": "flyus", "title": "Флюс", "role": "Flussonic, Украина", "kind": "ssh", "host": "195.234.6.153", "port": "8439"},
)
BY_ID = {s["id"]: s for s in SERVERS}
HISTORY = 720  # точек в памяти (при замере раз в 5 с это час)


def paths(root):
    base = Path(root) / "data" / "fleet"
    return base, base / "key", base / "known_hosts"


def agent_source():
    return Path(fleet_agent.__file__).read_text(encoding="utf-8")


def key_line(pub):
    """Строка для authorized_keys: только наш отчёт, только с адреса «Оператора», без терминала и пробросов."""
    packed = base64.b64encode(zlib.compress(agent_source().encode("utf-8"), 9)).decode()
    command = "echo %s | base64 -d | python3 -c 'import zlib,sys;exec(zlib.decompress(sys.stdin.buffer.read()))'" % packed
    return 'restrict,from="%s",command="%s" %s miptv-fleet' % (OPERATOR_IP, command, pub.strip())


def prepare(root):
    """Одноразовая подготовка на «Операторе»: ключ панели, отпечатки серверов; печатает строку для authorized_keys."""
    base, key, hosts = paths(root)
    base.mkdir(parents=True, exist_ok=True)
    base.chmod(0o700)
    if not key.exists():
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "miptv-fleet", "-f", str(key), "-q"], check=True)
    found = []
    for spec in SERVERS:
        if spec["kind"] == "ssh":
            out = subprocess.run(["ssh-keyscan", "-p", spec["port"], "-t", "ed25519", spec["host"]], capture_output=True, text=True, timeout=20).stdout
            found += [line for line in out.splitlines() if line and not line.startswith("#")]
    if found:
        hosts.write_text("\n".join(found) + "\n")
    return key_line(Path(str(key) + ".pub").read_text())


def pct(value, total):
    return round(100.0 * value / total, 1) if total else 0.0


class Fleet:
    def __init__(self, config, db, stalker):
        self.config, self.db, self.stalker = config, db, stalker
        self.state = {s["id"]: {"ok": False, "err": "ещё не опрашивался", "at": 0, "view": None, "raw": None} for s in SERVERS}
        self.history = {s["id"]: deque(maxlen=HISTORY) for s in SERVERS}
        self.speed = {s["id"]: {"running": False, "last": None, "log": []} for s in SERVERS}
        self.watched = 0.0
        self.saved = 0
        self.lock = Lock()
        self.pool = ThreadPoolExecutor(4, thread_name_prefix="fleet")

    # ---------- опрос ----------
    def tick(self):
        """Вызывается раз в 5 секунд из фонового потока."""
        fast = time() - self.watched < 45
        now = time()
        due = [s for s in SERVERS if now - self.state[s["id"]]["at"] >= (5 if fast else 60) - 0.5]
        list(self.pool.map(self.poll, due))
        if now - self.saved >= 60:
            self.saved = now
            self.save()

    def poll(self, spec):
        started = monotonic()
        try:
            raw = self.fetch(spec)
            took = int((monotonic() - started) * 1000)
            view = self.derive(spec, raw, self.state[spec["id"]]["raw"], took)
            with self.lock:
                self.state[spec["id"]].update(ok=True, err="", at=time(), view=view, raw=raw)
                self.history[spec["id"]].append(self.point(view))
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                self.state[spec["id"]].update(ok=False, err=str(exc)[:200] or type(exc).__name__, at=time())

    def fetch(self, spec):
        kind = spec["kind"]
        if kind == "local":
            return fleet_agent.snapshot()
        if kind == "stats":
            stats = self.stalker.server_raw() if self.stalker.configured else None
            if not stats:
                raise RuntimeError("служба miptv-stalker не отдаёт статистику")
            return {"stalker": stats, "t": float(stats.get("at") or time())}
        return json.loads(self.ssh(spec, "stats", timeout=15))

    def ssh_ready(self, spec):
        _base, key, hosts = paths(self.config.root)
        return key.is_file() and hosts.is_file() and spec["host"] in hosts.read_text()

    def ssh(self, spec, command, timeout=15):
        base, key, hosts = paths(self.config.root)
        if not self.ssh_ready(spec):
            raise RuntimeError("доступ не настроен: запустите run-fleet-install.bat на ПК")
        cmd = ["ssh", "-T", "-i", str(key), "-p", spec["port"], "-o", "BatchMode=yes", "-o", "UserKnownHostsFile=%s" % hosts,
               "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=5",
               "-o", "ServerAliveCountMax=2", "-o", "ControlMaster=auto", "-o", "ControlPath=%s/cm-%%C" % base,
               "-o", "ControlPersist=120", "root@" + spec["host"], command]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if done.returncode != 0 or not done.stdout.strip():
            raise RuntimeError((done.stderr.strip().splitlines() or ["ssh: нет ответа"])[-1][:160])
        return done.stdout

    def ssh_stream(self, spec, command, out_path, max_bytes, deadline, pace=None):
        """Команда на сервере → файл на панели (потоком). Нужна для скачивания EPG через другой сервер."""
        base, key, hosts = paths(self.config.root)
        if not self.ssh_ready(spec):
            raise RuntimeError("доступ к серверу не настроен: запустите run-fleet-install.bat на ПК")
        cmd = ["ssh", "-T", "-i", str(key), "-p", spec["port"], "-o", "BatchMode=yes", "-o", "UserKnownHostsFile=%s" % hosts,
               "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=10",
               "-o", "ServerAliveCountMax=3", "root@" + spec["host"], command]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        size = 0
        try:
            with open(out_path, "wb") as out:
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise RuntimeError("файл больше разрешённого размера")
                    if time() > deadline:
                        raise RuntimeError("загрузка идёт слишком долго")
                    out.write(chunk)
                    if pace:
                        pace(len(chunk))
            code = proc.wait(timeout=20)
            if code != 0 or not size:
                err = (proc.stderr.read().decode("utf-8", "replace").strip().splitlines() or ["ssh: нет ответа"])[-1][:160]
                raise RuntimeError(err)
            return size
        finally:
            if proc.poll() is None:
                proc.kill()

    # ---------- расчёт ----------
    def derive(self, spec, raw, prev, took):
        if spec["kind"] == "stats":
            return self.from_stalker(spec, raw["stalker"], took)
        dt = max(raw["t"] - prev["t"], 0.001) if prev else None
        cpu = raw["cpu"]
        total = {"pct": 0.0, "user": 0.0, "sys": 0.0, "iowait": 0.0, "steal": 0.0}
        cores = []
        if prev and "stalker" not in prev:
            def delta(a, b):
                span = max(a["t"] - b["t"], 1)
                return {"pct": round(100.0 * (1 - (a["i"] - b["i"]) / span), 1), "user": pct(a["u"] - b["u"], span), "sys": pct(a["s"] - b["s"], span),
                        "iowait": pct(a["w"] - b["w"], span), "steal": pct(a["st"] - b["st"], span)}
            total = delta(cpu["total"], prev["cpu"]["total"])
            cores = [delta(a, b)["pct"] for a, b in zip(cpu["cores"], prev["cpu"]["cores"])]
        mem = raw["mem"]
        used = (mem["total"] or 0) - (mem["available"] or 0)
        swap_used = (mem["swap_total"] or 0) - (mem["swap_free"] or 0)
        net = {}
        for name, now in raw["net"].items():
            before = prev["net"].get(name) if prev and "net" in prev else None
            rx = tx = rxp = txp = 0.0
            if before and dt:
                rx, tx = max(now["rx"] - before["rx"], 0) / dt, max(now["tx"] - before["tx"], 0) / dt
                rxp, txp = max(now["rxp"] - before["rxp"], 0) / dt, max(now["txp"] - before["txp"], 0) / dt
            net[name] = {"rx": rx, "tx": tx, "rxp": rxp, "txp": txp, "mbit": now["mbit"], "up": now["up"],
                         "err": now["rxe"] + now["txe"]}
        io = {}
        for name, now in raw["io"].items():
            before = prev["io"].get(name) if prev and "io" in prev else None
            if before and dt:
                io[name] = {"r": max(now["r"] - before["r"], 0) / dt, "w": max(now["w"] - before["w"], 0) / dt,
                            "iops": (max(now["ro"] - before["ro"], 0) + max(now["wo"] - before["wo"], 0)) / dt,
                            "busy": min(100.0, max(now["busy"] - before["busy"], 0) / (dt * 10))}
            else:
                io[name] = {"r": 0.0, "w": 0.0, "iops": 0.0, "busy": 0.0}
        return {"id": spec["id"], "took": took, "host": raw["host"], "os": raw["os"], "kernel": raw["kernel"], "arch": raw.get("arch"),
                "uptime": raw["uptime"], "model": cpu["model"], "ncores": len(cpu["cores"]), "mhz": cpu["mhz"],
                "cpu": total, "cores": cores, "load": raw["load"], "runq": raw["runq"],
                "mem": {"total": mem["total"], "used": used, "pct": pct(used, mem["total"]), "cached": mem["cached"], "buffers": mem["buffers"],
                        "free": mem["free"], "available": mem["available"], "swap_total": mem["swap_total"], "swap_used": swap_used,
                        "swap_pct": pct(swap_used, mem["swap_total"])},
                "disks": [{**d, "pct": pct(d["used"], d["size"])} for d in raw["disks"]], "io": io, "net": net,
                "rx": sum(v["rx"] for v in net.values()), "tx": sum(v["tx"] for v in net.values()),
                "temps": raw["temps"], "gpu": raw["gpu"], "procs": raw["procs"], "services": raw["services"],
                "sockets": raw["sockets"], "psi": raw["psi"], "users": raw["users"]}

    def from_stalker(self, spec, s, took):
        mem = s.get("mem") or {}
        total = mem.get("total") or 0
        avail = mem.get("available") or 0
        used = total - avail
        net = {k: {"rx": v.get("rx", 0), "tx": v.get("tx", 0), "rxp": 0, "txp": 0, "mbit": None, "up": True, "err": 0} for k, v in (s.get("net") or {}).items()}
        top = [{"name": p["name"], "n": 1, "cpu": p["cpu"], "mem": p["mem"], "rss": p["rss"]} for p in (s.get("top") or [])]
        swap_total = mem.get("swap_total") or 0
        swap_used = swap_total - (mem.get("swap_free") or 0)
        conns = s.get("connections") or {}
        return {"id": spec["id"], "took": took, "host": s.get("host"), "os": s.get("os"), "kernel": s.get("kernel"), "arch": None,
                "uptime": s.get("uptime"), "model": "", "ncores": s.get("cores") or 0, "mhz": [],
                "cpu": {"pct": s.get("cpu") or 0, "user": None, "sys": None, "iowait": None, "steal": None}, "cores": [],
                "load": s.get("load") or [0, 0, 0], "runq": "",
                "mem": {"total": total, "used": used, "pct": pct(used, total), "cached": mem.get("cached"), "buffers": mem.get("buffers"),
                        "free": mem.get("free"), "available": avail, "swap_total": swap_total, "swap_used": swap_used,
                        "swap_pct": pct(swap_used, swap_total)},
                "disks": [{"dev": "", "mount": d["mount"], "fs": "", "size": d["size"], "used": d["used"], "free": d["free"],
                           "pct": pct(d["used"], d["size"])} for d in s.get("disks") or []], "io": {}, "net": net,
                "rx": sum(v["rx"] for v in net.values()), "tx": sum(v["tx"] for v in net.values()), "temps": [], "gpu": [],
                "procs": {"top_cpu": top, "top_mem": sorted(top, key=lambda p: -p["rss"]), "count": None, "states": {}},
                "services": {"running": None, "failed": [k for k, v in (s.get("services") or {}).items() if v == "failed"],
                             "named": {k: ("running" if v == "active" else v) for k, v in (s.get("services") or {}).items()}},
                "sockets": {"states": {"ESTAB": conns.get("total", 0)}, "established": conns.get("total", 0), "listen": [],
                            "by_port": conns.get("by_port") or {}}, "psi": {}, "users": [], "portal": s.get("portal_version"),
                "note": "Данные «Сталкера» обновляются раз в минуту (их собирает служба miptv-stalker); ничего нового на нём не установлено."}

    @staticmethod
    def point(view):
        temps = [t["c"] for t in view["temps"] if t["c"] > 0]
        gpus = [g["util"] for g in view["gpu"] if g.get("util") is not None]
        return {"t": int(time()), "cpu": view["cpu"]["pct"], "mem": view["mem"]["pct"], "swap": view["mem"]["swap_pct"],
                "rx": round(view["rx"]), "tx": round(view["tx"]), "load": view["load"][0],
                "gpu": max(gpus) if gpus else None, "temp": max(temps) if temps else None,
                "dr": round(sum(v["r"] for v in view["io"].values())), "dw": round(sum(v["w"] for v in view["io"].values())),
                "conn": view["sockets"]["established"]}

    # ---------- хранение ----------
    def save(self):
        minute = int(time()) // 60 * 60
        rows = []
        with self.lock:
            for sid, points in self.history.items():
                if points and time() - points[-1]["t"] < 120:
                    p = points[-1]
                    rows.append((minute, sid, p["cpu"], p["mem"], p["rx"], p["tx"], p["load"], p["gpu"], p["temp"], p["conn"]))
        try:
            with self.db.write() as db:
                db.executemany("INSERT OR REPLACE INTO fleet_samples(at, server, cpu, mem, rx, tx, load1, gpu, temp, conn) VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
                db.execute("DELETE FROM fleet_samples WHERE at<?", (int(time()) - 7 * 86400,))
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Не удалось сохранить замеры серверов (%s)", type(exc).__name__)

    def past(self, sid, minutes):
        if minutes <= 60:
            with self.lock:
                return [p for p in self.history[sid] if p["t"] >= time() - minutes * 60]
        rows = self.db.all("SELECT at AS t, cpu, mem, rx, tx, load1 AS load, gpu, temp, conn FROM fleet_samples WHERE server=? AND at>? ORDER BY at",
                           (sid, int(time()) - minutes * 60))
        step = max(1, len(rows) // 480)
        return rows[::step]

    # ---------- выдача ----------
    def overview(self):
        self.watched = time()
        out = []
        for spec in SERVERS:
            st = self.state[spec["id"]]
            out.append({"id": spec["id"], "title": spec["title"], "role": spec["role"], "kind": spec["kind"], "host": spec["host"],
                        "ok": st["ok"], "err": st["err"], "age": int(time() - st["at"]) if st["at"] else None, "view": st["view"],
                        "history": list(self.history[spec["id"]])[-90:], "speed": self.speed[spec["id"]],
                        "access": True if spec["kind"] != "ssh" else self.ssh_ready(spec)})
        return out

    # ---------- замер скорости ----------
    def speed_start(self, sid):
        spec = BY_ID[sid]
        box = self.speed[sid]
        if spec["kind"] == "stats":
            raise ValueError("На «Сталкере» замер скорости не ставился: он требует вашего разрешения на изменение там")
        if box["running"]:
            raise ValueError("Замер уже идёт")
        box["running"] = True

        def work():
            try:
                if spec["kind"] == "local":
                    from .system import speed_test
                    result = speed_test()
                else:
                    result = json.loads(self.ssh(spec, "speed", timeout=40))
                result["ok"] = (result.get("down_mbit") or 0) > 0
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc)[:160], "at": int(time())}
            box["last"] = result
            box["log"] = (box["log"] + [result])[-8:]
            box["running"] = False

        Thread(target=work, daemon=True, name="fleet-speed").start()
