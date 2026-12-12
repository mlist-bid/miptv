"""Прокси для сайтов, которые закрыты для IP сервера (бан хостинга, «недоступно в вашей стране»).

Панель → Сервер → «Прокси для EPG»: адрес прокси (http://логин:пароль@хост:порт) и список сайтов, которые качать через него.
Остальные сайты идут напрямую. Действует на скрипты KIT (HttpxFetcher)."""
from __future__ import annotations

import socket
import time
from urllib.parse import urlsplit

_url = ""
_hosts: list[str] = []
_ua_urls: list[str] = []
_ua_hosts: list[str] = []
_md_url = ""
_md_hosts: list[str] = []
_alive_cache: dict[str, tuple[float, bool]] = {}


def set_md_rules(url: str, hosts: list[str]) -> None:
    """Прокси «Молдова» (свой yai-proxy на сервере в Молдове): сайты из списка качаются через него, остальные правила не меняются."""
    global _md_url, _md_hosts
    _md_url = (url or "").strip()
    _md_hosts = [h.strip().lower() for h in hosts if h.strip()]


def set_ua_rules(urls: list[str], hosts: list[str]) -> None:
    """Прокси с украинским IP (несколько серверов): сайты из списка качаются через первый живой."""
    global _ua_urls, _ua_hosts
    _ua_urls = [u.strip() for u in urls if u.strip()]
    _ua_hosts = [h.strip().lower() for h in hosts if h.strip()]


def parse_urls(text: str) -> list[str]:
    return [p.strip() for p in (text or "").replace(",", "\n").replace(";", "\n").split() if p.strip()]


def alive(url: str, ttl: float = 30.0) -> bool:
    """Принимает ли прокси соединения (проверка порта, результат помнится 30 секунд)."""
    now = time.monotonic()
    hit = _alive_cache.get(url)
    if hit and now - hit[0] < ttl:
        return hit[1]
    u = urlsplit(url)
    ok = False
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=3):
            ok = True
    except OSError:
        ok = False
    _alive_cache[url] = (now, ok)
    return ok


def ua_pick() -> str:
    """Первый отвечающий украинский прокси; если не отвечает ни один — первый (пусть скачивание честно покажет ошибку)."""
    for url in _ua_urls:
        if alive(url):
            return url
    return _ua_urls[0] if _ua_urls else ""


def set_rules(url: str, hosts: list[str]) -> None:
    global _url, _hosts
    _url = (url or "").strip()
    _hosts = [h.strip().lower() for h in hosts if h.strip()]


def parse_hosts(text: str) -> list[str]:
    parts = (text or "").replace(",", "\n").replace(";", "\n").split()
    return [p.strip().lower().removeprefix("https://").removeprefix("http://").strip("/") for p in parts if p.strip()]


def proxy_for(host: str) -> str:
    """Адрес прокси для хоста или пустая строка (напрямую). «*» в списке — все сайты; «bnt.bg» подходит и для www.bnt.bg."""
    host = (host or "").lower()
    if _md_url and _md_hosts:
        for rule in _md_hosts:
            if rule == "*" or host == rule or host.endswith("." + rule):
                return _md_url
    if _ua_urls and _ua_hosts:
        for rule in _ua_hosts:
            if rule == "*" or host == rule or host.endswith("." + rule):
                return ua_pick()
    if not _url or not _hosts:
        return ""
    for rule in _hosts:
        if rule == "*" or host == rule or host.endswith("." + rule):
            return _url
    return ""
