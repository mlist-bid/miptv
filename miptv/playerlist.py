"""Единый список каналов для плеера: один канал — одна строка со всеми названиями из разных источников.

Источники: «EPG сталкер портала отдельно» (stalker-all) — главный: ID на выходе такой же, как в Stalker; mlist EPG; IPTVX;
наши кинозалы ShowTime (названия из панели). Каналы, которых нет в Stalker, попадают отдельными строками с ID источника.
Список пересобирается сам, когда обновилась нарезка любого из источников, и вручную кнопкой в панели. Только чтение чужих файлов.
"""
from __future__ import annotations

import gzip
import html
import json
import re
import threading
from pathlib import Path
from time import time

TAG = re.compile(r"<[^>]*>")
WORD = re.compile(r"[a-zа-яіїєґ0-9+\[\]]+")
SKIP = {"hd", "fhd", "uhd", "sd", "4k", "8k", "hevc", "h265", "hdr", "1080p", "1080", "720p", "кинозал"}
PRIORITY = ("stalker-all", "mlist", "iptvx")  # откуда показывать программу
USES = ("stalker-all", "mlist", "iptvx")
MAX_NAMES = 14
AMBIGUOUS = 4  # название, которому подходит больше каналов, считаем общим (не склеиваем)


def clean(name) -> str:
    text = html.unescape(TAG.sub("", str(name or "")))
    return re.sub(r"\s+", " ", text).strip()


def key(name) -> str:
    """Ключ сравнения названий: без регистра, тегов, «HD/4K», знаков препинания и слова «Кинозал»."""
    text = clean(name).casefold().replace("ё", "е")
    return "".join(t for t in WORD.findall(text) if t not in SKIP)


def id_tails(source_id: str):
    """У Stalker ID с префиксом поставщика (VseTV_3_ntv, iptvx.one_rtr): хвосты после каждого «_»."""
    parts = source_id.split("_")
    return ["_".join(parts[i:]) for i in range(1, len(parts))]


def _push(names, value):
    value = clean(value)
    if value and value.casefold() not in {n.casefold() for n in names} and len(names) < MAX_NAMES:
        names.append(value)


def unify(stalker, mlist, iptvx, panel=()):
    """Сопоставление. Каждый список — [{id, names, icon, last}]; panel — [{slug, name}] наших кинозалов.

    Возвращает список строк {id, names, icon, last, stalker, mlist, iptvx, panel, src:[{s,id,last}]}.
    """
    ext: dict[str, dict] = {}
    for source, rows in (("iptvx", iptvx), ("mlist", mlist)):
        for c in rows:
            row = ext.setdefault(c["id"], {"id": c["id"], "names": [], "icon": "", "src": {}})
            for n in c.get("names") or []:
                _push(row["names"], n)
            row["icon"] = row["icon"] or c.get("icon") or ""
            row["src"][source] = c.get("last")
    index: dict[str, list[str]] = {}
    for row in ext.values():
        for n in row["names"]:
            k = key(n)
            if len(k) >= 3 and row["id"] not in index.setdefault(k, []):
                index[k].append(row["id"])
    panel_by_slug = {p["slug"]: p["name"] for p in panel if p.get("slug")}
    panel_by_key = {key(p["name"]): p["name"] for p in panel if p.get("name")}
    used: set[str] = set()
    out = []
    for c in stalker:
        names: list[str] = []
        for n in c.get("names") or []:
            _push(names, n)
        links: list[str] = []
        for n in c.get("names") or []:
            ids = index.get(key(n), [])
            if 0 < len(ids) <= AMBIGUOUS:
                links += [i for i in ids if i not in links]
        for tail in id_tails(c["id"]):
            if tail in ext and tail not in links:
                links.append(tail)
        row = {"id": c["id"], "names": names, "icon": c.get("icon") or "", "last": c.get("last"), "stalker": c["id"],
               "mlist": None, "iptvx": None, "panel": None, "src": [{"s": "stalker-all", "id": c["id"], "last": c.get("last")}]}
        for i in links:
            e = ext[i]
            used.add(i)
            for n in e["names"]:
                _push(names, n)
            row["icon"] = row["icon"] or e["icon"]
            for source in ("mlist", "iptvx"):
                if source in e["src"] and row[source] is None:
                    row[source] = i
                    row["src"].append({"s": source, "id": i, "last": e["src"][source]})
        slug = c["id"].split("_", 1)[1] if c["id"].startswith("ShowTime_") else ""
        shown = panel_by_slug.get(slug) or next((panel_by_key[key(n)] for n in c.get("names") or [] if key(n) in panel_by_key), None)
        if shown:
            row["panel"] = shown
            _push(names, shown)
        row["last"] = max([s["last"] for s in row["src"] if s["last"]] or [0]) or None
        out.append(row)
    for i, e in ext.items():
        if i in used:
            continue
        source = "mlist" if "mlist" in e["src"] and "iptvx" not in e["src"] else "iptvx"
        row = {"id": i, "names": e["names"], "icon": e["icon"], "last": None, "stalker": None, "mlist": i if "mlist" in e["src"] else None,
               "iptvx": i if "iptvx" in e["src"] else None, "panel": None,
               "src": [{"s": s, "id": i, "last": e["src"][s]} for s in ("mlist", "iptvx") if s in e["src"]]}
        row["last"] = max([s["last"] for s in row["src"] if s["last"]] or [0]) or None
        out.append(row)
    out.sort(key=lambda r: (r["names"][0].casefold() if r["names"] else r["id"].casefold()))
    return out


class PlayerList:
    """Хранит собранный список в data/epgx/_player/channels.json.gz и пересобирает его при изменении источников."""

    def __init__(self, services):
        self.s = services
        self.dir = Path(services.epgx.directory) / "_player"
        self.lock = threading.Lock()
        self.running = False
        self.memo = None  # (mtime, данные)

    @property
    def path(self):
        return self.dir / "channels.json.gz"

    def _signature(self):
        sig = {}
        for source in USES:
            meta = self.s.epgx.meta(source)
            sig[source] = meta["updated"] if meta else None
        return sig

    def _read(self, source):
        folder = self.s.epgx.live_dir(source)
        try:
            return self.s.epgx.read_json(folder / "channels.json.gz")["channels"]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def _panel(self):
        try:
            return [{"slug": r["slug"], "name": r["name"]} for r in self.s.db.all("SELECT slug, name FROM channels")]
        except Exception:  # noqa: BLE001
            return []

    def data(self):
        try:
            mtime = self.path.stat().st_mtime_ns
        except OSError:
            return None
        if self.memo and self.memo[0] == mtime:
            return self.memo[1]
        try:
            data = json.loads(gzip.decompress(self.path.read_bytes()))
        except (OSError, ValueError, EOFError):
            return None
        self.memo = (mtime, data)
        return data

    def build(self, force=False):
        if not self.lock.acquire(blocking=False):
            return self.status()
        try:
            sig = self._signature()
            old = self.data()
            if not force and old and old.get("sig") == sig:
                return self.status()
            if not any(sig.values()):
                return self.status()
            self.running = True
            from .kit import lowprio
            lowprio.enter()
            started = time()
            rows = unify(self._read("stalker-all"), self._read("mlist"), self._read("iptvx"), self._panel())
            payload = {"updated": time(), "seconds": round(time() - started, 1), "sig": sig, "channels": rows,
                       "stats": {"total": len(rows), "in_stalker": sum(1 for r in rows if r["stalker"]),
                                 "with_mlist": sum(1 for r in rows if r["mlist"]), "with_iptvx": sum(1 for r in rows if r["iptvx"]),
                                 "cinemas": sum(1 for r in rows if r["panel"])}}
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".part")
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
                json.dump(payload, out, ensure_ascii=False, separators=(",", ":"))
            tmp.replace(self.path)
            self.memo = None
            return self.status()
        finally:
            self.running = False
            self.lock.release()

    def build_async(self, force=False):
        if not self.running:
            threading.Thread(target=self.build, args=(force,), daemon=True).start()

    def tick(self):
        """Раз в минуту (вместе с нарезкой): источники обновились — собрать список заново."""
        if self.running or getattr(self.s.epgx, "running", False):
            return
        sig = self._signature()
        old = self.data()
        if any(sig.values()) and (not old or old.get("sig") != sig):
            self.build_async()

    def status(self):
        data = self.data()
        return {"running": self.running, "exists": bool(data), "updated": (data or {}).get("updated"),
                "seconds": (data or {}).get("seconds"), "stats": (data or {}).get("stats"),
                "view": "/epgx/view/all/", "json": "/epgx/all/channels.json"}
