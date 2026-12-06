"""Публичный сайт просмотра KIT: /kit/view/ — наборы, каналы набора и программа канала (как /epgx/view)."""
from __future__ import annotations

import html
import re
from datetime import datetime
from time import time
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, Response

from ..epgx_api import STYLE, WEEKDAYS
from .store import resolve_zone

PAGE = 200


def _size(value) -> str:
    value = float(value or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return ("%.0f %s" if unit == "Б" else "%.1f %s") % (value, unit)
        value /= 1024
    return ""


def _stamp(value, tz, fmt="%d.%m.%Y %H:%M") -> str:
    return datetime.fromtimestamp(value, tz).strftime(fmt) if value else "—"


def _out_id(pack: dict, ch: dict) -> str:
    """ID канала в готовом XMLTV: префикс набора + slug (как в xmltv.py)."""
    prefix = (pack.get("stalker_prefix") or "").strip()
    slug = ch["slug"]
    return prefix + slug if prefix and not slug.startswith(prefix) else slug


VIEW_JS = """document.addEventListener('click', async event => {
  const button = event.target.closest('[data-refresh]');
  if (!button) return;
  const note = document.getElementById('refresh-note');
  const label = button.textContent;
  button.disabled = true; button.textContent = 'Сверяю со Stalker…';
  try {
    const session = await fetch('/api/admin/session', {cache: 'no-store'});
    if (!session.ok) throw new Error('Нужно войти в панель /admin/ в этом же браузере');
    const {csrf} = await session.json();
    const response = await fetch(button.dataset.refresh, {method: 'POST', headers: {'X-CSRF-Token': csrf, 'Content-Type': 'application/json'}, body: '{}'});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Не удалось обновить');
    location.reload();
  } catch (error) {
    button.disabled = false; button.textContent = label;
    if (note) note.textContent = error.message;
  }
});
"""


def _stalker_cell(info, matches) -> str:
    """Ячейка «ID в Stalker»: найденные ID с номером и названием в портале или пометка, что канала там нет."""
    if not info:
        return "<span class=dim>не сверялось</span>"
    if not matches:
        return "<span style='color:#ff8a8a'>не найден на Stalker</span>"
    out = []
    for m in matches:
        loose = " <span class=dim title='название отличается только HD/SD'>≈</span>" if m.get("match") == "loose" else ""
        off = " <span class=dim>(выключен в Stalker)</span>" if m.get("status") == 0 else ""
        name = re.sub(r"<[^>]+>", "", m.get("name") or "")
        out.append(f"<code>{html.escape(m['xmltv_id'])}</code>{loose}{off}<div class=dim>№{m.get('number') or '—'} · {html.escape(name)}</div>")
    return "".join(out)


def _page(title: str, body: str, crumbs: str = "") -> HTMLResponse:
    text = ("<!doctype html><html lang=ru><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><link rel=stylesheet href='/epgx/view/style.css'>"
            "<script src='/kit/view/app.js' defer></script></head><body><main>"
            f"<div class=dim><a href='/kit/view/'>Все наборы EPG KIT</a>{crumbs}</div><h1>{html.escape(title)}</h1>{body}</main></body></html>")
    return HTMLResponse(text, headers={"Cache-Control": "no-cache"})


def view_routes(services) -> APIRouter:
    router = APIRouter()
    kit = services.kit
    store = kit.store

    def file_size(slug: str):
        for compressed in (True, False):
            path = kit.xml_path(slug, compressed)
            if path is not None and path.is_file():
                return path.stat().st_size, path.stat().st_mtime
        return None, None

    @router.get("/kit/view/app.js")
    def view_js():
        return Response(VIEW_JS, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "no-cache"})

    @router.get("/kit/view")
    @router.get("/kit/view/")
    def packs_page():
        rows = []
        for p in store.list_packs():
            if not p.get("enabled"):
                continue
            tz = resolve_zone(p.get("tz") or "Europe/Kyiv")
            size, mtime = file_size(p["slug"])
            st = store.get_stalker_pack(p["id"])
            stalker = (f"{st['found']} из {st['total']}" + (f" <span class=dim>· {html.escape(st['prefix'])}</span>" if st["prefix"] else "")
                       + (f"<div style='color:#ff8a8a'>не найдено: {st['missing']}</div>" if st["missing"] else "")
                       if st else "<span class=dim>не сверялось</span>")
            rows.append(
                f"<tr><td><a href='/kit/view/{html.escape(p['slug'])}/'>{html.escape(p['title'])}</a>"
                f"<div class=dim><code>{html.escape(p['slug'])}</code></div></td>"
                f"<td class=t>{_stamp(mtime or p.get('last_build_at'), tz)}</td><td>{p['channels_count']}</td>"
                f"<td>{p['programmes_count']}</td><td class=t>{_size(size) if size else '—'}</td><td>{stalker}</td></tr>")
        body = ("<p class=bar><button data-refresh='/api/admin/kit/stalker/refresh-all'>Обновить ID Stalker у всех наборов</button> "
                "<span id=refresh-note class=dim></span></p>"
                "<table><tr><th>Набор</th><th>Обновлён</th><th>Каналов</th><th>Передач</th><th>Размер файла</th><th>Найдено в Stalker</th></tr>"
                + "".join(rows) + "</table>") if rows else "<p class=dim>Наборов пока нет.</p>"
        return _page("EPG KIT: наборы", body)

    @router.get("/kit/view/{slug}")
    @router.get("/kit/view/{slug}/")
    def pack_page(slug: str, q: str = "", p: int = 1, src: int = 0, st: str = ""):
        pack = store.get_pack_by_slug(slug)
        if not pack:
            return HTMLResponse("Набор не найден", status_code=404)
        tz = resolve_zone(pack.get("tz") or "Europe/Kyiv")
        now = time()
        channels = store.list_channels(pack["id"], now=now)
        total = sum(c["programmes_count"] or 0 for c in channels)
        sources = store.list_sources(pack["id"])
        chosen = next((x for x in sources if x["id"] == src), None)
        if chosen is None:
            src = 0
        total_all = total
        if chosen is not None:
            channels = [c for c in channels if c["source_id"] == chosen["id"]]
            total = sum(c["programmes_count"] or 0 for c in channels)
        sinfo = store.get_stalker_pack(pack["id"])
        smatch = store.stalker_matches(pack["id"])
        if st == "missing" and sinfo:
            channels = [c for c in channels if c["id"] not in smatch]
        elif st == "found":
            channels = [c for c in channels if c["id"] in smatch]
        needle = q.strip().lower()
        items = [c for c in channels if not needle or needle in c["name"].lower() or needle in (c["source_name"] or "").lower()
                 or needle in _out_id(pack, c).lower() or any(needle in (m["xmltv_id"] or "").lower() for m in smatch.get(c["id"], [])) or needle in str(c.get("source_number") or "").lower()
                 or needle in (c.get("category") or "").lower() or needle in str(c.get("region") or "").lower()]
        pages = max(1, -(-len(items) // PAGE))
        p = min(max(p, 1), pages)
        rows = []
        for c in items[(p - 1) * PAGE:p * PAGE]:
            icon = (f"<img class=ico loading=lazy src='{html.escape(c['icon_url'], quote=True)}' alt=''>"
                    if (c.get("icon_url") or "").startswith(("http://", "https://")) else "")
            mark = ""
            if not c["enabled"]:
                mark = " <span class=dim>(выключен)</span>"
            elif c["no_programmes"]:
                mark = " <span style='color:#ff8a8a'>· нет программы</span>"
            elif c["short_programmes"]:
                mark = " <span style='color:#f0c36b'>· программа заканчивается</span>"
            oid = html.escape(_out_id(pack, c))
            rows.append(
                f"<tr><td class=t>{c['position']}</td><td>{icon}</td>"
                f"<td><a href='/kit/view/{html.escape(slug)}/{c['id']}'>{html.escape(c['name'])}</a>{mark}"
                f"<div class=dim><a href='?src={c['source_id']}'>{html.escape(c['source_name'] or '')}</a></div></td>"
                f"<td><code>{oid}</code></td><td>{_stalker_cell(sinfo, smatch.get(c['id']))}</td>"
                f"<td class=dim>{html.escape(str(c.get('source_number') or '—'))}</td>"
                f"<td class=dim>{html.escape(str(c.get('region') or '—'))}</td><td class=dim>{html.escape(c.get('category') or '—')}</td>"
                f"<td>{c['programmes_count'] or 0}</td>"
                f"<td class=t>{_stamp(c['first_programme_at'], tz)}</td><td class=t>{_stamp(c['last_programme_at'], tz)}</td></tr>")
        qq = html.escape(quote(q))
        keep = (f"&src={src}" if src else "") + (f"&st={html.escape(st)}" if st else "")
        nav = []
        if p > 1:
            nav.append(f"<a href='?q={qq}&p={p - 1}{keep}'>← назад</a>")
        nav.append(f"страница {p} из {pages}")
        if p < pages:
            nav.append(f"<a href='?q={qq}&p={p + 1}{keep}'>вперёд →</a>")
        size, mtime = file_size(slug)
        def src_row(x):
            state = "выключен" if not x["enabled"] else ("известная проблема" if x.get("hide_errors") and x.get("last_error")
                                                         else ("ошибка" if x.get("last_error") else "ок"))
            name = html.escape(x["name"])
            label = f"<b>{name}</b> ←" if x["id"] == src else f"<a href='?src={x['id']}'>{name}</a>"
            return (f"<tr><td>{label}</td><td class=t>{_stamp(x.get('last_run_at'), tz)}</td>"
                    f"<td>{x.get('last_channels') or 0}</td><td>{x.get('last_programmes') or 0}</td><td class=dim>{state}</td></tr>")
        srcs = "".join(src_row(x) for x in sources)
        head = (f"<p class=dim>Обновлён {_stamp(mtime or pack.get('last_build_at'), tz)} ({html.escape(pack.get('tz') or '')}) · "
                f"каналов {len(channels)} · передач {total}"
                + (f" (в наборе всего {total_all})" if chosen is not None else "") + f" · файл {_size(size) if size else '—'} · "
                f"<a href='/kit/{html.escape(slug)}.xml.gz'>{html.escape(slug)}.xml.gz</a></p>")
        form = f"<form class=bar>{f'<input type=hidden name=src value={src}>' if src else ''}{f'<input type=hidden name=st value={html.escape(st)}>' if st else ''}<input name=q value='{html.escape(q, quote=True)}' placeholder='Поиск: название, ID, номер, регион, категория'> <button>Найти</button></form>"
        def filt(label, value, count=None):
            tag = label + (f" ({count})" if count is not None else "")
            params = ([f"src={src}"] if src else []) + ([f"st={value}"] if value else [])
            return f"<b>{tag}</b>" if st == value else f"<a href='?{'&'.join(params)}'>{tag}</a>"
        if sinfo:
            sline = (f"<p class=dim>Stalker: префикс <code>{html.escape(sinfo['prefix'] or '—')}</code> · проверено {_stamp(sinfo['checked_at'], tz)} · "
                     f"найдено {sinfo['found']} из {sinfo['total']}, <span style='color:#ff8a8a'>не найдено на Stalker: {sinfo['missing']}</span>"
                     f" · есть в Stalker, но нет в наборе: {len(sinfo['extra'])}</p>")
            filters = ("<p class=bar>" + " · ".join([filt("Все каналы", ""), filt("Найдены в Stalker", "found", sinfo["found"]),
                                                       filt("Не найдены на Stalker", "missing", sinfo["missing"]),
                                                       filt("Лишние в Stalker", "extra", len(sinfo["extra"]))])
                       + "</p>")
        else:
            sline = "<p class=dim>Сверка со Stalker ещё не делалась — нажмите «Обновить ID Stalker».</p>"
            filters = ""
        refresh = (f"<p class=bar><button data-refresh='/api/admin/kit/packs/{pack['id']}/stalker/refresh'>Обновить ID Stalker</button> "
                   "<span id=refresh-note class=dim></span></p>")
        if st == "extra" and sinfo:
            extra_rows = "".join(
                f"<tr><td><code>{html.escape(r['xmltv_id'])}</code></td><td>№{r.get('number') or '—'}</td>"
                f"<td>{html.escape(re.sub(r'<[^>]+>', '', r.get('name') or ''))}</td>"
                f"<td class=dim>{'включён' if r.get('status') else 'выключен'}</td></tr>" for r in sinfo["extra"])
            return _page(pack["title"], head + refresh + sline + filters + "<h2>Есть в Stalker, но нет в наборе</h2>"
                         + ("<table><tr><th>ID в Stalker</th><th>№</th><th>Название в Stalker</th><th>Статус</th></tr>" + extra_rows + "</table>"
                            if extra_rows else "<p class=dim>Таких нет.</p>"))
        body = (head + refresh + sline + filters + "<h2>Источники</h2><p class=dim>Нажмите на название источника, чтобы увидеть только его каналы и программы.</p><table><tr><th>Источник</th><th>Последний сбор</th><th>Каналов</th><th>Передач</th><th>Статус</th></tr>"
                + srcs + "</table><h2>Каналы" + (f" источника «{html.escape(chosen['name'])}» · <a href='?'>показать все источники</a>" if chosen is not None else "") + "</h2>" + form
                + "<div style='overflow-x:auto'><table><tr><th>№</th><th></th><th>Канал и источник</th><th>ID на выходе (в XML)</th><th>ID в Stalker</th>"
                + "<th>№ на сайте</th><th>Регион</th><th>Категория</th><th>Передач</th><th>Программа с</th><th>Программа до</th></tr>"
                + "".join(rows) + "</table></div><p class=bar>" + " · ".join(nav) + "</p>")
        return _page(pack["title"], body)

    @router.get("/kit/view/{slug}/{channel_id}")
    def channel_page(slug: str, channel_id: int):
        pack = store.get_pack_by_slug(slug)
        ch = store.get_channel(channel_id) if pack else None
        if not pack or not ch or ch["pack_id"] != pack["id"]:
            return HTMLResponse("Канал не найден", status_code=404)
        tz = resolve_zone(pack.get("tz") or "Europe/Kyiv")
        progs = store.all("SELECT * FROM programmes WHERE channel_id=? ORDER BY start_utc", (channel_id,))
        days, rows = None, []
        for item in progs:
            moment = datetime.fromtimestamp(item["start_utc"], tz)
            day = moment.strftime("%d.%m.%Y") + ", " + WEEKDAYS[moment.weekday()]
            if day != days:
                days = day
                rows.append(f"<tr><th colspan=4>{html.escape(day)}</th></tr>")
            minutes = max(0, round((item["stop_utc"] - item["start_utc"]) / 60))
            title = html.escape(item["title"]) + (f" <span class=dim>{html.escape(item['subtitle'])}</span>" if item.get("subtitle") else "")
            rows.append(f"<tr><td class=t>{_stamp(item['start_utc'], tz, '%H:%M')}</td><td class=t>{minutes} мин</td>"
                        f"<td>{title}</td><td class=dim>{html.escape(item.get('description') or '')}</td></tr>")
        src_row = store.get_source(ch["source_id"])
        src_name = (src_row or {}).get("name") or "—"
        crumbs = f" · <a href='/kit/view/{html.escape(slug)}/'>{html.escape(pack['title'])}</a>"
        def kv(k, v):
            return f"<tr><td class=dim>{k}</td><td>{v}</td></tr>"
        first = progs[0]["start_utc"] if progs else None
        last = progs[-1]["stop_utc"] if progs else None
        info = ("<table style='max-width:640px'>"
                + kv("ID на выходе (в XML)", f"<code>{html.escape(_out_id(pack, ch))}</code>")
                + kv("Источник", f"<a href='/kit/view/{html.escape(slug)}/?src={ch['source_id']}'>{html.escape(src_name)}</a>")
                + kv("№ на сайте источника", html.escape(str(ch.get("source_number") or "—")))
                + kv("ID в Stalker", _stalker_cell(store.get_stalker_pack(pack["id"]), store.stalker_matches(pack["id"]).get(ch["id"])))
                + kv("Регион", html.escape(str(ch.get("region") or "—")))
                + kv("Категория", html.escape(ch.get("category") or "—"))
                + kv("Место в наборе", str(ch["position"]))
                + kv("В файле XML", "да" if ch["enabled"] else "нет (канал выключен)")
                + kv("Передач", str(len(progs)))
                + kv("Программа с / до", f"{_stamp(first, tz)} — {_stamp(last, tz)}")
                + kv("Часовой пояс набора", html.escape(pack.get("tz") or "")) + "</table>")
        body = (info + "<h2>Программа</h2>"
                + ("<table><tr><th>Время</th><th>Длит.</th><th>Название</th><th>Описание</th></tr>" + "".join(rows) + "</table>"
                   if rows else "<p class=dim>Программы нет.</p>"))
        return _page(ch["name"], body, crumbs)

    return router
