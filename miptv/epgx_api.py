"""HTTP: публичная раздача нарезанного EPG (/epgx/...), сайт просмотра (/epgx/view/...) и управление из панели (/api/admin/epgx)."""
import gzip
import hashlib
import html
import json
from datetime import datetime
from email.utils import formatdate, parsedate_to_datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from .extepg import zone
from .viewers import base_url

CACHE = "public, max-age=300, must-revalidate"
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Expose-Headers": "ETag, Last-Modified"}
PAGE = 200
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")

STYLE = """body{font:15px/1.45 system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#10151c;color:#e6ebf2}
main{max-width:980px;margin:0 auto;padding:18px 14px 40px}a{color:#7cc4ff;text-decoration:none}a:hover{text-decoration:underline}
h1{font-size:22px;margin:6px 0 14px}h2{font-size:17px;margin:22px 0 8px;color:#9fb0c4}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #243040;vertical-align:top}
th{color:#9fb0c4;font-weight:600;font-size:13px}.dim{color:#8697ab}.ico{width:34px;height:34px;object-fit:contain;background:#1b2430;border-radius:6px}
code{background:#1b2430;padding:1px 6px;border-radius:5px;font-size:13px}.bar{margin:10px 0}input{background:#1b2430;border:1px solid #2c3a4d;color:#e6ebf2;border-radius:8px;padding:7px 10px}
button{background:#2b7de9;border:0;color:#fff;border-radius:8px;padding:7px 14px;cursor:pointer}.t{white-space:nowrap;color:#9fb0c4}"""


class SourceInput(BaseModel):
    id: str = Field(max_length=64)
    enabled: bool


class BulkInput(BaseModel):
    enabled: bool


class RunInput(BaseModel):
    id: str | None = Field(default=None, max_length=64)


def make_etag(path_stat):
    return '"%x-%x"' % (path_stat.st_mtime_ns, path_stat.st_size)


def conditional(request, etag, modified):
    """304, если у плеера уже есть эта версия (If-None-Match или If-Modified-Since)."""
    match = request.headers.get("if-none-match")
    if match:
        return etag in [part.strip().removeprefix("W/") for part in match.split(",")] or match.strip() == "*"
    since = request.headers.get("if-modified-since")
    if since:
        try:
            return int(modified) <= int(parsedate_to_datetime(since).timestamp())
        except (TypeError, ValueError):
            return False
    return False


def send_packed(request, body_gz, etag, modified, media="application/json; charset=utf-8"):
    """Отдаёт готовый gzip как есть (Content-Encoding: gzip) или распаковывает для клиента без gzip."""
    accepts = "gzip" in request.headers.get("accept-encoding", "").lower()
    tag = etag if accepts else etag[:-1] + '-i"'
    headers = {**CORS, "Cache-Control": CACHE, "ETag": tag, "Last-Modified": formatdate(modified, usegmt=True), "Vary": "Accept-Encoding"}
    if conditional(request, tag, modified):
        return Response(status_code=304, headers=headers)
    if accepts:
        headers["Content-Encoding"] = "gzip"
        return Response(body_gz, media_type=media, headers=headers)
    return Response(gzip.decompress(body_gz), media_type=media, headers=headers)


def epgx_router(services, require):
    router = APIRouter(prefix="/api/admin/epgx", dependencies=[Depends(require)])
    epgx, cfg = services.epgx, services.config

    @router.get("/state")
    def state(request: Request):
        return epgx.summary(base_url(cfg, request))

    @router.put("/source")
    def source(body: SourceInput, request: Request):
        try:
            epgx.set_enabled(body.id, body.enabled)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return epgx.summary(base_url(cfg, request))

    @router.post("/sources/bulk")
    def bulk(body: BulkInput, request: Request):
        """Включить или выключить сразу все источники (включаются только те, у кого есть исходный файл)."""
        changed = epgx.set_enabled_many(body.enabled)
        return {**epgx.summary(base_url(cfg, request)), "changed": changed}

    @router.post("/run")
    def run(body: RunInput, request: Request):
        if body.id is not None and body.id not in {s["id"] for s in epgx.sources()}:
            raise HTTPException(422, "Неизвестный источник")
        if not epgx.run(only=body.id, force=True):
            raise HTTPException(409, "Нарезка уже идёт, подождите")
        return epgx.summary(base_url(cfg, request))

    return router


def public_routes(services):
    router = APIRouter()
    epgx, cfg = services.epgx, services.config

    def serve_file(request, path):
        if path is None:
            return Response(status_code=404, headers=CORS)
        for attempt in range(2):
            with epgx.swap_lock:
                try:
                    info, body = path.stat(), path.read_bytes()
                    break
                except OSError:
                    info = None
            if attempt == 0:
                from time import sleep
                sleep(0.05)
        if info is None:
            return Response(status_code=404, headers=CORS)
        return send_packed(request, body, make_etag(info), info.st_mtime)

    @router.api_route("/epgx/index.json", methods=["GET", "HEAD"])
    def index(request: Request):
        raw = json.dumps(epgx.index(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = '"' + hashlib.sha1(raw).hexdigest()[:16] + '"'
        rows = epgx.index()
        modified = max([r["updated"] for r in rows], default=0)
        return send_packed(request, gzip.compress(raw, 6, mtime=0), etag, modified)

    @router.api_route("/epgx/{source}/channels.json", methods=["GET", "HEAD"])
    def channels(source: str, request: Request):
        return serve_file(request, epgx.public_path(source, "channels.json.gz"))

    @router.api_route("/epgx/{source}/epg/{channel_id:path}", methods=["GET", "HEAD"])
    def channel(source: str, channel_id: str, request: Request):
        if not channel_id.endswith(".json"):
            return Response(status_code=404, headers=CORS)
        return serve_file(request, epgx.channel_file(source, channel_id[:-5]))

    # ---------- сайт просмотра ----------
    def page(title, body):
        text = ("<!doctype html><html lang=ru><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                f"<title>{html.escape(title)}</title><link rel=stylesheet href='/epgx/view/style.css'></head><body><main>"
                f"<div class=dim><a href='/epgx/view/'>Все источники</a></div><h1>{html.escape(title)}</h1>{body}</main></body></html>")
        return HTMLResponse(text, headers={"Cache-Control": "no-cache"})

    def stamp(value, tz, fmt="%d.%m.%Y %H:%M"):
        return datetime.fromtimestamp(value, tz).strftime(fmt) if value else "—"

    def size(value):
        value = float(value or 0)
        for unit in ("Б", "КБ", "МБ", "ГБ"):
            if value < 1024 or unit == "ГБ":
                return ("%.0f %s" if unit == "Б" else "%.1f %s") % (value, unit)
            value /= 1024

    @router.get("/epgx/view/style.css")
    def style():
        return Response(STYLE, media_type="text/css; charset=utf-8", headers={"Cache-Control": "public, max-age=3600"})

    @router.get("/epgx/view")
    @router.get("/epgx/view/")
    def view_sources():
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        rows = "".join(
            f"<tr><td><a href='/epgx/view/{html.escape(r['id'])}/'>{html.escape(r['name'])}</a><div class=dim><code>{html.escape(r['id'])}</code></div></td>"
            f"<td class=t>{stamp(r['updated'], tz)}</td><td>{r['channels']}</td><td class=t>{size(r['size'])}</td></tr>" for r in epgx.index())
        body = ("<table><tr><th>Источник</th><th>Обновлён</th><th>Каналов</th><th>Размер файла</th></tr>" + rows + "</table>"
                if rows else "<p class=dim>Пока нет подключённых источников.</p>")
        return page("EPG для плеера", body + "<p class=dim>Машинный список: <a href='/epgx/index.json'>/epgx/index.json</a></p>")

    @router.get("/epgx/view/{source}")
    @router.get("/epgx/view/{source}/")
    def view_source(source: str, q: str = "", p: int = 1):
        path = epgx.public_path(source, "channels.json.gz")
        if path is None or not path.is_file():
            return HTMLResponse("Источник не найден", status_code=404)
        data = epgx.read_json(path)
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        needle = q.strip().lower()
        items = [c for c in data["channels"] if not needle or needle in c["id"].lower() or any(needle in n.lower() for n in c["names"])]
        pages = max(1, -(-len(items) // PAGE))
        p = min(max(p, 1), pages)
        rows = []
        for c in items[(p - 1) * PAGE:p * PAGE]:
            icon = f"<img class=ico loading=lazy src='{html.escape(c['icon'], quote=True)}' alt=''>" if c["icon"].startswith(("http://", "https://")) else ""
            link = f"/epgx/view/{html.escape(source)}/{html.escape(quote(c['id'], safe=''))}"
            rows.append(f"<tr><td>{icon}</td><td>{html.escape(', '.join(c['names']))}</td><td><code>{html.escape(c['id'])}</code></td>"
                        f"<td class=t>{stamp(c['last'], tz)}</td><td><a href='{link}'>программа</a></td></tr>")
        nav = []
        if p > 1:
            nav.append(f"<a href='?q={html.escape(quote(q))}&p={p - 1}'>← назад</a>")
        nav.append(f"страница {p} из {pages}")
        if p < pages:
            nav.append(f"<a href='?q={html.escape(quote(q))}&p={p + 1}'>вперёд →</a>")
        form = f"<form class=bar><input name=q value='{html.escape(q, quote=True)}' placeholder='Поиск по названию или id'> <button>Найти</button></form>"
        head = (f"<p class=dim>Обновлён {stamp(data['updated'], tz)} · каналов {len(items)} · "
                f"<a href='/epgx/{html.escape(source)}/channels.json'>channels.json</a></p>")
        return page(epgx_name(source), head + form + "<table><tr><th></th><th>Названия</th><th>id</th><th>Программа до</th><th></th></tr>"
                    + "".join(rows) + "</table><p class=bar>" + " · ".join(nav) + "</p>")

    @router.get("/epgx/view/{source}/{channel_id:path}")
    def view_channel(source: str, channel_id: str):
        path = epgx.channel_file(source, channel_id)
        if path is None or not path.is_file():
            return HTMLResponse("Канал не найден", status_code=404)
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        data = epgx.read_json(path)["epg_data"]
        days, rows = None, []
        for item in data:
            moment = datetime.fromtimestamp(item["time"], tz)
            day = moment.strftime("%d.%m.%Y") + ", " + WEEKDAYS[moment.weekday()]
            if day != days:
                days = day
                rows.append(f"<tr><th colspan=4>{html.escape(day)}</th></tr>")
            minutes = max(0, round((item["time_to"] - item["time"]) / 60))
            rows.append(f"<tr><td class=t>{stamp(item['time'], tz, '%H:%M')}</td><td class=t>{minutes} мин</td>"
                        f"<td>{html.escape(item['name'])}</td><td class=dim>{html.escape(item['descr'])}</td></tr>")
        body = (f"<p class=dim>Источник: <a href='/epgx/view/{html.escape(source)}/'>{html.escape(epgx_name(source))}</a> · id <code>{html.escape(channel_id)}</code> · "
                f"передач {len(data)} · <a href='/epgx/{html.escape(source)}/epg/{html.escape(quote(channel_id, safe=''))}.json'>JSON</a></p>"
                + ("<table><tr><th>Время</th><th>Длит.</th><th>Название</th><th>Описание</th></tr>" + "".join(rows) + "</table>" if rows
                   else "<p class=dim>Программы нет.</p>"))
        return page(channel_id, body)

    def epgx_name(source):
        return next((s["name"] for s in epgx.sources() if s["id"] == source), source)

    return router
