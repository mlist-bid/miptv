"""M-лист → «Синхронизация со Сталкером»: какие каналы есть в портале, какие в плейлисте и чем они отличаются.

Обе базы ТОЛЬКО читаются. Пометки «переносить / не нужно / под вопросом» хранятся в базе панели и сами ничего не переносят.
Канал узнаём по потоку: на серверах оператора имя потока (…/Vkus_HD_BQ68u6…) одно и то же, даже если порт или хвост адреса другой.
Не нашли по потоку — ищем точное название.
"""
import csv
import html
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from io import StringIO
import re
from threading import Lock
from time import time
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from .fleet import OPERATOR_IP
from .mlist import decode

FLUS, ASTRA = "195.234.6.153", "195.234.6.155"
KEEP = 600      # секунд храним результат сравнения (кнопка «Сравнить заново» считает сразу)
KINDS = {"flus": "Флюс", "astra": "Астра", "kino": "Наши кинозалы", "ext": "Внешний (регион.)", "none": "Нет адреса"}
STATES = {
    "missing": "Нет в плейлисте", "hidden": "В плейлисте скрыт", "both": "Есть в обоих",
    "sdis": "В Сталкере выключен", "extra": "Только в плейлисте", "off": "Неактивные",
}
EPG = {"same": "ID одинаковый", "prefix": "Отличается только приставкой", "diff": "ID разный", "no_pl": "Нет ID в плейлисте",
       "no_st": "Нет ID в Сталкере", "none": "Нет ID нигде"}
MARKS = {"yes": "Переносить", "no": "Не нужно", "ask": "Под вопросом"}
SECRET = re.compile(r"token|key|pass|pwd|auth|sign|hash|login|user", re.I)
TAG = re.compile(r"<[^>]*>")
URL = re.compile(r"(?:https?|rtmp|rtsp|udp)://\S+", re.I)
QUALITY = re.compile(r"(?<!\w)(?:u?hd|fhd|sd|4k|uhd|hevc|50|1080p?|720p?)(?!\w)", re.I)


def plain(text):
    return " ".join(html.unescape(TAG.sub("", str(text or ""))).split())


def norm(name):
    return plain(name).casefold().replace("ё", "е")


def loose(name):
    return " ".join(QUALITY.sub(" ", norm(name)).split())


def stream(url, own_hosts=()):
    """(ключ потока, вид источника, хост:порт, адрес без токенов)."""
    found = URL.search(str(url or ""))
    if not found:
        return "", "none", "", ""
    try:
        parts = urlsplit(found[0])
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return "", "none", "", ""
    if not host:
        return "", "none", "", ""
    # в ?… у адресов вида streams.php?id=… стоит сам канал; ключи доступа в сравнении не участвуют и не показываются
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not SECRET.search(k)]
    tail = "?" + urlencode(query) if query else ""
    shown = f"{parts.scheme}://{host}{':' + str(port) if port else ''}{parts.path}{tail}"
    label = f"{host}:{port or (443 if parts.scheme == 'https' else 80)}"
    pieces = [p for p in parts.path.split("/") if p]
    if host in (FLUS, ASTRA):
        name = parts.path + tail if ".php" in parts.path else pieces[0] if pieces else ""
        return ("own:" + name if name else "", "flus" if host == FLUS else "astra", label, shown)
    if host in own_hosts:
        # …/live/<ключ зрителя>/<канал>/index.m3u8: ключ личный, канал узнаём по имени папки; ключ наружу не показываем
        name = pieces[-2] if len(pieces) > 1 and "." in pieces[-1] else (pieces[-1] if pieces else "")
        return ("kino:" + name if name else "", "kino", label, f"{parts.scheme}://{label}/…/{name}")
    return f"ext:{host}:{port or ''}{parts.path}{tail}", "ext", label, shown


def typo(portal_keys, playlist_key):
    """Название совпало, а поток «почти» тот же (feL8Rn / fel8Rn): похоже на опечатку в адресе плейлиста."""
    if not playlist_key.startswith("own:") or ".php" in playlist_key:
        return False
    return any(k.startswith("own:") and k != playlist_key and abs(len(k) - len(playlist_key)) <= 1
               and SequenceMatcher(None, k, playlist_key, autojunk=False).ratio() >= .9 for k in portal_keys)


def epg_id(value):
    value = str(value or "").strip()
    return "" if value.casefold() in ("none", "null", "0") else value


def epg_state(portal, playlist, prefixes):
    if not portal and not playlist:
        return "none"
    if not playlist:
        return "no_pl"
    if not portal:
        return "no_st"
    if portal == playlist:
        return "same"
    return "prefix" if any(portal == p + playlist for p in prefixes) else "diff"


class SyncMap:
    def __init__(self, services):
        self.s, self.lock, self.data = services, Lock(), None

    # ---------- чтение ----------
    def own_hosts(self):
        host = (urlsplit(self.s.config.get("PUBLIC_URL", "") or "").hostname or "").lower()
        return {h for h in (host, OPERATOR_IP) if h}

    def read(self):
        db, own = self.s.stalker.db, self.own_hosts()
        links = defaultdict(list)
        for row in db.all("SELECT ch_id, url, status, priority FROM ch_links ORDER BY ch_id, status DESC, priority"):
            links[row["ch_id"]].append(row["url"])
        prefixes = {r["id_prefix"] for r in db.all("SELECT id_prefix FROM epg_setting") if r["id_prefix"]}
        portal = []
        for r in db.all("SELECT i.id, i.number, i.name, i.status, i.xmltv_id, i.cmd, g.title AS genre "
                        "FROM itv i LEFT JOIN tv_genre g ON g.id=i.tv_genre_id ORDER BY i.number, i.id"):
            streams = [stream(u, own) for u in [*links.get(r["id"], []), r["cmd"]]]
            main = next((x for x in streams if x[0]), ("", "none", "", ""))
            portal.append({"id": r["id"], "number": r["number"], "name": plain(r["name"]), "on": int(r["status"] or 0) == 1,
                           "group": plain(r["genre"]) or "Без категории", "epg": epg_id(r["xmltv_id"]),
                           "keys": list(dict.fromkeys(x[0] for x in streams if x[0])), "kind": main[1], "host": main[2], "url": main[3]})
        playlist = []
        for r in self.s.playlists.repo.run(
                "SELECT ch.id, ch.name, ch.url, ch.hide, ch.tvg_id, c.name AS group_name FROM channels ch "
                "LEFT JOIN categories c ON c.id=ch.id_group ORDER BY ch.id", read=True):
            r = decode(r)
            key, kind, host, url = stream(r["url"], own)
            playlist.append({"id": r["id"], "name": plain(r["name"]), "on": not int(r["hide"] or 0), "group": plain(r["group_name"]) or "Без категории",
                             "epg": epg_id(r["tvg_id"]), "key": key, "kind": kind, "host": host, "url": url})
        return portal, playlist, prefixes

    # ---------- сравнение ----------
    @staticmethod
    def compare(portal, playlist, prefixes):
        by_key, by_name = defaultdict(list), defaultdict(list)
        for p in playlist:
            if p["key"]:
                by_key[p["key"]].append(p)
        pairs, used = {}, set()
        # сначала включённые каналы портала: им достаётся лучшая пара
        order = sorted(portal, key=lambda c: not c["on"])
        for c in order:
            options = [p for k in c["keys"] for p in by_key.get(k, ())]
            if options:
                best = min(options, key=lambda p: (p["id"] in used, norm(p["name"]) != norm(c["name"]), not p["on"], p["id"]))
                pairs[c["id"]] = (best, "url")
                used.add(best["id"])
        taken = {k for c in portal if c["id"] in pairs for k in c["keys"]}
        for p in playlist:
            if p["id"] not in used and not (p["key"] and p["key"] in taken):
                by_name[norm(p["name"])].append(p)
        for c in order:
            if c["id"] not in pairs:
                free = by_name.get(norm(c["name"])) or []
                if free:
                    best = min(free, key=lambda p: (not p["on"], p["id"]))
                    free.remove(best)
                    pairs[c["id"]] = (best, "name")
                    used.add(best["id"])

        # соответствие групп: куда в плейлисте попало большинство каналов этой категории портала
        votes = defaultdict(Counter)
        for c in portal:
            if c["id"] in pairs:
                votes[c["group"]][pairs[c["id"]][0]["group"]] += 1
        target = {g: v.most_common(1)[0][0] for g, v in votes.items()}
        similar = defaultdict(list)
        for p in playlist:
            similar[loose(p["name"])].append(p["name"])
        shared = Counter(p["id"] for p, _ in pairs.values())

        rows = []
        for c in portal:
            p, how = pairs.get(c["id"], (None, ""))
            state = ("off" if not c["on"] and not (p and p["on"]) else "sdis" if not c["on"]
                     else "missing" if not p else "both" if p["on"] else "hidden")
            rows.append({
                "sid": c["id"], "number": c["number"], "name": c["name"], "group": c["group"], "epg": c["epg"], "on": c["on"],
                "pid": p["id"] if p else None, "pname": p["name"] if p else "", "pgroup": p["group"] if p else "", "pepg": p["epg"] if p else "",
                "pon": bool(p and p["on"]), "how": how, "state": state, "kind": c["kind"], "host": c["host"], "url": c["url"],
                "purl": p["url"] if p and how == "name" else "", "target": target.get(c["group"], ""),
                "group_diff": bool(p and p["group"] != target.get(c["group"])),
                "epg_state": epg_state(c["epg"], p["epg"], prefixes) if p else ("none" if not c["epg"] else "no_pl"),
                "typo": bool(p and how == "name" and typo(c["keys"], p["key"])),
                "similar": "" if p else next(iter(similar.get(loose(c["name"]), [])), ""),
                "shared": shared[p["id"]] if p else 0,
            })
        doubles = 0
        for p in playlist:
            if p["id"] in used:
                continue
            if p["key"] and p["key"] in taken:
                doubles += p["on"]          # второй канал плейлиста с тем же потоком: в портале он уже есть
                continue
            rows.append({
                "sid": None, "number": None, "name": "", "group": "", "epg": "", "on": False, "pid": p["id"], "pname": p["name"], "pgroup": p["group"],
                "pepg": p["epg"], "pon": p["on"], "how": "", "state": "extra" if p["on"] else "off", "kind": p["kind"], "host": p["host"],
                "url": p["url"], "purl": "", "target": "", "group_diff": False, "epg_state": "no_st" if p["epg"] else "none", "similar": "", "shared": 0, "typo": False})
        groups = []
        for title in dict.fromkeys(c["group"] for c in portal):
            mine = [r for r in rows if r["sid"] and r["group"] == title]
            count = Counter(r["state"] for r in mine)
            groups.append({"group": title, "target": target.get(title, ""), "active": sum(r["on"] for r in mine),
                           "both": count["both"], "hidden": count["hidden"], "missing": count["missing"], "moved": sum(r["group_diff"] and r["on"] for r in mine),
                           "playlist": sum(p["on"] and p["group"] == target.get(title) for p in playlist),
                           "others": [[g, n] for g, n in votes[title].most_common(6)[1:]]})
        totals = {"stalker": len(portal), "stalker_on": sum(c["on"] for c in portal), "playlist": len(playlist),
                  "playlist_on": sum(p["on"] for p in playlist), "doubles": doubles,
                  "typo": sum(r["typo"] for r in rows), "by_name": sum(r["how"] == "name" for r in rows)}
        return {"at": time(), "rows": rows, "groups": groups, "totals": totals, "pgroups": sorted({p["group"] for p in playlist})}

    def load(self, refresh=False):
        with self.lock:
            if refresh or not self.data or time() - self.data["at"] > KEEP:
                self.data = self.compare(*self.read())
            return self.data

    # ---------- выборка ----------
    def marks(self):
        return {r["stalker_id"]: r["mark"] for r in self.s.db.all("SELECT stalker_id, mark FROM sync_marks")}

    def select(self, f, refresh=False):
        data, marks = self.load(refresh), self.marks()
        needle = norm(f.q)

        def fits(r, skip=""):
            return ((skip == "state" or not f.state or r["state"] == f.state)
                    and (skip == "kind" or not f.kind or r["kind"] == f.kind)
                    and (skip == "epg" or not f.epg or r["epg_state"] == f.epg)
                    and (skip == "mark" or not f.mark or (marks.get(r["sid"], "") or "-") == f.mark)
                    and (not f.group or r["group"] == f.group) and (not f.pgroup or r["pgroup"] == f.pgroup)
                    and (not f.typo or r["typo"]) and (not f.by_name or r["how"] == "name")
                    and (not f.group_diff or r["group_diff"]) and (not f.host or r["host"] == f.host)
                    and (not needle or needle in norm(r["name"]) or needle in norm(r["pname"]) or needle in r["epg"].casefold()
                         or needle in r["pepg"].casefold() or needle in r["url"].casefold() or needle == str(r["number"])))
        rows = [dict(r, mark=marks.get(r["sid"], "")) for r in data["rows"] if fits(r)]
        # число рядом с каждым фильтром — сколько будет строк, если его выбрать при остальных нынешних фильтрах
        facets = {"state": Counter(r["state"] for r in data["rows"] if fits(r, "state")),
                  "kind": Counter(r["kind"] for r in data["rows"] if fits(r, "kind")),
                  "epg": Counter(r["epg_state"] for r in data["rows"] if fits(r, "epg")),
                  "mark": Counter(marks.get(r["sid"], "") or "-" for r in data["rows"] if r["sid"] and fits(r, "mark"))}
        keys = {"name": lambda r: norm(r["name"] or r["pname"]), "group": lambda r: (norm(r["group"] or r["pgroup"]), r["number"] or 0),
                "host": lambda r: (r["host"], r["number"] or 0)}
        if f.sort in keys:
            rows.sort(key=keys[f.sort], reverse=f.desc)
        elif f.desc:
            rows.reverse()
        return data, rows, facets

    def mark(self, ids, value):
        known = {r["sid"] for r in self.load()["rows"] if r["sid"]}
        ids = [i for i in dict.fromkeys(ids) if i in known]
        with self.s.db.write() as db:
            if value:
                db.executemany("INSERT INTO sync_marks(stalker_id, mark, at) VALUES(?,?,?) ON CONFLICT(stalker_id) DO UPDATE SET mark=excluded.mark, at=excluded.at",
                               [(i, value, int(time())) for i in ids])
            else:
                db.executemany("DELETE FROM sync_marks WHERE stalker_id=?", [(i,) for i in ids])
        return len(ids)


class Filter(BaseModel):
    q: str = Field("", max_length=100)
    state: Literal["", "missing", "hidden", "both", "sdis", "extra", "off"] = ""
    kind: Literal["", "flus", "astra", "kino", "ext", "none"] = ""
    epg: Literal["", "same", "prefix", "diff", "no_pl", "no_st", "none"] = ""
    mark: Literal["", "-", "yes", "no", "ask"] = ""
    group: str = Field("", max_length=255)
    pgroup: str = Field("", max_length=255)
    host: str = Field("", max_length=255)
    group_diff: bool = False
    typo: bool = False
    by_name: bool = False
    sort: Literal["", "number", "name", "group", "host"] = ""
    desc: bool = False


class Search(Filter):
    limit: int = Field(100, ge=1, le=300)
    offset: int = Field(0, ge=0, le=100_000)
    refresh: bool = False


class Marking(BaseModel):
    mark: Literal["", "yes", "no", "ask"]
    ids: list[int] = Field(default_factory=list, max_length=300)
    filter: Filter | None = None        # пометить всё найденное
    expect: int | None = None           # сколько строк видел оператор: данные изменились — не помечаем


def safe_cell(value):
    text = str("" if value is None else value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def sync_router(services, require):
    router = APIRouter(prefix="/api/admin/sync", dependencies=[Depends(require)])
    sync = services.syncmap

    def ready():
        if not services.stalker.configured:
            raise HTTPException(503, "Портал Stalker не подключён")
        if not services.playlists.configured:
            raise HTTPException(503, "База плейлистов не подключена")

    @router.post("/search")
    def search(body: Search):
        ready()
        data, rows, facets = sync.select(body, body.refresh)
        return {"at": data["at"], "totals": data["totals"], "total": len(rows), "rows": rows[body.offset:body.offset + body.limit], "facets": facets,
                "groups": [g["group"] for g in data["groups"]], "pgroups": data["pgroups"]}

    @router.get("/groups")
    def groups():
        ready()
        return sync.load()["groups"]

    @router.post("/marks")
    def marks(body: Marking):
        ready()
        ids = body.ids
        if body.filter is not None:
            ids = [r["sid"] for r in sync.select(body.filter)[1] if r["sid"]]
            if body.expect is not None and body.expect != len(ids):
                raise HTTPException(409, "Список изменился. Обновите страницу и повторите")
        return {"changed": sync.mark(ids, body.mark)}

    @router.get("/export")
    def export(filter: str = Query("{}", max_length=2000)):
        ready()
        try:
            wanted = Filter.model_validate_json(filter)
        except ValueError:
            raise HTTPException(422, "Неверный фильтр") from None
        out = StringIO()
        writer = csv.writer(out, delimiter=";")
        writer.writerow(["Состояние", "№ в Сталкере", "Канал в Сталкере", "Категория в Сталкере", "ID EPG в Сталкере", "Канал в плейлисте", "Группа в плейлисте",
                         "Подходящая группа", "ID EPG в плейлисте", "Сравнение EPG", "Источник", "Адрес", "Другой адрес в плейлисте", "Пометка"])
        for r in sync.select(wanted)[1]:
            writer.writerow(map(safe_cell, [STATES[r["state"]], r["number"], r["name"], r["group"], r["epg"], r["pname"], r["pgroup"], r["target"], r["pepg"],
                                            EPG[r["epg_state"]], KINDS[r["kind"]], r["url"], r["purl"], MARKS.get(r["mark"], "")]))
        return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="sync-stalker-mlist.csv"', "Cache-Control": "no-store"})

    return router
