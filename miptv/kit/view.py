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
from .store import resolve_zone, zone_term

PAGE = 200


def _size(value) -> str:
    value = float(value or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return ("%.0f %s" if unit == "Б" else "%.1f %s") % (value, unit)
        value /= 1024
    return ""


def _shift_badge(pack, seconds=0):
    """Зелёная отметка «сдвиг −2 ч» (ручной + авто по зоне источника) — чтобы было видно, что время смещено."""
    zone = pack.get("shift_zone") or ""
    hours = (seconds + zone_term(pack.get("tz") or "Europe/Kyiv", zone, time())) / 3600
    if not hours and not zone:
        return ""
    text = ("сдвиг " + ("+" if hours > 0 else "−" if hours < 0 else "") + f"{abs(hours):g}".replace(".", ",") + " ч") if hours else "сдвиг 0 ч"
    if zone:
        text += f" · авто по зоне {zone}"
    return f" <span style='background:#12351f;color:#7ee2a0;border:1px solid #2d6a43;border-radius:999px;padding:1px 9px;font-size:.85em'>{html.escape(text)}</span>"


def _stamp(value, tz, fmt="%d.%m.%Y %H:%M") -> str:
    return datetime.fromtimestamp(value, tz).strftime(fmt) if value else "—"


def _out_id(pack: dict, ch: dict) -> str:
    """ID канала в готовом XMLTV: префикс набора + slug (как в xmltv.py)."""
    prefix = (pack.get("stalker_prefix") or "").strip()
    slug = ch["slug"]
    return prefix + slug if prefix and not slug.startswith(prefix) else slug


VIEW_JS = """(() => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let token = null;
  async function csrf() {
    if (token) return token;
    const r = await fetch('/api/admin/session', {cache: 'no-store'});
    if (!r.ok) throw new Error('Нужно войти в панель /admin/ в этом же браузере');
    token = (await r.json()).csrf;
    return token;
  }
  async function post(url, body) {
    const t = await csrf();
    const r = await fetch(url, {method: 'POST', headers: {'X-CSRF-Token': t, 'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Не удалось выполнить');
    return d;
  }
  async function get(url) {
    const r = await fetch(url, {cache: 'no-store'});
    if (!r.ok) throw new Error('нет ответа панели');
    return r.json();
  }
  const note = text => { const n = document.getElementById('refresh-note'); if (n) n.textContent = text; };

  async function watch(box) {
    const go = box.querySelector('.go'), stop = box.querySelector('.stop'), bar = box.querySelector('progress'), st = box.querySelector('.st');
    go.disabled = true; stop.hidden = false; bar.hidden = false;
    let polls = 0, seen = false, state = {};
    for (;;) {
      try { state = await get(box.dataset.state); } catch (e) { st.textContent = ' ' + e.message; break; }
      if (state.running) seen = true;
      const pr = state.progress;
      if (pr) {
        bar.value = pr.percent;
        st.textContent = ' ' + pr.percent + '% · ' + (pr.what || '') + (pr.channels_total ? ' · каналов ' + pr.channels_done + '/' + pr.channels_total : '') + (pr.stopping ? ' · останавливаю…' : '');
      } else if (state.running) st.textContent = ' идёт…';
      polls++;
      if (!state.running && (seen || polls > 3)) break;
      await sleep(1500);
    }
    stop.hidden = true; bar.hidden = true;
    const r = state.result;
    let text = ' готово';
    if (r) text = r.ok ? ' обновлено, передач: ' + r.programmes : ' не получилось: ' + (r.error || 'ошибка');
    else if (state.last_programmes != null) text = ' готово: каналов ' + (state.channels || 0) + ', передач ' + (state.last_programmes || 0) + (state.last_error ? ' (были ошибки)' : '');
    st.textContent = text + ' — обновляю страницу…';
    await sleep(2000);
    location.reload();
  }

  document.addEventListener('click', async event => {
    const refresh = event.target.closest('[data-refresh]');
    if (refresh) {
      const label = refresh.textContent;
      refresh.disabled = true; refresh.textContent = 'Сверяю…';
      try { await post(refresh.dataset.refresh); location.reload(); }
      catch (error) { refresh.disabled = false; refresh.textContent = label; note(error.message); }
      return;
    }
    const pick = event.target.closest('[data-pick]');
    if (pick) {
      pick.disabled = true;
      try {
        await post(pick.dataset.pick, {xmltv_id: pick.dataset.xid || ''});
        if (!pick.dataset.xid && pick.dataset.refresh) await post(pick.dataset.refresh);
        location.reload();
      } catch (error) { pick.disabled = false; note(error.message); }
      return;
    }
    const go = event.target.closest('.runbox .go');
    if (go) {
      const box = go.closest('.runbox');
      const st = box.querySelector('.st');
      go.disabled = true; st.textContent = ' запускаю…';
      try { await post(box.dataset.run); watch(box); }
      catch (error) { go.disabled = false; st.textContent = ' ' + error.message; }
      return;
    }
    const stop = event.target.closest('.runbox .stop');
    if (stop) {
      const box = stop.closest('.runbox');
      stop.disabled = true;
      try { await post(box.dataset.stop); box.querySelector('.st').textContent = ' останавливаю…'; } catch (error) { box.querySelector('.st').textContent = ' ' + error.message; }
      return;
    }
    const ign = event.target.closest('[data-ignore]');
    if (ign) {
      ign.disabled = true;
      try { await post(ign.dataset.ignore, {ignore: ign.dataset.flag !== '0', note: 'оператор: программа появится позже / канал отключён в источнике'}); location.reload(); }
      catch (error) { ign.disabled = false; note(error.message); }
    }
  });

  (async () => {
    try { await csrf(); } catch (e) {
      document.querySelectorAll('.adm').forEach(x => x.remove());  // посторонним кнопки управления не показываем
      return;
    }
    document.querySelectorAll('.runbox[data-resume]').forEach(async box => {
      try { const s = await get(box.dataset.state); if (s.running) watch(box); } catch (e) { /* ничего */ }
    });
  })();
})();
"""


def _n(value) -> str:
    """Номер канала Stalker без «.0» (в базе он дробный)."""
    try:
        return str(int(float(value))) if value not in (None, "") else "—"
    except (TypeError, ValueError):
        return str(value)


def _stalker_cell(info, matches, cid=None, pid=None) -> str:
    """Ячейка «ID в Stalker»: найденные ID с номером и названием в портале или пометка, что канала там нет.
    Если вариантов несколько, у каждого кнопка «выбрать»: выбор запоминается и больше не меняется."""
    if not info:
        return "<span class=dim>не сверялось</span>"
    if not matches:
        return "<span style='color:#ff8a8a'>не найден на Stalker</span>"
    many = len({m["xmltv_id"] for m in matches}) > 1 and cid is not None
    out = []
    for m in matches:
        mark = {"loose": " <span class=dim title='название отличается только HD/SD'>≈</span>",
                "other": " <span class=dim title='найден по названию в другой стране портала: проверьте'>?</span>",
                "pc": " <span class=dim title='название другое, но совпал ID из TV Guide ПК'>ПК</span>",
                "manual": " <span style='color:#7bd88f' title='выбрано оператором, автоматика это не меняет'>✓ выбрано</span>"}.get(m.get("match"), "")
        off = " <span class=dim>(выключен в Stalker)</span>" if m.get("status") == 0 else ""
        name = re.sub(r"<[^>]+>", "", m.get("name") or "")
        btn = (f" <button class='adm mini' data-pick='/api/admin/kit/channels/{cid}/stalker-pick' data-xid='{html.escape(m['xmltv_id'], quote=True)}' "
               "title='Это правильный ID: запомнить, больше не предлагать другие'>выбрать</button>") if many else ""
        if m.get("match") == "manual" and cid is not None:
            btn = (f" <button class='adm mini' data-pick='/api/admin/kit/channels/{cid}/stalker-pick' data-refresh='/api/admin/kit/packs/{pid}/stalker/refresh' "
                   "title='Снять выбор и подобрать заново'>сбросить</button>")
        out.append(f"<code>{html.escape(m['xmltv_id'])}</code>{mark}{off}{btn}<div class=dim>в Stalker: канал №{_n(m.get('number'))} «{html.escape(name)}»</div>")
    return "".join(out)


def _pc_cell(info, matches) -> str:
    """Ячейка «Сопоставление с TV Guide ПК»: ID канала в файле ПК → ID в Stalker (мелким шрифтом)."""
    if not info:
        return "<span class=dim>не сверялось</span>"
    if not info.get("pc_key"):
        return "<span class=dim>файл ПК не найден</span>"
    if not matches or not matches[0].get("pc_id"):
        return "<span style='color:#ff8a8a'>нет в TV Guide ПК</span>"
    out = []
    for m in matches:
        if m.get("itv_id") is not None:
            name = re.sub(r"<[^>]+>", "", m.get("st_name") or "")
            off = " (выключен)" if m.get("status") == 0 else ""
            other = f" · файл {html.escape(m['pc_key'])}" if m.get("pc_key") and m["pc_key"] != (info or {}).get("pc_key") else ""
            out.append(f"<code>{html.escape(m['xmltv_id'])}</code> <span class=dim>ПК {html.escape(m['pc_id'])}{other} · Stalker №{_n(m.get('number'))} «{html.escape(name)}»{off}</span>")
        else:
            out.append(f"<code>{html.escape(m['xmltv_id'] or '—')}</code> <span style='color:#f0c36b'>есть на ПК (id {html.escape(m['pc_id'])}), в Stalker такого ID нет</span>")
    return "<div class=pc>" + "<br>".join(out) + "</div>"


def _runbox(run: str, state: str, stop: str, label: str = "⟳ Обновить", resume: bool = False, hint: str = "") -> str:
    """Кнопка обновления с процентом и «Стоп»; работает через API панели (нужен вход в /admin/ в этом браузере)."""
    return (f"<span class='runbox adm' data-run='{html.escape(run)}' data-state='{html.escape(state)}' data-stop='{html.escape(stop)}'"
            f"{' data-resume=1' if resume else ''}><button class='go mini' title='{html.escape(hint, quote=True)}'>{label}</button> "
            "<button class='stop mini' hidden title='Остановить сбор: уже собранное сохранится'>⏹ Стоп</button> "
            "<progress max=100 value=0 hidden></progress><span class='st dim'></span></span>")


EXTRA_CSS = ("<style>.pc{font-size:11px;line-height:1.35;max-width:260px}.pc code{font-size:11px}.mini{padding:3px 9px;font-size:12px}progress{width:110px;height:10px;vertical-align:middle}"
             ".runbox{white-space:nowrap}.ign{font-size:12px}</style>")


def _page(title: str, body: str, crumbs: str = "") -> HTMLResponse:
    text = ("<!doctype html><html lang=ru><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><link rel=stylesheet href='/epgx/view/style.css'>"
            f"{EXTRA_CSS}<script src='/kit/view/app.js' defer></script></head><body><main>"
            f"<div class=dim><a href='/epgx/view/'>EPG-центр</a> · <a href='/kit/view/'>Все наборы EPG KIT</a>{crumbs}</div><h1>{html.escape(title)}</h1>{body}</main></body></html>")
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
                f"<td>{p['programmes_count']}</td><td class=t>{_size(size) if size else '—'}</td><td>{stalker}</td>"
                f"<td>{_runbox(f'/api/admin/kit/packs/{p['id']}/build', f'/api/admin/kit/packs/{p['id']}/state', f'/api/admin/kit/packs/{p['id']}/stop', '⟳ Обновить набор', False, 'Собрать телепрограмму всего набора заново')}</td></tr>")
        body = ("<p class=bar><button class=adm data-refresh='/api/admin/kit/stalker/refresh-all' title='Заново прочитать каналы портала Stalker и найти ID каждого канала. На Stalker ничего не пишется'>Проверить ID в Stalker у всех</button> "
                "<button class=adm data-refresh='/api/admin/kit/pc/refresh-all' title='Сопоставить каналы всех наборов с файлами TvGuide с ПК оператора: id на ПК → ID в Stalker'>Сопоставить все с TV Guide ПК</button> "
                "<span id=refresh-note class=dim></span></p>"
                "<table><tr><th>Набор</th><th>Обновлён</th><th>Каналов</th><th>Передач</th><th>Размер файла</th><th>Найдено в Stalker</th><th class=adm>Обновить</th></tr>"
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
        pinfo = store.get_pc_pack(pack["id"])
        pmatch = store.pc_matches(pack["id"])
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
        for n, c in enumerate(items[(p - 1) * PAGE:p * PAGE], (p - 1) * PAGE + 1):
            icon = (f"<img class=ico loading=lazy src='{html.escape(c['icon_url'], quote=True)}' alt=''>"
                    if (c.get("icon_url") or "").startswith(("http://", "https://")) else "")
            mark = ""
            ignored = bool(c.get("ignore_error"))
            if not c["enabled"]:
                mark = " <span class=dim>(выключен)</span>"
            elif c["no_programmes"] or c["short_programmes"]:
                what = "нет программы" if c["no_programmes"] else "программа заканчивается"
                if ignored:
                    mark = f" <span class=dim>· {what} (ошибка игнорируется)</span>"
                else:
                    mark = f" <span style='color:{'#ff8a8a' if c['no_programmes'] else '#f0c36b'}'>· {what}</span>"
            if c.get("last_error") and not ignored and not c["no_programmes"]:
                mark += f" <span style='color:#ff8a8a' title='{html.escape(c['last_error'], quote=True)}'>· ошибка при обновлении</span>"
            acts = _runbox(f"/api/admin/kit/channels/{c['id']}/run", f"/api/admin/kit/channels/{c['id']}/state",
                           f"/api/admin/kit/channels/{c['id']}/stop", "⟳", False, "Обновить телепрограмму только этого канала и пересобрать XML")
            if ignored:
                acts += f" <button class='adm ign mini' data-flag=0 data-ignore='/api/admin/kit/channels/{c['id']}/ignore-error' title='Снова считать отсутствие программы ошибкой'>вернуть ошибку</button>"
            elif c["enabled"] and (c["no_programmes"] or c["short_programmes"] or c.get("last_error")):
                acts += f" <button class='adm ign mini' data-ignore='/api/admin/kit/channels/{c['id']}/ignore-error' title='Знаю про это: программа появится позже. Ошибка больше не будет считаться'>игнорировать ошибку</button>"
            oid = html.escape(_out_id(pack, c))
            rows.append(
                f"<tr><td class=t>{n}</td><td>{icon}</td>"
                f"<td><a href='/kit/view/{html.escape(slug)}/{c['id']}'>{html.escape(c['name'])}</a>{mark}"
                f"<div class=dim><a href='?src={c['source_id']}'>{html.escape(c['source_name'] or '')}</a></div></td>"
                f"<td><code>{oid}</code></td><td>{_stalker_cell(sinfo, smatch.get(c['id']), c['id'], pack['id'])}</td>"
                f"<td>{_pc_cell(pinfo, pmatch.get(c['id']))}</td>"
                f"<td class=dim>{html.escape(str(c.get('source_number') or '—'))}</td>"
                f"<td class=dim>{html.escape(str(c.get('region') or '—'))}</td><td class=dim>{html.escape(c.get('category') or '—')}</td>"
                f"<td>{c['programmes_count'] or 0}</td>"
                f"<td class=t>{_stamp(c['first_programme_at'], tz)}</td><td class=t>{_stamp(c['last_programme_at'], tz)}</td>"
                f"<td class=t>{_stamp(c.get('checked_at'), tz)}</td><td class=adm>{acts}</td></tr>")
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
                    f"<td>{x.get('last_channels') or 0}</td><td>{x.get('last_programmes') or 0}</td><td class=dim>{state}</td>"
                    f"<td class=adm>{_runbox(f'/api/admin/kit/sources/{x['id']}/run', f'/api/admin/kit/sources/{x['id']}/state', f'/api/admin/kit/sources/{x['id']}/stop', '⟳ Обновить источник', True, 'Собрать все каналы этого источника и пересобрать XML набора')}</td></tr>")
        srcs = "".join(src_row(x) for x in sources)
        head = (f"<p class=dim>Обновлён {_stamp(mtime or pack.get('last_build_at'), tz)} ({html.escape(pack.get('tz') or '')}){_shift_badge(pack, store.pack_shift(pack['id']))} · "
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
            filters = ("<p class=bar>" + " · ".join([filt("Все каналы", ""), filt("Каналы в Stalker", "stalker", len(sinfo.get("all") or [])),
                                                       filt("Найдены в Stalker", "found", sinfo["found"]),
                                                       filt("Не найдены на Stalker", "missing", sinfo["missing"]),
                                                       filt("Лишние в Stalker", "extra", len(sinfo["extra"]))])
                       + "</p>")
        else:
            sline = "<p class=dim>Сверка со Stalker ещё не делалась — нажмите «Проверить ID в Stalker» (само делается раз в 6 часов).</p>"
            filters = ""
        if pinfo:
            sline += (f"<p class=dim>TV Guide ПК: файл <code>{html.escape('mip_' + pinfo['pc_key'] + '.xml') if pinfo['pc_key'] else '— не найден'}</code> "
                      f"({pinfo['pc_total']} каналов) · найдено каналов набора в файле ПК: {pinfo['in_pc']} из {pinfo['total']} · "
                      f"с ID в Stalker: {pinfo['in_stalker']}</p>")
        packrun = _runbox(f"/api/admin/kit/packs/{pack['id']}/build", f"/api/admin/kit/packs/{pack['id']}/state",
                          f"/api/admin/kit/packs/{pack['id']}/stop", "⟳ Обновить весь набор", True, "Собрать телепрограмму всех источников набора заново")
        refresh = (f"<p class=bar>{packrun} <button class=adm data-refresh='/api/admin/kit/packs/{pack['id']}/stalker/refresh' title='Заново прочитать каналы Stalker и найти ID каждого канала набора. На Stalker ничего не пишется'>Проверить ID в Stalker</button> "
                   f"<button class=adm data-refresh='/api/admin/kit/packs/{pack['id']}/pc/refresh' title='Сопоставить каналы набора с файлом TvGuide с ПК: id на ПК → ID в Stalker'>Сопоставить с TV Guide ПК</button> "
                   f"<button class='adm mini' data-refresh='/api/admin/kit/packs/{pack['id']}/pc/keep-only' title='Отключить (не удалять) каналы набора, которых нет в файле TvGuide ПК. Нужно после сопоставления'>Оставить только каналы ПК</button> "
                   "<span id=refresh-note class=dim></span></p>")
        if st == "stalker" and sinfo:
            by_x: dict[str, list] = {}
            for cc in store.list_channels(pack["id"]):
                for m in smatch.get(cc["id"], []):
                    by_x.setdefault(m["xmltv_id"], []).append(cc)
            allr = sinfo.get("all") or []
            needle2 = q.strip().lower()
            lines, with_pack = [], 0
            for r in allr:
                nm = re.sub(r"<[^>]+>", "", r.get("name") or "")
                mine = by_x.get(r["xmltv_id"], [])
                if needle2 and needle2 not in nm.lower() and needle2 not in (r["xmltv_id"] or "").lower() and not any(needle2 in x["name"].lower() for x in mine):
                    continue
                with_pack += bool(mine)
                who = ", ".join(f"<a href='/kit/view/{html.escape(slug)}/{x['id']}'>{html.escape(x['name'])}</a>" for x in mine) \
                    or "<span style='color:#f0c36b'>нет в наборе</span>"
                lines.append(f"<tr><td><code>{html.escape(r['xmltv_id'])}</code></td><td>№{_n(r.get('number'))}</td>"
                             f"<td>{html.escape(nm)}</td><td class=dim>{'включён' if r.get('status') else 'выключен'}</td><td>{who}</td></tr>")
            note2 = ("" if allr else "<p class=dim>Список появится после нажатия «Проверить ID в Stalker».</p>")
            sform = (f"<form class=bar><input type=hidden name=st value=stalker><input name=q value='{html.escape(q, quote=True)}' "
                     "placeholder='Поиск: название или ID в Stalker'> <button>Найти</button></form>")
            return _page(pack["title"], head + refresh + sline + filters
                         + f"<h2>Каналы в Stalker с префиксом <code>{html.escape(sinfo['prefix'] or '—')}</code>: {len(lines)} из {len(allr)}</h2>"
                         + "<p class=dim>Все каналы портала, у которых ID ЭПГ этого набора. В последней колонке — какой канал набора им соответствует.</p>"
                         + sform + note2 + "<div style='overflow-x:auto'><table><tr><th>ID в Stalker</th><th>№</th><th>Название в Stalker</th><th>Статус</th><th>Канал набора</th></tr>"
                         + "".join(lines) + "</table></div>")
        if st == "extra" and sinfo:
            extra_rows = "".join(
                f"<tr><td><code>{html.escape(r['xmltv_id'])}</code></td><td>№{_n(r.get('number'))}</td>"
                f"<td>{html.escape(re.sub(r'<[^>]+>', '', r.get('name') or ''))}</td>"
                f"<td class=dim>{'включён' if r.get('status') else 'выключен'}</td></tr>" for r in sinfo["extra"])
            return _page(pack["title"], head + refresh + sline + filters + "<h2>Есть в Stalker, но нет в наборе</h2>"
                         + ("<table><tr><th>ID в Stalker</th><th>№</th><th>Название в Stalker</th><th>Статус</th></tr>" + extra_rows + "</table>"
                            if extra_rows else "<p class=dim>Таких нет.</p>"))
        body = (head + refresh + sline + filters + "<h2>Источники</h2><p class=dim>Нажмите на название источника, чтобы увидеть только его каналы и программы.</p><table><tr><th>Источник</th><th>Последний сбор</th><th>Каналов</th><th>Передач</th><th>Статус</th><th class=adm>Обновить</th></tr>"
                + srcs + "</table><h2>Каналы" + (f" источника «{html.escape(chosen['name'])}» · <a href='?'>показать все источники</a>" if chosen is not None else "") + "</h2>" + form
                + "<div style='overflow-x:auto'><table><tr><th>№</th><th></th><th>Канал и источник</th><th>ID на выходе (в XML)</th><th>ID в Stalker</th><th>Сопоставление с TV Guide ПК</th>"
                + "<th>№ на сайте</th><th>Регион</th><th>Категория</th><th>Передач</th><th>Программа с</th><th>Программа до</th><th>Обновлён</th><th class=adm>Действия</th></tr>"
                + "".join(rows) + "</table></div><p class=bar>" + " · ".join(nav) + "</p>")
        return _page(pack["title"], body)

    @router.get("/kit/view/{slug}/{channel_id}")
    def channel_page(slug: str, channel_id: int):
        pack = store.get_pack_by_slug(slug)
        ch = store.get_channel(channel_id) if pack else None
        if not pack or not ch or ch["pack_id"] != pack["id"]:
            return HTMLResponse("Канал не найден", status_code=404)
        tz = resolve_zone(pack.get("tz") or "Europe/Kyiv")
        shift = store.channel_shift(channel_id)
        zone = pack.get("shift_zone") or ""
        ptz = pack.get("tz") or "Europe/Kyiv"
        progs = [{**p, "start_utc": p["start_utc"] + shift + zone_term(ptz, zone, p["start_utc"]), "stop_utc": p["stop_utc"] + shift + zone_term(ptz, zone, p["start_utc"])}
                 for p in store.all("SELECT * FROM programmes WHERE channel_id=? ORDER BY start_utc", (channel_id,))]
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
                + kv("ID в Stalker", _stalker_cell(store.get_stalker_pack(pack["id"]), store.stalker_matches(pack["id"]).get(ch["id"]), ch["id"], pack["id"]))
                + kv("Сопоставление с TV Guide ПК", _pc_cell(store.get_pc_pack(pack["id"]), store.pc_matches(pack["id"]).get(ch["id"])))
                + kv("Регион", html.escape(str(ch.get("region") or "—")))
                + kv("Категория", html.escape(ch.get("category") or "—"))
                + kv("Место в наборе", str(ch["position"]))
                + kv("В файле XML", "да" if ch["enabled"] else "нет (канал выключен)")
                + kv("Передач", str(len(progs)))
                + kv("Обновлён", _stamp(ch.get("checked_at"), tz) + (f" <span style='color:#ff8a8a'>· {html.escape(ch['last_error'])}</span>" if ch.get("last_error") else ""))
                + kv("Обновить", _runbox(f"/api/admin/kit/channels/{ch['id']}/run", f"/api/admin/kit/channels/{ch['id']}/state",
                                         f"/api/admin/kit/channels/{ch['id']}/stop", "⟳ Обновить этот канал", True, "Обновить телепрограмму только этого канала и пересобрать XML"))
                + kv("Программа с / до", f"{_stamp(first, tz)} — {_stamp(last, tz)}")
                + kv("Часовой пояс набора", html.escape(pack.get("tz") or "") + _shift_badge(pack, shift)) + "</table>")
        body = (info + "<h2>Программа</h2>"
                + ("<table><tr><th>Время</th><th>Длит.</th><th>Название</th><th>Описание</th></tr>" + "".join(rows) + "</table>"
                   if rows else "<p class=dim>Программы нет.</p>"))
        return _page(ch["name"], body, crumbs)

    return router
