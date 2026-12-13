from hashlib import md5
from hmac import compare_digest
from ipaddress import ip_network
import json
import random
import os
import re
from pathlib import Path
from sqlite3 import IntegrityError
from time import time
from typing import Literal
from urllib.parse import urlsplit
from secrets import token_urlsafe

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from ..auth import Login, hash_password, login_key, peer, verify_password
from ..catalog import catalog_query
from .. import epgimport
from ..newfilms import distribute
from ..schedule import MOVED_TO_END
from ..config import SETTINGS, SLUG
from ..media import MediaError
from ..portal import Device, PortalError, http_url
from .. import series as series_tools
from ..epg import next_weekly_slot
from ..naming import epg_name, public, resolve
from ..viewers import base_url, playlist as build_playlist
from ..schedule import QueueError, Schedule, reflow
from .. import applogs, feedback, logos, notices
from ..activity import busy, clean
from ..fleet import SERVERS as fleet_servers
from ..system import app_release, record_app_versions, server_info, speed_test
from ..subscribers import MAC, SubscriberInput, derive_identity, mac_for_login

STATIC = Path(__file__).parent / "static"
COOKIE = "miptv_admin"
PREFIX = re.compile(r"/[a-z0-9_-]{1,32}")
LITERAL = re.compile(r"([\"'`])/(admin|api/admin)")


def serve(name, request):
    """Отдаёт файл админки; за обратным прокси (nginx /panel/) переписывает абсолютные адреса."""
    path = STATIC / name
    prefix = request.headers.get("X-Forwarded-Prefix", "").rstrip("/")
    if prefix and PREFIX.fullmatch(prefix) and path.suffix in {".html", ".js"}:
        text = LITERAL.sub(lambda m: f"{m.group(1)}{prefix}/{m.group(2)}", path.read_text(encoding="utf-8"))
        return Response(text, media_type="text/html; charset=utf-8" if path.suffix == ".html"
                        else "text/javascript; charset=utf-8")
    return FileResponse(path)
ADMIN_SECONDS = 90 * 86400  # вход запоминается на 90 дней (просьба оператора: не выкидывать из панели)


class PulseInput(BaseModel):
    client: str = Field(max_length=40)
    page: str = Field(default="", max_length=120)
    title: str = Field(default="", max_length=120)
    hidden: bool = False
    browser: str = Field(default="", max_length=40)


class RenameInput(BaseModel):
    new_id: str = Field(min_length=1, max_length=64)


class PoolInput(BaseModel):
    film_ids: list[int] = Field(default_factory=list, max_length=5000)
    source: str = Field(default="", max_length=64)
    after: int | None = None   # канал-сериал: вставить фильмы после этой серии (id фильма-серии)
    place: Literal["end", "start", "shuffle"] = "end"   # куда встают добавленные: в конец, в начало или вперемешку со всем списком


class ChannelInput(BaseModel):
    id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=120)
    position: int = Field(default=0, ge=0, le=99999)
    mode: Literal["film_library"] = "film_library"
    genres: list[int] = Field(default_factory=list, max_length=100)
    min_year: int | None = Field(default=None, ge=1880, le=2200)
    max_year: int | None = Field(default=None, ge=1880, le=2200)
    min_minutes: int | None = Field(default=None, ge=1, le=1440)
    max_minutes: int | None = Field(default=None, ge=1, le=1440)
    min_rating: float | None = Field(default=None, ge=0, le=10)
    max_rating: float | None = Field(default=None, ge=0, le=10)
    no_repeat_days: int = Field(default=0, ge=0, le=365)
    shuffle: bool = True
    allow_adult: bool = False
    device: str = Field(default="", max_length=128)
    manual_only: bool = False
    categories: list[str] = Field(default_factory=lambda: ["Мировое кино"], max_length=50)
    slug: str = Field(default="", max_length=64)
    epg_id: str = Field(default="", max_length=64)
    server: Literal["", "operator", "stalker"] = ""   # где идёт тяжёлая часть эфира; пусто — не менять

    @field_validator("id", "slug", "epg_id", mode="before")
    @classmethod
    def tidy_identifier(cls, value):
        """Пробелы по краям убираем, заглавные делаем строчными, пробелы внутри заменяем на «-»."""
        return re.sub(r"\s+", "-", value.strip()).lower() if isinstance(value, str) else value

    @model_validator(mode="after")
    def check(self):
        if not SLUG.fullmatch(self.id) or not self.name.strip():
            raise ValueError("Укажите имя и идентификатор из латиницы, цифр, - или _")
        for value in (self.slug, self.epg_id):
            if value and not SLUG.fullmatch(value):
                raise ValueError("Идентификатор и EPG-id: латиница, цифры, - или _")
        for low, high in ((self.min_year, self.max_year), (self.min_minutes, self.max_minutes), (self.min_rating, self.max_rating)):
            if low is not None and high is not None and low > high:
                raise ValueError("Минимум не может превышать максимум")
        return self


class QueueInput(BaseModel):
    action: Literal["add", "add_next", "next", "remove", "reorder", "fill"]
    film_id: int | None = None
    entry_id: int | None = None
    order: list[int] | None = Field(default=None, max_length=2000)


class PasswordInput(BaseModel):
    current: str = Field(min_length=1, max_length=256)
    new: str = Field(min_length=12, max_length=256)


def validate_settings(values):
    if set(values) - SETTINGS:
        raise ValueError("Неизвестный ключ настройки")
    # список служебных устройств растёт с числом MAC (лимита на них нет), поэтому ему отдельный большой предел
    if any(len(v or "") > (500000 if key == "SERVICE_DEVICES" else 12000) or "\x00" in (v or "") for key, v in values.items()):
        raise ValueError("Недопустимое значение настройки")
    for key in ("PORTAL_URL", "PLAYLIST_URL", "EPG_URL", "UPDATE_URL", "PUBLIC_URL"):
        if values.get(key) and not http_url(values[key]):
            raise ValueError(f"{key}: укажите абсолютную HTTP(S) ссылку")
    if values.get("MLIST_PUBLIC_URL"):
        base = urlsplit(values["MLIST_PUBLIC_URL"])
        if not http_url(values["MLIST_PUBLIC_URL"]) or base.path.strip("/") or base.query or base.fragment:
            raise ValueError("MLIST_PUBLIC_URL: только адрес сайта, например https://mlist.bid")
    if values.get("APP_DEFAULT_TARIFF") and not values["APP_DEFAULT_TARIFF"].isdigit():
        raise ValueError("APP_DEFAULT_TARIFF: номер тарифа")
    for key, low, high in (("MAC_LIMIT", 1, 3), ("SESSION_HOURS", 1, 720), ("APP_PLAYLIST_CONNECTIONS", 1, 10)):
        if values.get(key) and not low <= int(values[key]) <= high:
            raise ValueError(f"{key}: допустимые значения {low}–{high}")
    if values.get("LIVE_SECRET") and not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", values["LIVE_SECRET"]):
        raise ValueError("Секрет HLS должен содержать 24–128 символов из A–Z, a–z, 0–9, _ и -")
    for ip in values.get("LIVE_IPS", "").split():
        ip_network(ip, strict=False)
    for item in values.get("LIVE_CORS", "").split():
        if item == "*":
            continue
        parsed = urlsplit(item)
        if not http_url(item) or parsed.path or parsed.query or parsed.fragment:
            raise ValueError("CORS: укажите origins с протоколом и портом, без пути")
    if values.get("CATEGORIES"):
        items = json.loads(values["CATEGORIES"])
        if not isinstance(items, list) or not items or not all(isinstance(x, str) and x.strip() for x in items):
            raise ValueError("Укажите хотя бы одну категорию")
    if values.get("MLIST_READONLY") not in (None, "", "0", "1"):
        raise ValueError("MLIST_READONLY: 0 или 1")
    if values.get("TELEGRAM_TOKEN") and not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", values["TELEGRAM_TOKEN"]):
        raise ValueError("Некорректный формат токена Telegram")
    if values.get("SERVICE_DEVICES"):
        devices = json.loads(values["SERVICE_DEVICES"])
        if not isinstance(devices, list):
            raise ValueError("Некорректный список устройств")
        normalized = set()
        devices[:] = [d for d in devices if isinstance(d, dict) and (d.get("login") or d.get("mac"))]
        for raw in devices:
            login = str(raw.get("login") or "").strip()
            if not raw.get("mac"):
                raise ValueError(f"Служебный вход «{login}»: сначала нажмите «Подключить к порталу»")
            raw.pop("password", None)
            device = Device(**{k: raw.get(k, "") for k in ("mac", "serial", "device_id", "device_id2")})
            if not all(isinstance(v, str) and v.strip() for k, v in raw.items() if k != "login") or not MAC.fullmatch(device.mac.upper()):
                raise ValueError("Заполните MAC, серийный номер и оба ID для каждого устройства")
            if device.mac.upper() in normalized:
                raise ValueError("Служебные MAC должны отличаться")
            normalized.add(device.mac.upper())
            raw["mac"] = device.mac.upper()
            raw["login"] = login
        values["SERVICE_DEVICES"] = json.dumps(devices, ensure_ascii=False)


def admin_routes(services):
    router = APIRouter()
    db, cfg, sessions = services.db, services.config, services.sessions
    queue, engine = services.schedule, services.engine
    scanner, subscribers = services.scanner, services.subscribers

    fleet_ids = {item['id'] for item in fleet_servers}

    def require(request: Request):
        session = sessions.get("admin", request.cookies.get(COOKIE))
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            supplied = request.headers.get("X-CSRF-Token", "")
            if not supplied.isascii() or not compare_digest(supplied, session["csrf"]):
                raise HTTPException(403, "Недействительный CSRF-токен")
        request.state.admin = session["owner"]
        return session

    def channel(channel_id):
        found = db.one("SELECT * FROM channels WHERE id=?", (channel_id,))
        if not found:
            raise HTTPException(404, "Канал не найден")
        return found

    @router.get("/admin")
    @router.get("/admin/")
    def index(request: Request):
        try:
            require(request)
        except HTTPException:
            return serve("login.html", request)
        return serve("index.html", request)

    @router.get("/admin/player")
    def player(request: Request):
        try:
            require(request)
        except HTTPException:
            return RedirectResponse(request.headers.get("X-Forwarded-Prefix", "").rstrip("/") + "/admin/")
        return serve("index.html", request)

    @router.post("/api/admin/login")
    def login(body: Login, request: Request, response: Response):
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            raise HTTPException(403, "Вход с другого сайта запрещён")
        name = login_key(body.login)
        sessions.admin_limit.check(peer(request), name)
        row = db.one("SELECT * FROM admins WHERE login=?", (name,))
        hashed = row["password_hash"] if row else sessions.dummy_hash
        if not verify_password(hashed, body.password) or not row:
            raise HTTPException(401, "Неверный логин или пароль")
        token, expires, csrf = sessions.issue("admin", name, ADMIN_SECONDS, hashed)
        secure = request.url.scheme == "https" or cfg.get("COOKIE_SECURE").lower() in {"1", "true", "yes"}
        response.set_cookie(COOKIE, token, max_age=ADMIN_SECONDS, secure=secure,
                            httponly=True, samesite="strict", path="/")
        return {"login": name, "expires_at": expires, "csrf": csrf}

    api = APIRouter(prefix="/api/admin", dependencies=[Depends(require)])

    @api.get("/session")
    def session(auth=Depends(require)):
        return {"login": auth["owner"], "csrf": auth["csrf"], "expires_at": auth["expires"]}

    @api.post("/logout", status_code=204)
    def logout(auth=Depends(require)):
        sessions.revoke(auth)
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/")
        return response

    @api.post("/password", status_code=204)
    def password(body: PasswordInput, auth=Depends(require)):
        row = db.one("SELECT * FROM admins WHERE login=?", (auth["owner"],))
        if not row or not verify_password(row["password_hash"], body.current):
            raise HTTPException(403, "Неверный текущий пароль")
        hashed = hash_password(body.new)
        with db.write() as conn:
            changed = conn.execute("UPDATE admins SET password_hash=? WHERE login=? AND password_hash=?",
                                   (hashed, auth["owner"], row["password_hash"])).rowcount
            if not changed:
                raise HTTPException(409, "Пароль уже изменён")
            conn.execute("DELETE FROM sessions WHERE kind='admin' AND owner=?", (auth["owner"],))
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/")
        return response

    def refresh_epg():
        """Опубликованный EPG пересобирается при любом изменении каналов и расписания (события сливаются в одну пересборку)."""
        services.epg.request(queue)

    def device_key(value):
        """Служебный вход, как он записан в канале (логин или MAC), → MAC в нижнем регистре для сравнения."""
        value = (value or "").strip().casefold()
        if not value:
            return ""
        for item in cfg.json("SERVICE_DEVICES", []):
            if value in {str(item.get("login") or "").casefold(), str(item.get("mac") or "").casefold()}:
                return str(item["mac"]).casefold()
        return value

    def device_owner(device, except_channel=None):
        """Название канала, за которым уже закреплён этот MAC, или None."""
        wanted = device_key(device)
        if not wanted:
            return None
        for row in db.all("SELECT id,name,rules FROM channels"):
            if row["id"] != except_channel and device_key(json.loads(row["rules"]).get("device")) == wanted:
                return row["name"]
        return None

    def name_taken(value, own_id):
        """slug и epg-id не должны совпадать с чужими slug, id и epg-id."""
        return db.one("SELECT 1 AS x FROM channels WHERE id IS NOT ? AND (slug=? OR id=? OR epg_id=?)",
                      (own_id, value, value, value)) is not None

    @api.get("/epg/info")
    def epg_info():
        zone_name = cfg.get("EPG_TIMEZONE", "Europe/Berlin")
        now = time()
        return {**services.epg.info(), "timezone": zone_name, "next_at": next_weekly_slot(now, zone_name),
                "rule": "каждое воскресенье в 21:00 (часовой пояс " + zone_name + ") и при любом изменении набора каналов"}

    @api.post("/epg/rebuild")
    def epg_rebuild():
        services.epg.rebuild(queue)
        return epg_info()

    @api.get("/channels/{channel_id}/links")
    def channel_links(channel_id: str):
        record = channel(channel_id)
        secret = cfg.get("LIVE_SECRET")
        name = public(record)
        return {"stream": f"/live/{secret}/{name}/index.m3u8" if secret else None, "slug": name,
                "epg_id": epg_name(record),
                "epg_xml": f"/epg/{name}.xml", "epg_gz": f"/epg/{name}.xml.gz",
                "epg_all_xml": "/epg.xml", "epg_all_gz": "/epg.xml.gz"}

    @api.post("/channels/{channel_id}/rename")
    def rename_channel(channel_id: str, body: RenameInput):
        """Меняет идентификатор в ссылках (поток и EPG). Эфир не прерывается: внутренний код канала остаётся прежним."""
        channel(channel_id)
        new_id = body.new_id.strip()
        if not SLUG.fullmatch(new_id):
            raise HTTPException(422, "Идентификатор: латиница, цифры, - или _")
        if name_taken(new_id, channel_id):
            raise HTTPException(409, "Такой идентификатор уже есть")
        with db.write() as conn:
            conn.execute("UPDATE channels SET slug=? WHERE id=?", (new_id, channel_id))
        services.epg.rebuild()
        return {"id": channel_id, "slug": new_id}

    @api.post("/channels/{channel_id}/logo")
    async def upload_channel_logo(channel_id: str, request: Request):
        """Свой логотип канала: файл с компьютера кладётся на сервер, в плейлист идёт ссылка на него."""
        record = channel(channel_id)
        try:
            name = logos.save(cfg.root, await request.body())
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        with db.write() as conn:
            conn.execute("UPDATE channels SET logo=? WHERE id=?", (name, channel_id))
        return {"logo": name, "url": f"/logo/{name}"}

    @api.delete("/channels/{channel_id}/logo", status_code=204)
    def reset_channel_logo(channel_id: str):
        channel(channel_id)
        with db.write() as conn:
            conn.execute("UPDATE channels SET logo='' WHERE id=?", (channel_id,))

    @api.get("/channels/{channel_id}/logo")
    def channel_logo(channel_id: str):
        record = channel(channel_id)
        own = (record.get("logo") or "").strip()
        key = None if own and logos.find(cfg.root, own) else logos.match(record.get("name"), record.get("slug") or record["id"])
        file = own if own and logos.find(cfg.root, own) else (f"{key}.png" if key else "")
        return {"own": bool(own and logos.find(cfg.root, own)), "url": f"/logo/{file}" if file else ""}

    @api.get("/channels/{channel_id}/pool")
    def channel_pool(channel_id: str, q: str = Query("", max_length=100), offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
        """Все фильмы канала: подходящие под правила и добавленные вручную (extra)."""
        record = channel(channel_id)
        with db.read() as connection:
            ids = [row["id"] for row in Schedule.pool(connection, channel_id, json.loads(record["rules"]))]
        extras = {row["film_id"] for row in db.all("SELECT film_id FROM channel_films WHERE channel=?", (channel_id,))}
        like = "%" + q.casefold().replace("%", "").replace("_", "") + "%"
        ordered = bool(json.loads(record["rules"]).get("sequential"))
        genres = """(SELECT group_concat(g.name, ', ') FROM film_genres fg JOIN genres g ON g.id=fg.genre_id WHERE fg.film_id=f.id) AS genres """
        if ordered:   # каналы «по порядку» (франшизы, сериалы): список в том же порядке, в каком фильмы идут в эфир
            base = """FROM json_each(?) j JOIN films f ON f.id=j.value WHERE (?='%%' OR f.folded_title LIKE ?)"""
            total = db.one("SELECT count(*) AS n " + base, (json.dumps(ids), like, like))["n"]
            rows = db.all("SELECT f.id,f.title,f.year,f.minutes,f.rating_imdb,f.rating_kp,j.key+1 AS n," + genres
                          + base + " ORDER BY j.key LIMIT ? OFFSET ?", (json.dumps(ids), like, like, limit, offset))
        else:
            base = """FROM films f WHERE f.id IN (SELECT value FROM json_each(?)) AND (?='%%' OR f.folded_title LIKE ?)"""
            total = db.one("SELECT count(*) AS n " + base, (json.dumps(ids), like, like))["n"]
            rows = db.all("SELECT f.id,f.title,f.year,f.minutes,f.rating_imdb,f.rating_kp," + genres
                          + base + " ORDER BY f.folded_title,f.id LIMIT ? OFFSET ?", (json.dumps(ids), like, like, limit, offset))
        for row in rows:
            row["extra"] = row["id"] in extras
        return {"total": total, "items": rows, "ordered": ordered}

    @api.post("/channels/{channel_id}/pool", status_code=201)
    def pool_add(channel_id: str, body: PoolInput):
        channel(channel_id)
        with db.write() as conn:
            if body.source:
                source = channel(body.source)
                ids = [row["id"] for row in Schedule.pool(conn, body.source, json.loads(source["rules"]))]
            else:
                ids = body.film_ids
            ids = [i for i in dict.fromkeys(ids) if conn.execute("SELECT 1 FROM films WHERE id=? AND missing=0", (i,)).fetchone()]
            rules = json.loads(channel(channel_id)["rules"])
            inside = {row["id"] for row in Schedule.pool(conn, channel_id, rules)}
            if body.source:   # перенос из другого канала: уже имеющиеся не переставляются
                ids = [i for i in ids if i not in inside]
            added = len([i for i in ids if i not in inside])   # новые для канала
            moved = len(ids) - added                          # уже были в канале: переставляются вместе с новыми
            def upsert(film_id, place, after=None):
                if not conn.execute("UPDATE channel_films SET position=?,after_film=? WHERE channel=? AND film_id=?", (place, after, channel_id, film_id)).rowcount:
                    conn.execute("INSERT OR IGNORE INTO channel_films(channel,film_id,position,after_film) VALUES(?,?,?,?)", (channel_id, film_id, place, after))
                conn.execute("DELETE FROM channel_exclude WHERE channel=? AND film_id=?", (channel_id, film_id))
            if body.place == "start" and ids:
                low = min(0, conn.execute("SELECT COALESCE(MIN(position),0) FROM channel_films WHERE channel=?", (channel_id,)).fetchone()[0])
                for index, film_id in enumerate(ids):
                    upsert(film_id, low - len(ids) + index, body.after)
            elif body.place == "shuffle" and ids:
                have = [row["id"] for row in Schedule.pool(conn, channel_id, rules)] if rules.get("manual_only") else \
                    [row[0] for row in conn.execute("SELECT film_id FROM channel_films WHERE channel=? ORDER BY position", (channel_id,))]
                order = [i for i in have if i not in ids]
                for film_id in ids:
                    order.insert(random.randint(0, len(order)), film_id)
                conn.execute("DELETE FROM channel_films WHERE channel=?", (channel_id,))
                for place, film_id in enumerate(order, 1):
                    conn.execute("INSERT INTO channel_films(channel,film_id,position,after_film) VALUES(?,?,?,NULL)", (channel_id, film_id, place))
            else:
                base = conn.execute("SELECT COALESCE(MAX(position),0) FROM channel_films WHERE channel=?", (channel_id,)).fetchone()[0]
                start = base if rules.get("manual_only") else max(base, MOVED_TO_END)
                for film_id in ids:
                    start += 1
                    upsert(film_id, start, body.after)
            queue.invalidate_auto(channel_id, conn, "добавлены фильмы")
        refresh_epg()
        return {"added": added, "moved": moved}

    @api.delete("/channels/{channel_id}/pool/{film_id}", status_code=204)
    def pool_remove(channel_id: str, film_id: int):
        channel(channel_id)
        with db.write() as conn:
            conn.execute("DELETE FROM channel_films WHERE channel=? AND film_id=?", (channel_id, film_id))
            queue.invalidate_auto(channel_id, conn, "убран фильм")
        refresh_epg()

    class RemoveInput(BaseModel):
        film_ids: list[int] = Field(default_factory=list, max_length=5000)
        series: str | None = Field(default=None, max_length=500)   # убрать сериал целиком (films.series)
        season: int | None = None                                   # …или только его сезон

    @api.get("/channels/{channel_id}/seasons")
    def channel_seasons(channel_id: str):
        """Сериалы и сезоны канала (для «убрать сезон/сериал») и число обычных фильмов."""
        record = channel(channel_id)
        with db.read() as connection:
            ids = [row["id"] for row in Schedule.pool(connection, channel_id, json.loads(record["rules"]))]
        rows = db.all("SELECT series,category,season,count(*) AS episodes,min(year) AS year,min(title) AS sample FROM films "
                      "WHERE id IN (SELECT value FROM json_each(?)) AND series IS NOT NULL GROUP BY series,category,season "
                      "ORDER BY category,series,season", (json.dumps(ids),))
        films = db.one("SELECT count(*) AS n FROM films WHERE id IN (SELECT value FROM json_each(?)) AND series IS NULL", (json.dumps(ids),))["n"]
        return {"seasons": [{"series": r["series"], "title": (r["category"] or "").removeprefix("Сериал: "), "season": r["season"],
                             "episodes": r["episodes"], "year": r["year"]} for r in rows], "films": films}

    @api.post("/channels/{channel_id}/remove")
    def channel_remove(channel_id: str, body: RemoveInput):
        """Убрать фильмы / сезон / сериал из канала сразу: из очереди и EPG; если такой фильм идёт сейчас — эфир переходит к следующему."""
        record = channel(channel_id)
        rules = json.loads(record["rules"])
        with db.write() as conn:
            inside = {row["id"] for row in Schedule.pool(conn, channel_id, rules)}
            wanted = set(body.film_ids)
            if body.series is not None:
                sql, args = "SELECT id FROM films WHERE series=?", [body.series]
                if body.season is not None:
                    sql, args = sql + " AND season=?", args + [body.season]
                wanted |= {row[0] for row in conn.execute(sql, args)}
            ids = sorted(wanted & inside)
            if not ids:
                raise HTTPException(422, "В канале таких фильмов нет")
            payload = json.dumps(ids)
            conn.execute("DELETE FROM channel_films WHERE channel=? AND film_id IN (SELECT value FROM json_each(?))", (channel_id, payload))
            conn.execute("INSERT OR IGNORE INTO channel_exclude(channel,film_id,at) SELECT ?,value,? FROM json_each(?)", (channel_id, time(), payload))
            conn.execute("DELETE FROM schedule WHERE channel=? AND state='queued' AND film_id IN (SELECT value FROM json_each(?))", (channel_id, payload))
            if rules.get("sequential"):
                # сериал/франшиза: порядок строго по списку — очередь строится заново с места, где остановились
                left = {row["id"] for row in Schedule.pool(conn, channel_id, rules)}
                if rules.get("season_order"):
                    alive = {(r[0], r[1]) for r in conn.execute("SELECT DISTINCT category,season FROM films WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(left)),))}
                    rules["season_order"] = [p for p in rules["season_order"] if (p[0], p[1]) in alive]
                    rules["categories"] = [c for c in (rules.get("categories") or []) if c in {a[0] for a in alive} or not c.startswith("Сериал: ")]
                    conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False), channel_id))
                queue.invalidate_auto(channel_id, conn, "убраны фильмы или сезоны")
            else:
                reflow(conn, channel_id, time())
            titles = [row["title"] for row in conn.execute("SELECT title FROM films WHERE id IN (SELECT value FROM json_each(?)) LIMIT 3", (payload,))]
            conn.execute("INSERT INTO channel_log(channel,at,message) VALUES(?,?,?)",
                         (channel_id, time(), f"Убрано из канала: {len(ids)} " + ("(" + "; ".join(titles) + ("…" if len(ids) > 3 else "") + ")")))
        engine.skip_films(channel_id, ids)
        refresh_epg()
        return {"removed": len(ids)}

    @api.get("/channels/{channel_id}/excluded")
    def channel_excluded(channel_id: str):
        channel(channel_id)
        return db.all("SELECT f.id,f.title,f.year FROM channel_exclude e JOIN films f ON f.id=e.film_id WHERE e.channel=? ORDER BY e.at DESC LIMIT 300", (channel_id,))

    @api.post("/channels/{channel_id}/restore")
    def channel_restore(channel_id: str, body: RemoveInput):
        channel(channel_id)
        with db.write() as conn:
            conn.execute("DELETE FROM channel_exclude WHERE channel=? AND film_id IN (SELECT value FROM json_each(?))", (channel_id, json.dumps(body.film_ids)))
            rules = json.loads(channel(channel_id)["rules"])
            back = {row["id"] for row in Schedule.pool(conn, channel_id, rules)}
            start = conn.execute("SELECT COALESCE(MAX(position),0) FROM channel_films WHERE channel=?", (channel_id,)).fetchone()[0]
            for film_id in body.film_ids:   # фильм, который канал сам по правилам не берёт (был «свой»), возвращается в свой список
                if film_id not in back and conn.execute("SELECT 1 FROM films WHERE id=? AND missing=0", (film_id,)).fetchone():
                    start += 1
                    conn.execute("INSERT OR IGNORE INTO channel_films(channel,film_id,position) VALUES(?,?,?)", (channel_id, film_id, start))
            queue.invalidate_auto(channel_id, conn, "фильмы возвращены в канал")
        refresh_epg()
        return {"ok": True}

    @api.get("/channels")
    def channels():
        result = db.all("SELECT * FROM channels ORDER BY position,id")
        for row in result:
            row["rules"] = json.loads(row["rules"])
            row["slug"] = public(row)
            row.update(engine.status(row["id"]))
        return result

    @api.post("/channels", status_code=201)
    @api.put("/channels/{channel_id}")
    def save_channel(body: ChannelInput, channel_id: str | None = None):
        if channel_id and body.id != channel_id:
            raise HTTPException(422, "Внутренний код канала постоянный; адрес в ссылках меняется в поле «Идентификатор»")
        rules = body.model_dump(exclude={"id", "name", "position", "mode", "slug", "epg_id"})
        if not rules.get("server"):
            rules.pop("server", None)
        slug, epg = body.slug.strip() or body.id, body.epg_id.strip()
        if name_taken(slug, channel_id or body.id) or (epg and name_taken(epg, channel_id or body.id)):
            raise HTTPException(409, "Идентификатор или EPG-id уже используется другим каналом")
        if epg == slug:
            epg = ""
        devices_all = [d for d in cfg.json("SERVICE_DEVICES", []) if d.get("mac")]
        if len(devices_all) > 1 and device_key(body.device) and device_key(body.device) == services.pool.scan_mac():
            raise HTTPException(409, "Этот MAC зарезервирован для сканера каталога")
        owner = device_owner(body.device, channel_id or body.id)
        if owner:
            raise HTTPException(409, f"Этот MAC уже занят каналом «{owner}»")
        genres = db.all("SELECT id,name FROM genres")
        by_id = {row["id"]: row["name"] for row in genres}
        if set(rules["genres"]) - by_id.keys():
            raise HTTPException(422, "Неизвестный жанр")
        rules["genre_names"] = [by_id[i] for i in rules["genres"]]
        if channel_id:
            was = db.one("SELECT rules FROM channels WHERE id=?", (channel_id,))
            if was and json.loads(was["rules"]).get("franchise"):
                # канал со своим списком: «Перемешивать» = порядок (перемешанный или строго по списку), список только свой
                rules["franchise"], rules["manual_only"] = True, True
                rules["sequential"] = not rules["shuffle"]
            # правила, которых нет в форме (например «sequential» у канала из сериала), при сохранении не теряем
            before = db.one("SELECT rules FROM channels WHERE id=?", (channel_id,))
            if before:
                for key, value in json.loads(before["rules"]).items():
                    rules.setdefault(key, value)
        record = json.dumps(rules, ensure_ascii=False, sort_keys=True)
        try:
            with db.write() as conn:
                if channel_id:
                    old = conn.execute("SELECT rules FROM channels WHERE id=?", (channel_id,)).fetchone()
                    if not old:
                        raise HTTPException(404, "Канал не найден")
                    conn.execute("UPDATE channels SET name=?,position=?,rules=?,mode=?,slug=?,epg_id=? WHERE id=?",
                                 (body.name.strip(), body.position, record, body.mode, slug, epg, channel_id))
                    def schedule_part(text):
                        data = json.loads(text)
                        data.pop("device", None)
                        data.pop("server", None)
                        return data
                    moved = json.loads(old["rules"]).get("server", "operator") != rules.get("server", "operator")
                    if schedule_part(record) != schedule_part(old["rules"]):
                        queue.invalidate_auto(channel_id, conn, "изменены настройки канала")
                else:
                    conn.execute("INSERT INTO channels(id,name,position,rules,mode,slug,epg_id) VALUES(?,?,?,?,?,?,?)",
                                 (body.id, body.name.strip(), body.position, record, body.mode, slug, epg))
        except IntegrityError:
            raise HTTPException(409, "Идентификатор канала уже занят") from None
        if channel_id and locals().get("moved"):
            engine.hop(channel_id)
        refresh_epg()
        return {"id": body.id}

    class ServerMove(BaseModel):
        ids: list[str] = Field(min_length=1, max_length=500)
        server: Literal["operator", "stalker"]

    @api.post("/channels/servers/move")
    def move_channels(body: ServerMove):
        """Перенести каналы на другой сервер эфира. Идущие каналы продолжают текущий фильм с того же места уже там."""
        from ..media import worker_ready
        if body.server != "operator" and not worker_ready(cfg, body.server):
            raise HTTPException(409, "Сервер эфира «Сталкер» ещё не подключён (run-worker-setup.bat)")
        moved = []
        with db.write() as conn:
            for channel_id in body.ids:
                row = conn.execute("SELECT rules FROM channels WHERE id=?", (channel_id,)).fetchone()
                if not row:
                    continue
                rules = json.loads(row["rules"])
                if rules.get("server", "operator") == body.server:
                    continue
                rules["server"] = body.server
                conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False, sort_keys=True), channel_id))
                moved.append(channel_id)
        hopped = [channel_id for channel_id in moved if engine.hop(channel_id)]
        return {"moved": moved, "switched_now": hopped}

    @api.get("/servers")
    def servers():
        """Загрузка серверов эфира и где каналы идут НА САМОМ ДЕЛЕ (назначение и факт могут расходиться)."""
        from ..media import worker_ready
        from ..system import cached, live_cpu
        rows = db.all("SELECT id,name,rules,desired FROM channels")
        assigned = {r["id"]: json.loads(r["rules"]).get("server", "operator") for r in rows}
        actual, notes = {}, {}
        for r in rows:
            status = engine.status(r["id"])
            if status["state"] in ("playing", "starting") and status.get("current"):
                actual[r["id"]] = status.get("server") or "operator"
                if status.get("server_note"):
                    notes[r["id"]] = status["server_note"]
        cores = os.cpu_count() or 1
        try:
            live = cached("live_cpu", 5, live_cpu)
            busy = 100 - live.get("idle", 0)
            ours = sum(g["cores"] for g in live.get("groups", []) if "ffmpeg" in g["name"].lower())
        except Exception:
            busy, ours = None, None
        here = [c for c, s in actual.items() if s == "operator"]
        op = {"title": "Оператор", "cores": cores, "load": [round(x, 2) for x in os.getloadavg()], "percent": busy, "ready": True,
              "channels": len(here), "assigned": sum(1 for c in assigned if assigned[c] == "operator" and c in actual),
              "ours_cpu": round(ours * 100) if ours is not None else None}
        op["per_channel"] = round(op["ours_cpu"] / len(here), 1) if here and op["ours_cpu"] is not None else None
        stats = services.stalker.server_raw() or {}
        worker = stats.get("worker") or {}
        fresh = bool(stats.get("at")) and time() - stats["at"] < 180
        there = [c for c, s in actual.items() if s == "stalker"]
        wanted_there = [c for c in actual if assigned.get(c) == "stalker"]
        st = {"title": "Сталкер", "cores": stats.get("cores") or 0, "load": stats.get("load"), "ready": worker_ready(cfg, "stalker"),
              "online": fresh, "percent": stats.get("cpu") if fresh else None, "ours_cpu": worker.get("cpu"),
              "ours_processes": worker.get("processes"), "limit_cores": worker.get("limit_cores") or 6,
              "channels": len(there), "assigned": len(wanted_there), "at": stats.get("at"),
              "failing": [{"id": c, "note": notes.get(c, "")} for c in wanted_there if c not in there]}
        st["per_channel"] = round(st["ours_cpu"] / len(there), 1) if there and st["ours_cpu"] else None
        tips = []
        if op["percent"] is not None and op["percent"] >= 85:
            tips.append(f"«Оператор» загружен на {op['percent']}%: перенесите часть каналов на «Сталкер».")
        if st["failing"]:
            reason = st["failing"][0]["note"] or "фильм там не запустился"
            tips.append(f"{len(st['failing'])} кан. назначены на «Сталкер», но идут с «Оператора»: {reason}. "
                        "Эфир не прерывается; канал сам пробует «Сталкер» раз в 5 минут при смене фильма.")
        if op["per_channel"]:
            spare = max(0, int((cores * 70 - (busy or 0) * cores) / max(op["per_channel"], 1)))
            tips.append(f"Один канал на «Операторе» берёт ≈{op['per_channel']}% одного ядра. Чтобы загрузка была ≈70%, "
                        + (f"можно добавить ещё ≈{spare} кан." if spare else "часть каналов лучше держать на «Сталкере»."))
        if st["ready"]:
            per = st["per_channel"] or op["per_channel"] or 6
            tips.append(f"На «Сталкере» нашим каналам разрешено до {st['limit_cores']} ядер из {st['cores'] or 20} — это ≈{int(st['limit_cores'] * 100 / per)} каналов.")
        return {"operator": op, "stalker": st, "by_channel": assigned, "actual": actual, "notes": notes, "tips": tips}

    @api.post("/channels/{channel_id}/control/{action}", status_code=202)
    def control(channel_id: str, action: Literal["start", "stop", "restart"]):
        channel(channel_id)
        if not engine.control(channel_id, action):
            raise HTTPException(409, "Дождитесь остановки канала")
        refresh_epg()
        return engine.status(channel_id)

    @api.get("/channels/{channel_id}/logs")
    def logs(channel_id: str, limit: int = Query(50, ge=1, le=200)):
        channel(channel_id)
        return db.all("SELECT at,message FROM channel_log WHERE channel=? ORDER BY id DESC LIMIT ?", (channel_id, limit))

    @api.get("/logs/day")
    def day_logs(channel_id: str = Query("", max_length=100), limit: int = Query(1500, ge=1, le=5000)):
        """Журнал каналов за последние сутки: что шло, с какими дорожками, когда и почему пропущен фильм."""
        args = [time() - 24 * 3600]
        where = "l.at >= ?"
        if channel_id:
            where += " AND l.channel=?"
            args.append(channel_id)
        return db.all("SELECT l.at,l.channel,c.name,l.message FROM channel_log l LEFT JOIN channels c ON c.id=l.channel "
                      f"WHERE {where} ORDER BY l.at DESC,l.id DESC LIMIT ?", (*args, limit))

    PROBLEM = ("Пропуск", "завис", "Слишком много", "лимит", "Свободных служебных", "завершился с кодом", "Не удалось", "ошибк", "Недоступ")

    @api.get("/logs/search")
    def search_logs(q: str = Query("", max_length=100), channel_id: str = Query("", max_length=100),
                    hours: int = Query(24, ge=1, le=72), problems: bool = False, limit: int = Query(600, ge=1, le=3000)):
        """Журнал каналов: поиск по названию фильма или тексту, период до 72 часов, только проблемы. «kind»: problem / restart / info."""
        where, args = ["l.at >= ?"], [time() - hours * 3600]
        if channel_id:
            where.append("l.channel=?")
            args.append(channel_id)
        if q.strip():
            where.append("l.message LIKE ? ESCAPE '\\'")
            args.append("%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        rows = db.all("SELECT l.at,l.channel,c.name,l.message FROM channel_log l LEFT JOIN channels c ON c.id=l.channel "
                      f"WHERE {' AND '.join(where)} ORDER BY l.at DESC,l.id DESC LIMIT ?", (*args, limit))
        for row in rows:
            text = row["message"]
            row["kind"] = ("restart" if text.startswith("HLS-мультиплексор завершился") else
                           "problem" if any(word in text for word in PROBLEM) else "info")
        return [row for row in rows if row["kind"] == "problem"] if problems else rows

    @api.get("/channels/{channel_id}/schedule")
    def schedule(channel_id: str):
        channel(channel_id)
        return queue.view(channel_id)

    @api.post("/channels/{channel_id}/schedule")
    def edit_queue(channel_id: str, body: QueueInput):
        channel(channel_id)
        try:
            if body.action == "fill":
                queue.fill(channel_id)
            else:
                queue.edit(channel_id, **body.model_dump())
        except QueueError as exc:
            raise HTTPException(409, str(exc)) from None
        refresh_epg()
        return queue.view(channel_id)

    @api.get("/channels/{channel_id}/matching")
    def matching(channel_id: str):
        """Сколько фильмов каталога подходит под правила канала и сколько это часов эфира."""
        record = db.one("SELECT rules FROM channels WHERE id=?", (channel_id,))
        if not record:
            raise HTTPException(404, "Канал не найден")
        with db.read() as connection:
            rows = Schedule.pool(connection, channel_id, json.loads(record["rules"]))
        return {"films": len(rows), "hours": round(sum((row["minutes"] or 0) for row in rows) / 60)}

    @api.post("/channels/matching")
    def matching_preview(body: ChannelInput):
        """То же для ещё не сохранённых правил (форма канала): показывает число подходящих фильмов по ходу ввода."""
        rules = body.model_dump(exclude={"id", "name", "position", "mode", "slug", "epg_id"})
        names = {row["id"]: row["name"] for row in db.all("SELECT id,name FROM genres")}
        rules["genre_names"] = [names[i] for i in rules["genres"] if i in names]
        with db.read() as connection:
            rows = Schedule.pool(connection, body.id if body.id != "preview" else "", rules)
        return {"films": len(rows), "hours": round(sum((row["minutes"] or 0) for row in rows) / 60)}

    @api.get("/channels/{channel_id}/programme")
    def programme(channel_id: str):
        channel(channel_id)
        return {"now": time(), "items": queue.view(channel_id, "programme"),
                "status": engine.status(channel_id)}

    @api.get("/catalog")
    def films(q: str = Query("", max_length=200), genre: int | None = None, year: int | None = None,
              min_minutes: int | None = Query(None, ge=1), max_minutes: int | None = Query(None, ge=1),
              include_missing: bool = False, limit: int = Query(50, ge=1, le=200),
              offset: int = Query(0, ge=0), min_rating: float | None = Query(None, ge=0, le=10),
              max_rating: float | None = Query(None, ge=0, le=10),
              person: str = Query("", max_length=100), rating_src: Literal["", "imdb", "kp"] = "",
              usable: bool = False, by_year: bool = False,
              year_min: int | None = None, year_max: int | None = None):
        return catalog_query(db, q, genre, year, min_minutes, max_minutes, include_missing, limit, offset,
                             min_rating, max_rating, person, rating_src, usable, by_year, year_min=year_min, year_max=year_max)

    @api.get("/catalog/count")
    def films_count(q: str = Query("", max_length=200), genre: int | None = None, year: int | None = None,
                    min_rating: float | None = Query(None, ge=0, le=10), person: str = Query("", max_length=100),
                    rating_src: Literal["", "imdb", "kp"] = "", usable: bool = False,
                    max_rating: float | None = Query(None, ge=0, le=10), year_min: int | None = None, year_max: int | None = None):
        return {"total": catalog_query(db, q, genre, year, None, None, False, 1, 0, min_rating, max_rating, person, rating_src, usable,
                                       count=True, year_min=year_min, year_max=year_max)}

    class DraftBody(BaseModel):
        data: str = Field(max_length=400000)

    @api.get("/drafts")
    def draft_list():
        result = []
        for row in db.all("SELECT name,data,updated FROM drafts WHERE name NOT LIKE 'franchise-%' ORDER BY updated DESC"):
            try:
                data = json.loads(row["data"])
            except ValueError:
                data = []
            rows_, title = (data.get("rows", []), data.get("title", "")) if isinstance(data, dict) else (data, "")
            result.append({"name": row["name"], "title": title, "count": len(rows_) if isinstance(rows_, list) else 0, "updated": row["updated"]})
        return result

    @api.delete("/drafts/{name}")
    def draft_delete(name: str):
        if not re.fullmatch(r"[a-z0-9_.-]{1,40}", name):
            raise HTTPException(404, "Нет такого черновика")
        with db.write() as conn:
            conn.execute("DELETE FROM drafts WHERE name=?", (name,))
        return {"ok": True}

    @api.get("/drafts/{name}")
    def draft_get(name: str):
        if not re.fullmatch(r"[a-z0-9_.-]{1,40}", name):
            raise HTTPException(404, "Нет такого черновика")
        row = db.one("SELECT data,updated FROM drafts WHERE name=?", (name,))
        return row or {"data": "", "updated": 0}

    @api.put("/drafts/{name}")
    def draft_put(name: str, body: DraftBody):
        if not re.fullmatch(r"[a-z0-9_.-]{1,40}", name):
            raise HTTPException(404, "Нет такого черновика")
        with db.write() as conn:
            conn.execute("INSERT INTO drafts(name,data,updated) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET data=excluded.data,updated=excluded.updated",
                         (name, body.data, time()))
        return {"ok": True}

    importer = services.importer

    class EpgLoad(BaseModel):
        url: str = Field(min_length=8, max_length=1000)

    class EpgLink(BaseModel):
        channel: str = Field(max_length=64)
        source: int
        epg_channel: str = Field(max_length=200)
        epg_name: str = Field(default="", max_length=200)
        added: int = Field(default=0, ge=0, le=100000)   # сколько фильмов добавлено в канал этим импортом
        auto: bool = False   # включить автообновление списка из EPG (дни/час можно поменять на странице канала)

    class EpgAuto(BaseModel):
        enabled: bool
        days: str = Field(default="1", pattern=r"^[1-7]{1,7}$")
        hour: int = Field(default=3, ge=0, le=23)

    class ChannelOrder(BaseModel):
        shuffle: bool

    @api.post("/epg-import/load", status_code=202)
    def epg_import_load(body: EpgLoad):
        url = body.url.strip()
        try:
            epgimport.check_host(url)
        except epgimport.ImportError_ as exc:
            raise HTTPException(422, str(exc)) from None
        if not importer.start(url):
            raise HTTPException(409, "Загрузка уже идёт, подождите")
        return importer.status()

    @api.post("/epg-import/cancel")
    def epg_import_cancel():
        return {"stopped": importer.cancel()}

    @api.get("/epg-import/status")
    def epg_import_status():
        return importer.status()

    @api.get("/epg-import/sources")
    def epg_import_sources():
        return {"sources": db.all("""SELECT s.id,s.url,s.fetched,s.programmes,(SELECT count(*) FROM epg_channels c WHERE c.source=s.id) AS channels
                                     FROM epg_sources s ORDER BY s.fetched DESC LIMIT 30"""),
                "links": db.all("""SELECT l.channel,c.name AS channel_name,l.source,s.url,l.epg_channel,l.epg_name,l.updated
                                   FROM epg_links l JOIN channels c ON c.id=l.channel JOIN epg_sources s ON s.id=l.source ORDER BY l.updated DESC""")}

    @api.get("/epg-import/channels")
    def epg_import_channels(source: int):
        return db.all("""SELECT c.channel_id,c.name,c.films,
                        (SELECT count(DISTINCT f.title) FROM epg_films f WHERE f.source=c.source AND f.channel_id=c.channel_id) AS titles
                        FROM epg_channels c WHERE c.source=? ORDER BY c.name COLLATE NOCASE""", (source,))

    @api.get("/epg-import/match")
    def epg_import_match(source: int, channel_id: str = Query(max_length=200)):
        return epgimport.match(db, source, channel_id)

    class TitleList(BaseModel):
        titles: list[str] = Field(default_factory=list, max_length=3000)

    @api.post("/franchise/match")
    def franchise_match_titles(body: TitleList):
        """Список названий фильмов (из чата, с сайта) → что нашлось в нашей базе. Дальше канал создаётся как из EPG."""
        return epgimport.match_titles(db, body.titles)

    @api.post("/epg-import/link")
    def epg_import_link(body: EpgLink):
        channel(body.channel)
        with db.write() as conn:
            now = time()
            conn.execute("INSERT INTO epg_links(channel,source,epg_channel,epg_name,updated,added,last_added,checked) VALUES(?,?,?,?,?,?,?,?) "
                         "ON CONFLICT(channel,source,epg_channel) DO UPDATE SET epg_name=excluded.epg_name,updated=excluded.updated,"
                         "added=added+excluded.added,last_added=CASE WHEN excluded.added>0 THEN excluded.updated ELSE last_added END,checked=excluded.updated",
                         (body.channel, body.source, body.epg_channel, body.epg_name, now, body.added, now if body.added else None, now))
            if body.auto:
                conn.execute("INSERT OR IGNORE INTO epg_auto(channel,enabled) VALUES(?,1)", (body.channel,))
                conn.execute("UPDATE epg_auto SET enabled=1 WHERE channel=?", (body.channel,))
        return {"ok": True}

    @api.delete("/epg-import/link", status_code=204)
    def epg_import_unlink(channel_id: str = Query(max_length=64), source: int = 0, epg_channel: str = Query(max_length=200)):
        with db.write() as conn:
            conn.execute("DELETE FROM epg_links WHERE channel=? AND source=? AND epg_channel=?", (channel_id, source, epg_channel))
            if not conn.execute("SELECT 1 FROM epg_links WHERE channel=?", (channel_id,)).fetchone():
                conn.execute("DELETE FROM epg_auto WHERE channel=?", (channel_id,))

    @api.get("/channels/{channel_id}/epg-sources")
    def channel_epg_sources(channel_id: str):
        record = channel(channel_id)
        rules = json.loads(record["rules"])
        links = db.all("""SELECT l.source,l.epg_channel,l.epg_name,s.url,s.fetched,l.added,l.last_added,l.checked,
                                 (SELECT c.films FROM epg_channels c WHERE c.source=l.source AND c.channel_id=l.epg_channel) AS films
                          FROM epg_links l JOIN epg_sources s ON s.id=l.source WHERE l.channel=? ORDER BY l.updated""", (channel_id,))
        auto = db.one("SELECT enabled,days,hour,last_run,last_result FROM epg_auto WHERE channel=?", (channel_id,)) or \
            {"enabled": 0, "days": "1", "hour": 3, "last_run": None, "last_result": ""}
        return {"links": links, "auto": {**auto, "enabled": bool(auto["enabled"]), "running": channel_id in services.autoupdate.running},
                "franchise": bool(rules.get("franchise")), "shuffle": not rules.get("sequential", False),
                "timezone": cfg.get("EPG_TIMEZONE", "Europe/Berlin")}

    @api.put("/channels/{channel_id}/epg-auto")
    def channel_epg_auto(channel_id: str, body: EpgAuto):
        channel(channel_id)
        if body.enabled and not db.one("SELECT 1 AS x FROM epg_links WHERE channel=?", (channel_id,)):
            raise HTTPException(422, "Сначала привяжите канал к EPG-каналу (импорт из EPG)")
        days = "".join(sorted(set(body.days)))
        with db.write() as conn:
            conn.execute("INSERT INTO epg_auto(channel,enabled,days,hour) VALUES(?,?,?,?) ON CONFLICT(channel) DO UPDATE SET "
                         "enabled=excluded.enabled,days=excluded.days,hour=excluded.hour", (channel_id, int(body.enabled), days, body.hour))
        return {"ok": True}

    @api.post("/channels/{channel_id}/epg-auto/run", status_code=202)
    def channel_epg_auto_run(channel_id: str, refetch: bool = True):
        channel(channel_id)
        if not db.one("SELECT 1 AS x FROM epg_links WHERE channel=?", (channel_id,)):
            raise HTTPException(422, "Канал не привязан к EPG")
        if not services.autoupdate.start(channel_id, refetch):
            raise HTTPException(409, "Обновление уже идёт")
        return {"ok": True}

    @api.put("/channels/{channel_id}/order")
    def channel_order(channel_id: str, body: ChannelOrder):
        """Свой список (франшизы/импорт): по порядку списка по кругу или вперемешку (каждый фильм раз за круг). EPG пересобирается."""
        record = channel(channel_id)
        rules = json.loads(record["rules"])
        if not rules.get("franchise"):
            raise HTTPException(422, "Порядок выбирается только у каналов со своим списком фильмов")
        rules["sequential"], rules["shuffle"] = (not body.shuffle), body.shuffle
        with db.write() as conn:
            conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False), channel_id))
            queue.invalidate_auto(channel_id, conn, "изменён порядок или «Перемешивать»")
        refresh_epg()
        return {"shuffle": body.shuffle}

    @api.post("/channels/{channel_id}/reshuffle")
    def channel_reshuffle(channel_id: str):
        record = channel(channel_id)
        if not json.loads(record["rules"]).get("franchise"):
            raise HTTPException(422, "Только для каналов со своим списком фильмов")
        with db.write() as conn:
            queue.invalidate_auto(channel_id, conn, "список перемешан заново")
        refresh_epg()
        return {"ok": True}

    @api.post("/channels/{channel_id}/shuffle-list")
    def channel_shuffle_list(channel_id: str):
        """Перемешать весь список канала. Канал со своим списком — порядок списка меняется навсегда; канал по правилам
        начинает играть вперемешку (каждый круг в новом порядке)."""
        record = channel(channel_id)
        rules = json.loads(record["rules"])
        with db.write() as conn:
            if rules.get("manual_only"):
                order = [row["id"] for row in Schedule.pool(conn, channel_id, rules)]
                random.shuffle(order)
                conn.execute("DELETE FROM channel_films WHERE channel=?", (channel_id,))
                for place, film_id in enumerate(order, 1):
                    conn.execute("INSERT INTO channel_films(channel,film_id,position,after_film) VALUES(?,?,?,NULL)", (channel_id, film_id, place))
            else:
                rules["shuffle"] = True
                conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False), channel_id))
            queue.invalidate_auto(channel_id, conn, "список перемешан")
        refresh_epg()
        return {"manual": bool(rules.get("manual_only"))}

    @api.get("/channels/{channel_id}/order")
    def channel_order(channel_id: str, ids: str = Query("", max_length=4000), head: int = Query(12, ge=0, le=100)):
        """Порядок фильмов канала так, как они идут в списке: начало, конец и места выбранных фильмов (ids через запятую)."""
        record = channel(channel_id)
        rules = json.loads(record["rules"])
        with db.read() as connection:
            order = [row["id"] for row in Schedule.pool(connection, channel_id, rules)]
        wanted = [int(x) for x in ids.split(",") if x.strip().isdigit()][:200]
        show = list(dict.fromkeys(order[:head] + order[-head:] + [i for i in wanted if i in order])) if head else [i for i in wanted if i in order]
        names = {row["id"]: row for row in db.all("SELECT id,title,year FROM films WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(show),))}
        place = {film_id: n for n, film_id in enumerate(order, 1)}
        items = [{"n": place[i], "id": i, "title": names[i]["title"], "year": names[i]["year"]} for i in sorted(show, key=place.get) if i in names]
        return {"total": len(order), "shuffle": bool(rules.get("shuffle", True)) and not rules.get("sequential"), "items": items}

    @api.get("/channels/{channel_id}/pool-ids")
    def channel_pool_ids(channel_id: str):
        record = channel(channel_id)
        with db.read() as connection:
            return [row["id"] for row in Schedule.pool(connection, channel_id, json.loads(record["rules"]))]

    @api.get("/catalog/stats")
    def catalog_stats():
        """Подробная сводка по сохранённому каталогу: жанры (число фильмов, годы), годы, рейтинги."""
        genres = db.all(
            """SELECT g.id,g.name,count(*) AS films,min(f.year) AS first_year,max(f.year) AS last_year,
                      count(f.rating_imdb) AS rated
               FROM genres g JOIN film_genres fg ON fg.genre_id=g.id JOIN films f ON f.id=fg.film_id AND f.missing=0 AND f.series IS NULL
               GROUP BY g.id ORDER BY films DESC,g.name""")
        years = db.all("SELECT year,count(*) AS films FROM films WHERE missing=0 AND series IS NULL AND year IS NOT NULL GROUP BY year ORDER BY year DESC")
        totals = db.one("""SELECT count(*) AS films,count(rating_imdb) AS imdb,count(rating_kp) AS kp,
                                  count(CASE WHEN hd=1 THEN 1 END) AS hd FROM films WHERE missing=0 AND series IS NULL""")
        return {"genres": genres, "years": years, "totals": totals}

    @api.get("/catalog/genre/{genre_id}/years")
    def genre_years(genre_id: int):
        return db.all(
            """SELECT f.year,count(*) AS films FROM films f JOIN film_genres fg ON fg.film_id=f.id
               WHERE fg.genre_id=? AND f.missing=0 AND f.series IS NULL AND f.year IS NOT NULL GROUP BY f.year ORDER BY f.year DESC""", (genre_id,))

    class PinBody(BaseModel):
        device: str = Field(default="", max_length=128)

    @api.post("/channels/{channel_id}/pin")
    def pin_channel(channel_id: str, body: PinBody):
        """Закрепить канал за MAC (или снять закрепление: пустое значение). Расписание не сбрасывается."""
        found = channel(channel_id)
        wanted = device_key(body.device)
        if wanted:
            if wanted not in {str(d.get("mac") or "").casefold() for d in cfg.json("SERVICE_DEVICES", [])}:
                raise HTTPException(422, "Такого MAC нет в настройках")
            if len([d for d in cfg.json("SERVICE_DEVICES", []) if d.get("mac")]) > 1 and wanted == services.pool.scan_mac():
                raise HTTPException(409, "Этот MAC зарезервирован для сканера каталога")
            owner = device_owner(wanted, channel_id)
            if owner:
                raise HTTPException(409, f"Этот MAC уже занят каналом «{owner}»")
        rules = json.loads(found["rules"])
        if wanted:
            rules["device"] = body.device.strip()
        else:
            rules.pop("device", None)
            rules["device"] = ""
        with db.write() as conn:
            conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False, sort_keys=True), channel_id))
        return {"id": channel_id, "device": rules["device"]}

    @api.get("/settings/devices-status")
    def devices_status():
        """Какие служебные входы сейчас заняты (зелёный кружок в настройках)."""
        scanning = scanner.status().get("status") == "running"
        scan_mac = services.pool.scan_mac()
        devices = cfg.json("SERVICE_DEVICES", [])
        names = {row["id"]: row["name"] for row in db.all("SELECT id,name FROM channels")}
        with services.pool.condition:
            owners = dict(services.pool.owners)
        assigned = {}
        for row in db.all("SELECT id,name,rules FROM channels"):
            key = device_key(json.loads(row["rules"]).get("device"))
            if key:
                assigned.setdefault(key, []).append({"id": row["id"], "name": row["name"]})
        return [{"login": d.get("login") or d["mac"], "mac": d["mac"], "busy": services.pool.active.get(d["mac"].casefold(), 0),
                 "scan": d["mac"].casefold() == scan_mac, "scanning_now": scanning and d["mac"].casefold() == scan_mac,
                 "channels": assigned.get(d["mac"].casefold(), []),
                 "using": [names.get(owner, "сканирование каталога") for owner, mac in owners.items() if mac == d["mac"].casefold()],
                 "using_channels": [{"id": owner, "name": names[owner]} for owner, mac in owners.items()
                                    if mac == d["mac"].casefold() and owner in names]}
                for d in devices]

    @api.get("/catalog/info")
    def catalog_info():
        return {"stats": db.one(
            """SELECT count(*) AS total,coalesce(sum(missing),0) AS missing,
                      count(CASE WHEN suitable=1 THEN 1 END) AS suitable,
                      count(CASE WHEN suitable=0 THEN 1 END) AS unsuitable FROM films WHERE series IS NULL"""
        ), "genres": db.all("SELECT * FROM genres ORDER BY name"), "scan": scanner.status(),
            "categories": db.all("SELECT category AS name,count(*) AS films FROM films WHERE missing=0 AND series IS NULL GROUP BY category ORDER BY category")}

    class ScanAuto(BaseModel):
        enabled: bool
        days: str = Field(default="1", pattern=r"^[1-7]{1,7}$")
        hour: int = Field(default=5, ge=0, le=23)
        mode: Literal["new", "full"] = "new"

    @api.get("/catalog/scan-schedule")
    def scan_schedule():
        row = db.one("SELECT enabled,days,hour,mode,last_run,last_result FROM scan_auto WHERE id=1")
        return {**row, "enabled": bool(row["enabled"]), "timezone": cfg.get("EPG_TIMEZONE", "Europe/Berlin")}

    @api.put("/catalog/scan-schedule")
    def scan_schedule_save(body: ScanAuto):
        with db.write() as conn:
            conn.execute("UPDATE scan_auto SET enabled=?,days=?,hour=?,mode=? WHERE id=1",
                         (int(body.enabled), "".join(sorted(set(body.days))), body.hour, body.mode))
        return scan_schedule()

    @api.get("/catalog/recent")
    def catalog_recent(days: int = Query(30, ge=1, le=365), limit: int = Query(300, ge=1, le=1000)):
        """Недавно добавленные в каталог фильмы (не сериалы) и каналы, в которые они попали после сканирования."""
        since = time() - days * 86400
        rows = db.all("""SELECT f.id,f.title,f.year,f.minutes,f.category,f.added,COALESCE(f.rating_imdb,f.rating_kp) AS rating,
                         (SELECT group_concat(g.name, ', ') FROM film_genres fg JOIN genres g ON g.id=fg.genre_id WHERE fg.film_id=f.id) AS genres
                         FROM films f WHERE f.added>=? AND f.missing=0 AND f.series IS NULL ORDER BY f.added DESC,f.id DESC LIMIT ?""", (since, limit))
        news = {}
        for row in db.all("""SELECT n.film_id,n.channel,c.name FROM film_news n JOIN channels c ON c.id=n.channel
                           WHERE n.film_id IN (SELECT value FROM json_each(?)) ORDER BY c.position""", (json.dumps([r["id"] for r in rows]),)):
            news.setdefault(row["film_id"], []).append({"id": row["channel"], "name": row["name"]})
        for row in rows:
            row["channels"] = news.get(row["id"], [])
        return rows

    @api.get("/catalog/series-list")
    def catalog_series_list(q: str = Query("", max_length=100), limit: int = Query(100, ge=1, le=300)):
        """Сериалы базы (сезоны) для добавления в обычные кинозалы: название, сезон, число серий и id серий по порядку."""
        like = "%" + q.strip().casefold() + "%"
        rows = db.all("SELECT series,category,season,count(*) AS episodes,min(year) AS year FROM films WHERE series IS NOT NULL AND missing=0 AND "
                      "(?='%%' OR lower(series) LIKE ? OR lower(category) LIKE ?) GROUP BY series,category,season ORDER BY category,series,season LIMIT ?",
                      (like, like, like, limit))
        for row in rows:
            row["title"] = (row["category"] or "").removeprefix("Сериал: ") or row["series"]
            row["ids"] = [r["id"] for r in db.all("SELECT id FROM films WHERE series=? AND missing=0 AND COALESCE(season,-1)=COALESCE(?,-1) ORDER BY episode,id", (row["series"], row["season"]))]
        return rows

    @api.get("/catalog/unsuitable")
    def catalog_unsuitable(limit: int = Query(500, ge=1, le=2000)):
        """Фильмы, признанные несовместимыми при проверке пригодности (не попадают ни в один канал)."""
        return db.all("""SELECT id,title,year,category,media FROM films WHERE suitable=0 AND missing=0 AND series IS NULL
                         ORDER BY title LIMIT ?""", (limit,))

    @api.get("/catalog/orphans")
    def catalog_orphans(category: str = Query("", max_length=120), q: str = Query("", max_length=120),
                        limit: int = Query(300, ge=1, le=1000), offset: int = Query(0, ge=0)):
        """Фильмы из базы, которые не входят ни в один канал (ни по правилам, ни вручную); category='-' — без категории."""
        used = set()
        with db.read() as conn:
            for record in db.all("SELECT id,rules FROM channels"):
                try:
                    rules = json.loads(record["rules"])
                except ValueError:
                    continue
                used.update(row["id"] for row in services.schedule.pool(conn, record["id"], rules))
        rows = db.all("""SELECT f.id,f.title,f.year,f.category,f.added,COALESCE(f.rating_imdb,f.rating_kp) AS rating,
                         (SELECT group_concat(g.name, ', ') FROM film_genres fg JOIN genres g ON g.id=fg.genre_id WHERE fg.film_id=f.id) AS genres
                         FROM films f WHERE f.missing=0 AND f.series IS NULL AND COALESCE(f.suitable,1)=1 ORDER BY f.folded_title,f.id""")
        rows = [row for row in rows if row["id"] not in used]
        counts = {}
        for row in rows:
            key = row["category"] or "-"
            counts[key] = counts.get(key, 0) + 1
        if category:
            rows = [row for row in rows if (row["category"] or "-") == category]
        needle = q.strip().casefold()
        if needle:
            rows = [row for row in rows if needle in (row["title"] or "").casefold()]
        return {"total": len(rows), "categories": [{"name": k, "films": v} for k, v in sorted(counts.items())],
                "films": rows[offset:offset + limit]}

    @api.post("/catalog/recent/distribute")
    def catalog_recent_distribute(days: int = Query(30, ge=1, le=365)):
        """Распределить недавние фильмы по подходящим каналам (то же, что делается после каждого сканирования)."""
        return distribute(services, time() - days * 86400)

    @api.post("/catalog/scan/{action}", status_code=202)
    def scan(action: Literal["new", "full", "probe", "stop"]):
        if action == "stop":
            scanner.stop()
        elif not scanner.start(action):
            raise HTTPException(409, "Задача каталога уже выполняется")
        return scanner.status()

    @api.get("/summary/app")
    def app_summary():
        """Сводка по нашему приложению MIP Player: абоненты, сроки, сеансы, связи со Stalker и плейлистом."""
        from datetime import date as _date, timedelta as _td
        today = _date.today()
        rows = db.all("SELECT id,expires,active,mlist_user_id FROM subscribers")
        def left(row):
            try:
                return (_date.fromisoformat(row["expires"]) - today).days if row["expires"] else None
            except ValueError:
                return None
        days = [left(r) for r in rows]
        online = db.one("SELECT COUNT(DISTINCT owner) n FROM sessions WHERE kind='app' AND expires>?", (time(),))["n"]
        try:
            linked = db.one("SELECT COUNT(*) n, COUNT(DISTINCT subscriber_id) s FROM subscriber_stalker")
        except Exception:
            linked = {"n": 0, "s": 0}
        return {"total": len(rows), "active": sum(1 for r, d in zip(rows, days) if r["active"] and (d is None or d >= 0)),
                "blocked": sum(1 for r in rows if not r["active"]),
                "expiring": sum(1 for r, d in zip(rows, days) if r["active"] and d is not None and 0 <= d <= 7),
                "expired": sum(1 for d in days if d is not None and d < 0),
                "online": online, "stalker_logins": linked["n"], "with_stalker": linked["s"],
                "with_playlist": sum(1 for r in rows if r["mlist_user_id"])}

    @api.get("/subscribers")
    def subscriber_list():
        return subscribers.list()

    @api.post("/subscribers/suggest-mac")
    def suggest_mac():
        try:
            return subscribers.suggest()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/subscribers/derive")
    def derive(body: dict[str, str]):
        login = login_key(body.get("login", ""))
        if not login:
            raise HTTPException(422, "Укажите логин")
        taken = subscribers.taken_macs()
        for bump in range(64):
            mac = mac_for_login(login, bump)
            if mac not in taken:
                return derive_identity(mac)
        raise HTTPException(409, "Не удалось подобрать свободный MAC")

    @api.post("/subscribers", status_code=201)
    @api.put("/subscribers/{subscriber_id}")
    def save_subscriber(body: SubscriberInput, subscriber_id: str | None = None, auth=Depends(require)):
        try:
            saved = subscribers.save(body, subscriber_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if subscriber_id:
            # срок и включение абонента приложения переносятся на его логины Stalker и плейлист
            try:
                saved["synced"] = services.linking.sync(auth["owner"], saved["id"])
            except HTTPException as exc:
                saved["synced"] = [str(exc.detail)]
        return saved

    class StalkerDevice(BaseModel):
        login: str | None = Field(default=None, pattern=r"^[0-9A-Za-z_.@+-]{2,64}$")
        mac: str | None = Field(default=None, pattern=r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
        tariff: int | None = None

    class StalkerLinkInput(BaseModel):
        tariff: int | None = None
        count: int = Field(default=1, ge=1, le=5)
        login: str | None = Field(default=None, pattern=r"^[0-9A-Za-z_.@+-]{2,64}$")
        mac: str | None = Field(default=None, pattern=r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
        devices: list[StalkerDevice] = Field(default_factory=list, max_length=5)

    class PlaylistLinkInput(BaseModel):
        connections: int | None = Field(default=None, ge=1, le=10)
        login: str | None = Field(default=None, pattern=r"^[0-9A-Za-z_@-]{2,29}$")
        key: str | None = Field(default=None, pattern=r"^[0-9A-Za-z_@-]{6,20}$")

    @api.get("/subscribers/draft")
    def subscriber_draft(part: str = "all"):
        """Заготовка нового абонента (кнопки «Перегенерировать» берут из неё нужную часть)."""
        try:
            return services.linking.draft()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.get("/subscribers/{subscriber_id}/links")
    def subscriber_links(subscriber_id: str):
        return services.linking.info(subscriber_id)

    @api.post("/subscribers/{subscriber_id}/stalker")
    def subscriber_stalker(subscriber_id: str, body: StalkerLinkInput, auth=Depends(require)):
        return services.linking.create_stalker(auth["owner"], subscriber_id, body.tariff, body.count, body.login, body.mac, [d.model_dump() for d in body.devices])

    @api.delete("/subscribers/{subscriber_id}/stalker/{stalker_id}")
    def subscriber_stalker_delete(subscriber_id: str, stalker_id: int, auth=Depends(require)):
        return services.linking.remove_stalker(auth["owner"], subscriber_id, stalker_id)

    @api.post("/subscribers/{subscriber_id}/playlist")
    def subscriber_playlist(subscriber_id: str, body: PlaylistLinkInput, auth=Depends(require)):
        return services.linking.create_playlist(auth["owner"], subscriber_id, body.connections, body.login, body.key)

    @api.get("/settings")
    def settings():
        return {k: cfg.get(k) for k in sorted(SETTINGS)}

    @api.put("/settings")
    def update_settings(values: dict[str, str]):
        try:
            validate_settings(values)
            with cfg.lock:
                if "SERVICE_DEVICES" in values:
                    identities = {item["mac"] for item in subscribers.list()}
                    if any(d["mac"] in identities for d in json.loads(values["SERVICE_DEVICES"] or "[]")):
                        raise ValueError("Служебный MAC уже выдан абоненту")
                cfg.update(values)
        except (TypeError, ValueError):
            # Some parser exceptions include raw settings values.
            raise HTTPException(422, "Проверьте формат адресов, лимитов, MAC и настроек доступа") from None
        return settings()

    @api.post("/settings/rotate-live-secret")
    def rotate():
        secret = token_urlsafe(32)
        cfg.update({"LIVE_SECRET": secret})
        return {"secret": secret}

    class ViewerInput(BaseModel):
        name: str = Field(min_length=1, max_length=120)
        expires: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
        note: str = Field(default="", max_length=1000)
        max_connections: int = Field(default=1, ge=1, le=100)

    class ViewerPatch(BaseModel):
        name: str | None = Field(default=None, min_length=1, max_length=120)
        active: bool | None = None
        expires: str | None = Field(default=None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
        note: str | None = Field(default=None, max_length=1000)
        max_connections: int | None = Field(default=None, ge=1, le=100)

    @api.get("/viewers")
    def viewer_list():
        return {"stats": services.viewers.stats(), "items": services.viewers.list()}

    @api.post("/viewers", status_code=201)
    def viewer_create(body: ViewerInput):
        return services.viewers.create(body.name, body.expires, body.note, body.max_connections)

    @api.put("/viewers/{viewer_id}")
    def viewer_update(viewer_id: str, body: ViewerPatch):
        values = body.model_dump(exclude_unset=True)
        if "expires" in values:
            values["expires"] = values["expires"] or None
        services.viewers.update(viewer_id, **values)
        return {"ok": True}

    @api.post("/viewers/{viewer_id}/rotate")
    def viewer_rotate(viewer_id: str):
        try:
            return {"token": services.viewers.rotate(viewer_id)}
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None

    @api.delete("/viewers/{viewer_id}", status_code=204)
    def viewer_delete(viewer_id: str):
        services.viewers.delete(viewer_id)
        return Response(status_code=204)

    @api.get("/playlist.m3u")
    def admin_playlist(request: Request):
        """Плейлист запущенных каналов для самого оператора (общий секрет HLS), скачивается файлом."""
        secret = cfg.get("LIVE_SECRET")
        if not secret:
            raise HTTPException(409, "Сначала задайте секрет выходного HLS в «Настройки ТВ-каналов»")
        return Response(build_playlist(db, base_url(cfg, request), secret, cfg.root), media_type="audio/x-mpegurl",
                        headers={"Content-Disposition": 'attachment; filename="miptv.m3u"'})

    @api.get("/notices")
    def notice_list():
        return notices.history(db)

    @api.post("/notices", status_code=201)
    def notice_send(body: notices.NoticeInput, auth=Depends(require)):
        return {"id": notices.create(db, auth["owner"], body)}

    @api.delete("/notices/{notice_id}", status_code=204)
    def notice_revoke(notice_id: int):
        with db.write() as conn:
            conn.execute("UPDATE notices SET revoked=1 WHERE id=?", (notice_id,))
        return Response(status_code=204)

    @api.get("/feedback")
    def feedback_list(status: str | None = None):
        return {"items": feedback.listing(db, services.subscribers, status), "new": feedback.new_count(db)}

    @api.post("/feedback/{feedback_id}/status")
    def feedback_status(feedback_id: int, body: dict):
        try:
            feedback.set_status(db, feedback_id, str(body.get("status", "")))
        except LookupError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"ok": True}

    @api.delete("/feedback/{feedback_id}", status_code=204)
    def feedback_delete(feedback_id: int):
        feedback.delete(db, feedback_id)
        return Response(status_code=204)

    @api.get("/logs")
    def logs_list(status: str | None = None):
        return {"items": applogs.listing(db, status), "new": applogs.new_count(db)}

    @api.get("/logs/{log_id}")
    def logs_one(log_id: int):
        row = applogs.get(db, log_id)
        if not row:
            raise HTTPException(404, "Журнал не найден")
        return row

    @api.post("/logs/{log_id}/status")
    def logs_status(log_id: int, body: dict):
        try:
            applogs.set_status(db, log_id, str(body.get("status", "")))
        except LookupError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"ok": True}

    @api.delete("/logs/{log_id}", status_code=204)
    def logs_delete(log_id: int):
        applogs.delete(db, log_id)
        return Response(status_code=204)

    def apply_bandwidth():
        """Лимит скорости сбора EPG = замеренная скорость скачивания × выбранный процент (без замера — без лимита)."""
        from ..kit import throttle
        try:
            down = float(cfg.get("NET_DOWN_MBIT") or 0)
            pct = float(cfg.get("EPG_BW_PCT") or 0)
        except ValueError:
            down = pct = 0
        throttle.set_limit(down * pct / 100 if down > 0 and 0 < pct < 100 else 0)
        apply_cpu()
        return throttle.limit_mbit()

    def apply_cpu():
        """Потолок процессора для сбора EPG (процентов одного ядра; 0 — без потолка). По умолчанию 40 %."""
        from ..kit import lowprio
        try:
            pct = float(cfg.get("EPG_CPU_PCT") or 40)
        except ValueError:
            pct = 40.0
        lowprio.set_cpu_pct(pct)
        return pct

    def apply_proxy():
        from ..kit import proxy
        proxy.set_rules(cfg.get("EPG_PROXY_URL") or "", proxy.parse_hosts(cfg.get("EPG_PROXY_HOSTS") or ""))
        proxy.set_ua_rules(proxy.parse_urls(cfg.get("EPG_PROXY_UA_URLS") or ""), proxy.parse_hosts(cfg.get("EPG_PROXY_UA_HOSTS") or ""))
        proxy.set_md_rules(cfg.get("EPG_PROXY_MD_URL") or "", proxy.parse_hosts(cfg.get("EPG_PROXY_MD_HOSTS") or ""))

    def proxy_info():
        from ..kit import proxy
        apply_proxy()
        url = cfg.get("EPG_PROXY_URL") or ""
        shown = re.sub(r"//[^@/]*@", "//***@", url)  # пароль прокси в панели не показываем
        ua = proxy.parse_urls(cfg.get("EPG_PROXY_UA_URLS") or "")
        return {"url_set": bool(url), "url_masked": shown, "hosts": cfg.get("EPG_PROXY_HOSTS") or "",
                "ua_urls_masked": [re.sub(r"//[^@/]*@", "//***@", u) for u in ua], "ua_alive": [proxy.alive(u, 0) for u in ua],
                "ua_hosts": cfg.get("EPG_PROXY_UA_HOSTS") or "",
                "md_url_set": bool(cfg.get("EPG_PROXY_MD_URL")), "md_url_masked": re.sub(r"//[^@/]*@", "//***@", cfg.get("EPG_PROXY_MD_URL") or ""),
                "md_alive": bool(cfg.get("EPG_PROXY_MD_URL")) and proxy.alive(cfg.get("EPG_PROXY_MD_URL"), 0),
                "md_hosts": cfg.get("EPG_PROXY_MD_HOSTS") or ""}

    @api.get("/system/proxy")
    def proxy_get():
        return proxy_info()

    @api.put("/system/proxy")
    def proxy_put(body: dict):
        from ..kit import proxy
        url = str(body.get("url") or "").strip()
        hosts = proxy.parse_hosts(str(body.get("hosts") or ""))
        if url and not re.match(r"^https?://[^\s]+$", url):
            raise HTTPException(422, "Адрес прокси — вида http://хост:порт или http://логин:пароль@хост:порт")
        update = {}
        if "md_hosts" in body or "md_url" in body or body.get("md_clear"):
            md_url = str(body.get("md_url") or "").strip()
            if md_url and not re.match(r"^https?://[^\s]+$", md_url):
                raise HTTPException(422, "Адрес прокси Молдовы — вида http://логин:пароль@хост:порт")
            update["EPG_PROXY_MD_HOSTS"] = "\n".join(proxy.parse_hosts(str(body.get("md_hosts") or "")))
            if md_url or body.get("md_clear"):
                update["EPG_PROXY_MD_URL"] = md_url  # пустой адрес не затирает сохранённый, пока не нажата «Убрать»
        elif "ua_hosts" in body or "ua_urls" in body or body.get("ua_clear"):
            ua_urls = proxy.parse_urls(str(body.get("ua_urls") or ""))
            if any(not re.match(r"^https?://[^\s]+$", u) for u in ua_urls):
                raise HTTPException(422, "Адреса украинских прокси — по одному в строке, вида http://логин:пароль@хост:порт")
            update["EPG_PROXY_UA_HOSTS"] = "\n".join(proxy.parse_hosts(str(body.get("ua_hosts") or "")))
            if ua_urls or body.get("ua_clear"):
                update["EPG_PROXY_UA_URLS"] = "\n".join(ua_urls)  # пустой список не затирает сохранённые, пока не нажата «Убрать»
        else:
            update["EPG_PROXY_HOSTS"] = "\n".join(hosts)
            if url or body.get("clear"):
                update["EPG_PROXY_URL"] = url  # пустой адрес не затирает сохранённый, пока не нажата «Убрать прокси»
        cfg.update(update)
        return proxy_info()

    @api.post("/system/proxy/test")
    def proxy_test(body: dict):
        import httpx
        from ..kit import proxy
        if body.get("md"):  # проверка прокси Молдовы
            md_url = cfg.get("EPG_PROXY_MD_URL") or ""
            if not md_url:
                raise HTTPException(409, "Сначала сохраните адрес прокси Молдовы")
            target = str(body.get("url") or "https://api.ipify.org").strip()
            try:
                with httpx.Client(timeout=20, follow_redirects=True, proxy=md_url) as c:
                    r = c.get(target)
                    return {"md": {"status": r.status_code, "head": r.text[:120]}}
            except Exception as exc:  # noqa: BLE001
                return {"md": {"error": str(exc)[:200]}}
        if body.get("ua"):  # проверка украинских прокси: каждый отдельно
            target = str(body.get("url") or "https://api.ipify.org").strip()
            out = {}
            for i, u in enumerate(proxy.parse_urls(cfg.get("EPG_PROXY_UA_URLS") or ""), 1):
                try:
                    with httpx.Client(timeout=20, follow_redirects=True, proxy=u) as c:
                        r = c.get(target)
                        out[f"ua{i}"] = {"status": r.status_code, "head": r.text[:120]}
                except Exception as exc:  # noqa: BLE001
                    out[f"ua{i}"] = {"error": str(exc)[:200]}
            if not out:
                raise HTTPException(409, "Сначала сохраните адреса украинских прокси")
            return out
        url = cfg.get("EPG_PROXY_URL") or ""
        if not url:
            raise HTTPException(409, "Сначала сохраните адрес прокси")
        target = str(body.get("url") or "https://api.ipify.org").strip()
        out = {}
        for label, kwargs in (("direct", {}), ("proxy", {"proxy": url})):
            try:
                with httpx.Client(timeout=20, follow_redirects=True, **kwargs) as c:
                    r = c.get(target)
                    out[label] = {"status": r.status_code, "head": r.text[:120]}
            except Exception as exc:  # noqa: BLE001
                out[label] = {"error": str(exc)[:200]}
        return out

    @api.get("/system/speed")
    def speed_info():
        return {"down_mbit": cfg.get("NET_DOWN_MBIT") or "", "up_mbit": cfg.get("NET_UP_MBIT") or "",
                "at": cfg.get("NET_TEST_AT") or "", "pct": cfg.get("EPG_BW_PCT") or "100", "limit_mbit": apply_bandwidth()}

    @api.post("/system/speed/test")
    def speed_run():
        result = speed_test()
        if result["down_mbit"] <= 0:
            raise HTTPException(502, "Скачивание не измерилось: " + result.get("down_error", "нет ответа"))
        cfg.update({"NET_DOWN_MBIT": str(result["down_mbit"]), "NET_UP_MBIT": str(result["up_mbit"]), "NET_TEST_AT": str(result["at"])})
        return speed_info()

    @api.put("/system/speed/percent")
    def speed_percent(body: dict):
        try:
            pct = int(body.get("pct"))
        except (TypeError, ValueError):
            raise HTTPException(422, "Укажите число от 5 до 100") from None
        if not 5 <= pct <= 100:
            raise HTTPException(422, "Допустимо от 5 до 100 процентов")
        cfg.update({"EPG_BW_PCT": str(pct)})
        return speed_info()

    @api.get("/actions")
    def actions_list(limit: int = 70, admin: str = "", q: str = "", failed: bool = False):
        """Журнал действий админов: что и когда нажато (последние дни, до 200 строк)."""
        from .. import actionlog
        items = actionlog.listing(db, limit, admin.strip(), q.strip(), failed)
        names = [r["admin"] for r in db.all("SELECT DISTINCT admin FROM admin_log ORDER BY admin")]
        return {"items": items, "admins": names, "keep_days": actionlog.KEEP_DAYS}

    @api.get("/system/epg-load")
    def epg_load():
        """Настройки нагрузки сбора EPG для страницы «Настройки EPG»: процессор, канал, параллельность, текущая загрузка."""
        import os as _os
        load = _os.getloadavg()
        return {"cpu_pct": apply_cpu(), "cores": _os.cpu_count() or 1, "load1": round(load[0], 2), "load5": round(load[1], 2),
                "speed": speed_info(), "workers": services.kit.options.get("channel_workers", 3),
                "pause": services.kit.options.get("request_pause", 0.4)}

    @api.put("/system/epg-load/cpu")
    def epg_load_cpu(body: dict):
        try:
            pct = int(body.get("pct"))
        except (TypeError, ValueError):
            raise HTTPException(422, "Укажите число от 10 до 400") from None
        if not 10 <= pct <= 400:
            raise HTTPException(422, "Допустимо от 10 до 400 процентов одного ядра (100 = одно ядро целиком)")
        cfg.update({"EPG_CPU_PCT": str(pct)})
        return epg_load()

    @api.post("/pulse")
    def pulse(body: PulseInput, request: Request):
        """Пульс открытой панели: кто онлайн (IP, раздел) и что сейчас обновляется — для значков в шапке."""
        client = clean(body.client, 40)
        if not client:
            raise HTTPException(422, "Нет идентификатора вкладки")
        online = services.presence.beat(client, peer(request), clean(body.page, 80), clean(body.title, 80), body.hidden, clean(body.browser, 40))
        from .. import livestat
        try:
            load = livestat.read(cfg.root, float(cfg.get("NET_DOWN_MBIT") or 0), float(cfg.get("NET_UP_MBIT") or 0), apply_cpu())
        except Exception:  # noqa: BLE001 — не Linux или нет /proc
            load = None
        inbox, sent = services.presence.mailbox(client)
        return {"online": online, "busy": busy(services), "at": int(time()), "load": load, "inbox": inbox, "sent": sent}

    class MessageInput(BaseModel):
        client: str = Field(max_length=40)
        to: str = Field(max_length=12)
        text: str = Field(min_length=1, max_length=500)

    @api.post("/admin-message")
    def admin_message(body: MessageInput, request: Request):
        """Сообщение другому человеку, который сейчас работает в панели: у него оно появится на весь экран."""
        who = getattr(request.state, "admin", "") + " (" + peer(request) + ")"
        msg_id = services.presence.send(clean(body.client, 40), clean(body.to, 12), who, body.text)
        if not msg_id:
            raise HTTPException(404, "Этого человека уже нет в панели")
        return {"id": msg_id}

    @api.post("/admin-message/shown")
    def admin_message_shown(body: dict):
        services.presence.mark_shown(clean(body.get("client"), 40), int(body.get("id") or 0))
        return {"ok": True}

    @api.post("/admin-message/seen")
    def admin_message_seen(body: dict):
        services.presence.mark_seen(clean(body.get("client"), 40), int(body.get("id") or 0))
        return {"ok": True}

    @api.get("/system/fleet")
    def fleet_info():
        return services.fleet.overview()

    @api.get("/system/fleet/{sid}/history")
    def fleet_history(sid: str, minutes: int = 30):
        if sid not in fleet_ids:
            raise HTTPException(404, "Нет такого сервера")
        return services.fleet.past(sid, max(5, min(minutes, 7 * 1440)))

    @api.post("/system/fleet/{sid}/speed")
    def fleet_speed(sid: str):
        if sid not in fleet_ids:
            raise HTTPException(404, "Нет такого сервера")
        try:
            services.fleet.speed_start(sid)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        return {"started": True}

    @api.get("/system")
    def system():
        site = cfg.env.get("MLIST_SITE_DIR") or "/var/www/mlist.bid"
        info = server_info(cfg.root, site)
        rows = db.all("SELECT id FROM channels")
        info["channels_total"] = len(rows)
        info["channels_playing"] = sum(1 for r in rows if engine.status(r["id"]).get("state") == "playing")
        return info

    @api.get("/app-release")
    def release():
        return app_release(cfg.get("APP_REPO"))

    @api.get("/app-news")
    def app_news():
        """Новости приложения: текущие основная версия и бета (ссылки на скачивание) и история всех версий,
        которые панель видела, с их «что нового» (GitHub хранит только последнюю сборку каждой ветки)."""
        current = app_release(cfg.get("APP_REPO"))
        record_app_versions(db, current)
        history = db.all("SELECT channel, version, date, notes, seen FROM app_versions ORDER BY seen DESC, version DESC LIMIT 100")
        return {**current, "history": history}

    @api.post("/channels/control-all/{action}")
    def control_all(action: Literal["start", "stop", "restart"]):
        done = []
        for row in db.all("SELECT id FROM channels ORDER BY position,id"):
            if engine.control(row["id"], action):
                done.append(row["id"])
        refresh_epg()
        return {"changed": len(done)}

    class PresetInput(BaseModel):
        category: str = Field(default="Мировое кино", max_length=120)

    def category_tag(category):
        """Короткая приставка идентификатора для категории; «Мировое кино» оставляет прежние адреса (genre-N, mix-…)."""
        return "" if category == "Мировое кино" else "c" + md5(category.encode()).hexdigest()[:4] + "-"

    def preset_rules(category, extra=None):
        return {"genres": [], "genre_names": [], "min_year": None, "max_year": None, "min_minutes": None,
                "max_minutes": None, "min_rating": None, "max_rating": None, "no_repeat_days": 0,
                "shuffle": True, "allow_adult": False, "device": "", "categories": [category]} | (extra or {})

    def add_preset(conn, key, name, rules, position):
        return conn.execute("INSERT OR IGNORE INTO channels(id,name,position,rules,mode,slug) VALUES(?,?,?,?,?,?)",
                            (key, name, position, json.dumps(rules, ensure_ascii=False, sort_keys=True), "film_library", key)).rowcount

    @api.post("/channels/preset-genres")
    def preset_genres(body: PresetInput | None = None):
        """Один канал на каждый жанр выбранной категории портала (по умолчанию «Мировое кино»). Существующие не трогает."""
        category = (body or PresetInput()).category
        genres = db.all(
            """SELECT DISTINCT g.id,g.name FROM genres g JOIN film_genres fg ON fg.genre_id=g.id
               JOIN films f ON f.id=fg.film_id AND f.missing=0 AND f.category=? ORDER BY g.name""", (category,))
        if not genres:
            raise HTTPException(409, f"В категории «{category}» фильмов пока нет: сначала отсканируйте её в «Каталоге фильмов»")
        tag, created = category_tag(category), 0
        with db.write() as conn:
            position = (conn.execute("SELECT coalesce(max(position),0) FROM channels").fetchone()[0] or 0) + 10
            for genre in genres:
                adult = "эротик" in genre["name"].casefold()
                rules = preset_rules(category, {"genres": [genre["id"]], "genre_names": [genre["name"]], "allow_adult": adult})
                changed = add_preset(conn, f"{tag}genre-{genre['id']}", genre["name"] if not tag else f"{category} · {genre['name']}",
                                     rules, position)
                created += changed
                position += 10 if changed else 0
        refresh_epg()
        return {"created": created}

    @api.post("/channels/preset-category")
    def preset_category(body: PresetInput):
        """Один канал на всю категорию портала (например, «Украинское кино» целиком, без разбивки по жанрам)."""
        category = body.category
        if not db.one("SELECT 1 AS x FROM films WHERE missing=0 AND category=? LIMIT 1", (category,)):
            raise HTTPException(409, f"В категории «{category}» фильмов пока нет: сначала отсканируйте её")
        with db.write() as conn:
            position = (conn.execute("SELECT coalesce(max(position),0) FROM channels").fetchone()[0] or 0) + 10
            created = add_preset(conn, (category_tag(category) or "world-") + "all", f"{category} (всё)",
                                 preset_rules(category, {"allow_adult": "взросл" in category.casefold()}), position)
        refresh_epg()
        return {"created": created}

    class ServiceConnect(BaseModel):
        login: str = Field(min_length=1, max_length=128)
        password: str = Field(min_length=1, max_length=256)

    MIXES = (
        ("mix-all", "Всё кино (микс всех жанров)", {}),
        ("mix-best", "Лучшее: рейтинг IMDb от 7", {"min_rating": 7.0}),
        ("mix-classic", "Классика до 1990 года", {"max_year": 1989}),
        ("mix-90s", "Кино 90-х", {"min_year": 1990, "max_year": 1999}),
        ("mix-2000s", "Кино 2000-х", {"min_year": 2000, "max_year": 2009}),
        ("mix-2010s", "Кино 2010-х", {"min_year": 2010, "max_year": 2019}),
        ("mix-new", "Новинки: от 2022 года", {"min_year": 2022}),
        ("mix-short", "Короткое кино до 90 минут", {"max_minutes": 90}),
        ("mix-long", "Большое кино от 120 минут", {"min_minutes": 120}),
    )

    @api.post("/channels/preset-mixes")
    def preset_mixes(body: PresetInput | None = None):
        """Готовые смешанные каналы выбранной категории (лучшее по рейтингу, десятилетия, новинки, длительность)."""
        category = (body or PresetInput()).category
        if not db.one("SELECT 1 AS x FROM films WHERE missing=0 AND category=? LIMIT 1", (category,)):
            raise HTTPException(409, f"В категории «{category}» фильмов пока нет: сначала отсканируйте её в «Каталоге фильмов»")
        tag, created = category_tag(category), 0
        with db.write() as conn:
            position = (conn.execute("SELECT coalesce(max(position),0) FROM channels").fetchone()[0] or 0) + 10
            for key, name, extra in MIXES:
                changed = add_preset(conn, tag + key, name if not tag else f"{category} · {name}", preset_rules(category, extra), position)
                created += changed
                position += 10 if changed else 0
        refresh_epg()
        return {"created": created}

    @api.post("/settings/connect-service-device")
    def connect_service_device(body: ServiceConnect):
        """Первый вход на Stalker по логину и паролю оператора. Создаёт MAC/serial/device id, проверяет вход по ним.
        Пароль в базе и настройках не сохраняется."""
        from ..portal import Portal, PortalError
        url = cfg.get("PORTAL_URL")
        if not url:
            raise HTTPException(409, "Сначала укажите адрес Stalker и сохраните настройки")
        login = body.login.strip()
        taken = {d.get("mac") for d in cfg.json("SERVICE_DEVICES", []) if d.get("login") != login}
        taken |= {item["mac"] for item in subscribers.list()}
        for bump in range(20):
            identity = derive_identity(mac_for_login(login, bump))
            if identity["mac"] not in taken:
                break
        else:
            raise HTTPException(409, "Не удалось подобрать свободный MAC")
        try:
            Portal(url, Device(**identity)).authorize(login, body.password)
        except (PortalError, OSError, ValueError) as error:
            raise HTTPException(409, f"Вход не выполнен: {str(error)[:200]}") from None
        try:
            count = Portal(url, Device(**identity)).verify()
        except (PortalError, OSError, ValueError) as error:
            raise HTTPException(409, f"Первый вход прошёл, но проверка по MAC не удалась: {str(error)[:160]}") from None
        return {**identity, "login": login, "message": f"Вход проверен: портал принимает MAC {identity['mac']} без пароля, каталог доступен (категорий: {count}). Нажмите «Сохранить»."}

    @api.get("/settings/portal-categories")
    def portal_categories():
        """Все категории портала (для выбора, что сканировать)."""
        from ..portal import Portal, PortalError
        url = cfg.get("PORTAL_URL")
        devices = [d for d in cfg.json("SERVICE_DEVICES", []) if d.get("mac")]
        if not url or not devices:
            raise HTTPException(409, "Сначала укажите адрес Stalker и подключите хотя бы один MAC")
        try:
            found = Portal(url, Device(**{k: devices[-1][k] for k in Device.__dataclass_fields__})).categories()
        except (PortalError, OSError, ValueError) as error:
            raise HTTPException(409, f"Портал не отдал категории: {str(error)[:160]}") from None
        return [{"id": str(c.get("id")), "title": str(c.get("title"))} for c in found
                if str(c.get("id")) not in ("*", "0", "None") and c.get("title")]

    class DeviceCheck(BaseModel):
        mac: str = Field(max_length=17)
        serial: str = Field(max_length=64)
        device_id: str = Field(max_length=128)
        device_id2: str = Field(max_length=128)

    @api.post("/settings/test-service-device")
    def test_device(body: DeviceCheck):
        """Проверка одного служебного входа: пускает ли портал по этим MAC и ID прямо сейчас (логин и пароль не нужны)."""
        from ..portal import Portal, PortalError
        url = cfg.get("PORTAL_URL")
        if not url:
            raise HTTPException(409, "Сначала укажите адрес Stalker и сохраните настройки")
        try:
            count = Portal(url, Device(**body.model_dump())).verify()
        except (PortalError, OSError, ValueError) as error:
            return {"ok": False, "message": "Доступа нет: " + (str(error)[:200] or "портал не принял вход по этому MAC")}
        return {"ok": True, "message": f"Доступ есть: портал принимает этот MAC, каталог доступен (категорий: {count})"}

    @api.post("/settings/test-service-devices")
    def test_devices():
        """Пробует войти на портал каждым служебным устройством (только handshake и профиль)."""
        from ..portal import Portal, PortalError
        url = cfg.get("PORTAL_URL")
        devices = cfg.json("SERVICE_DEVICES", [])
        if not url or not devices:
            raise HTTPException(409, "Сначала укажите адрес Stalker и служебный логин")
        results = []
        for item in devices:
            try:
                count = Portal(url, Device(**{k: item[k] for k in Device.__dataclass_fields__})).verify()
                results.append({"login": item.get("login") or item["mac"], "ok": True, "message": f"вход по MAC проверен, каталог доступен (категорий: {count})"})
            except (PortalError, OSError, ValueError) as error:
                results.append({"login": item.get("login") or item["mac"], "ok": False, "message": str(error)[:200]})
        return results


    # ---- Каналы из сериалов: поиск на портале, выбор сезонов, канал «серия за серией по кругу» ----
    found_series = {}

    class SeriesChannel(BaseModel):
        base: str = Field(min_length=1, max_length=300)
        item_ids: list[str] = Field(min_length=1, max_length=200)
        name: str = Field(default="", max_length=120)
        start: bool = True
        channel_id: str = Field(default="", max_length=120)  # добавить сериал в этот канал-сериал (в конец, после уже имеющихся)

    def series_channel_of(category):
        for row in db.all("SELECT id,name,rules FROM channels"):
            rules = json.loads(row["rules"])
            if rules.get("sequential") and not rules.get("franchise") and category in (rules.get("categories") or []):
                return row
        return None

    @api.get("/series/channels")
    def series_channel_list():
        """Каналы из сериалов (для «добавить сериал в существующий канал»)."""
        found = []
        for row in db.all("SELECT id,name,rules FROM channels ORDER BY position,id"):
            rules = json.loads(row["rules"])
            cats = rules.get("categories") or []
            if rules.get("sequential") and not rules.get("franchise") and cats and all(c.startswith("Сериал: ") for c in cats):
                found.append({"id": row["id"], "name": row["name"], "shows": [c[len("Сериал: "):] for c in cats]})
        return found

    def portal_lease(timeout=25):
        return services.pool.lease(None, timeout=timeout, prefer=services.pool.scan_mac(), owner="__scan__", soft=True)

    @api.get("/series/search")
    def series_search(q: str = Query(min_length=2, max_length=100)):
        """Ищет сериалы на портале по названию (все категории). Серии не сканируются заранее: каталог для них не нужен."""
        try:
            with portal_lease() as portal:
                shows = series_tools.search(portal, q.strip())
        except (PortalError, OSError, ValueError) as error:
            raise HTTPException(409, f"Портал не ответил: {str(error)[:160]}") from None
        for show in shows:
            found_series[show.base.casefold()] = show
        while len(found_series) > 300:
            found_series.pop(next(iter(found_series)))
        result = []
        for show in shows:
            existing = series_channel_of(show.category)
            result.append(show.public() | {"channel": existing and {"id": existing["id"], "name": existing["name"]}})
        return result

    @api.post("/series/channel", status_code=201)
    def series_make_channel(body: SeriesChannel):
        """Создаёт серии выбранных сезонов в каталоге и канал, который показывает их по порядку и по кругу.
        Если канал этого сериала уже есть, добавляет в него новые сезоны."""
        show = found_series.get(body.base.casefold())
        if not show:
            # память поиска сбросилась (перезапуск панели и т. п.): находим сериал заново сами, по его названию
            try:
                with portal_lease() as portal:
                    for found in series_tools.search(portal, body.base.split(" / ")[0].strip()):
                        found_series[found.base.casefold()] = found
            except (PortalError, OSError, ValueError) as error:
                raise HTTPException(409, f"Портал не ответил: {str(error)[:160]}") from None
            show = found_series.get(body.base.casefold())
        if not show:
            raise HTTPException(409, "Сериал не нашёлся на портале (возможно, переименован): уберите его из списка или найдите заново")
        chosen = [s for s in show.seasons if s.item_id in set(body.item_ids)]
        if not chosen:
            raise HTTPException(422, "Выберите хотя бы один сезон")
        minutes = {}
        try:
            # длительность серии узнаём по первой серии нескольких сезонов (не больше 6 проб): время эфира в расписании и EPG
            # получается близким к настоящему, остальное уточняется при показе. Лишней нагрузки нет: читается только заголовок файла.
            step = max(1, len(chosen) // 6)
            for season in chosen[::step][:6]:
                try:
                    with portal_lease() as portal:
                        info = services.media.probe(portal.link(series_tools.episode_url(season.cmd, season.episodes[0])))
                    if info.duration:
                        minutes[season.item_id] = round(info.duration / 60, 1)
                except MediaError:
                    continue
        except (PortalError, OSError, ValueError) as error:
            raise HTTPException(409, f"Портал не ответил: {str(error)[:160]}") from None
        known = sorted(minutes.values())
        if known:
            median = known[len(known) // 2]
            for season in chosen:
                minutes.setdefault(season.item_id, median)
        added = series_tools.import_show(db, show, chosen, minutes)
        existing = series_channel_of(show.category)
        if body.channel_id:
            target = db.one("SELECT id,name,rules FROM channels WHERE id=?", (body.channel_id,))
            trules = json.loads(target["rules"]) if target else {}
            if not target or not trules.get("sequential") or trules.get("franchise"):
                raise HTTPException(409, "Канал для добавления сериала не найден или это не канал из сериалов")
            existing = target
            cats = list(trules.get("categories") or [])
            if show.category not in cats:
                cats.append(show.category)  # новый сериал встаёт в конец; серии уже идущих сериалов не сбиваются
                trules["categories"] = cats
                with db.write() as conn:
                    conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(trules, ensure_ascii=False), target["id"]))
        created = existing is None
        if created:
            base_id, number = series_tools.slugify(show.short), 1
            channel_id = base_id
            while name_taken(channel_id, None):
                number += 1
                channel_id = f"{base_id}-{number}"
            name = (body.name.strip() or show.short)[:120]
            with db.write() as conn:
                position = (conn.execute("SELECT coalesce(max(position),0) FROM channels").fetchone()[0] or 0) + 10
                add_preset(conn, channel_id, name, preset_rules(show.category, {"sequential": True, "shuffle": False}), position)
        else:
            channel_id = existing["id"]
            with db.write() as conn:
                queue.invalidate_auto(channel_id, conn, "добавлены сезоны сериала")  # порядок пересчитается с учётом новых сезонов
        if body.start:
            engine.control(channel_id, "start")
        refresh_epg()
        return {"id": channel_id, "created": created, "episodes_added": added,
                "episodes": sum(len(s.episodes) for s in chosen), "seasons": len(chosen)}

    class SeriesOrder(BaseModel):
        order: list[list] = Field(min_length=1, max_length=900)  # [[«Сериал: Название», номер сезона], …] в нужном порядке
        append: bool = False   # True: добавить эти сезоны в конец уже заданного порядка канала
        start: bool = False

    @api.post("/series/channel/{channel_id}/order")
    def series_set_order(channel_id: str, body: SeriesOrder):
        """Порядок сезонов канала из сериалов: любой, в том числе вперемешку между сериалами (по годам, по франшизе)."""
        target = db.one("SELECT id,rules FROM channels WHERE id=?", (channel_id,))
        rules = json.loads(target["rules"]) if target else {}
        if not target or not rules.get("sequential") or rules.get("franchise"):
            raise HTTPException(409, "Это не канал из сериалов")
        pairs = []
        for item in body.order:
            if len(item) != 2 or not isinstance(item[0], str) or not item[0].startswith(series_tools.CATEGORY_PREFIX):
                raise HTTPException(422, "Неверный порядок сезонов")
            try:
                pair = [item[0], int(item[1])]
            except (TypeError, ValueError):
                raise HTTPException(422, "Неверный номер сезона") from None
            if pair not in pairs:
                pairs.append(pair)
        cats = list(rules.get("categories") or [])
        if body.append:
            current = rules.get("season_order")
            if not current:  # порядок ещё не задавали: берём тот, по которому канал идёт сейчас
                rank = {name: index for index, name in enumerate(cats)}
                rows = db.all("SELECT DISTINCT category,season FROM films WHERE category IN (%s)" % ",".join("?" for _ in cats), cats) if cats else []
                current = [[row["category"], row["season"]] for row in sorted(rows, key=lambda r: (rank[r["category"]], r["season"] or 0))]
            pairs = [list(p) for p in current] + [p for p in pairs if list(p) not in [list(c) for c in current]]
        for category, _ in pairs:
            if category not in cats:
                cats.append(category)
        rules["categories"] = cats
        rules["season_order"] = pairs
        with db.write() as conn:
            conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False), channel_id))
            queue.invalidate_auto(channel_id, conn, "изменён порядок сезонов")
        if body.start:
            engine.control(channel_id, "start")
        refresh_epg()
        return {"id": channel_id, "seasons": len(pairs)}

    class SeriesFilms(BaseModel):
        # Ряд в порядке эфира: {"season": ["Сериал: Название", 1]} или {"film": 123}
        items: list[dict] = Field(min_length=1, max_length=900)

    @api.post("/series/channel/{channel_id}/films")
    def series_place_films(channel_id: str, body: SeriesFilms):
        """Фильмы между сезонами: каждый фильм встаёт сразу после предыдущего ряда списка (серии сезона или другого фильма)."""
        target = db.one("SELECT id,rules FROM channels WHERE id=?", (channel_id,))
        rules = json.loads(target["rules"]) if target else {}
        if not target or not rules.get("sequential") or rules.get("franchise"):
            raise HTTPException(409, "Это не канал из сериалов")
        full = [list(p) for p in (rules.get("season_order") or [])]

        def last_episode(category, season):
            row = db.one("SELECT id FROM films WHERE category=? AND season=? AND missing=0 ORDER BY COALESCE(episode,0) DESC,id DESC LIMIT 1", (category, season))
            return row["id"] if row else None

        anchor = None
        first_season = next((i["season"] for i in body.items if isinstance(i.get("season"), list) and len(i["season"]) == 2), None)
        if first_season is not None and [first_season[0], int(first_season[1])] in full:
            at = full.index([first_season[0], int(first_season[1])])
            # фильм перед первым из добавленных сезонов стоит после сезона, который идёт перед ним в общем порядке
            lead = last_episode(*full[at - 1]) if at > 0 else 0
        else:
            lead = 0
        anchor = lead
        placed = 0
        with db.write() as conn:
            start = conn.execute("SELECT COALESCE(MAX(position),0) FROM channel_films WHERE channel=?", (channel_id,)).fetchone()[0]
            for item in body.items:
                if isinstance(item.get("season"), list) and len(item["season"]) == 2:
                    try:
                        found = last_episode(item["season"][0], int(item["season"][1]))
                    except (TypeError, ValueError):
                        found = None
                    if found:
                        anchor = found
                    continue
                try:
                    film_id = int(item.get("film"))
                except (TypeError, ValueError):
                    continue
                if not conn.execute("SELECT 1 FROM films WHERE id=? AND missing=0", (film_id,)).fetchone():
                    continue
                start += 1
                conn.execute("DELETE FROM channel_films WHERE channel=? AND film_id=?", (channel_id, film_id))
                conn.execute("INSERT INTO channel_films(channel,film_id,position,after_film) VALUES(?,?,?,?)", (channel_id, film_id, start, anchor))
                anchor = film_id
                placed += 1
            queue.invalidate_auto(channel_id, conn, "фильмы вставлены между сезонами")
        refresh_epg()
        return {"id": channel_id, "films": placed}

    class ManualInput(BaseModel):
        keep: bool = True   # True: фильмы, которые канал берёт сейчас по правилам, остаются в его списке

    @api.post("/channels/{channel_id}/manual")
    def channel_to_manual(channel_id: str, body: ManualInput):
        """Канал «по правилам» → канал со своим списком фильмов (как франшизы): только добавленные вами фильмы, по порядку и по кругу."""
        record = channel(channel_id)
        rules = json.loads(record["rules"])
        if rules.get("franchise"):
            raise HTTPException(409, "Канал уже работает по своему списку")
        if rules.get("sequential"):
            raise HTTPException(409, "Канал из сериалов нельзя перевести на список фильмов")
        with db.write() as conn:
            kept = 0
            if body.keep:
                pool = Schedule.pool(conn, channel_id, rules)
                ids = [row["id"] for row in pool]
                rows = conn.execute("SELECT id FROM films WHERE id IN (SELECT value FROM json_each(?)) ORDER BY COALESCE(year,9999),folded_title,id",
                                    (json.dumps(ids),)).fetchall() if ids else []
                start = conn.execute("SELECT COALESCE(MAX(position),0) FROM channel_films WHERE channel=?", (channel_id,)).fetchone()[0]
                for row in rows:
                    start += 1
                    kept += conn.execute("INSERT OR IGNORE INTO channel_films(channel,film_id,position) VALUES(?,?,?)", (channel_id, row["id"], start)).rowcount
            rules.update({"franchise": True, "manual_only": True, "sequential": True, "shuffle": False, "categories": []})
            conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False), channel_id))
            queue.invalidate_auto(channel_id, conn, "канал переведён на свой список")
        refresh_epg()
        return {"id": channel_id, "kept": kept}

    # ---- Франшизы: фильмы с продолжениями из каталога одним каналом, по годам, по кругу ----
    class FranchiseChannel(BaseModel):
        film_ids: list[int] = Field(default_factory=list, max_length=5000)
        groups: list[list[int]] = Field(default_factory=list, max_length=2000)  # франшиза за франшизой; внутри каждой — по годам
        name: str = Field(default="", max_length=120)
        start: bool = True
        shuffle: bool = False   # True: канал играет вперемешку (каждый фильм раз за круг), иначе по порядку списка
        ordered: bool = False   # True: порядок film_ids задан вручную — не сортировать по годам
        replace: bool = False   # True: список канала становится ровно таким (с этим порядком); убранные из списка уходят из канала

    def franchise_channels():
        found = []
        for row in db.all("SELECT id,name,rules FROM channels ORDER BY position,id"):
            if json.loads(row["rules"]).get("franchise"):
                found.append({"id": row["id"], "name": row["name"]})
        return found

    @api.get("/franchise/channels")
    def franchise_channel_list():
        return franchise_channels()

    @api.get("/franchise/channel/{channel_id}/films")
    def franchise_channel_films(channel_id: str):
        """Фильмы канала франшиз в его порядке (чтобы расставить новые фильмы среди уже имеющихся)."""
        row = db.one("SELECT rules FROM channels WHERE id=?", (channel_id,))
        if not row or not json.loads(row["rules"]).get("franchise"):
            raise HTTPException(404, "Канал франшиз не найден")
        rows = db.all("""SELECT f.id,f.title,f.year,f.minutes,f.category,f.missing FROM channel_films c JOIN films f ON f.id=c.film_id
                         WHERE c.channel=? ORDER BY c.position,f.folded_title""", (channel_id,))
        return [{"id": r["id"], "title": r["title"], "year": r["year"], "minutes": r["minutes"], "category": r["category"],
                 "missing": bool(r["missing"])} for r in rows]

    @api.get("/franchise/search")
    def franchise_search(q: str = Query(min_length=2, max_length=100)):
        """Фильмы каталога по части названия (часть франшизы): по годам, чтобы отметить нужные части."""
        rows = [r for r in catalog_query(db, q=q.strip(), limit=300) if r["suitable"] != 0 and not r["missing"]]
        rows.sort(key=lambda r: (r["year"] or 9999, r["title"]))
        return {"films": [{"id": r["id"], "title": r["title"], "year": r["year"], "minutes": r["minutes"],
                           "category": r["category"], "rating": r["rating_imdb"] or r["rating_kp"],
                           "actors": r["actors"], "director": r["director"], "genres": r["genres"],
                           "rating_imdb": r["rating_imdb"], "rating_kp": r["rating_kp"]} for r in rows],
                "channels": franchise_channels()}

    @api.post("/franchise/channel", status_code=201)
    def franchise_make_channel(body: FranchiseChannel):
        """Добавляет выбранные фильмы в канал франшиз (создаёт канал при первом разе). Порядок — по годам, потом по кругу."""
        films, seen = [], set()
        for group in (body.groups or [body.film_ids]):
            part = []
            for film_id in dict.fromkeys(group):
                if body.replace:  # свой список целиком: уже стоящие в канале фильмы не отбрасываем, даже если они сейчас недоступны
                    row = db.one("SELECT id,year,title FROM films WHERE id=? AND series IS NULL", (film_id,))
                else:
                    row = db.one("SELECT id,year,title FROM films WHERE id=? AND missing=0 AND series IS NULL AND COALESCE(suitable,1)=1", (film_id,))
                if row and row["id"] not in seen:
                    seen.add(row["id"])
                    part.append(row)
            if not body.ordered:
                part.sort(key=lambda r: (r["year"] or 9999, r["title"]))
            films.extend(part)
        if not films:
            raise HTTPException(422, "Выберите хотя бы один доступный фильм")
        name = (body.name.strip() or "miptv Кинофраншизы")[:120]
        existing = next((c for c in franchise_channels() if c["name"].casefold() == name.casefold()), None)
        created = existing is None
        if created:
            base_id, number = series_tools.slugify(name), 1
            channel_id = base_id
            while name_taken(channel_id, None):
                number += 1
                channel_id = f"{base_id}-{number}"
        else:
            channel_id = existing["id"]
        added = 0
        with db.write() as conn:
            if created:
                position = (conn.execute("SELECT coalesce(max(position),0) FROM channels").fetchone()[0] or 0) + 10
                add_preset(conn, channel_id, name, preset_rules("", {"franchise": True, "manual_only": True, "sequential": not body.shuffle,
                                                                     "shuffle": body.shuffle, "categories": []}), position)
            if body.replace and not created:
                conn.execute("DELETE FROM channel_films WHERE channel=?", (channel_id,))
            start = conn.execute("SELECT COALESCE(MAX(position),0) FROM channel_films WHERE channel=?", (channel_id,)).fetchone()[0]
            for film in films:
                start += 1
                added += conn.execute("INSERT OR IGNORE INTO channel_films(channel,film_id,position) VALUES(?,?,?)",
                                      (channel_id, film["id"], start)).rowcount
            queue.invalidate_auto(channel_id, conn, "изменён список фильмов канала")
        if body.start:
            engine.control(channel_id, "start")
        refresh_epg()
        total = db.one("SELECT count(*) AS n FROM channel_films WHERE channel=?", (channel_id,))["n"]
        return {"id": channel_id, "created": created, "added": added, "films": len(films), "total": total}

    router.include_router(api)
    try:
        apply_proxy()
        apply_bandwidth()  # лимит скорости сбора EPG действует сразу после запуска
    except Exception:  # noqa: BLE001
        pass
    return router, require
