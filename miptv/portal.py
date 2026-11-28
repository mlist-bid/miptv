from contextlib import contextmanager
from dataclasses import dataclass
import json
import re
from threading import Condition, RLock, local
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

UA = "Mozilla/5.0 (QtEmbedded; U; Linux; C) AppleWebKit/533.3 (KHTML, like Gecko) MAG200 stbapp ver: 4 rev: 2721 Safari/533.3"


class PortalError(RuntimeError):
    pass


class PortalDown(PortalError):
    """Портал недоступен или не принимает вход (сеть, handshake, логин) — это не вина фильма: фильм пропускать нельзя."""


class NoFreeDevice(PortalDown):
    """Все подходящие служебные входы заняты: это временно (канал ждёт и пробует снова), фильм пропускать нельзя."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_json(req, timeout):
    with build_opener(NoRedirect()).open(req, timeout=timeout) as response:
        return json.load(response)


def strip_player(cmd):
    return re.sub(r"^(ffmpeg|ffrt\d*|auto)\s+", "", cmd.strip(), flags=re.I)


def http_url(value):
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username
    except ValueError:
        return False


@dataclass(frozen=True)
class Device:
    mac: str
    serial: str
    device_id: str
    device_id2: str


class Portal:
    def __init__(self, url, device, transport=http_json):
        if not http_url(url):
            raise PortalError("Адрес портала не настроен")
        self.root = url.strip().rstrip("/")
        if self.root.lower().endswith("/c"):
            self.root = self.root[:-2]
        self.device = device
        self.transport = transport
        self.api = self.token = None
        self.lock = RLock()
        self.scan = local()

    @contextmanager
    def scan_requests(self, stop, interval):
        self.scan.stop = stop
        self.scan.interval = interval
        self.scan.last = None
        try:
            yield self
        finally:
            self.scan.stop = None

    def raw(self, api, kind, action, bearer=None, **params):
        headers = {
            "User-Agent": UA, "X-User-Agent": "Model: MAG250; Link: WiFi",
            "Cookie": f"mac={quote(self.device.mac, safe='')}; stb_lang=ru; timezone=Europe/Berlin",
            "Referer": self.root + "/c/",
        }
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        query = urlencode(dict(type=kind, action=action, JsHttpRequest="1-xml", **params), quote_via=quote)
        stop = getattr(self.scan, "stop", None)
        if stop is not None:
            deadline = self.scan.last + self.scan.interval if self.scan.last is not None else monotonic()
            while not stop.is_set():
                delay = deadline - monotonic()
                if delay <= 0:
                    break
                stop.wait(delay)
            if stop.is_set():
                raise PortalError("Сканирование остановлено")
            self.scan.last = monotonic()
        result = self.transport(Request(f"{api}?{query}", headers=headers), 25)
        if not isinstance(result, dict) or "js" not in result:
            raise PortalError("Портал вернул ответ в неизвестном формате")
        return result["js"]

    def login(self):
        self.api = self.token = None
        for suffix in ("/portal.php", "/stalker_portal/server/load.php", "/server/load.php"):
            api = self.root + suffix
            try:
                handshake = self.raw(api, "stb", "handshake", token="")
                token = handshake.get("token") if isinstance(handshake, dict) else None
                if token:
                    break
            except (OSError, ValueError, PortalError):
                continue
        else:
            raise PortalError("Stalker handshake не прошёл")
        params = dict(hd=1, auth_second_step=1, sn=self.device.serial,
                      device_id=self.device.device_id, device_id2=self.device.device_id2)
        profile = self.raw(api, "stb", "get_profile", token, **params)
        if not isinstance(profile, dict) or not profile.get("id"):
            profile = self.raw(api, "stb", "get_profile", token, **params, stb_type="MAG200")
        if not isinstance(profile, dict) or not profile.get("id"):
            raise PortalError("Stalker не выдал профиль устройства")
        self.api, self.token = api, token

    def verify(self):
        """Вход только по MAC/ID (как будет всегда) и чтение каталога: подтверждает, что доступ реально есть."""
        self.login()
        result = self.call("vod", "get_categories")
        if not isinstance(result, list):
            raise PortalError("Портал вошёл, но не отдал список категорий")
        return len([c for c in result if str(c.get("id")) not in ("*", "0", "None")])

    def authorize(self, login, password):
        """Первый вход по логину и паролю Stalker: портал привязывает к ним наши MAC/serial/device id.
        Дальше вход идёт только по этим данным (login()). Пароль нигде не сохраняется."""
        self.api = self.token = None
        for suffix in ("/portal.php", "/stalker_portal/server/load.php", "/server/load.php"):
            api = self.root + suffix
            try:
                handshake = self.raw(api, "stb", "handshake", token="")
                token = handshake.get("token") if isinstance(handshake, dict) else None
                if token:
                    break
            except (OSError, ValueError, PortalError):
                continue
        else:
            raise PortalError("Stalker handshake не прошёл")
        self.raw(api, "stb", "get_profile", token, hd=1, sn=self.device.serial,
                 device_id=self.device.device_id, device_id2=self.device.device_id2)
        answer = self.raw(api, "stb", "do_auth", token, login=login, password=password,
                          device_id=self.device.device_id, device_id2=self.device.device_id2)
        if answer is False or (isinstance(answer, dict) and answer.get("error")):
            raise PortalError("Портал не принял логин и пароль")
        self.login()

    def call(self, kind, action, **params):
        with self.lock:
            down = None
            for attempt in range(2):
                try:
                    if self.api is None:
                        self.login()
                    response = self.raw(self.api, kind, action, self.token, **params)
                    if isinstance(response, dict) and str(response.get("error", "")).casefold() in {
                        "authorization failed", "unauthorized", "invalid token",
                    }:
                        raise PortalError("Сессия Stalker истекла")
                    return response
                except (OSError, ValueError, PortalError) as exc:
                    self.api = self.token = None
                    # причина попадает в журнал (раньше было просто «завершился ошибкой»); тексты наши, без токенов
                    reason = str(exc) if isinstance(exc, PortalError) else "ответ не в формате JSON" if isinstance(exc, ValueError) else type(exc).__name__
                    if isinstance(exc, OSError) or (isinstance(exc, PortalError) and str(exc) != "Сессия Stalker истекла"):
                        down = str(exc) or type(exc).__name__
                    if attempt == 0 and isinstance(exc, HTTPError) and exc.code == 429:
                        break
            if down:
                raise PortalDown(f"Портал недоступен или не принимает вход ({action}): {down[:120]}") from None
            raise PortalError(f"Запрос Stalker завершился ошибкой ({action}): {reason[:80]}") from None

    def categories(self):
        result = self.call("vod", "get_categories")
        if not isinstance(result, list):
            raise PortalError("Категории Stalker недоступны")
        return result

    def ordered_list(self, category, page):
        result = self.call("vod", "get_ordered_list", category=category, sortby="added", p=page)
        if not isinstance(result, dict) or not isinstance(result.get("data"), list):
            raise PortalError("Страница каталога недоступна")
        return result

    def link(self, cmd):
        result = self.call("vod", "create_link", cmd=cmd, forced_storage=0, disable_ad=0)
        link = strip_player(str(result.get("cmd") or "")) if isinstance(result, dict) else ""
        direct = strip_player(cmd)
        if http_url(link):
            return link
        if direct.startswith("/") and not direct.startswith("//"):
            direct = urljoin(self.root, direct)
        if http_url(direct) and link.startswith("?"):
            return direct.split("#", 1)[0].split("?", 1)[0] + link
        if http_url(direct) and link.startswith("&"):
            base = direct.split("#", 1)[0]
            return base + (link if "?" in base else "?" + link[1:])
        raise PortalError("Stalker не выдал ссылку на фильм")


class PortalPool:
    def pick_device(self, name):
        """MAC (в нижнем регистре) служебного входа по логину или MAC; пустое имя — нет выбора."""
        name = str(name or "").strip().casefold()
        for item in self.config.json("SERVICE_DEVICES", []):
            if name and name in {str(item.get("login", "")).casefold(), str(item.get("mac", "")).casefold()}:
                return item["mac"].casefold()
        return None

    def __init__(self, config, factory=Portal):
        self.config, self.factory = config, factory
        self.condition = Condition()
        self.clients = {}
        self.active = {}
        self.owners = {}

    def owner_mac(self, owner):
        with self.condition:
            return self.owners.get(owner)

    def scan_mac(self):
        """MAC сканирования каталога: выбранный в настройках, иначе ПЕРВЫЙ в списке (остальные остаются каналам)."""
        chosen = self.pick_device(self.config.get("SCAN_DEVICE"))
        if chosen:
            return chosen
        devices = [d for d in self.config.json("SERVICE_DEVICES", []) if d.get("mac")]
        return devices[0]["mac"].casefold() if devices else None

    def reserved(self, owner):
        """MAC, закреплённые за другими включёнными каналами: канал «авто» (без закрепления) их не занимает,
        иначе при перезапуске канала его MAC уводил соседний (так «Биография» забирала MAC «Фантастики»)."""
        database = getattr(self.config, "db", None)
        if database is None:
            return set()
        found = set()
        try:
            with database.read() as conn:
                rows = conn.execute("SELECT id,rules FROM channels WHERE desired=1").fetchall()
            for row in rows:
                if row["id"] == owner:
                    continue
                mac = self.pick_device(json.loads(row["rules"]).get("device"))
                if mac:
                    found.add(mac)
        except (ValueError, TypeError, AttributeError):
            return set()
        return found

    @contextmanager
    def lease(self, stop=None, timeout=60, prefer=None, owner=None, avoid=None, soft=False):
        """prefer — закрепление (строгое; при soft=True — лишь предпочтение), avoid — MAC, которого стоит избегать."""
        deadline = monotonic() + timeout
        taken = self.reserved(owner)
        with self.condition:
            while True:
                url = self.config.get("PORTAL_URL")
                devices = [Device(**{k: d[k] for k in Device.__dataclass_fields__}) for d in self.config.json("SERVICE_DEVICES", [])]
                limit = int(self.config.get("MAC_LIMIT"))
                if not url or not devices:
                    raise PortalError("Настройте портал и служебные устройства")
                if stop and stop.is_set():
                    raise PortalError("Ожидание устройства отменено")
                chosen = None
                if prefer is not None:
                    chosen = self.pick_device(prefer)
                    if chosen and not soft:
                        devices = [d for d in devices if d.mac.casefold() == chosen]
                    elif not chosen and str(prefer).strip() and not soft:
                        raise PortalError("Выбранный служебный вход не найден в настройках")
                available = [d for d in devices if self.active.get(d.mac.casefold(), 0) < limit]
                if taken and not chosen:
                    # без закрепления: чужие закреплённые MAC не трогаем (сканер, если свободных больше нет, берёт любой)
                    spare = [d for d in available if d.mac.casefold() not in taken]
                    available = spare if (spare or not soft) else available
                if soft and chosen and any(d.mac.casefold() == chosen for d in available):
                    available = [d for d in available if d.mac.casefold() == chosen]
                elif avoid and not chosen:
                    # MAC сканера каналы обходят; берут его лишь когда других свободных нет (запас на подготовку следующего фильма)
                    others = [d for d in available if d.mac.casefold() != str(avoid).casefold()]
                    available = others or available
                if available:
                    device = min(available, key=lambda d: self.active.get(d.mac.casefold(), 0))
                    mac = device.mac.casefold()
                    key = (url, device)
                    if key not in self.clients:
                        self.clients = {k: v for k, v in self.clients.items() if k[0] == url and k[1] in devices}
                        self.clients[key] = self.factory(url, device)
                    client = self.clients[key]
                    self.active[mac] = self.active.get(mac, 0) + 1
                    if owner:
                        self.owners[owner] = mac
                    break
                if monotonic() >= deadline:
                    raise NoFreeDevice("Свободных служебных устройств нет")
                self.condition.wait(min(0.25, max(0, deadline - monotonic())))
        try:
            yield client
        finally:
            with self.condition:
                self.active[mac] -= 1
                if owner and self.owners.get(owner) == mac:
                    self.owners.pop(owner, None)
                self.condition.notify_all()
