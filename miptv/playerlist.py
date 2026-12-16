"""EPG Player — единый список каналов для плеера.

Основа — список IPTVX лайт (их ID, названия, значки). К нему по названию дописываются каналы «EPG сталкер портала отдельно» (Stalker):
их названия добавляются к строке, а телепрограмма берётся из Stalker (там она самая полная). Каналов Stalker, которых нет в IPTVX, добавляются
отдельными строками со своим ID. Наши кинозалы ShowTime — из Stalker, с названиями, как они прописаны в панели. mlist EPG не участвует.

Если название подходит нескольким каналам IPTVX, канал НЕ склеивается, а попадает в «сомнения»: человек выбирает вариант галочкой.
Решения и правки (ID, названия) хранятся в overrides.json и применяются при каждой пересборке.
Выход: list.json.gz (для плеера и панели), epg-player.xml.gz (весь XMLTV) и источник «player» в EPG-центре (нарезка по каналам).
"""
from __future__ import annotations

import gzip
import html
import json
import re
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from time import sleep, time
from xml.sax.saxutils import escape, quoteattr

TAG = re.compile(r"<[^>]*>")
WORD = re.compile(r"[a-zа-яіїєґ0-9+\[\]]+")
SKIP = {"hd", "fhd", "uhd", "sd", "4k", "8k", "hevc", "h265", "hdr", "1080p", "1080", "720p", "кинозал"}
PROG = re.compile(r'<programme start="([^"]*)" stop="([^"]*)" channel=(?:"([^"]*)"|\'([^\']*)\')><title>(.*?)</title></programme>')
MAX_NAMES = 30
SOURCE_ID = "player"


def clean(name) -> str:
    text = html.unescape(TAG.sub("", str(name or "")))
    return re.sub(r"\s+", " ", text).strip()


def key(name) -> str:
    """Ключ сравнения: без регистра, тегов, «HD/4K», знаков препинания и слова «Кинозал»."""
    text = clean(name).casefold().replace("ё", "е")
    return "".join(t for t in WORD.findall(text) if t not in SKIP)


def id_tails(source_id: str):
    parts = source_id.split("_")
    return ["_".join(parts[i:]) for i in range(1, len(parts))]


def _push(names, value):
    value = clean(value)
    if value and value.casefold() not in {n.casefold() for n in names} and len(names) < MAX_NAMES:
        names.append(value)


def unify(iptvx, stalker, panel=(), ov=None):
    """Возвращает (строки, сомнения). iptvx/stalker — [{id, names, icon, last}]; panel — [{slug, name}] кинозалов; ov — решения и правки."""
    ov = ov or {}
    links, ids, add, drop = ov.get("links", {}), ov.get("ids", {}), ov.get("add", {}), ov.get("drop", {})
    rows: dict[str, dict] = {}
    index: dict[str, list[str]] = {}
    for c in iptvx:
        names: list[str] = []
        for n in c.get("names") or []:
            _push(names, n)
        rows[c["id"]] = {"key": c["id"], "names": names, "icon": c.get("icon") or "", "iptvx": c["id"], "stalker": [], "panel": None,
                         "last_i": c.get("last"), "last_s": {}, "why": ""}
        for n in names:
            k = key(n)
            if len(k) >= 2 and c["id"] not in index.setdefault(k, []):
                index[k].append(c["id"])
    panel_by_slug = {p["slug"]: p["name"] for p in panel if p.get("slug")}
    panel_by_key = {key(p["name"]): p["name"] for p in panel if p.get("name")}
    doubts = []
    for s in stalker:
        sid = s["id"]
        target, why, cands = None, "", []
        if sid in links:
            target, why = (links[sid] or None), "решение"
            if target and target not in rows:
                target = None
        else:
            tails = [t for t in id_tails(sid) if t in rows]
            for n in s.get("names") or []:
                for i in index.get(key(n), []):
                    if i not in cands:
                        cands.append(i)
            if len(tails) == 1:
                target, why = tails[0], "по ID"
            elif len(cands) == 1:
                target, why = cands[0], "по названию"
            elif len(cands) > 1:
                doubts.append({"stalker": sid, "name": clean((s.get("names") or [sid])[0]), "last": s.get("last"),
                               "cands": [{"id": i, "name": rows[i]["names"][0] if rows[i]["names"] else i} for i in cands[:8]]})
        if target:
            row = rows[target]
            row["why"] = row["why"] or why
        else:
            row = rows.setdefault(sid, {"key": sid, "names": [], "icon": "", "iptvx": None, "stalker": [], "panel": None,
                                        "last_i": None, "last_s": {}, "why": "нет в IPTVX"})
        row["stalker"].append(sid)
        row["last_s"][sid] = s.get("last")
        for n in s.get("names") or []:
            _push(row["names"], n)
        slug = sid.split("_", 1)[1] if sid.startswith("ShowTime_") else ""
        shown = panel_by_slug.get(slug) or next((panel_by_key[key(n)] for n in s.get("names") or [] if key(n) in panel_by_key), None)
        if shown:
            row["panel"] = shown
            _push(row["names"], shown)
    out, used = [], set()
    for k, row in rows.items():
        for n in add.get(k, []):
            _push(row["names"], n)
        gone = {clean(n).casefold() for n in drop.get(k, [])}
        row["names"] = [n for n in row["names"] if n.casefold() not in gone]
        best = max(row["stalker"], key=lambda i: row["last_s"].get(i) or 0) if row["stalker"] else None
        new_id = (ids.get(k) or "").strip()
        out_id = new_id if new_id and new_id not in used else k
        used.add(out_id)
        lasts = [v for v in [row["last_i"], *row["last_s"].values()] if v]
        out.append({"key": k, "id": out_id, "names": row["names"] or [out_id], "icon": row["icon"], "iptvx": row["iptvx"], "stalker": row["stalker"],
                    "prog": best, "panel": row["panel"], "why": row["why"], "last": max(lasts) if lasts else None,
                    "edited": bool(new_id or add.get(k) or drop.get(k))})
    out.sort(key=lambda r: (r["names"][0].casefold(), r["id"]))
    return out, doubts


class PlayerList:
    def __init__(self, services):
        self.s = services
        self.dir = Path(services.epgx.directory) / "_player"
        self.lock = threading.Lock()
        self.running = False
        self.phase = ""
        self.memo = None
        self.ov_lock = threading.Lock()

    # ---------- файлы ----------
    @property
    def path(self):
        return self.dir / "list.json.gz"

    @property
    def xml_path(self):
        return self.dir / "epg-player.xml.gz"

    @property
    def ov_path(self):
        return self.dir / "overrides.json"

    @property
    def state_path(self):
        return self.dir / "state.json"

    def _iptvx_path(self):
        return self.s.extepg.path("iptvx", "epg_lite.xml.gz")

    def _stalker_path(self):
        return self.s.stalker.epgall.path

    def overrides(self):
        try:
            return json.loads(self.ov_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_ov(self, data):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.ov_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.ov_path)

    def _state(self):
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_state(self, data):
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(data), encoding="utf-8")

    def _signature(self):
        def mt(path):
            try:
                return int(path.stat().st_mtime)
            except OSError:
                return 0
        return [mt(self._iptvx_path()), mt(self._stalker_path()), mt(self.ov_path)]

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

    # ---------- сборка ----------
    def build(self, force=False):
        if not self.lock.acquire(blocking=False):
            return self.status()
        try:
            sig = self._signature()
            state = self._state()
            if not force and state.get("sig") == sig and self.data():
                return self.status()
            iptvx, stalker = self._read("iptvx"), self._read("stalker-all")
            if not iptvx and not stalker:
                return self.status()
            self.running, self.phase = True, "сопоставляю названия"
            from .kit import lowprio
            lowprio.enter()
            started = time()
            rows, doubts = unify(iptvx, stalker, self._panel(), self.overrides())
            payload = {"updated": time(), "sig": sig, "channels": rows, "doubts": doubts,
                       "stats": {"total": len(rows), "iptvx": sum(1 for r in rows if r["iptvx"]),
                                 "stalker_linked": sum(1 for r in rows if r["iptvx"] and r["stalker"]),
                                 "only_stalker": sum(1 for r in rows if not r["iptvx"]), "doubts": len(doubts),
                                 "cinemas": sum(1 for r in rows if r["panel"]), "edited": sum(1 for r in rows if r["edited"])}}
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".part")
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
                json.dump(payload, out, ensure_ascii=False, separators=(",", ":"))
            tmp.replace(self.path)
            self.memo = None
            self.phase = "собираю общий файл программы"
            programmes = self.build_xml(rows)
            payload["stats"]["programmes"] = programmes
            payload["xml_at"] = time()
            payload["seconds"] = round(time() - started, 1)
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
                json.dump(payload, out, ensure_ascii=False, separators=(",", ":"))
            tmp.replace(self.path)
            self.memo = None
            state.update(sig=sig, slice_pending=True)
            self._save_state(state)
            self.slice_now()
            return self.status()
        except Exception as exc:  # noqa: BLE001
            self._save_state({**self._state(), "error": f"{type(exc).__name__}: {exc}"[:200], "error_at": time()})
            return self.status()
        finally:
            self.running, self.phase = False, ""
            self.lock.release()

    def build_xml(self, rows):
        """Общий XMLTV: каналы единого списка; программа — из Stalker, а где его нет — из IPTVX лайт."""
        to_out = {}      # id в Stalker -> id в списке
        from_iptvx = {}  # id в IPTVX -> id в списке (только каналы без Stalker)
        for r in rows:
            if r["prog"]:
                to_out[r["prog"]] = r["id"]
            elif r["iptvx"]:
                from_iptvx[r["iptvx"]] = r["id"]
        tmp = self.xml_path.with_suffix(".part")
        count = 0
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
            out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="miptv EPG Player">\n')
            for r in rows:
                icon = f'<icon src={quoteattr(r["icon"])}/>' if r["icon"].startswith(("http://", "https://")) else ""
                out.write(f'<channel id={quoteattr(r["id"])}>' + "".join(f"<display-name>{escape(n)}</display-name>" for n in r["names"]) + icon + "</channel>\n")
            from .kit import lowprio
            stalker_file = self._stalker_path()
            if to_out and stalker_file.is_file():
                with gzip.open(stalker_file, "rt", encoding="utf-8") as src:
                    for line in src:
                        m = PROG.match(line)
                        if not m:
                            continue
                        cid = html.unescape(m.group(3) if m.group(3) is not None else m.group(4))
                        target = to_out.get(cid)
                        if target is None:
                            continue
                        out.write(f'<programme start="{m.group(1)}" stop="{m.group(2)}" channel={quoteattr(target)}><title>{m.group(5)}</title></programme>\n')
                        count += 1
                        if count % 40000 == 0:
                            lowprio.pace()
                            sleep(0.05)
            iptvx_file = self._iptvx_path()
            if from_iptvx and iptvx_file.is_file():
                with gzip.open(iptvx_file, "rb") as src:
                    for _, elem in ET.iterparse(src, events=("end",)):
                        if elem.tag == "programme":
                            target = from_iptvx.get(elem.get("channel"))
                            if target is not None:
                                elem.set("channel", target)
                                out.write(ET.tostring(elem, encoding="unicode").rstrip() + "\n")
                                count += 1
                                if count % 40000 == 0:
                                    lowprio.pace()
                                    sleep(0.05)
                        if elem.tag in ("programme", "channel"):
                            elem.clear()
            out.write("</tv>\n")
        tmp.replace(self.xml_path)
        return count

    def slice_now(self):
        state = self._state()
        if not state.get("slice_pending"):
            return
        try:
            if self.s.epgx.run(only=SOURCE_ID, force=True):
                state["slice_pending"] = False
                self._save_state(state)
        except Exception:  # noqa: BLE001
            pass

    def build_async(self, force=False):
        if not self.running:
            threading.Thread(target=self.build, args=(force,), daemon=True, name="epgplayer").start()

    def tick(self):
        """Раз в минуту: источники или правки изменились — пересобрать; нарезка ждёт, пока освободится EPG-центр."""
        if self.running:
            return
        if self._state().get("slice_pending"):
            self.slice_now()
            return
        if getattr(self.s.epgx, "running", False):
            return
        if self._state().get("sig") != self._signature() and (self._read("iptvx") or self._read("stalker-all")):
            self.build_async()

    # ---------- правки ----------
    def decide(self, stalker_id, target):
        """target — ID канала IPTVX, к которому отнести канал Stalker; "" — оставить отдельным каналом."""
        with self.ov_lock:
            ov = self.overrides()
            ov.setdefault("links", {})[stalker_id] = target or ""
            self._save_ov(ov)
        self.build_async(force=True)

    def edit(self, row_key, new_id=None, add=(), drop=()):
        with self.ov_lock:
            ov = self.overrides()
            if new_id is not None:
                if new_id.strip() and new_id.strip() != row_key:
                    ov.setdefault("ids", {})[row_key] = new_id.strip()
                else:
                    ov.setdefault("ids", {}).pop(row_key, None)
            for name in add:
                if clean(name):
                    lst = ov.setdefault("add", {}).setdefault(row_key, [])
                    if clean(name) not in lst:
                        lst.append(clean(name))
                    gone = ov.get("drop", {}).get(row_key, [])
                    ov.setdefault("drop", {})[row_key] = [x for x in gone if x.casefold() != clean(name).casefold()]
            for name in drop:
                lst = ov.setdefault("drop", {}).setdefault(row_key, [])
                if clean(name) not in lst:
                    lst.append(clean(name))
                ov.setdefault("add", {})[row_key] = [x for x in ov.get("add", {}).get(row_key, []) if x.casefold() != clean(name).casefold()]
            self._save_ov(ov)
        self.build_async(force=True)

    def reset(self, row_key):
        with self.ov_lock:
            ov = self.overrides()
            for part in ("ids", "add", "drop"):
                ov.get(part, {}).pop(row_key, None)
            self._save_ov(ov)
        self.build_async(force=True)

    def find(self, q="", only="", page=1, per=40):
        data = self.data() or {"channels": []}
        needle = q.strip().casefold()
        rows = [r for r in data["channels"]
                if (not needle or needle in r["id"].casefold() or any(needle in n.casefold() for n in r["names"]))
                and (only != "iptvx" or r["iptvx"]) and (only != "stalker" or not r["iptvx"]) and (only != "both" or (r["iptvx"] and r["stalker"]))
                and (only != "cinema" or r["panel"]) and (only != "edited" or r["edited"])]
        pages = max(1, -(-len(rows) // per))
        page = min(max(page, 1), pages)
        return {"total": len(rows), "page": page, "pages": pages, "rows": rows[(page - 1) * per:page * per]}

    def status(self):
        data = self.data()
        state = self._state()
        return {"running": self.running, "phase": self.phase, "exists": bool(data), "updated": (data or {}).get("updated"),
                "xml_at": (data or {}).get("xml_at"), "seconds": (data or {}).get("seconds"), "stats": (data or {}).get("stats"),
                "error": state.get("error") if (state.get("error_at") or 0) > ((data or {}).get("updated") or 0) else "",
                "slice_pending": bool(state.get("slice_pending")), "view": "/epgx/view/all/", "json": "/epgx/all/channels.json",
                "xml": "/epgx/file/player.xml.gz", "sliced": "/epgx/view/player/",
                "xml_size": self.xml_path.stat().st_size if self.xml_path.is_file() else None}
