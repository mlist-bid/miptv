from dataclasses import asdict, dataclass, field
import json
import logging
import math
import re
from threading import Event, Lock, Thread
from time import time

from . import jobtrack
from .media import MediaError, save_probe
from .portal import PortalError

LOG = logging.getLogger(__name__)


def numeric(value, cast):
    try:
        number = cast(value)
        return number if math.isfinite(number) and number > 0 else None
    except (ValueError, OverflowError, TypeError):
        return None


def rating(value):
    number = numeric(value, float)
    return number if number is not None and number <= 10 else None


def people(value):
    """Актёры/режиссёры из карточки портала: строка через запятую либо список → «А, Б, В» (до 600 знаков)."""
    if isinstance(value, list):
        value = ", ".join(str(v.get("name", "")) if isinstance(v, dict) else str(v) for v in value)
    names = [n.strip() for n in re.split(r"[,;]", str(value or "")) if n.strip()]
    return (", ".join(dict.fromkeys(names))[:600]) or None


def card(item, category):
    raw_id, cmd = item.get("id"), item.get("cmd")
    if raw_id is None or not str(raw_id).strip() or not isinstance(cmd, str) or not cmd.strip() or item.get("series"):
        return None
    title = str(item.get("name") or "").strip()
    if not title:
        return None
    original = str(item.get("o_name") or item.get("original_name") or item.get("orig_name") or "").strip()
    genres = item.get("genres_str") or item.get("genres") or ""
    if isinstance(genres, list):
        genres = [g.get("title", g.get("name", "")) if isinstance(g, dict) else g for g in genres]
    else:
        genres = re.split(r"[,;/]", str(genres))
    genres = sorted({str(g).strip() for g in genres if g and str(g).strip()})
    minutes = numeric(item.get("time", item.get("duration")), float)
    if minutes is None:
        match = re.fullmatch(r"(\d+)\s*(?:мин\.?|min\.?)", str(item.get("time", "")), flags=re.I)
        minutes = numeric(match[1], float) if match else None
    return (
        str(raw_id), title, original, numeric(item.get("year"), int), minutes, cmd,
        str(item.get("hd", "")).casefold() in {"1", "true", "yes", "hd"},
        category, time(), f"{title} {original}".casefold(),
        (rating(item.get("rating_imdb")), rating(item.get("rating_kinopoisk") or item.get("rating_kp")),
         (str(item.get("country") or "").strip()[:80] or None),
         people(item.get("actors")), people(item.get("director"))), genres,
    )


def catalog_query(database, q="", genre=None, year=None, min_minutes=None, max_minutes=None,
                  include_missing=False, limit=50, offset=0, min_rating=None, max_rating=None, person="", rating_src="", usable=False, by_year=False, count=False, year_min=None, year_max=None):
    where, params = ["f.series IS NULL"], []
    if not include_missing:
        where.append("f.missing=0")
    if q:
        where.append("instr(f.folded_title,?)>0")
        params.append(q.casefold())
    if person:
        where.append("instr(f.people_folded,?)>0")
        params.append(person.casefold().strip())
    if genre is not None:
        where.append("EXISTS(SELECT 1 FROM film_genres WHERE film_id=f.id AND genre_id=?)")
        params.append(genre)
    score = {"imdb": "f.rating_imdb", "kp": "f.rating_kp"}.get(rating_src, "COALESCE(f.rating_imdb,f.rating_kp)")
    for expr, value in (("f.year=?", year), ("f.year>=?", year_min), ("f.year<=?", year_max), ("f.minutes>=?", min_minutes), ("f.minutes<=?", max_minutes),
                        (score + ">=?", min_rating), (score + "<=?", max_rating)):
        if value is not None:
            where.append(expr)
            params.append(value)
    if usable:
        where.append("COALESCE(f.suitable,1)=1")
    filters = " AND ".join(where) or "1=1"
    if count:
        return database.one(f"SELECT count(*) AS n FROM films f WHERE {filters}", tuple(params))["n"]
    order = "f.year IS NULL,f.year,f.folded_title,f.id" if by_year else "f.folded_title,f.id"
    return database.all(
        f"""SELECT f.id,f.title,f.original_title,f.year,f.minutes,f.hd,f.category,f.missing,
                   f.suitable,f.rating_imdb,f.rating_kp,f.country,f.actors,f.director,(SELECT group_concat(g.name,', ') FROM film_genres fg
                   JOIN genres g ON fg.genre_id=g.id WHERE fg.film_id=f.id) AS genres
            FROM films f WHERE {filters} ORDER BY {order} LIMIT ? OFFSET ?""",
        (*params, limit, offset),
    )


@dataclass
class Progress:
    status: str = "idle"
    mode: str = ""
    visited: int = 0
    found: int = 0
    pages: int = 0
    message: str = ""
    genres: dict = field(default_factory=dict)
    years: dict = field(default_factory=dict)
    rated: int = 0


class Scanner:
    def __init__(self, database, config, pool, media, notify, pause=0.5):
        self.db, self.config, self.pool, self.media = database, config, pool, media
        self.notify, self.pause = notify, pause
        self.lock = Lock()
        self.stop_event = Event()
        self.thread = None
        self.progress = Progress()
        self.on_done = None   # вызывается после успешного сканирования: on_done(mode, started_at)

    def status(self):
        with self.lock:
            return asdict(self.progress)

    def update(self, **values):
        with self.lock:
            for name, value in values.items():
                setattr(self.progress, name, value)

    def start(self, mode):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return False
            self.progress = Progress("running", mode)
            self.stop_event.clear()
            self.thread = Thread(target=self.run, args=(mode,), daemon=True, name="catalog")
            self.thread.start()
            return True

    def stop(self):
        self.stop_event.set()

    def run(self, mode):
        try:
            started = time()
            with jobtrack.track("scan", {"new": "Сканирование каталога: только новые", "full": "Сканирование каталога: всё заново", "probe": "Проверка фильмов"}.get(mode, "Сканирование каталога"), "scan") as jt:
                complete = self.probe_pending() if mode == "probe" else self.scan(mode)
                jt.ok = bool(complete)
                jt.note = "" if complete else "остановлено"
                if complete and mode != "probe" and self.on_done:
                    try:
                        summary = self.on_done(mode, started)
                    except Exception as exc:
                        LOG.error("Сбой распределения новинок (%s)", type(exc).__name__)
                        summary = None
                        jt.note = "сбой распределения новинок"
                    if isinstance(summary, dict):
                        jt.programmes = None
                        jt.channels = len(summary.get("channels") or {})
                        jt.note = (f"новых фильмов: {summary['films']}; попало в каналы по правилам: {summary['films'] - summary.get('free', 0)} "
                                   f"(каналов: {jt.channels}); ни в один канал не подошло: {summary.get('free', 0)}")
            if complete:
                self.update(status="done")
                self.notify("miptv: проверка фильмов завершена" if mode == "probe" else "miptv: сканирование каталога завершено")
            else:
                self.update(status="cancelled")
        except PortalError as exc:
            self.update(status="cancelled" if self.stop_event.is_set() else "error", message=str(exc))
        except Exception as exc:
            LOG.error("Сбой задачи каталога (%s)", type(exc).__name__)
            self.update(status="error", message="Сбой задачи каталога")

    def scan_device(self):
        """Сканирование и проверка фильмов идут выбранным служебным входом (по умолчанию первым в списке);
        если он занят каналом, берётся любой свободный — каналы из-за сканирования не останавливаются."""
        return self.pool.scan_mac() if hasattr(self.pool, "scan_mac") else self.config.get("SCAN_DEVICE") or None

    def scan(self, mode):
        configured = self.config.json("CATEGORIES", ["Мировое кино"])
        existing = {r["portal_id"] for r in self.db.all("SELECT portal_id FROM films")}
        rows, scanned, visited, found, pages = {}, set(), 0, 0, 0
        live_genres, live_years, rated = {}, {}, 0
        with self.pool.lease(self.stop_event, prefer=self.scan_device(), owner="__scan__", soft=True) as portal, portal.scan_requests(self.stop_event, self.pause):
            categories = [
                (str(c["id"]), str(c["title"])) for c in portal.categories()
                if c.get("title") in configured and str(c.get("id")) not in ("*", "0", "None")
            ]
            if not categories or set(configured) - {name for _, name in categories}:
                raise PortalError("Портал не выдал все выбранные категории")
            for category_id, name in categories:
                scanned.add(name)
                previous = None
                received = 0
                for page in range(1, 10001):
                    if self.stop_event.is_set():
                        return False
                    response = portal.ordered_list(category_id, page)
                    items = response["data"]
                    total = numeric(response.get("total_items"), int)
                    if not items:
                        if total and total > received:
                            raise PortalError("Каталог оборвался до последней страницы")
                        break
                    if items == previous:
                        raise PortalError("Портал повторяет страницу каталога")
                    previous = items
                    visited += len(items)
                    received += len(items)
                    pages += 1
                    for item in items:
                        row = card(item, name)
                        if row and row[0] not in rows:
                            found += row[0] not in existing
                            rows[row[0]] = row
                            for genre in row[-1]:
                                live_genres[genre] = live_genres.get(genre, 0) + 1
                            if row[3]:
                                live_years[str(row[3])] = live_years.get(str(row[3]), 0) + 1
                            rated += bool(row[-2][0] or row[-2][1])
                    self.update(visited=visited, found=found, pages=pages, genres=dict(live_genres),
                                years=dict(live_years), rated=rated)
                    if total and received >= total:
                        break
                else:
                    raise PortalError("Превышен предел страниц каталога")
        if self.stop_event.is_set():
            return False
        with self.db.write() as db:
            db.executemany("UPDATE films SET missing=1 WHERE category=?", ((name,) for name in scanned))
            for key, row in rows.items():
                if mode == "new" and key in existing:
                    db.execute("UPDATE films SET missing=0,category=?,actors=COALESCE(?,actors),director=COALESCE(?,director),"
                               "people_folded=CASE WHEN ? IS NULL AND ? IS NULL THEN people_folded ELSE ? END WHERE portal_id=?",
                               (row[7], row[10][3], row[10][4], row[10][3], row[10][4],
                                f"{row[10][3] or ''}, {row[10][4] or ''}".casefold(), key))
                    continue
                db.execute(
                    """INSERT INTO films(portal_id,title,original_title,year,minutes,cmd,hd,category,added,folded_title,
                                         rating_imdb,rating_kp,country,actors,director,people_folded)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(portal_id) DO UPDATE SET
                       actors=COALESCE(excluded.actors,films.actors),director=COALESCE(excluded.director,films.director),
                       people_folded=CASE WHEN excluded.actors IS NULL AND excluded.director IS NULL THEN films.people_folded
                                          ELSE excluded.people_folded END,
                       rating_imdb=excluded.rating_imdb,rating_kp=excluded.rating_kp,country=excluded.country,
                       title=excluded.title,original_title=excluded.original_title,year=excluded.year,
                       minutes=CASE WHEN films.cmd=excluded.cmd AND films.media IS NOT NULL THEN films.minutes
                                    ELSE excluded.minutes END,
                       suitable=CASE WHEN films.cmd=excluded.cmd THEN films.suitable END,
                       media=CASE WHEN films.cmd=excluded.cmd THEN films.media END,
                       cmd=excluded.cmd,hd=excluded.hd,category=excluded.category,missing=0,
                       folded_title=excluded.folded_title""", (*row[:10], *row[10], f"{row[10][3] or ''}, {row[10][4] or ''}".casefold()),
                )
                film_id = db.execute("SELECT id FROM films WHERE portal_id=?", (key,)).fetchone()[0]
                db.execute("DELETE FROM film_genres WHERE film_id=?", (film_id,))
                for genre in row[-1]:
                    db.execute("INSERT OR IGNORE INTO genres(name) VALUES (?)", (genre,))
                    db.execute("INSERT INTO film_genres SELECT ?,id FROM genres WHERE name=?", (film_id, genre))
        return True

    def probe_pending(self):
        films = self.db.all("SELECT id AS film_id,cmd FROM films WHERE missing=0 AND suitable IS NULL AND series IS NULL ORDER BY id")
        checked = 0
        for visited, film in enumerate(films, 1):
            if self.stop_event.wait(max(2, self.pause)):
                return False
            with self.pool.lease(self.stop_event, prefer=self.scan_device(), owner="__scan__", soft=True) as portal:
                try:
                    info = self.media.probe(portal.link(film["cmd"]))
                    save_probe(self.db, film, info)
                    checked += 1
                except (MediaError, PortalError):
                    LOG.info("Проверка фильма %s отложена до следующей попытки", film["film_id"])
            self.update(visited=visited, found=checked)
        return True
