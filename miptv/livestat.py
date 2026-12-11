"""Живые цифры сервера для шапки панели: процессор, сеть (занято/свободно), память, диск. Только чтение /proc."""
from __future__ import annotations

import os
import shutil
from threading import Lock
from time import monotonic

_lock = Lock()
_prev: dict = {}
_cache: dict = {}


def _cpu():
    with open("/proc/stat", encoding="utf-8") as f:
        parts = [int(x) for x in f.readline().split()[1:9]]
    idle = parts[3] + parts[4]
    return sum(parts), idle


def _net():
    rx = tx = 0
    with open("/proc/net/dev", encoding="utf-8") as f:
        for line in list(f)[2:]:
            name, data = line.split(":", 1)
            if name.strip() in ("lo",) or name.strip().startswith(("docker", "veth", "br-")):
                continue
            cols = data.split()
            rx += int(cols[0])
            tx += int(cols[8])
    return rx, tx


def read(root, down_mbit: float = 0.0, up_mbit: float = 0.0, epg_cpu_cap: float = 0.0) -> dict:
    """Загрузка с прошлого вызова. Чаще раза в секунду пересчитывать не имеет смысла — отдаётся прежний результат."""
    now = monotonic()
    with _lock:
        if _cache and now - _prev.get("t", 0) < 1.0:
            return _cache
        total, idle = _cpu()
        rx, tx = _net()
        out = {"cores": os.cpu_count() or 1, "load1": round(os.getloadavg()[0], 2)}
        if _prev:
            dt = max(now - _prev["t"], 0.001)
            dtotal = max(total - _prev["total"], 1)
            out["cpu_pct"] = round(100.0 * (1 - (idle - _prev["idle"]) / dtotal), 1)
            out["rx_mbit"] = round((rx - _prev["rx"]) * 8 / dt / 1e6, 1)
            out["tx_mbit"] = round((tx - _prev["tx"]) * 8 / dt / 1e6, 1)
        else:
            out.update(cpu_pct=None, rx_mbit=None, tx_mbit=None)
        _prev.update(t=now, total=total, idle=idle, rx=rx, tx=tx)
        try:
            mem = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in open("/proc/meminfo", encoding="utf-8"))}
            out["mem_pct"] = round(100.0 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
            out["mem_free_mb"] = mem["MemAvailable"] // 1024
        except (OSError, KeyError, ValueError):
            out["mem_pct"] = out["mem_free_mb"] = None
        try:
            disk = shutil.disk_usage(root)
            out["disk_pct"] = round(100.0 * disk.used / disk.total, 1)
            out["disk_free_gb"] = round(disk.free / 1e9, 1)
        except OSError:
            out["disk_pct"] = out["disk_free_gb"] = None
        out["down_cap_mbit"], out["up_cap_mbit"], out["epg_cpu_cap"] = down_mbit, up_mbit, epg_cpu_cap
        _cache.clear()
        _cache.update(out)
        return dict(_cache)
