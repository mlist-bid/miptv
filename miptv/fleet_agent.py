"""miptv fleet agent: снимок состояния сервера в JSON. ТОЛЬКО ЧТЕНИЕ, ничего не пишет на диск и ничего не меняет.

Запускается так: на «Операторе» — прямо из панели; на «Астре» и «Флюсе» — через ssh с принудительной командой
(в authorized_keys ключа панели, файлов на тех серверах не создаётся). Только стандартная библиотека Python 3.8+.
Режимы (переменная SSH_ORIGINAL_COMMAND): пусто/"stats" — снимок, "speed" — замер скорости канала,
"fetch <url>" — скачать файл EPG (только epg.one и iptvx) и отдать байты на stdout (на диск ничего не пишется).
"""
import json, os, re, shutil, subprocess, sys, threading, time

SERVICES = ("flussonic", "astra", "nginx", "apache2", "mysql", "mariadb", "php5.6-fpm", "memcached", "docker", "cron", "ssh",
            "miptv", "miptv-stalker", "telegraf", "yai-proxy", "neotelecom", "o11", "wg-quick@wg0", "amnezia")


def run(cmd, timeout=6):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


def read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return default


def cpu():
    total, cores = None, []
    for line in read("/proc/stat").splitlines():
        if not line.startswith("cpu"):
            continue
        name, *rest = line.split()
        values = list(map(int, rest))
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        item = {"t": sum(values), "i": idle, "u": values[0] + values[1], "s": values[2], "w": values[4] if len(values) > 4 else 0,
                "st": values[7] if len(values) > 7 else 0}
        if name == "cpu":
            total = item
        else:
            cores.append(item)
    model = ""
    for line in read("/proc/cpuinfo").splitlines():
        if line.startswith("model name"):
            model = line.split(":", 1)[1].strip()
            break
    freq = []
    for index in range(len(cores)):
        value = read("/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq" % index).strip()
        if value.isdigit():
            freq.append(int(value) // 1000)
    return {"total": total, "cores": cores, "model": model, "mhz": freq}


def memory():
    mem = {}
    for line in read("/proc/meminfo").splitlines():
        key, _, value = line.partition(":")
        parts = value.split()
        if parts:
            mem[key] = int(parts[0]) * 1024
    return {"total": mem.get("MemTotal"), "available": mem.get("MemAvailable"), "free": mem.get("MemFree"),
            "cached": mem.get("Cached", 0) + mem.get("SReclaimable", 0), "buffers": mem.get("Buffers"),
            "swap_total": mem.get("SwapTotal"), "swap_free": mem.get("SwapFree"), "dirty": mem.get("Dirty"),
            "shmem": mem.get("Shmem")}


def disks():
    out = []
    for line in run(["df", "-B1", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs", "-x", "overlay", "-x", "efivarfs",
                     "--output=source,target,fstype,size,used,avail"]).splitlines()[1:]:
        p = line.split()
        if len(p) == 6 and p[3].isdigit():
            out.append({"dev": p[0], "mount": p[1], "fs": p[2], "size": int(p[3]), "used": int(p[4]), "free": int(p[5])})
    return out


def diskio():
    result = {}
    for line in read("/proc/diskstats").splitlines():
        p = line.split()
        if len(p) < 14:
            continue
        name = p[2]
        if re.match(r"^(loop|ram|dm-|sr|fd|nbd)", name) or re.match(r"^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+)\d+$", name) \
                or re.match(r"^(nvme\d+n\d+)p\d+$", name) or re.match(r"^(mmcblk\d+)p\d+$", name):
            continue
        result[name] = {"r": int(p[5]) * 512, "w": int(p[9]) * 512, "ro": int(p[3]), "wo": int(p[7]), "busy": int(p[12])}
    return result


def network():
    result = {}
    for line in read("/proc/net/dev").splitlines()[2:]:
        name, _, data = line.partition(":")
        name = name.strip()
        p = data.split()
        if name == "lo" or len(p) < 16 or re.match(r"^(veth|docker|br-|virbr)", name):
            continue
        speed = read("/sys/class/net/%s/speed" % name).strip()
        result[name] = {"rx": int(p[0]), "tx": int(p[8]), "rxp": int(p[1]), "txp": int(p[9]), "rxe": int(p[2]) + int(p[3]),
                        "txe": int(p[10]) + int(p[11]), "mbit": int(speed) if speed.lstrip("-").isdigit() and int(speed) > 0 else None,
                        "up": read("/sys/class/net/%s/operstate" % name).strip() == "up"}
    return result


def temperatures():
    out = []
    base = "/sys/class/hwmon"
    try:
        for hw in sorted(os.listdir(base)):
            chip = read("%s/%s/name" % (base, hw)).strip()
            for entry in sorted(os.listdir("%s/%s" % (base, hw))):
                if entry.startswith("temp") and entry.endswith("_input"):
                    value = read("%s/%s/%s" % (base, hw, entry)).strip()
                    if value.lstrip("-").isdigit():
                        label = read("%s/%s/%s" % (base, hw, entry.replace("_input", "_label"))).strip() or entry[:-6]
                        out.append({"chip": chip, "label": label, "c": int(value) / 1000})
    except OSError:
        pass
    return out[:24]


def gpu():
    if not shutil.which("nvidia-smi"):
        return []
    text = run(["nvidia-smi", "--query-gpu=index,name,utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu,power.draw,fan.speed",
                "--format=csv,noheader,nounits"], timeout=8)
    out = []
    for line in text.splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 7:
            def num(x):
                try:
                    return float(x)
                except ValueError:
                    return None
            out.append({"i": p[0], "name": p[1], "util": num(p[2]), "mem_util": num(p[3]), "mem_used": num(p[4]), "mem_total": num(p[5]),
                        "temp": num(p[6]), "power": num(p[7]) if len(p) > 7 else None, "fan": num(p[8]) if len(p) > 8 else None})
    return out


def processes():
    rows = []
    for line in run(["ps", "-eo", "pid,comm,pcpu,pmem,rss,nlwp,etimes", "--sort=-pcpu", "--no-headers"]).splitlines()[:400]:
        p = line.split(None, 6)
        if len(p) == 7:
            try:
                rows.append({"pid": int(p[0]), "name": p[1], "cpu": float(p[2]), "mem": float(p[3]), "rss": int(p[4]) * 1024,
                             "threads": int(p[5]), "age": int(p[6])})
            except ValueError:
                pass
    groups = {}
    for row in rows:
        g = groups.setdefault(row["name"], {"name": row["name"], "n": 0, "cpu": 0.0, "mem": 0.0, "rss": 0})
        g["n"] += 1
        g["cpu"] += row["cpu"]
        g["mem"] += row["mem"]
        g["rss"] += row["rss"]
    by_mem = sorted(groups.values(), key=lambda g: -g["rss"])[:8]
    by_cpu = sorted(groups.values(), key=lambda g: -g["cpu"])[:8]
    states = {}
    for line in run(["ps", "-eo", "stat", "--no-headers"]).splitlines():
        key = line[:1]
        states[key] = states.get(key, 0) + 1
    return {"top_cpu": by_cpu, "top_mem": by_mem, "count": sum(states.values()), "states": states,
            "single": [r for r in rows[:6]]}


def services():
    found = {}
    out = run(["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager"], timeout=8)
    running = 0
    failed = []
    for line in out.splitlines():
        p = line.split(None, 4)
        if len(p) < 4:
            continue
        unit, active, sub = p[0], p[2], p[3]
        base = unit[:-8] if unit.endswith(".service") else unit
        if active == "active" and sub == "running":
            running += 1
        if active == "failed":
            failed.append(base)
        for want in SERVICES:
            if base == want or base.startswith(want + "-") and want in ("flussonic", "astra", "miptv"):
                found[base] = sub if active == "active" else active
    return {"running": running, "failed": failed[:12], "named": dict(sorted(found.items())[:30])}


def sockets():
    states = {}
    for line in run(["ss", "-Htan"]).splitlines():
        key = line.split(None, 1)[0] if line.strip() else ""
        if key:
            states[key] = states.get(key, 0) + 1
    listen = []
    for line in run(["ss", "-Htlnp"]).splitlines():
        p = line.split()
        if len(p) >= 4:
            addr = p[3]
            proc = re.search(r'\("([^"]+)"', line)
            listen.append({"addr": addr, "proc": proc.group(1) if proc else ""})
    by_port = {}
    for line in run(["ss", "-Htn", "state", "established"]).splitlines():
        p = line.split()
        if len(p) >= 4:
            port = p[2].rsplit(":", 1)[-1]
            by_port[port] = by_port.get(port, 0) + 1
    return {"states": states, "listen": listen[:40], "by_port": dict(sorted(by_port.items(), key=lambda kv: -kv[1])[:10]),
            "established": states.get("ESTAB", 0)}


def pressure():
    out = {}
    for name in ("cpu", "memory", "io"):
        line = (read("/proc/pressure/" + name).splitlines() or [""])[0]
        match = re.search(r"avg10=([0-9.]+)", line)
        if match:
            out[name] = float(match.group(1))
    return out


def users():
    return [l.split()[0] for l in run(["who"]).splitlines() if l.strip()][:20]


def snapshot():
    load = os.getloadavg()
    loadavg = read("/proc/loadavg").split()
    os_name = ""
    for line in read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            os_name = line.split("=", 1)[1].strip().strip('"')
    uptime = float((read("/proc/uptime") or "0").split()[0])
    return {"t": time.time(), "host": os.uname().nodename, "kernel": os.uname().release, "os": os_name, "uptime": int(uptime),
            "load": list(load), "runq": loadavg[3] if len(loadavg) > 3 else "", "cpu": cpu(), "mem": memory(), "disks": disks(),
            "io": diskio(), "net": network(), "temps": temperatures(), "gpu": gpu(), "procs": processes(), "services": services(),
            "sockets": sockets(), "psi": pressure(), "users": users(), "arch": os.uname().machine}


def speed():
    """Замер канала сервера: ~6 с скачивание и ~4 с отдача (Cloudflare), в 4 потока. Ничего не сохраняет."""
    import urllib.request
    result = {"at": int(time.time())}

    def down(deadline, box):
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("https://speed.cloudflare.com/__down?bytes=25000000", timeout=10) as r:
                    while time.time() < deadline:
                        chunk = r.read(65536)
                        if not chunk:
                            break
                        box.append(len(chunk))
            except Exception as exc:  # noqa: BLE001
                result["down_error"] = str(exc)[:100]
                return

    def up(deadline, box):
        blob = os.urandom(1000000)
        while time.time() < deadline:
            try:
                request = urllib.request.Request("https://speed.cloudflare.com/__up", data=blob, method="POST")
                urllib.request.urlopen(request, timeout=10).read()
                box.append(len(blob))
            except Exception as exc:  # noqa: BLE001
                result["up_error"] = str(exc)[:100]
                return

    for name, fn, seconds in (("down", down, 6), ("up", up, 4)):
        box, start = [], time.time()
        threads = [threading.Thread(target=fn, args=(start + seconds, box)) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        result[name + "_mbit"] = round(sum(box) * 8 / max(time.time() - start, 0.1) / 1e6, 1)
    return result


FETCH_HOSTS = ("epg.one", "iptvx.one", "epgx.net", "doas.top")


def fetch(url):
    """Скачивает файл по адресу и отдаёт его на stdout (прокси-скачивание для панели). Разрешены только хосты EPG."""
    import urllib.request
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not any(host == h or host.endswith("." + h) for h in FETCH_HOSTS):
        sys.stderr.write("host not allowed\n")
        sys.exit(3)
    request = urllib.request.Request(url, headers={"User-Agent": "miptv-panel/1.163", "Accept-Encoding": "identity"})
    with urllib.request.urlopen(request, timeout=30) as response:
        out = sys.stdout.buffer
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            out.write(chunk)
        out.flush()


def main():
    mode = (os.environ.get("SSH_ORIGINAL_COMMAND") or (sys.argv[1] if len(sys.argv) > 1 else "stats")).strip() or "stats"
    if mode.startswith("fetch "):
        fetch(mode[6:].strip())
        return
    print(json.dumps(speed() if mode == "speed" else snapshot(), ensure_ascii=False))


if __name__ == "__main__":
    main()
