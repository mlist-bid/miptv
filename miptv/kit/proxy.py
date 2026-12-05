"""Прокси для сайтов, которые закрыты для IP сервера (бан хостинга, «недоступно в вашей стране»).

Панель → Сервер → «Прокси для EPG»: адрес прокси (http://логин:пароль@хост:порт) и список сайтов, которые качать через него.
Остальные сайты идут напрямую. Действует на скрипты KIT (HttpxFetcher)."""
from __future__ import annotations

_url = ""
_hosts: list[str] = []


def set_rules(url: str, hosts: list[str]) -> None:
    global _url, _hosts
    _url = (url or "").strip()
    _hosts = [h.strip().lower() for h in hosts if h.strip()]


def parse_hosts(text: str) -> list[str]:
    parts = (text or "").replace(",", "\n").replace(";", "\n").split()
    return [p.strip().lower().removeprefix("https://").removeprefix("http://").strip("/") for p in parts if p.strip()]


def proxy_for(host: str) -> str:
    """Адрес прокси для хоста или пустая строка (напрямую). «*» в списке — все сайты; «bnt.bg» подходит и для www.bnt.bg."""
    if not _url or not _hosts:
        return ""
    host = (host or "").lower()
    for rule in _hosts:
        if rule == "*" or host == rule or host.endswith("." + rule):
            return _url
    return ""
