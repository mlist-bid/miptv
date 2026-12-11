"""Импорт тематических каналов из чужого EPG (XMLTV) или M3U-плейлиста.

Берутся только названия и расписание фильмов канала: по ним ищутся фильмы в нашем каталоге.
Чужие потоки не используются. Файл читается потоком, в памяти остаются только фильмы (длиннее 65 минут).
"""
import gzip
from bisect import bisect_left
import ipaddress
import json
import re
import shutil
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from threading import Lock, Thread
from time import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree.ElementTree import iterparse

MIN_FILM = 65 * 60
MAX_FILM = 6 * 3600
MAX_BYTES = 600 * 1024 * 1024
MAX_FILMS = 300000
NOT_FILM = re.compile(r"(\d+\s*[-–]?\s*(сезон|серия|с\.|сер\.)|сезон\s*\d|серия\s*\d|\bs\d+\s*e\d+|выпуск|эпизод|новости|"
                      r"ток-шоу|шоу\b|ведущ|концерт|прямая трансляция|\bт/с\b|мультсериал)", re.I)
NOT_CATEGORY = re.compile(r"(сериал|новост|шоу|спорт|ток|реалити|развлекат|мультсериал|передач|программ)", re.I)


class ImportError_(Exception):
    pass


def check_host(url):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ImportError_("Нужна ссылка вида http://… или https://…")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError:
        raise ImportError_("Адрес не найден") from None
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved or address.is_multicast:
            raise ImportError_("Адрес из внутренней сети не разрешён")


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Limited:
    """Читает не больше MAX_BYTES (после распаковки) — защита от огромных файлов."""
    def __init__(self, stream):
        self.stream, self.total = stream, 0

    def read(self, size=-1):
        data = self.stream.read(size)
        self.total += len(data)
        if self.total > MAX_BYTES:
            raise ImportError_("Файл слишком большой")
        return data


def open_url(url):
    check_host(url)
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 miptv-epg-import", "Accept-Encoding": "identity"})
    try:
        response = build_opener(SafeRedirect).open(request, timeout=60)
    except OSError as exc:
        raise ImportError_(f"Не удалось скачать: {str(exc)[:120]}") from None
    head = response.read(2)
    rest = response

    class Joined:
        def __init__(self):
            self.head = head

        def read(self, size=-1):
            if self.head:
                chunk, self.head = self.head, b""
                if size < 0 or size > len(chunk):
                    return chunk + (rest.read(-1 if size < 0 else size - len(chunk)))
                return chunk
            return rest.read(size)

    stream = Joined()
    if head == b"\x1f\x8b":
        return Limited(gzip.GzipFile(fileobj=stream))
    return Limited(stream)


def xmltv_time(value):
    text = (value or "").strip()
    match = re.match(r"(\d{14})\s*([+-]\d{4})?", text)
    if not match:
        return None
    zone = match[2] or "+0000"
    try:
        return datetime.strptime(match[1] + zone, "%Y%m%d%H%M%S%z").timestamp()
    except ValueError:
        return None


def parse_playlist(text):
    """M3U: возвращает ({tvg_id: название}, [ссылки на EPG])."""
    guides, names = [], {}
    first = next((line for line in text.splitlines() if line.strip()), "")
    for key in ("url-tvg", "x-tvg-url", "tvg-url"):
        found = re.search(key + r'="([^"]+)"', first, re.I)
        if found:
            guides += [x.strip() for x in found[1].split(",") if x.strip()]
    for line in text.splitlines():
        if not line.startswith("#EXTINF"):
            continue
        tvg = re.search(r'tvg-id="([^"]*)"', line)
        name = line.rsplit(",", 1)[-1].strip() if "," in line else ""
        if tvg and tvg[1].strip():
            names.setdefault(tvg[1].strip(), name or tvg[1].strip())
    return names, list(dict.fromkeys(guides))


def parse_guide(stream, only=None):
    """Читает XMLTV потоком. Возвращает (каналы {id: имя}, фильмы [(канал, название, начало, конец)], всего передач)."""
    channels, films, total = {}, [], 0
    for _event, node in iterparse(stream, events=("end",)):
        if node.tag == "channel":
            name = next((n.text.strip() for n in node.findall("display-name") if n.text and n.text.strip()), "")
            channels[node.get("id", "")] = name or node.get("id", "")
            node.clear()
        elif node.tag == "programme":
            total += 1
            channel = node.get("channel", "")
            start, stop = xmltv_time(node.get("start")), xmltv_time(node.get("stop"))
            title = next((t.text.strip() for t in node.findall("title") if t.text and t.text.strip()), "")
            if start and stop and title and MIN_FILM <= stop - start <= MAX_FILM and (only is None or channel in only):
                categories = " ".join((c.text or "") for c in node.findall("category"))
                if not NOT_FILM.search(title) and not NOT_CATEGORY.search(categories) and len(films) < MAX_FILMS:
                    films.append((channel, title[:200], start, stop))
            node.clear()
    return channels, films, total


def norm(text):
    text = str(text or "").casefold().replace("ё", "е")
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text)
    text = re.sub(r"^(х/ф|худ\.?\s*фильм|художественный фильм|кинопоказ|фильм|т/с)\b[:\s-]*", "", text)
    return re.sub(r"[^0-9a-zа-я]+", " ", text).strip()


def year_of(text):
    found = re.findall(r"(?<!\d)((?:19|20)\d\d)(?!\d)", str(text or ""))
    return int(found[-1]) if found else None


class Importer:
    def __init__(self, database):
        self.db = database
        self.lock = Lock()
        self.state = {"status": "idle", "message": "", "source": None, "url": ""}
        self.proc, self.cancelled = None, False

    def status(self):
        return dict(self.state)

    def start(self, url):
        with self.lock:
            if self.state["status"] == "running":
                return False
            self.state = {"status": "running", "message": "Скачиваю…", "source": None, "url": url}
            Thread(target=__import__("miptv.kit.lowprio", fromlist=["wrap"]).wrap(self.run), args=(url,), daemon=True).start()
            return True

    def run(self, url):
        try:
            source = self.fetch(url)
            self.state = {"status": "done", "message": "", "source": source, "url": url}
        except ImportError_ as exc:
            self.state = {"status": "error", "message": str(exc), "source": None, "url": url}
        except Exception as exc:
            self.state = {"status": "error", "message": "Не удалось загрузить (" + type(exc).__name__ + ")", "source": None, "url": url}

    def cancel(self):
        """Останавливает идущую загрузку (процесс убивается, в базу ничего не записывается: запись идёт в конце одной транзакцией)."""
        proc = self.proc
        if proc is None:
            return False
        self.cancelled = True
        proc.kill()
        return True

    def fetch(self, url):
        """Скачивает и разбирает файл в ОТДЕЛЬНОМ процессе с самым низким приоритетом (nice 19, ionice idle): разбор большого EPG
        не должен тормозить идущие каналы. Возвращает id источника."""
        check_host(url)
        command = [sys.executable, "-m", "miptv.epgimport", str(self.db.path), url]
        if shutil.which("ionice"):
            command = ["ionice", "-c", "3"] + command
        if shutil.which("nice"):
            command = ["nice", "-n", "19"] + command
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(Path(__file__).resolve().parent.parent))
        self.proc, self.cancelled = proc, False
        try:
            out, _err = proc.communicate(timeout=900)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise ImportError_("Файл слишком долго скачивается (больше 15 минут)") from None
        finally:
            self.proc = None
        if self.cancelled:
            raise ImportError_("Загрузка остановлена")
        line = (out.strip().splitlines() or [""])[-1]
        try:
            answer = json.loads(line)
        except ValueError:
            raise ImportError_("Не удалось разобрать файл") from None
        if "error" in answer:
            raise ImportError_(answer["error"])
        return int(answer["source"])

    def load(self, url):
        stream = open_url(url)
        head = stream.read(4096)
        text = head.decode("utf-8", "ignore").lstrip("﻿ \r\n\t")
        names, guides = {}, []
        if text.startswith("#EXTM3U"):
            body = head + stream.read(20 * 1024 * 1024)
            names, guides = parse_playlist(body.decode("utf-8", "ignore"))
            if not guides:
                raise ImportError_("В плейлисте нет ссылки на EPG (url-tvg). Вставьте ссылку на сам EPG.")
            self.state["message"] = "Плейлист прочитан, скачиваю EPG…"
            channels, films, total, last = {}, [], 0, None
            for guide in guides:
                try:
                    one = open_url(guide)
                    c, f, t = parse_guide(one, only=set(names))
                except ImportError_ as exc:
                    last = exc
                    continue
                channels.update(c)
                films += f
                total += t
            if not channels and last:
                raise last
            channels = {k: names.get(k) or v for k, v in channels.items() if k in names}
        else:
            class Chain:
                def __init__(self):
                    self.head = head

                def read(self, size=-1):
                    if self.head:
                        chunk, self.head = self.head, b""
                        return chunk
                    return stream.read(size)
            channels, films, total = parse_guide(Chain())
        if not films:
            raise ImportError_("В файле нет фильмов (передач длиннее 65 минут)")
        counts = {}
        for channel, *_ in films:
            counts[channel] = counts.get(channel, 0) + 1
        with self.db.write() as conn:
            conn.execute("INSERT INTO epg_sources(url,title,fetched,programmes,error) VALUES(?,?,?,?,NULL) "
                         "ON CONFLICT(url) DO UPDATE SET fetched=excluded.fetched,programmes=excluded.programmes,error=NULL",
                         (url, urlsplit(url).netloc, time(), total))
            source = conn.execute("SELECT id FROM epg_sources WHERE url=?", (url,)).fetchone()[0]
            conn.execute("DELETE FROM epg_films WHERE source=?", (source,))
            conn.execute("DELETE FROM epg_channels WHERE source=?", (source,))
            conn.executemany("INSERT INTO epg_channels(source,channel_id,name,films) VALUES(?,?,?,?)",
                             ((source, c, channels.get(c) or c, n) for c, n in counts.items()))
            conn.executemany("INSERT INTO epg_films(source,channel_id,title,start,stop) VALUES(?,?,?,?,?)",
                             ((source, c, t, s, e) for c, t, s, e in films))
        return source


def match(database, source, channel):
    """Сопоставляет фильмы EPG-канала с каталогом. Возвращает список по порядку первого показа."""
    rows = database.all("SELECT title,start FROM epg_films WHERE source=? AND channel_id=? ORDER BY start", (source, channel))
    return match_rows(database, rows)


def match_titles(database, titles):
    """То же сопоставление для списка названий (по одному на строку, год можно писать в скобках): список из чата, сайта и т. п."""
    clean = [str(t).strip()[:200] for t in titles if str(t).strip()]
    return match_rows(database, [{"title": t, "start": float(i)} for i, t in enumerate(clean)], related=len(clean) <= 300)


def match_rows(database, rows, related=False):
    index = {}
    for film in database.all("SELECT id,title,original_title,year,minutes,category FROM films WHERE missing=0 AND series IS NULL AND COALESCE(suitable,1)=1"):
        keys = {norm(film["title"]), norm(film["original_title"])}
        for part in str(film["title"]).split("/"):
            keys.add(norm(part))
        for part in str(film["original_title"]).split("/"):
            keys.add(norm(part))
        for key in keys:
            if key:
                index.setdefault(key, {})[film["id"]] = film
    sorted_keys = sorted(index)
    tokens = {}
    for films in index.values():
        for film_id, film in films.items():
            if film_id not in tokens:
                tokens[film_id] = (film, [{w for w in key.split() if len(w) > 2} for key in (norm(film["title"]), norm(film["original_title"]))])
    # Один фильм в EPG идёт много раз (повторы) и бывает записан то с годом, то без: объединяем по названию
    groups = {}
    for row in rows:
        year = year_of(row["title"])
        key = norm(row["title"])
        group = groups.setdefault(key, {"title": row["title"], "year": year, "first": row["start"], "count": 0, "key": key, "variants": set()})
        group["count"] += 1
        group["variants"].add(row["title"])
        if group["year"] is None and year:
            group["year"] = year
            group["title"] = row["title"]
    result = []
    for group in sorted(groups.values(), key=lambda g: g["first"]):
        found = dict(index.get(group["key"], {}))
        if not found:  # «Название / Original» в EPG — пробуем части
            for part in re.split(r"\s/\s|/", group["title"]):
                found.update(index.get(norm(part), {}))
        similar = False
        if not found and len(group["key"]) >= 6:
            # «Универсальный солдат 2» в EPG ↔ «Универсальный солдат 2: Возвращение» в базе: название базы начинается с названия EPG
            # (или наоборот). Такие совпадения не отмечаются сами — пользователь выбирает.
            for key, films in index.items():
                if key.startswith(group["key"] + " ") or group["key"].startswith(key + " ") and len(key) >= 8:
                    found.update(films)
            similar = bool(found)
        if not found:
            # Нечёткое совпадение по словам (порядок слов, лишние слова, «и»/«the»): не отмечается само, выбирает пользователь
            words = {w for w in group["key"].split() if len(w) > 2}
            if len(words) >= 2:
                for film_id, (film, variants) in tokens.items():
                    if any(one and len(words & one) / len(words | one) >= 0.6 for one in variants):
                        found[film_id] = film
                similar = bool(found)
        candidates = list(found.values())
        parts = []
        if related and len(group["key"]) >= 4:
            # другие части и версии («Терминатор» → «Терминатор 2», «Терминатор: Генезис»…): названия, начинающиеся с этого слова
            taken = {c["id"] for c in candidates}
            at = bisect_left(sorted_keys, group["key"])
            while at < len(sorted_keys) and sorted_keys[at].startswith(group["key"]) and len(parts) < 60:
                for film in index[sorted_keys[at]].values():
                    if film["id"] not in taken:
                        taken.add(film["id"])
                        parts.append(film)
                at += 1
            parts.sort(key=lambda c: (c["year"] or 9999, c["id"]))
            parts = parts[:40]
        if group["year"] and len(candidates) > 1:
            close = [c for c in candidates if c["year"] and abs(c["year"] - group["year"]) <= 1]
            candidates = close or candidates
        candidates.sort(key=lambda c: (c["year"] or 9999, c["id"]))
        status = "none" if not candidates else "similar" if similar else "found" if len(candidates) == 1 else "ambiguous"
        result.append({"title": group["title"], "year": group["year"], "first": group["first"], "count": group["count"],
                       "status": status, "titles": len(group["variants"]),
                       "related": [{k: c[k] for k in ("id", "title", "year", "minutes", "category")} for c in parts], "candidates": [{k: c[k] for k in ("id", "title", "year", "minutes", "category")} for c in candidates[:12]]})
    return result


def _main():
    from .db import Database
    try:
        source = Importer(Database(sys.argv[1])).load(sys.argv[2])
        print(json.dumps({"source": source}))
    except ImportError_ as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"error": "Не удалось разобрать файл (" + type(exc).__name__ + ")"}, ensure_ascii=False))


if __name__ == "__main__":
    _main()
