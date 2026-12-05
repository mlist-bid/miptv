"""Сведения о сервере (только чтение) и о релизах приложения на GitHub."""
import json
import os
import shutil
import subprocess
from threading import Lock
from time import monotonic, time
from urllib.request import Request, urlopen

_cache = {}
_lock = Lock()


def cached(key, seconds, factory):
    with _lock:
        hit = _cache.get(key)
        if hit and monotonic() - hit[0] < seconds:
            return hit[1]
    value = factory()
    with _lock:
        _cache[key] = (monotonic(), value)
    return value


def folder_size(path, limit=25):
    """Размер и число файлов папки; только чтение. du надёжнее и быстрее обхода на Python."""
    if not os.path.isdir(path):
        return None
    try:
        out = subprocess.run(["du", "-sk", "--", path], capture_output=True, text=True, timeout=limit,
                             stdin=subprocess.DEVNULL).stdout.split()
        kb = int(out[0]) if out else None
    except (OSError, subprocess.SubprocessError, ValueError):
        kb = None
    return {"path": path, "mb": round(kb / 1024) if kb is not None else None}


def newest_oldest(path, limit=2000):
    """Возраст самого старого и самого нового файла в корне папки (только имена и даты)."""
    try:
        times = []
        with os.scandir(path) as it:
            for entry in it:
                if entry.is_file(follow_symlinks=False):
                    times.append(entry.stat(follow_symlinks=False).st_mtime)
                    if len(times) >= limit:
                        break
    except OSError:
        return None
    if not times:
        return {"files": 0}
    now = time()
    return {"files": len(times), "capped": len(times) >= limit,
            "oldest_days": round((now - min(times)) / 86400, 1), "newest_days": round((now - max(times)) / 86400, 1)}


def _proc_cpu():
    """{pid: (группа, тики ЦП)} из /proc: только чтение; ps показывает среднее за всю жизнь процесса, а не нагрузку сейчас."""
    result = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", encoding="utf-8", errors="replace") as handle:
                raw = handle.read()
            comm = raw[raw.index("(") + 1:raw.rindex(")")]
            fields = raw[raw.rindex(")") + 2:].split()
            ticks = int(fields[11]) + int(fields[12])
            name = comm
            if comm == "ffmpeg":
                with open(f"/proc/{entry}/cmdline", "rb") as handle:
                    args = handle.read().split(b"\0")
                name = "ffmpeg: нарезка HLS" if b"hls" in args else "ffmpeg: фильм"
            elif comm.startswith("php"):
                name = "php (старый сайт)"
            elif comm in ("mariadbd", "mysqld"):
                name = "mariadb"
            elif comm in ("apache2", "httpd"):
                name = "apache"
            result[int(entry)] = (name, ticks)
        except (OSError, ValueError, IndexError):
            continue
    return result


def _total_cpu():
    with open("/proc/stat", encoding="ascii") as handle:
        values = [int(x) for x in handle.readline().split()[1:9]]
    return values  # user nice system idle iowait irq softirq steal


def live_cpu(interval=1.0):
    """Нагрузка процессора за последнюю секунду: доли user/system/iowait и ядра по группам процессов."""
    import time as _time
    before_total, before = _total_cpu(), _proc_cpu()
    _time.sleep(interval)
    after_total, after = _total_cpu(), _proc_cpu()
    delta = [b - a for a, b in zip(before_total, after_total)]
    whole = sum(delta) or 1
    tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    groups = {}
    for pid, (name, ticks) in after.items():
        used = ticks - before.get(pid, (name, ticks))[1]
        row = groups.setdefault(name, {"name": name, "count": 0, "cores": 0.0})
        row["count"] += 1
        row["cores"] += used / tick / interval
    rows = sorted(groups.values(), key=lambda r: -r["cores"])[:8]
    for row in rows:
        row["cores"] = round(row["cores"], 2)
    return {"user": round((delta[0] + delta[1]) * 100 / whole), "system": round((delta[2] + delta[5] + delta[6]) * 100 / whole),
            "iowait": round(delta[4] * 100 / whole), "idle": round(delta[3] * 100 / whole), "groups": rows}


def server_info(root, site_dir):
    usage = shutil.disk_usage("/")
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
    mem = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if key in {"MemTotal", "MemAvailable"}:
                    mem[key] = int(rest.split()[0]) // 1024
    except OSError:
        pass
    swap = None
    try:
        info = {}
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if key in {"SwapTotal", "SwapFree"}:
                    info[key] = int(rest.split()[0]) // 1024
        if info.get("SwapTotal"):
            swap = {"total": info["SwapTotal"], "used": info["SwapTotal"] - info["SwapFree"]}
    except OSError:
        pass
    try:
        uptime = round(float(open("/proc/uptime", encoding="ascii").read().split()[0]) / 86400, 1)
    except OSError:
        uptime = 0
    try:
        st = os.statvfs("/")
        inodes = round((st.f_files - st.f_ffree) * 100 / st.f_files) if st.f_files else 0
    except OSError:
        inodes = 0

    def run(args):
        try:
            return subprocess.run(args, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
    try:
        live = cached("live_cpu", 5, live_cpu)
    except (OSError, ValueError):
        live = None
    services = {}
    for name in ("nginx", "apache2", "mariadb", "php5.6-fpm"):
        state = run(["systemctl", "is-active", name]).strip()
        if state:
            services[name] = state
    result = {
        "cpus": os.cpu_count() or 1, "swap_mb": swap, "uptime_days": uptime, "inodes_percent": inodes,
        "live": live, "services": services, "ffmpeg": run(["pgrep", "-c", "ffmpeg"]).strip() or "0",
        "disk": {"total_gb": round(usage.total / 2**30, 1), "used_gb": round(usage.used / 2**30, 1),
                 "free_gb": round(usage.free / 2**30, 1), "percent": round(usage.used * 100 / usage.total)},
        "load": [round(x, 2) for x in load], "memory_mb": mem,
        "own": {name: cached("own:" + name, 300, lambda p=str(root / name): folder_size(p))
                for name in ("hls", "data", "logs")},
        "old_site": None,
    }
    if site_dir and os.path.isdir(site_dir):
        result["old_site"] = {
            name: {**(cached("old:" + name, 600, lambda p=os.path.join(site_dir, name): folder_size(p)) or {}),
                   "dates": cached("oldd:" + name, 600, lambda p=os.path.join(site_dir, name): newest_oldest(p))}
            for name in ("temp", "logs")
        }
    return result


OLD_APP_REPO = "mlist-bid/miptv-app"
APP_TAGS = {"release": "mip-release", "beta": "mip-beta"}
APP_FILES = {"release": ("miptv-TV.apk", "miptv-Mobile.apk"), "beta": ("miptv-TV-beta.apk", "miptv-Mobile-beta.apk")}


def app_release(repo):
    """Основная версия и бета приложения miptv с GitHub (только чтение, кэш 10 минут).
    Сборки лежат в релизах с постоянными метками mip-release / mip-beta; ссылки на APK постоянные."""
    if not repo or not str(repo).startswith("mlist-bid/") or repo == OLD_APP_REPO:
        repo = "mlist-bid/miptv"

    def one(kind):
        tag = APP_TAGS[kind]
        # Постоянные адреса: работают, как только релиз с этой меткой опубликован, независимо от ответа API
        base = f"https://github.com/{repo}/releases/download/{tag}/"
        fixed_tv, fixed_phone = (base + name for name in APP_FILES[kind])
        request = Request(f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
                          headers={"Accept": "application/vnd.github+json", "User-Agent": "miptv-admin"})
        try:
            with urlopen(request, timeout=8) as response:
                item = json.load(response)
        except Exception as error:  # noqa: BLE001
            if getattr(error, "code", None) == 404:
                return {"version": None, "date": "", "tv": fixed_tv, "phone": fixed_phone, "apk": fixed_tv,
                        "notes": "", "published": False}
            raise
        return {"version": item.get("name") or tag, "date": (item.get("published_at") or "")[:10],
                "tv": fixed_tv, "phone": fixed_phone, "apk": fixed_tv, "notes": (item.get("body") or "")[:4000],
                "published": True}

    def fetch():
        try:
            return {"repo": repo, "release": one("release"), "beta": one("beta")}
        except Exception as error:  # noqa: BLE001 — сеть или лимит GitHub
            return {"repo": repo, "error": "GitHub недоступен (" + type(error).__name__ + "), попробуйте позже"}
    return cached("release:" + repo, 600, fetch)


def record_app_versions(db, current):
    """Запоминает каждую увиденную версию (GitHub хранит только последнюю сборку метки), чтобы лента «что нового» не теряла выпуски."""
    with db.write() as tx:
        for channel in ("release", "beta"):
            item = (current or {}).get(channel)
            if item and item.get("version"):
                tx.execute("INSERT OR IGNORE INTO app_versions(channel,version,date,notes,tv,phone,seen) VALUES(?,?,?,?,?,?,?)",
                           (channel, item["version"], item.get("date") or "", item.get("notes") or "", item.get("tv"), item.get("phone"), time()))
                tx.execute("UPDATE app_versions SET notes=?, date=? WHERE channel=? AND version=?",
                           (item.get("notes") or "", item.get("date") or "", channel, item["version"]))


def speed_test(down_seconds=6, up_seconds=4, streams=4):
    """Замер канала сервера в интернет (Мбит/с): скачивание и отдача через speed.cloudflare.com. Идёт ~10 секунд и ненадолго занимает канал."""
    import httpx
    from concurrent.futures import ThreadPoolExecutor

    sources = ["https://speed.cloudflare.com/__down?bytes=25000000", "https://proof.ovh.net/files/100Mb.dat",
               "http://speedtest.tele2.net/100MB.zip"]
    errors = []

    def down_one(deadline):
        got = 0
        while monotonic() < deadline:
            moved = 0
            for url in sources:
                try:
                    with httpx.stream("GET", url, timeout=15, follow_redirects=True) as r:
                        r.raise_for_status()
                        for chunk in r.iter_bytes(65536):
                            moved += len(chunk)
                            if monotonic() > deadline:
                                break
                    if moved:
                        break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{url.split('/')[2]}: {str(exc)[:80]}")
            got += moved
            if not moved:
                break
        return got

    def up_one(deadline):
        sent = 0
        blob = os.urandom(2_000_000)
        try:
            with httpx.Client(timeout=15) as c:
                while monotonic() < deadline:
                    c.post("https://speed.cloudflare.com/__up", content=blob)
                    sent += len(blob)
        except Exception:  # noqa: BLE001
            pass
        return sent

    result = {"at": int(time())}
    start = monotonic()
    with ThreadPoolExecutor(streams) as pool:
        total = sum(pool.map(down_one, [start + down_seconds] * streams))
    result["down_mbit"] = round(total * 8 / max(monotonic() - start, 0.1) / 1e6, 1)
    if total == 0:
        result["down_error"] = "; ".join(dict.fromkeys(errors))[:300] or "нет ответа"
    start = monotonic()
    with ThreadPoolExecutor(streams) as pool:
        total = sum(pool.map(up_one, [start + up_seconds] * streams))
    result["up_mbit"] = round(total * 8 / max(monotonic() - start, 0.1) / 1e6, 1)
    return result
