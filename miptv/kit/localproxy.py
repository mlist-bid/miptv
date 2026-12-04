"""Встроенные «прокси» для провайдеров КИТ, которым нужен промежуточный скрипт.

В КИТ на компьютере такие провайдеры (meuguia-tv, rte.ie) работали через маленький локальный сервер
(proxy.ps1 / proxy.py + start_proxy.bat), который слушал 127.0.0.1:18766 / :8088, сам ходил на сайт,
разбирал страницу и отдавал КИТу простой XML. Здесь тот же разбор встроен в панель: когда скрипт провайдера
обращается к такому адресу, панель делает всё внутри себя — запускать .bat на компьютере не нужно.
"""
from __future__ import annotations

import html as htmllib
import json
import re
import threading
from datetime import date, datetime, timedelta, timezone
from time import monotonic
from urllib.parse import urlsplit
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

RTE_PORT = 8088
MEUGUIA_PORT = 18766
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
CACHE_TTL = 600.0  # как в proxy.ps1: страница канала держится 10 минут, чтобы не качать её на каждый день

_PT_WEEKDAYS = ["domingo", "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado"]
_cache: dict[str, tuple[float, date, dict[str, str]]] = {}
_cache_lock = threading.Lock()


def is_local_proxy_url(url: str) -> bool:
    parts = urlsplit(url)
    return (parts.hostname or "").lower() in LOCAL_HOSTS and parts.port in (RTE_PORT, MEUGUIA_PORT)


def _esc(text: str) -> str:
    return xml_escape(text or "")


# ---------- rte.ie (порт 8088) ----------
def _rte(url: str, get_text) -> str:
    """http://127.0.0.1:8088/?url=<адрес data-feed> → <schedule><item><t><n><s><d>…"""
    raw = urlsplit(url)
    query = url.split("?url=", 1)[1] if "?url=" in url else ""
    target = query or (("https://www.rte.ie" + raw.path) if raw.path not in ("", "/") else "")
    if not target.startswith("http"):
        target = "https://www.rte.ie" + target
    data = json.loads(get_text(target))
    items = data.get("item") or []
    out = ["<schedule>"]
    for it in items:
        summary = it.get("summary") or {}
        desc = summary.get("long") or summary.get("medium") or summary.get("short") or ""
        parts = []
        season = (it.get("season") or {}).get("number")
        episode = (it.get("episode") or {}).get("number")
        ep_title = (it.get("episode") or {}).get("title")
        if season:
            parts.append(f"Season {season}")
        if episode:
            parts.append(f"Ep {episode}")
        if ep_title:
            parts.append(f'"{ep_title}"')
        out.append(
            f"<item><t>{_esc(str(it.get('dateTime', '')))}</t><n>{_esc(str(it.get('title', '')))}</n>"
            f"<s>{_esc(', '.join(parts))}</s><d>{_esc(desc)}</d></item>"
        )
    out.append("</schedule>")
    return "\n".join(out)


# ---------- meuguia.tv (порт 18766) ----------
def _meuguia_today() -> date:
    return datetime.now(timezone.utc).astimezone(ZoneInfo("America/Sao_Paulo")).date()


def _meuguia_days(channel: str, today: date, get_text) -> dict[str, str]:
    with _cache_lock:
        hit = _cache.get(channel)
        if hit and hit[0] > monotonic() and hit[1] == today:
            return hit[2]
    page = get_text("https://meuguia.tv/programacao/canal/" + channel)
    page = re.sub(r"(?s)<!--.*?-->", "", page)
    block = re.search(r'(?s)<ul class="mw">(.*?)</ul>', page)
    listing = block.group(1) if block else ""
    headings = list(re.finditer(r'<li class="subheader devicepadding">([^,<]+),\s*(\d{1,2})/(\d{1,2})</li>', listing))
    if not headings:
        raise ValueError("MeuGuia не вернул заголовки с датами (канал убран или сменилась вёрстка)")
    days: dict[str, str] = {}
    previous: date | None = None
    for i, h in enumerate(headings):
        found: date | None = None
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                cand = date(year, int(h.group(3)), int(h.group(2)))
            except ValueError:
                continue
            if (abs((cand - today).days) <= 31
                    and _PT_WEEKDAYS[(cand.weekday() + 1) % 7] == h.group(1).strip()
                    and (previous is None or cand > previous)):
                found = cand
                break
        if found is None:
            raise ValueError(f"Неверный или устаревший заголовок даты MeuGuia: {h.group(0)[:80]}")
        previous = found
        if found < today or found >= today + timedelta(days=8):
            continue
        end = headings[i + 1].start() if i + 1 < len(headings) else len(listing)
        chunk = listing[h.end():end]
        items = re.finditer(
            r"""(?s)<div class=['"]lileft time['"]>\s*((?:[01]\d|2[0-3]):[0-5]\d)\s*</div>\s*<div class="licontent">\s*<h2>(.*?)</h2>""",
            chunk)
        seen: set[str] = set()
        xml = ["<schedule>"]
        for m in items:
            name = htmllib.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
            key = f"{m.group(1)}|{name}"
            if name and key not in seen:
                seen.add(key)
                xml.append(f"<item><t>{m.group(1)}</t><n>{_esc(name)}</n></item>")
        xml.append("</schedule>")
        days[found.isoformat()] = "".join(xml)
    with _cache_lock:
        _cache[channel] = (monotonic() + CACHE_TTL, today, days)
    return days


def _meuguia(url: str, get_text) -> str:
    """http://127.0.0.1:18766/schedule/<КАНАЛ>/<yyyy-mm-dd> → <schedule><item><t>HH:mm</t><n>…"""
    m = re.fullmatch(r"/schedule/([A-Z0-9]{1,12})/(\d{4}-\d{2}-\d{2})", urlsplit(url).path)
    if not m:
        raise ValueError("Неверный адрес для встроенного MeuGuia-прокси")
    channel, iso = m.groups()
    try:
        wanted = date.fromisoformat(iso)
    except ValueError:
        raise ValueError("Неверная дата в адресе") from None
    today = _meuguia_today()
    if wanted < today or wanted >= today + timedelta(days=8):
        return "<schedule/>"
    return _meuguia_days(channel, today, get_text).get(iso, "<schedule/>")


def handle(url: str, get_text) -> str | None:
    """Если адрес — локальный прокси КИТ, вернуть его ответ (get_text(url) — обычная загрузка страницы); иначе None."""
    if not is_local_proxy_url(url):
        return None
    port = urlsplit(url).port
    if port == RTE_PORT:
        return _rte(url, get_text)
    return _meuguia(url, get_text)
