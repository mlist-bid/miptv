"""Публичный сайт просмотра KIT: /kit/view/ — наборы, каналы набора и программа канала (как /epgx/view)."""
from __future__ import annotations

import html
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


def _page(title: str, body: str, crumbs: str = "") -> HTMLResponse:
    text = ("<!doctype html><html lang=ru><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><link rel=stylesheet href='/epgx/view/style.css'></head><body><main>"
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

    @router.get("/kit/view")
    @router.get("/kit/view/")
    def packs_page():
        rows = []
        for p in store.list_packs():
            if not p.get("enabled"):
                continue
            tz = resolve_zone(p.get("tz") or "Europe/Kyiv")
            size, mtime = file_size(p["slug"])
            rows.append(
                f"<tr><td><a href='/kit/view/{html.escape(p['slug'])}/'>{html.escape(p['title'])}</a>"
                f"<div class=dim><code>{html.escape(p['slug'])}</code></div></td>"
                f"<td class=t>{_stamp(mtime or p.get('last_build_at'), tz)}</td><td>{p['channels_count']}</td>"
                f"<td>{p['programmes_count']}</td><td class=t>{_size(size) if size else '—'}</td></tr>")
        body = ("<table><tr><th>Набор</th><th>Обновлён</th><th>Каналов</th><th>Передач</th><th>Размер файла</th></tr>"
                + "".join(rows) + "</table>") if rows else "<p class=dim>Наборов пока нет.</p>"
        return _page("EPG KIT: наборы", body)

    @router.get("/kit/view/{slug}")
    @router.get("/kit/view/{slug}/")
    def pack_page(slug: str, q: str = "", p: int = 1):
        pack = store.get_pack_by_slug(slug)
        if not pack:
            return HTMLResponse("Набор не найден", status_code=404)
        tz = resolve_zone(pack.get("tz") or "Europe/Kyiv")
        now = time()
        channels = store.list_channels(pack["id"], now=now)
        total = sum(c["programmes_count"] or 0 for c in channels)
        needle = q.strip().lower()
        items = [c for c in channels if not needle or needle in c["name"].lower() or needle in (c["source_name"] or "").lower()
                 or needle in (c["slug"] or "").lower()]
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
            rows.append(
                f"<tr><td>{icon}</td><td><a href='/kit/view/{html.escape(slug)}/{c['id']}'>{html.escape(c['name'])}</a>{mark}"
                f"<div class=dim>{html.escape(c['source_name'] or '')}</div></td><td>{c['programmes_count'] or 0}</td>"
                f"<td class=t>{_stamp(c['first_programme_at'], tz)}</td><td class=t>{_stamp(c['last_programme_at'], tz)}</td></tr>")
        qq = html.escape(quote(q))
        nav = []
        if p > 1:
            nav.append(f"<a href='?q={qq}&p={p - 1}'>← назад</a>")
        nav.append(f"страница {p} из {pages}")
        if p < pages:
            nav.append(f"<a href='?q={qq}&p={p + 1}'>вперёд →</a>")
        size, mtime = file_size(slug)
        srcs = "".join(
            f"<tr><td>{html.escape(s['name'])}</td><td class=t>{_stamp(s.get('last_run_at'), tz)}</td>"
            f"<td>{s.get('last_channels') or 0}</td><td>{s.get('last_programmes') or 0}</td>"
            f"<td class=dim>{'выключен' if not s['enabled'] else ('известная проблема' if s.get('hide_errors') and s.get('last_error') else ('ошибка' if s.get('last_error') else 'ок'))}</td></tr>"
            for s in store.list_sources(pack["id"]))
        head = (f"<p class=dim>Обновлён {_stamp(mtime or pack.get('last_build_at'), tz)} ({html.escape(pack.get('tz') or '')}) · "
                f"каналов {len(channels)} · передач {total} · файл {_size(size) if size else '—'} · "
                f"<a href='/kit/{html.escape(slug)}.xml.gz'>{html.escape(slug)}.xml.gz</a></p>")
        form = f"<form class=bar><input name=q value='{html.escape(q, quote=True)}' placeholder='Поиск по названию или источнику'> <button>Найти</button></form>"
        body = (head + "<h2>Источники</h2><table><tr><th>Источник</th><th>Последний сбор</th><th>Каналов</th><th>Передач</th><th>Статус</th></tr>"
                + srcs + "</table><h2>Каналы</h2>" + form
                + "<table><tr><th></th><th>Канал</th><th>Передач</th><th>Программа с</th><th>Программа до</th></tr>"
                + "".join(rows) + "</table><p class=bar>" + " · ".join(nav) + "</p>")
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
        crumbs = f" · <a href='/kit/view/{html.escape(slug)}/'>{html.escape(pack['title'])}</a>"
        body = (f"<p class=dim>Набор: <a href='/kit/view/{html.escape(slug)}/'>{html.escape(pack['title'])}</a> · "
                f"источник-канал: <code>{html.escape(ch['slug'])}</code> · передач {len(progs)} · часовой пояс {html.escape(pack.get('tz') or '')}</p>"
                + ("<table><tr><th>Время</th><th>Длит.</th><th>Название</th><th>Описание</th></tr>" + "".join(rows) + "</table>"
                   if rows else "<p class=dim>Программы нет.</p>"))
        return _page(ch["name"], body, crumbs)

    return router
