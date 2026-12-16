"""HTTP: публичная раздача нарезанного EPG (/epgx/...), сайт просмотра (/epgx/view/...) и управление из панели (/api/admin/epgx)."""
import gzip
import hashlib
import html
import json
from pathlib import Path
from datetime import datetime
from email.utils import formatdate, parsedate_to_datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .epgabc import KEY as ABC_KEY, bucket, order as abc_order
from .extepg import zone
from .viewers import base_url

CACHE = "public, max-age=300, must-revalidate"
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Expose-Headers": "ETag, Last-Modified"}
PRIORITY_SOURCES = ("stalker-all", "mlist", "iptvx")
PAGE = 200
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")

EDIT_JS = r"""(function () {
  var csrf = null;
  function api(path, body) {
    var run = function () {
      return fetch('/api/admin' + path, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify(body)})
        .then(function (r) { if (!r.ok) return r.json().then(function (j) { throw new Error(j.detail || 'Ошибка'); }); return r.json(); });
    };
    if (csrf) return run();
    return fetch('/api/admin/session', {credentials: 'same-origin'}).then(function (r) { if (!r.ok) throw new Error('Войдите в панель'); return r.json(); })
      .then(function (j) { csrf = j.csrf; return run(); });
  }
  function note(box, text, bad) { var n = box.querySelector('.enote'); n.textContent = text; n.className = 'enote' + (bad ? ' bad' : ''); }
  function build(host) {
    var key = host.dataset.key, names = JSON.parse(host.dataset.names || '[]');
    var box = document.createElement('div'); box.className = 'editor';
    var idRow = document.createElement('div'); idRow.className = 'erow';
    var idIn = document.createElement('input'); idIn.value = host.dataset.id; idIn.size = 26;
    var idBtn = document.createElement('button'); idBtn.textContent = 'Сохранить ID';
    idRow.append('EPG ID: ', idIn, idBtn);
    var list = document.createElement('div'); list.className = 'enames';
    var addRow = document.createElement('div'); addRow.className = 'erow';
    var addIn = document.createElement('input'); addIn.placeholder = 'Добавить название'; addIn.size = 26;
    var addBtn = document.createElement('button'); addBtn.textContent = '+ название';
    var resetBtn = document.createElement('button'); resetBtn.textContent = 'Сбросить правки';
    addRow.append(addIn, addBtn, resetBtn);
    var n = document.createElement('div'); n.className = 'enote';
    box.append(idRow, list, addRow, n);
    var saved = 'Сохранено. Список пересобирается в фоне (1–3 минуты), обновите страницу позже.';
    function paint() {
      list.textContent = '';
      names.forEach(function (name) {
        var chip = document.createElement('span'); chip.className = 'ename'; chip.append(name);
        var x = document.createElement('button'); x.textContent = '✕'; x.title = 'Убрать это название';
        x.onclick = function () { api('/epgx/player/edit', {key: key, drop: [name]}).then(function () { names = names.filter(function (v) { return v !== name; }); paint(); note(box, saved); }).catch(function (e) { note(box, e.message, true); }); };
        chip.append(x); list.append(chip);
      });
    }
    idBtn.onclick = function () { api('/epgx/player/edit', {key: key, new_id: idIn.value.trim()}).then(function () { note(box, saved); }).catch(function (e) { note(box, e.message, true); }); };
    addBtn.onclick = function () { var v = addIn.value.trim(); if (!v) return; api('/epgx/player/edit', {key: key, add: [v]}).then(function () { names.push(v); addIn.value = ''; paint(); note(box, saved); }).catch(function (e) { note(box, e.message, true); }); };
    resetBtn.onclick = function () { api('/epgx/player/reset', {key: key}).then(function () { note(box, saved); }).catch(function (e) { note(box, e.message, true); }); };
    paint();
    return box;
  }
  document.querySelectorAll('.editbox').forEach(function (h) { h.append(build(h)); });
  document.querySelectorAll('tr[data-key]').forEach(function (tr) {
    var cell = tr.children[1], btn = document.createElement('button'); btn.className = 'editbtn'; btn.textContent = '✎'; btn.title = 'Править ID и названия';
    var open = null;
    btn.onclick = function () {
      if (open) { open.remove(); open = null; return; }
      open = document.createElement('tr'); var td = document.createElement('td'); td.colSpan = 4; td.append(build(tr)); open.append(td); tr.after(open);
    };
    cell.prepend(btn, ' ');
  });
})();
"""

STYLE = """body{font:15px/1.45 system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#10151c;color:#e6ebf2}
main{max-width:980px;margin:0 auto;padding:18px 14px 40px}a{color:#7cc4ff;text-decoration:none}a:hover{text-decoration:underline}
h1{font-size:22px;margin:6px 0 14px}h2{font-size:17px;margin:22px 0 8px;color:#9fb0c4}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #243040;vertical-align:top}
th{color:#9fb0c4;font-weight:600;font-size:13px}.dim{color:#8697ab}.ico{width:34px;height:34px;object-fit:contain;background:#1b2430;border-radius:6px}
code{background:#1b2430;padding:1px 6px;border-radius:5px;font-size:13px}.bar{margin:10px 0}input{background:#1b2430;border:1px solid #2c3a4d;color:#e6ebf2;border-radius:8px;padding:7px 10px}
button{background:#2b7de9;border:0;color:#fff;border-radius:8px;padding:7px 14px;cursor:pointer}.t{white-space:nowrap;color:#9fb0c4}
.chips{display:grid;grid-template-columns:repeat(auto-fill,minmax(112px,1fr));gap:8px;margin:8px 0 18px}
.chip{background:#16202c;border:1px solid #243040;border-radius:12px;padding:8px 10px;display:grid;gap:2px;justify-items:start}
.chip.on{border-color:#2b7de9;background:#1a2a40}.chip .big{font-size:22px;font-weight:700}.chip .files{font-size:12px}
.nm{font-weight:600}.alt{color:#8fa0b5;font-size:13px;margin-top:2px}.alt i{color:#4b5a6c;font-style:normal}.src{display:inline-block;font-size:11px;padding:0 6px;border-radius:9px;margin:2px 3px 0 0;background:#1d2733;color:#9fb3c8}.s-stalker-all{background:#1c3a2c;color:#7fe0a8}.s-mlist{background:#2a2a4a;color:#a9a9ff}.s-panel{background:#4a3a1c;color:#ffcf7f}
table.all td:first-child{width:44px}
.admin{background:#1c2d1f;border:1px solid #2f5a38;color:#9fe3ae;padding:7px 10px;border-radius:9px;font-size:13px}.editbtn{padding:0 7px;font-size:13px;margin-right:4px}.editor{background:#16202c;border:1px solid #2c3a4d;border-radius:10px;padding:8px 10px;display:grid;gap:7px}.erow{display:flex;gap:6px;flex-wrap:wrap;align-items:center}.enames{display:flex;flex-wrap:wrap;gap:5px}.ename{background:#1d2733;border-radius:999px;padding:1px 3px 1px 9px;font-size:13px}.ename button{background:transparent;color:#f87171;padding:0 6px}.enote{font-size:12px;color:#9fb0c4}.enote.bad{color:#f87171}"""


class SourceInput(BaseModel):
    id: str = Field(max_length=64)
    enabled: bool


class BulkInput(BaseModel):
    enabled: bool
    prefix: str | None = Field(default=None, max_length=32)


class DecideInput(BaseModel):
    stalker: str = Field(min_length=1, max_length=300)
    target: str = Field("", max_length=300)


class EditInput(BaseModel):
    key: str = Field(min_length=1, max_length=300)
    new_id: str | None = Field(None, max_length=200)
    add: list[str] = Field(default_factory=list, max_length=20)
    drop: list[str] = Field(default_factory=list, max_length=20)


class ScheduleInput(BaseModel):
    id: str = Field(max_length=64)
    mode: str = Field(max_length=10)
    times: list[str] = Field(default_factory=list, max_length=6)


class RunInput(BaseModel):
    id: str | None = Field(default=None, max_length=64)
    prefix: str | None = Field(default=None, max_length=32)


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
        ids = {x["id"] for x in epgx.sources() if x["id"].startswith(tuple(body.prefix.split(",")))} if body.prefix else None
        changed = epgx.set_enabled_many(body.enabled, ids)
        return {**epgx.summary(base_url(cfg, request)), "changed": changed}

    @router.post("/run")
    def run(body: RunInput, request: Request):
        if body.id is not None and body.id not in {s["id"] for s in epgx.sources()}:
            raise HTTPException(422, "Неизвестный источник")
        only = body.id
        if body.prefix:
            only = {x["id"] for x in epgx.sources() if x["id"].startswith(tuple(body.prefix.split(","))) and epgx.enabled(x["id"])}
            if not only:
                raise HTTPException(422, "В группе нет включённых источников")
        if not epgx.run(only=only, force=True):
            raise HTTPException(409, "Нарезка уже идёт, подождите")
        return epgx.summary(base_url(cfg, request))

    @router.get("/player")
    def player_state():
        return services.playerlist.status()

    @router.post("/player/rebuild")
    def player_rebuild():
        services.playerlist.build_async(force=True)
        return services.playerlist.status() | {"running": True}

    @router.get("/player/channels")
    def player_channels(q: str = "", only: str = "", p: int = 1):
        return services.playerlist.find(q, only, p)

    @router.get("/player/doubts")
    def player_doubts():
        data = services.playerlist.data() or {}
        return {"doubts": data.get("doubts", [])}

    @router.post("/player/decide")
    def player_decide(body: DecideInput):
        services.playerlist.decide(body.stalker, body.target)
        return {"ok": True}

    @router.post("/player/edit")
    def player_edit(body: EditInput):
        services.playerlist.edit(body.key, body.new_id, body.add, body.drop)
        return {"ok": True}

    @router.post("/player/reset")
    def player_reset(body: EditInput):
        services.playerlist.reset(body.key)
        return {"ok": True}

    @router.put("/schedule")
    def schedule(body: ScheduleInput, request: Request):
        try:
            epgx.set_schedule(body.id, body.mode, body.times)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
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

    # ---------- EPG Player: единый список каналов (до общих маршрутов {source}) ----------
    plist = services.playerlist
    ALL_PER_PAGE = 60

    @router.api_route("/epgx/all/channels.json", methods=["GET", "HEAD"])
    def all_channels(request: Request):
        if not plist.path.is_file():
            return Response(status_code=404, headers=CORS)
        info = plist.path.stat()
        return send_packed(request, plist.path.read_bytes(), make_etag(info), info.st_mtime)

    def is_admin(request):
        try:
            services.sessions.get("admin", request.cookies.get("miptv_admin"))
            return True
        except HTTPException:
            return False

    @router.get("/epgx/view/edit.js")
    def edit_js():
        return Response(EDIT_JS, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "no-cache"})

    WHY = {"": "", "по ID": "по ID", "по названию": "по названию", "решение": "по вашему решению", "нет в IPTVX": "нет в IPTVX"}

    @router.get("/epgx/view/all")
    @router.get("/epgx/view/all/")
    def view_all(request: Request, q: str = "", p: int = 1, only: str = ""):
        admin = is_admin(request)
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        data = plist.data()
        if not data:
            return page("EPG Player — все каналы", "<p>Список ещё не собран. Он появится после нарезки IPTVX и «EPG сталкер портала отдельно» "
                        "(панель → EPG Player → «Собрать список»).</p>")
        found = plist.find(q, only, p, ALL_PER_PAGE)
        out = []
        for r in found["rows"]:
            icon = f"<img class=ico loading=lazy src='{html.escape(r['icon'], quote=True)}' alt=''>" if r["icon"].startswith(("http://", "https://")) else ""
            link = f"/epgx/view/all/{html.escape(quote(r['id'], safe=''))}"
            main, rest = r["names"][0], r["names"][1:]
            chips = []
            if r["iptvx"]:
                chips.append("<span class='src s-iptvx'>IPTVX</span>")
            if r["stalker"]:
                chips.append("<span class='src s-stalker-all'>Stalker</span>")
            else:
                chips.append("<span class='src s-none'>нет в Stalker</span>")
            if not r["iptvx"]:
                chips.append("<span class='src s-none'>нет в IPTVX</span>")
            if r["panel"]:
                chips.append("<span class='src s-panel'>кинозал</span>")
            marks = (f" data-key='{html.escape(r['key'], quote=True)}' data-id='{html.escape(r['id'], quote=True)}' "
                     f"data-names='{html.escape(json.dumps(r['names'], ensure_ascii=False), quote=True)}'") if admin else ""
            out.append(f"<tr{marks}><td>{icon}</td><td><a class=nm href='{link}'>{html.escape(main)}</a>"
                       + (f"<div class=alt>{' <i>·</i> '.join(html.escape(n) for n in rest)}</div>" if rest else "")
                       + f"</td><td><code>{html.escape(r['id'])}</code><div>{''.join(chips)}</div></td><td class=t>{stamp(r['last'], tz)}</td></tr>")
        keep = f"q={html.escape(quote(q))}&only={html.escape(only)}"
        nav = []
        if found["page"] > 1:
            nav.append(f"<a href='?{keep}&p={found['page'] - 1}'>← назад</a>")
        nav.append(f"страница {found['page']} из {found['pages']}")
        if found["page"] < found["pages"]:
            nav.append(f"<a href='?{keep}&p={found['page'] + 1}'>вперёд →</a>")
        st = data["stats"]
        filters = " · ".join(f"<a href='?only={k}'>{t}</a>" for k, t in (("", "все"), ("iptvx", "есть в IPTVX"), ("both", "и в IPTVX, и в Stalker"),
                                                                       ("stalker", "только Stalker"), ("cinema", "кинозалы ShowTime")))
        head = (f"<p class=dim>Собран {stamp(data['updated'], tz)} · каналов {st['total']} (из IPTVX {st['iptvx']}, из них с программой Stalker {st['stalker_linked']}; "
                f"только в Stalker {st['only_stalker']}; кинозалов {st['cinemas']}; сомнений {st['doubts']}) · "
                f"<a href='/epgx/all/channels.json'>channels.json</a> · <a href='/epgx/file/player.xml.gz'>player.xml.gz</a> · <a href='/epgx/view/player/'>нарезка по каналам</a></p>"
                f"<p class=dim>ID — как в IPTVX лайт; у каналов, которых там нет, — ID из Stalker. В строке — все названия канала. Программа берётся из Stalker портала. "
                f"Показано {found['total']}. Фильтр: {filters}</p>")
        form = (f"<form class=bar><input type=hidden name=only value='{html.escape(only)}'><input name=q value='{html.escape(q, quote=True)}' size=40 "
                "placeholder='Поиск по любому названию или ID'> <button>Найти</button></form>")
        banner = (f"<p class=admin>✎ Вы вошли в панель: рядом с каналами доступно редактирование (ID и названия). "
                  f"Сомнений: {st['doubts']} — <a href='/admin/#epg/playerlist'>проверить в панели</a></p>") if admin else ""
        return page("EPG Player — все каналы", banner + head + form + "<table class=all><tr><th></th><th>Канал и все его названия</th><th>EPG ID</th><th>Программа до</th></tr>"
                    + "".join(out) + "</table><p class=bar>" + " · ".join(nav) + "</p>", admin=admin)

    @router.get("/epgx/view/all/{channel_id:path}")
    def view_all_channel(request: Request, channel_id: str):
        admin = is_admin(request)
        data = plist.data() or {"channels": []}
        row = next((r for r in data["channels"] if r["id"] == channel_id), None)
        if row is None:
            return HTMLResponse("Канал не найден", status_code=404)
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        path, label_src = None, ""
        for source, cid, label in (("player", row["id"], "EPG Player"), ("stalker-all", row["prog"], "Stalker портал"), ("iptvx", row["iptvx"], "IPTVX")):
            if cid:
                candidate = epgx.channel_file(source, cid)
                if candidate is not None and candidate.is_file():
                    path, label_src = candidate, label
                    break
        items = epgx.read_json(path)["epg_data"] if path else []
        days, rows = None, []
        for item in items:
            moment = datetime.fromtimestamp(item["time"], tz)
            day = moment.strftime("%d.%m.%Y") + ", " + WEEKDAYS[moment.weekday()]
            if day != days:
                days = day
                rows.append(f"<tr><th colspan=4>{html.escape(day)}</th></tr>")
            minutes = max(0, round((item["time_to"] - item["time"]) / 60))
            rows.append(f"<tr><td class=t>{stamp(item['time'], tz, '%H:%M')}</td><td class=t>{minutes} мин</td>"
                        f"<td>{html.escape(item['name'])}</td><td class=dim>{html.escape(item['descr'])}</td></tr>")
        srcs = []
        if row["iptvx"]:
            meta = epgx.meta("iptvx") or {}
            srcs.append(f"<tr><td>IPTVX лайт</td><td><code>{html.escape(row['iptvx'])}</code></td><td class=t>{stamp(meta.get('updated'), tz)}</td>"
                        f"<td><a href='/epgx/view/iptvx/{html.escape(quote(row['iptvx'], safe=''))}'>программа</a></td></tr>")
        for sid in row["stalker"]:
            meta = epgx.meta("stalker-all") or {}
            mark = " <b>(используется)</b>" if sid == row["prog"] else ""
            srcs.append(f"<tr><td>Stalker портал{mark}</td><td><code>{html.escape(sid)}</code></td><td class=t>{stamp(meta.get('updated'), tz)}</td>"
                        f"<td><a href='/epgx/view/stalker-all/{html.escape(quote(sid, safe=''))}'>программа</a></td></tr>")
        names = "".join(f"<li>{html.escape(n)}</li>" for n in row["names"])
        icon = (f"<p><img class=ico loading=lazy src='{html.escape(row['icon'], quote=True)}' alt=''></p>"
                if row["icon"].startswith(("http://", "https://")) else "")
        body = (icon + f"<p class=dim><a href='/epgx/view/all/'>← весь список</a> · EPG ID <code>{html.escape(row['id'])}</code>"
                + (" · нет в IPTVX" if not row["iptvx"] else "") + (" · нет в Stalker" if not row["stalker"] else "")
                + f" · программа до <b>{stamp(row['last'], tz)}</b></p><h2>Все названия</h2><ul>{names}</ul>"
                "<h2>Откуда канал</h2><table><tr><th>Источник</th><th>ID в источнике</th><th>Источник нарезан</th><th></th></tr>" + "".join(srcs) + "</table>"
                + (f"<h2>Телепрограмма</h2><p class=dim>Из «{label_src}» · передач {len(items)}</p>"
                   "<table><tr><th>Время</th><th>Длит.</th><th>Название</th><th>Описание</th></tr>" + "".join(rows) + "</table>" if rows
                   else "<h2>Телепрограмма</h2><p class=dim>Программы нет: источники ещё не нарезаны или в них пусто.</p>"))
        if admin:
            body = (f"<p class=admin>✎ Вы вошли в панель — канал можно править:</p><div class=editbox data-key='{html.escape(row['key'], quote=True)}' "
                    f"data-id='{html.escape(row['id'], quote=True)}' data-names='{html.escape(json.dumps(row['names'], ensure_ascii=False), quote=True)}'></div>") + body
        return page(row["names"][0], body, admin=admin)

    @router.api_route("/epgx/index.json", methods=["GET", "HEAD"])
    def index(request: Request):
        raw = json.dumps(epgx.index(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = '"' + hashlib.sha1(raw).hexdigest()[:16] + '"'
        rows = epgx.index()
        modified = max([r["updated"] for r in rows], default=0)
        return send_packed(request, gzip.compress(raw, 6, mtime=0), etag, modified)

    @router.api_route("/epgx/file/{name}", methods=["GET", "HEAD"])
    def whole_file(name: str):
        """Целые xml.gz: общий EPG Stalker и mlist EPG (приставка может взять готовый файл целиком)."""
        ext = services.extepg
        files = {"stalker-all.xml.gz": services.stalker.epgall.path,
                 "mlist.xml.gz": ext.mlist_path(), "player.xml.gz": services.playerlist.xml_path}
        path = files.get(name)
        if path is None or not path.is_file():
            raise HTTPException(404, "Файла нет")
        return FileResponse(path, media_type="application/gzip", filename=name)

    @router.api_route("/epgx/{source}/channels.json", methods=["GET", "HEAD"])
    def channels(source: str, request: Request):
        return serve_file(request, epgx.public_path(source, "channels.json.gz"))

    @router.api_route("/epgx/{source}/epg/{channel_id:path}", methods=["GET", "HEAD"])
    def channel(source: str, channel_id: str, request: Request):
        if not channel_id.endswith(".json"):
            return Response(status_code=404, headers=CORS)
        return serve_file(request, epgx.channel_file(source, channel_id[:-5]))

    # ---------- файлы по первой цифре/букве ID: /epgabc/<источник>/<группа>.xml.gz и .xml, а также all.* — весь файл источника ----------
    def abc_target(source, key):
        if source not in {s["id"] for s in epgx.sources()} or not epgx.enabled(source):
            return None
        if key == "all":
            return next((Path(s["path"]) for s in epgx.sources() if s["id"] == source and Path(s["path"]).is_file()), None)
        return epgx.abc.file(source, key)

    def gunzip_stream(path):
        with gzip.open(path, "rb") as handle:
            while True:
                chunk = handle.read(1 << 20)
                if not chunk:
                    break
                yield chunk

    @router.api_route("/epgabc/{source}/{name}", methods=["GET", "HEAD"])
    def abc_file(source: str, name: str, request: Request):
        packed = name.endswith(".xml.gz")
        if not (packed or name.endswith(".xml")):
            return Response(status_code=404, headers=CORS)
        key = name[:-7] if packed else name[:-4]
        if key != "all" and not ABC_KEY.fullmatch(key):
            return Response(status_code=404, headers=CORS)
        path = abc_target(source, key)
        if path is None:
            return Response(status_code=404, headers=CORS)
        info = path.stat()
        gzipped_source = str(path).endswith(".gz")
        base_headers = {**CORS, "Cache-Control": "no-cache, must-revalidate", "Last-Modified": formatdate(info.st_mtime, usegmt=True),
                        "ETag": make_etag(info)[:-1] + ('-g"' if packed else '-x"')}
        if conditional(request, base_headers["ETag"], info.st_mtime):
            return Response(status_code=304, headers=base_headers)
        if packed and gzipped_source:
            return FileResponse(path, media_type="application/gzip", headers=base_headers, filename=f"{source}-{key}.xml.gz", content_disposition_type="inline")
        if packed:  # источник — несжатый XML: пакуем на лету
            def compress():
                import zlib
                packer = zlib.compressobj(6, zlib.DEFLATED, 31)
                with open(path, "rb") as handle:
                    while chunk := handle.read(1 << 20):
                        yield packer.compress(chunk)
                yield packer.flush()
            return StreamingResponse(compress(), media_type="application/gzip", headers=base_headers)
        if not gzipped_source:
            return FileResponse(path, media_type="application/xml", headers=base_headers)
        return StreamingResponse(gunzip_stream(path), media_type="application/xml; charset=utf-8", headers=base_headers)

    # ---------- сайт просмотра ----------
    def page(title, body, admin=False):
        extra = "<script src='/epgx/view/edit.js' defer></script>" if admin else ""
        text = ("<!doctype html><html lang=ru><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                f"<title>{html.escape(title)}</title><link rel=stylesheet href='/epgx/view/style.css'>{extra}</head><body><main>"
                f"<div class=dim><a href='/epgx/view/'>EPG-центр</a></div><h1>{html.escape(title)}</h1>{body}</main></body></html>")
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

    HUBS = (("iptvx", "IPTVX", "/iptvx/"), ("free", "IPTVX Free", "/iptvx/free/"), ("epgone", "EPG.one", "/epgone/"))

    def hub_table(rows, tz):
        out = ["<table><tr><th>Источник</th><th>Обновлён</th><th>Каналов</th><th>Весь файл</th></tr>"]
        for r in rows:
            name = html.escape(r["name"])
            title = (f"<a href='/epgx/view/{html.escape(r['id'])}/'>{name}</a>" if r["live"]
                     else f"{name} <span class=dim>· не подключён: включите в панели → EPG для плеера</span>")
            files = (f"<a href='{r['url']}'>{html.escape(r['file'])}</a>" if r["file"] else "—")
            out.append(f"<tr><td>{title}<div class=dim><code>{html.escape(r['id'])}</code></div></td><td class=t>{stamp(r['updated'], tz)}</td>"
                       f"<td>{r['channels'] if r['live'] else '—'}</td><td>{files}</td></tr>")
        return "".join(out) + "</table>"

    @router.get("/epgx/view")
    @router.get("/epgx/view/")
    def view_sources():
        """Общий сайт EPG: IPTVX, IPTVX Free, EPG.one, EPG KIT и остальные источники."""
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        sources = epgx.sources()
        rows = {"iptvx": [], "free": [], "epgone": [], "rest": []}
        for src in sources:
            meta = epgx.meta(src["id"]) if epgx.enabled(src["id"]) else None
            name = Path(src["path"]).name
            group = next((k for k, _, _ in HUBS if src["id"].startswith(k)), "rest")
            prefix = next((u for k, _, u in HUBS if k == group), "")
            rows[group].append({"id": src["id"], "name": src["name"], "live": bool(meta), "updated": (meta or {}).get("updated"),
                                "channels": (meta or {}).get("channels", 0), "file": name if prefix else "", "url": prefix + name})
        body = ["<form class=bar action='/epgx/view/search' method=get><input name=q size=40 placeholder='Найти канал по названию или ID во всех источниках'> <button>Найти везде</button></form>",
                "<p class=dim>Все списки телепрограммы панели в одном месте. Зайдите в нужный раздел: у каждого источника есть список каналов, "
                "программа и файлы XML/GZ, а у IPTVX и EPG.one ещё и разбивка по первой цифре/букве ID.</p>"]
        for key, title, _ in HUBS:
            if rows[key]:
                body.append(f"<h2 id='{key}'>{title}</h2>" + hub_table(rows[key], tz))
        packs = []
        try:
            packs = services.kit.store.list_packs()
        except Exception:  # noqa: BLE001
            pass
        if packs:
            kit_rows = "".join(
                f"<tr><td><a href='/kit/view/{html.escape(p['slug'])}/'>{html.escape(p['title'])}</a>"
                f"<div class=dim>{html.escape(p.get('group_name') or '')}</div></td><td class=t>{stamp(p.get('last_build_at'), tz)}</td>"
                f"<td>{p.get('channels_count', 0)}</td><td><a href='/kit/{html.escape(p['slug'])}.xml.gz'>{html.escape(p['slug'])}.xml.gz</a></td></tr>"
                for p in packs if p.get("enabled"))
            body.append("<h2 id='kit'>EPG KIT</h2><p><a href='/kit/view/'>Открыть сайт EPG KIT целиком</a></p>"
                        "<table><tr><th>Набор</th><th>Обновлён</th><th>Каналов</th><th>Файл</th></tr>" + kit_rows + "</table>")
        if rows["rest"]:
            body.append("<h2 id='other'>Остальные источники</h2>" + hub_table(rows["rest"], tz))
        body.append("<p class=dim>Машинный список: <a href='/epgx/index.json'>/epgx/index.json</a></p>")
        return page("EPG-центр", "".join(body))

    @router.get("/epgx/view/search")
    @router.get("/epgx/view/search/")
    def view_search(q: str = ""):
        """Общий поиск канала по названию или ID — по всем источникам сразу (наборы KIT, IPTVX, IPTVX Free, EPG.one…)."""
        from . import chsearch
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        form = (f"<form class=bar action='/epgx/view/search' method=get><input name=q value='{html.escape(q, quote=True)}' size=40 "
                "placeholder='Название или ID канала, например 1+1' autofocus> <button>Найти везде</button></form>")
        if len(q.strip()) < 2:
            return page("Поиск канала", form + "<p class=dim>Введите хотя бы 2 символа. Поиск идёт по всем источникам сразу.</p>")
        res = chsearch.search(services, q)
        rows = []
        for r in res["rows"]:
            link = html.escape(r["view"], quote=True)
            src = f" · <a href='{html.escape(r['source_view'], quote=True)}'>открыть источник</a>" if r.get("source_view") else ""
            rows.append(f"<tr><td><a href='{link}'>{html.escape(r['name'])}</a>" + (f"<div class=dim>{html.escape(r['region'])}</div>" if r["region"] else "")
                        + f"</td><td><code>{html.escape(r['id'])}</code></td><td>{html.escape(r['source'])}<div class=dim>{html.escape(r['group'])}{src}</div></td>"
                        f"<td class=t>{stamp(r['updated'], tz)}</td><td class=t>{stamp(r['last_programme'], tz)}</td></tr>")
        head = f"<p class=dim>Найдено: {res['total']}" + (f" (показаны первые {len(res['rows'])})" if res["truncated"] else "") + "</p>"
        table = ("<table><tr><th>Канал</th><th>ID</th><th>Источник</th><th>Источник обновлён</th><th>Программа до</th></tr>" + "".join(rows) + "</table>") if rows else "<p>Ничего не найдено.</p>"
        return page("Поиск канала", form + head + table)

    @router.get("/epgx/view/{source}")
    @router.get("/epgx/view/{source}/")
    def view_source(source: str, q: str = "", p: int = 1, g: str = ""):
        path = epgx.public_path(source, "channels.json.gz")
        if path is None or not path.is_file():
            known = next((x for x in epgx.sources() if x["id"] == source), None)
            if known:
                return page(known["name"], "<p>Этот источник пока не подключён: список каналов ещё не нарезан. Включите его в панели "
                            "(EPG для плеера или раздел IPTVX / EPG.one → «Включить и разбить») и подождите несколько минут.</p>")
            return HTMLResponse("Источник не найден", status_code=404)
        data = epgx.read_json(path)
        tz = zone(cfg.get("EPG_TIMEZONE", "Europe/Berlin"))
        needle = q.strip().lower()
        counts = {}
        for c in data["channels"]:
            counts[bucket(c["id"])] = counts.get(bucket(c["id"]), 0) + 1
        g = g if g in counts else ""
        items = [c for c in data["channels"] if (not g or bucket(c["id"]) == g)
                 and (not needle or needle in c["id"].lower() or any(needle in n.lower() for n in c["names"]))]
        pages = max(1, -(-len(items) // PAGE))
        p = min(max(p, 1), pages)
        rows = []
        for c in items[(p - 1) * PAGE:p * PAGE]:
            icon = f"<img class=ico loading=lazy src='{html.escape(c['icon'], quote=True)}' alt=''>" if c["icon"].startswith(("http://", "https://")) else ""
            link = f"/epgx/view/{html.escape(source)}/{html.escape(quote(c['id'], safe=''))}"
            rows.append(f"<tr><td>{icon}</td><td>{html.escape(', '.join(c['names']))}</td><td><code>{html.escape(c['id'])}</code></td>"
                        f"<td class=t>{stamp(c['last'], tz)}</td><td><a href='{link}'>программа</a></td></tr>")
        nav = []
        keep = f"q={html.escape(quote(q))}&g={html.escape(g)}"
        if p > 1:
            nav.append(f"<a href='?{keep}&p={p - 1}'>← назад</a>")
        nav.append(f"страница {p} из {pages}")
        if p < pages:
            nav.append(f"<a href='?{keep}&p={p + 1}'>вперёд →</a>")
        meta = epgx.abc.meta(source)
        groups_meta = (meta or {}).get("groups", {})
        sid = html.escape(source)
        chips = []
        for key in abc_order(counts):
            label = "др." if key == "other" else key.upper()
            files = (f"<a href='/epgabc/{sid}/{key}.xml' title='XML группы {label}'>XML</a> · <a href='/epgabc/{sid}/{key}.xml.gz' title='Сжатый файл группы {label}'>GZ</a>"
                     if key in groups_meta else "<span class=dim>файлов ещё нет</span>")
            chips.append(f"<div class='chip{' on' if key == g else ''}'><a class=big href='?g={key}' title='Показать каналы группы {label}'>{label}</a>"
                         f"<span class=dim>{counts[key]} кан.</span><span class=files>{files}</span></div>")
        whole = ""
        if epgx.abc_wanted({"id": source}):
            whole = (f"<h2>Весь файл</h2><p><a href='/epgabc/{sid}/all.xml.gz'><b>XML.GZ</b> — весь список</a> · <a href='/epgabc/{sid}/all.xml'><b>XML</b> — весь список</a>"
                     f" <span class=dim>(обновлён {stamp(data['updated'], tz)})</span></p>"
                     f"<h2>По первому символу ID канала</h2><p class=dim>Нажмите на букву или цифру — покажутся только её каналы; у каждой группы свой XML и GZ"
                     + (f" (собраны {stamp(meta['updated'], tz)})" if meta else " (появятся после ближайшей разбивки)")
                     + "." + (" <a href='?'>Показать все группы</a>" if g else "") + "</p><div class=chips>" + "".join(chips) + "</div>")
        form = f"<form class=bar><input type=hidden name=g value='{html.escape(g)}'><input name=q value='{html.escape(q, quote=True)}' placeholder='Поиск по названию или id'> <button>Найти</button></form>"
        head = (f"<p class=dim>Обновлён {stamp(data['updated'], tz)} · каналов {len(items)} · "
                f"<a href='/epgx/{html.escape(source)}/channels.json'>channels.json</a></p>")
        return page(epgx_name(source) + (f" — группа {'др.' if g == 'other' else g.upper()}" if g else ""), head + whole + form + "<table><tr><th></th><th>Названия</th><th>id</th><th>Программа до</th><th></th></tr>"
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
