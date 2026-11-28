"""Bounded, direct HTTP checks for public stream URLs."""
import os
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from ipaddress import ip_address
from queue import Empty, Queue
import socket
from threading import BoundedSemaphore, Thread
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit
import ssl

SLOTS = BoundedSemaphore(2)


def token_applies(url):
    """Главный токен подставляем только на серверы оператора (по умолчанию 195.234.6.*), а не на чужие хосты плейлиста.
    Список префиксов хоста: переменная MIPTV_TOKEN_HOSTS через запятую; «*» — на все адреса."""
    prefixes = [item.strip() for item in os.environ.get("MIPTV_TOKEN_HOSTS", "195.234.6.").split(",") if item.strip()]
    if "*" in prefixes:
        return True
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    return any(host.startswith(prefix) for prefix in prefixes)


def with_token(url, token):
    """Добавляет общий токен Flussonic (?token=), если в адресе канала его ещё нет и адрес принадлежит серверу оператора."""
    token = (token or "").strip()
    if not token or "token=" in url or not token_applies(url):
        return url
    base, _, fragment = url.partition("#")
    return base + ("&" if "?" in base else "?") + "token=" + quote(token, safe="") + ("#" + fragment if fragment else "")


def public(address):
    ip = ip_address(address)
    return ip.is_global and not ip.is_multicast


def probe(url):
    if not SLOTS.acquire(blocking=False):
        return {"ok": False, "message": "Уже выполняются две проверки"}
    result = Queue(maxsize=1)
    deadline = monotonic() + 5

    def work():
        try:
            result.put(check(url, deadline))
        except Exception as error:  # noqa: BLE001 — показываем причину, а не общее «недоступен»
            result.put({"ok": False, "message": explain(error) + where(url)})
        finally:
            SLOTS.release()

    Thread(target=work, daemon=True, name="playlist-probe").start()
    try:
        return result.get(timeout=max(0, deadline - monotonic()))
    except Empty:
        return {"ok": False, "message": "Сервер не получил ответ от потока за 5 секунд" + where(url)}


def where(url):
    """Куда именно стучались (без токена и пути)."""
    parts = urlsplit(url)
    try:
        return f" [{parts.hostname}:{parts.port or (443 if parts.scheme == 'https' else 80)}]"
    except ValueError:
        return ""


def explain(error):
    if isinstance(error, socket.gaierror):
        return "Адрес потока не найден в DNS"
    if isinstance(error, ConnectionRefusedError):
        return "Сервер потока отказал в соединении (порт закрыт)"
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "Сервер потока не ответил вовремя"
    if isinstance(error, ssl.SSLError):
        return "Ошибка HTTPS у сервера потока: " + str(error)[:80]
    if isinstance(error, ConnectionResetError):
        return "Сервер потока оборвал соединение"
    return "Поток недоступен: " + type(error).__name__ + " " + str(error)[:80]


HINTS = {401: "нет доступа: токен не принят", 403: "доступ запрещён: токен не подошёл или привязан к другому IP",
         404: "поток с таким именем не найден на сервере", 410: "токен истёк"}


def check(url, deadline, hops=0):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        return {"ok": False, "message": "Нужен адрес HTTP(S) без логина и пароля"}
    port = parts.port or (443 if parts.scheme == "https" else 80)
    addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    if not addresses or any(not public(item[4][0]) for item in addresses):
        return {"ok": False, "message": "Проверка доступна для публичных адресов"}
    family, kind, protocol, _, address = addresses[0]

    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    def pinned_connection(*args, **kwargs):
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining())
            sock.connect(address)
            return sock
        except BaseException:
            sock.close()
            raise

    target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    connector = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    for method in ("HEAD", "GET"):
        with closing(connector(parts.hostname, port, timeout=remaining())) as conn:
            conn._create_connection = pinned_connection
            conn.request(method, target, headers={"Range": "bytes=0-0"} if method == "GET" else {})
            response = conn.getresponse()
            try:
                status = response.status
                location = response.getheader("Location")
                if method == "GET" and 200 <= status < 300:
                    response.read(1)
            finally:
                response.close()
        if status in {301, 302, 303, 307, 308} and location and hops < 3:
            return check(urljoin(url, location), deadline, hops + 1)
        if status not in {405, 501} or method == "GET":
            note = HINTS.get(status, "")
            return {"ok": 200 <= status < 300, "message": f"HTTP {status}" + (f" — {note}" if note and status >= 400 else "")}



FETCH_SLOTS = BoundedSemaphore(8)


def fetch(url, seconds=20, limit=30_000_000):
    """Прямой GET публичного адреса для серверного предпросмотра (браузер сам не может: нет CORS у потока).
    Возвращает (status, content_type, body). Только публичные адреса, соединение привязано к проверенному IP."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ValueError("Нужен адрес HTTP(S) без логина и пароля")
    if not FETCH_SLOTS.acquire(blocking=False):
        raise OSError("Слишком много одновременных запросов")
    try:
        deadline = monotonic() + seconds
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
        if not addresses or any(not public(a[4][0]) for a in addresses):
            raise ValueError("Доступны только публичные адреса")
        family, kind, protocol, _, address = addresses[0]

        def pinned(*args, **kwargs):
            sock = socket.socket(family, kind, protocol)
            try:
                sock.settimeout(max(0.1, deadline - monotonic()))
                sock.connect(address)
                return sock
            except BaseException:
                sock.close()
                raise

        connector = HTTPSConnection if parts.scheme == "https" else HTTPConnection
        with closing(connector(parts.hostname, port, timeout=seconds)) as conn:
            conn._create_connection = pinned
            conn.request("GET", (parts.path or "/") + ("?" + parts.query if parts.query else ""))
            response = conn.getresponse()
            body = response.read(limit + 1)
            if len(body) > limit:
                raise OSError("Ответ слишком большой для предпросмотра")
            return response.status, response.getheader("Content-Type") or "", body
    finally:
        FETCH_SLOTS.release()
