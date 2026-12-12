"""Фоновый сбор телепрограммы (KIT-скрипты и XMLTV), ретраи, паузы и планировщик."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import io
import os
import re
import threading
from time import monotonic, sleep, time
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

from . import lowprio
from .dsl import DslError, HttpxFetcher, KitScriptRunner, UnsupportedProviderError, clean_text, fix_unicode_escapes, is_chromium_provider
from .store import KEEP_FUTURE_DAYS, KEEP_PAST_DAYS, KitStore, parse_day_times, parse_schedule_times, resolve_zone
from .xmltv import write_pack_xmltv

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

DEFAULT_MIN_INTERVAL = 0.4
DEFAULT_TIMEOUT = 30.0
DEFAULT_RETRIES = 2
XMLTV_TS_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\s*([+-]\d{4}))?$")


class BuildCancelled(BaseException):
    """Сбор остановлен кнопкой «Стоп» (BaseException, чтобы его не проглотили общие `except Exception`)."""


class BuildControl:
    """Общее состояние одного сбора: кнопка «Стоп» + живой прогресс (каналы, запросы, мегабайты, «ждём ответ N с»)."""

    def __init__(self, pack_title: str = ""):
        self.cancel = threading.Event()
        self.skip_sources: set[int] = set()
        self.lock = threading.Lock()
        self.pack_title = pack_title
        self.started = monotonic()
        self.source_name = ""
        self.source_id = 0
        self.source_idx = 0
        self.source_total = 1
        self.channels_total = 0
        self.channels_done = 0
        self.channels_failed = 0
        self.requests = 0
        self.bytes = 0
        self.last_url = ""
        self.last_response = monotonic()
        self.active: dict[int, tuple[str, float]] = {}
        self.stage = ""
        self.xml_progress = 0.0   # доля обработанного файла XMLTV (0..1), чтобы не висеть на нуле

    # --- остановка ---
    def stop(self):
        self.cancel.set()

    def stop_source(self, source_id: int):
        with self.lock:
            self.skip_sources.add(int(source_id))

    def check(self):
        if self.cancel.is_set() or (self.source_id and self.source_id in self.skip_sources):
            raise BuildCancelled()

    def wait(self, seconds: float):
        """Пауза, которую «Стоп» прерывает сразу."""
        end = monotonic() + seconds
        while True:
            self.check()
            left = end - monotonic()
            if left <= 0:
                return
            self.cancel.wait(min(0.25, left))

    # --- прогресс ---
    def begin_source(self, idx: int, total: int, source_id: int, name: str):
        with self.lock:
            self.source_idx, self.source_total, self.source_id, self.source_name = idx, max(1, total), source_id, name
            self.channels_total = self.channels_done = self.channels_failed = 0
            self.stage = ""

    def request_start(self, url: str):
        with self.lock:
            self.last_url = url
            self.active[threading.get_ident()] = (url, monotonic())

    def request_done(self, nbytes: int = 0):
        with self.lock:
            self.active.pop(threading.get_ident(), None)
            self.requests += 1
            self.bytes += max(0, int(nbytes))
            self.last_response = monotonic()

    def channel_finished(self, ok: bool):
        with self.lock:
            if ok:
                self.channels_done += 1
            else:
                self.channels_failed += 1

    def snapshot(self) -> dict:
        with self.lock:
            now = monotonic()
            finished = self.channels_done + self.channels_failed
            frac = (finished / self.channels_total) if self.channels_total else 0.0
            if self.xml_progress and not self.channels_total:
                frac = self.xml_progress
            percent = round((self.source_idx + frac) / self.source_total * 100)
            if self.stage and self.stage == "файл XMLTV":
                percent = max(percent, 97)
            waiting = max((now - t0 for _, t0 in self.active.values()), default=0.0)
            idle = now - self.last_response
            if self.cancel.is_set():
                state = "stopping"
            elif waiting >= 45:
                state = "slow"       # запрос висит долго — сайт «думает»
            elif self.active or idle < 20:
                state = "working"
            else:
                state = "pause"      # пауза между запросами / разбор страницы
            return {
                "percent": min(100, percent),
                "what": self.stage or self.source_name,
                "source_idx": self.source_idx + 1, "source_total": self.source_total,
                "channels_done": finished, "channels_total": self.channels_total, "channels_failed": self.channels_failed,
                "requests": self.requests, "mb": round(self.bytes / 1_000_000, 2),
                "last_url": self.last_url, "waiting_s": round(waiting), "idle_s": round(idle),
                "elapsed_s": round(now - self.started), "state": state, "stopping": self.cancel.is_set(),
            }


def _lower_priority():
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 15)
    except (AttributeError, OSError):
        pass


TRANSIENT_CODES = {429, 500, 502, 503, 504}
TRANSIENT_DELAYS = (5.0, 15.0, 40.0)  # паузы перед повторами, если сайт временно отказал (503/429 …)
RETRY_PASS_DELAY = 30.0  # пауза перед вторым проходом по каналам, которые не отдались


def _host(url: str) -> str:
    try:
        return urlparse(url).netloc or url
    except ValueError:
        return url


def explain_error(exc: Exception, url: str = "") -> tuple[str, bool]:
    """Понятный текст ошибки по-русски и признак «временная» (стоит повторить позже)."""
    host = _host(url)
    where = f" ({host})" if host else ""
    if httpx is not None and isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 503:
            return f"сайт{where} ответил 503: временно недоступен или ограничивает частоту запросов", True
        if code == 429:
            return f"сайт{where} ответил 429: слишком много запросов, нас притормозили", True
        if code in (500, 502, 504):
            return f"сайт{where} ответил {code}: ошибка на стороне сайта", True
        if code in (403, 451):
            return f"сайт{where} ответил {code}: доступ закрыт (возможно, блокировка адреса сервера)", False
        if code in (404, 410):
            return f"сайт{where} ответил {code}: страницы нет (канал убран или сменился адрес)", False
        return f"сайт{where} ответил кодом {code}", False
    if httpx is not None and isinstance(exc, httpx.TimeoutException):
        return f"сайт{where} не ответил вовремя (таймаут)", True
    if httpx is not None and isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        return f"не удалось соединиться с сайтом{where}: сеть или DNS", True
    return f"{type(exc).__name__}: {exc}"[:300], False


def _transient_delay(exc: Exception, attempt: int) -> float | None:
    """Сколько ждать перед повтором, если ошибка временная; None — повторять не стоит."""
    if attempt >= len(TRANSIENT_DELAYS):
        return None
    _, transient = explain_error(exc, "")
    if not transient:
        return None
    delay = TRANSIENT_DELAYS[attempt]
    try:
        retry_after = exc.response.headers.get("Retry-After")  # type: ignore[attr-defined]
        if retry_after and str(retry_after).isdigit():
            delay = max(delay, min(float(retry_after), 60.0))
    except AttributeError:
        pass
    return delay


class PoliteFetcher:
    """Обёртка над HTTP-загрузчиком: пауза >= min_interval, 2 повтора, перехват адреса при ошибке."""

    def __init__(self, inner=None, min_interval: float = DEFAULT_MIN_INTERVAL, retries: int = DEFAULT_RETRIES, control: "BuildControl | None" = None):
        self.control = control
        self.inner = inner or HttpxFetcher()
        self.own_inner = inner is None
        self.min_interval = min_interval
        self.retries = retries
        self.last_call = 0.0
        self.last_url = ""
        self.transient_streak = 0

    def _backoff(self, exc: Exception, transient_attempt: int) -> bool:
        """Сайт временно отказал (503/429/таймаут): подождать подольше, замедлиться, повторить."""
        if self.transient_streak >= 3:
            return False  # сайт лежит подряд на нескольких каналах — не тратим время на долгие ожидания
        delay = _transient_delay(exc, transient_attempt)
        if delay is None:
            return False
        self.min_interval = min(max(self.min_interval * 2, 1.5), 6.0)
        self._sleep(delay)
        return True

    def _sleep(self, seconds: float):
        if self.control is not None:
            self.control.wait(seconds)
        else:
            sleep(seconds)

    def _interruptible(self, call):
        """Запрос в отдельном потоке: «Стоп» обрывает ожидание сразу, а не после ответа сайта (брошенный запрос доживает сам)."""
        if self.control is None:
            return call()
        box: dict = {}
        done = threading.Event()

        def work():
            try:
                box["res"] = call()
            except BaseException as exc:  # noqa: BLE001
                box["exc"] = exc
            finally:
                done.set()
        threading.Thread(target=lowprio.wrap(work), daemon=True, name="kit-fetch").start()
        while not done.wait(0.2):
            self.control.check()
        if "exc" in box:
            raise box["exc"]
        return box["res"]

    def _pace(self):
        if self.control is not None:
            self.control.check()
        if self.min_interval > 0 and self.last_call > 0:
            gap = self.min_interval - (monotonic() - self.last_call)
            if gap > 0:
                self._sleep(gap)
        self.last_call = monotonic()

    def fetch(self, url: str, method: str = "GET", headers: dict[str, str] | None = None,
              data: str | None = None, timeout: float = DEFAULT_TIMEOUT, charset: str = "utf-8",
              cookie_jar: str = "default", blacklist: set[str] | None = None):
        self.last_url = url
        last_exc = None
        transient_attempt = 0
        for attempt in range(self.retries + 1 + len(TRANSIENT_DELAYS)):
            self._pace()
            if self.control is not None:
                self.control.request_start(url)
            try:
                if callable(self.inner) and not hasattr(self.inner, "fetch"):
                    res = self._interruptible(lambda: self.inner(url, method=method, headers=headers, data=data, timeout=timeout, charset=charset))
                else:
                    res = self._interruptible(lambda: self.inner.fetch(
                        url, method=method, headers=headers, data=data, timeout=timeout,
                        charset=charset, cookie_jar=cookie_jar, blacklist=blacklist,
                    ))
                self.transient_streak = 0
                if self.control is not None:
                    self.control.request_done(len(res) if isinstance(res, (str, bytes)) else 0)
                    self.control.check()
                return res
            except DslError:
                if self.control is not None:
                    self.control.request_done(0)
                raise
            except Exception as exc:  # noqa: BLE001
                if self.control is not None:
                    self.control.request_done(0)
                last_exc = exc
                if self._backoff(exc, transient_attempt):
                    transient_attempt += 1
                    continue
                if attempt >= self.retries:
                    break
                self._sleep(min(0.5 * (attempt + 1), 1.5))
        if last_exc is not None and explain_error(last_exc, url)[1]:
            self.transient_streak += 1
        raise last_exc

    def fetch_bytes(self, url: str, timeout: float = DEFAULT_TIMEOUT) -> bytes:
        self.last_url = url
        last_exc = None
        transient_attempt = 0
        for attempt in range(self.retries + 1 + len(TRANSIENT_DELAYS)):
            self._pace()
            if self.control is not None:
                self.control.request_start(url)

            def download():
                if callable(self.inner) and not hasattr(self.inner, "fetch"):
                    res = self.inner(url, method="GET", headers={}, data=None, timeout=timeout, charset="")
                    return res if isinstance(res, bytes) else res.encode("utf-8")
                if hasattr(self.inner, "fetch_bytes"):
                    return self.inner.fetch_bytes(url, timeout=timeout)
                if httpx is None:
                    raise DslError("Модуль httpx не установлен")
                from .throttle import pace
                with httpx.Client(follow_redirects=True, headers={"User-Agent": "miptv-epgkit/1.0"}) as client:
                    # потоком, кусками: общий лимит скорости (Настройки EPG → доля канала) действует и на большие XMLTV-файлы
                    with client.stream("GET", url, timeout=timeout) as resp:
                        resp.raise_for_status()
                        chunks = []
                        for chunk in resp.iter_bytes(65536):
                            chunks.append(chunk)
                            pace(len(chunk))
                            lowprio.pace()
                        return b"".join(chunks)
            try:
                data = self._interruptible(download)   # «Стоп» обрывает даже скачивание огромного файла
                if self.control is not None:
                    self.control.request_done(len(data))
                    self.control.check()
                return data
            except Exception as exc:  # noqa: BLE001
                if self.control is not None:
                    self.control.request_done(0)
                last_exc = exc
                if self._backoff(exc, transient_attempt):
                    transient_attempt += 1
                    continue
                if attempt >= self.retries:
                    break
                self._sleep(min(0.5 * (attempt + 1), 1.5))
        raise last_exc

    def close(self):
        if self.own_inner and hasattr(self.inner, "close"):
            self.inner.close()


def _parse_xmltv_ts(raw: str, tz_name: str = "") -> float | None:
    """Время XMLTV. Со смещением (+0300) — как есть; без смещения — в поясе tz_name источника, а если он не задан, это UTC."""
    m = XMLTV_TS_RE.match((raw or "").strip())
    if not m:
        return None
    y, mo, d, h, mi, s, off = m.groups()
    if off:
        sign = 1 if off[0] == "+" else -1
        oh, om = int(off[1:3]), int(off[3:5])
        tz = timezone(timedelta(hours=sign * oh, minutes=sign * om))
    elif tz_name:
        tz = resolve_zone(tz_name)
    else:
        tz = timezone.utc
    return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=tz).timestamp()


def _collect_xmltv_source(store: KitStore, pack: dict, source: dict, fetcher: PoliteFetcher, now: float, control: "BuildControl | None" = None) -> tuple[int, int, list[dict]]:
    """Источник XMLTV. Настройки config: url; tz — пояс для времён без смещения;
    fill_existing — не создавать каналы, а наполнить передачами уже существующие каналы набора (по source_number),
    нужно, чтобы заменить сломанный скриптовый источник готовым файлом."""
    cfg = source["config"]
    url = (cfg.get("url") or "").strip()
    if not url:
        return 0, 0, [{"url": "", "error": "Не указан URL XMLTV"}]
    tz_name = (cfg.get("tz") or "").strip()
    fill_existing = bool(cfg.get("fill_existing"))
    if fill_existing and not store.one("SELECT id FROM channels WHERE pack_id=? LIMIT 1", (pack["id"],)):
        fill_existing = False  # наполнять нечего (в наборе нет каналов) — создаём каналы из файла
    only = cfg.get("only") if isinstance(cfg.get("only"), dict) else None  # {id канала в XMLTV: название у нас}: берём только их
    if control is not None:
        control.stage = "скачивание XMLTV"
    raw = fetcher.fetch_bytes(url, timeout=max(DEFAULT_TIMEOUT, 180))
    if control is not None:
        control.check()
        control.stage = "разбор XMLTV"
    win_start = now - KEEP_PAST_DAYS * 86400
    win_end = now + KEEP_FUTURE_DAYS * 86400
    raw_pos = io.BytesIO(raw)
    stream = raw_pos
    if url.lower().endswith(".gz") or raw[:2] == b"\x1f\x8b":
        stream = gzip.GzipFile(fileobj=stream)

    if fill_existing:
        existing = {c["source_number"]: c for c in store.all("SELECT * FROM channels WHERE pack_id=?", (pack["id"],))}
    else:
        existing = {c["source_number"]: c for c in store.all("SELECT * FROM channels WHERE source_id=?", (source["id"],))}
    ch_map: dict[str, dict] = {}
    by_channel: dict[int, list[dict]] = {}
    pos = 0
    seen = 0
    for _event, el in ET.iterparse(stream, events=("end",)):
        seen += 1
        if control is not None and seen % 200 == 0:
            control.check()                       # «Стоп» срабатывает в пределах долей секунды
            try:
                control.xml_progress = min(0.95, raw_pos.tell() / max(1, len(raw)))
            except Exception:  # noqa: BLE001
                pass
        if seen % 500 == 0:
            lowprio.pace()                        # потолок процессора для сбора EPG (Настройки EPG)
        if seen % 2000 == 0:
            sleep(0.002)                          # не занимать процессор целиком: панель остаётся живой
        tag = el.tag
        if tag == "channel":
            cid = (el.attrib.get("id") or "").strip()
            if cid and only is not None and cid not in only:
                cid = ""
            if cid:
                if cid in existing:
                    ch_map[cid] = existing[cid]
                elif not fill_existing:
                    icon_el = el.find("icon")
                    ch = store.upsert_channel(
                        pack_id=pack["id"], source_id=source["id"],
                        name=(only or {}).get(cid) or el.findtext("display-name") or cid, source_number=cid,
                        icon_url=icon_el.attrib.get("src", "") if icon_el is not None else "", position=pos,
                    )
                    existing[cid] = ch
                    ch_map[cid] = ch
                pos += 1
            el.clear()
        elif tag == "programme":
            ch = ch_map.get((el.attrib.get("channel") or "").strip())
            if ch and ch["enabled"]:
                start_ts = _parse_xmltv_ts(el.attrib.get("start", ""), tz_name)
                stop_ts = _parse_xmltv_ts(el.attrib.get("stop", ""), tz_name)
                title = (el.findtext("title") or "").strip()
                if start_ts is not None and title and start_ts <= win_end and (stop_ts or start_ts) >= win_start:   # вне окна всё равно отбросится — не копим в памяти
                    if stop_ts is None or stop_ts <= start_ts:
                        stop_ts = start_ts + 3600
                    icon_el = el.find("icon")
                    rating_el = el.find("rating/value")
                    year_txt = (el.findtext("date") or "").strip()
                    by_channel.setdefault(ch["id"], []).append({
                        "start_utc": start_ts,
                        "stop_utc": stop_ts,
                        "title": title,
                        "subtitle": (el.findtext("sub-title") or "").strip(),
                        "category": ", ".join((c.text or "").strip() for c in el.findall("category") if (c.text or "").strip()),
                        "description": (el.findtext("desc") or "").strip(),
                        "country": (el.findtext("country") or "").strip(),
                        "year": int(year_txt[:4]) if len(year_txt) >= 4 and year_txt[:4].isdigit() else None,
                        "rating": (rating_el.text or "").strip() if rating_el is not None else "",
                        "image_url": icon_el.attrib.get("src", "") if icon_el is not None else "",
                    })
            el.clear()

    del raw
    total_progs = 0
    if control is not None:
        control.stage = "запись в базу"
        with control.lock:
            control.channels_total = len(by_channel)
    for i, (ch_id, items) in enumerate(by_channel.items()):
        if control is not None:
            control.check()
        total_progs += store.replace_channel_programmes(ch_id, items, now=now)
        if control is not None:
            control.channel_finished(True)
        lowprio.pace()
        if i % 20 == 19:
            sleep(0.002)
    return len(ch_map), total_progs, []


def summarize_errors(errors: list[dict]) -> str | None:
    """Ошибки источника по-человечески: сгруппированы по причине, с числом и списком каналов."""
    if not errors:
        return None
    groups: dict[str, list[str]] = {}
    for e in errors:
        groups.setdefault(e["error"], []).append(e.get("channel") or "источник")
    lines = []
    for text, names in groups.items():
        shown = ", ".join(names[:8]) + (f" и ещё {len(names) - 8}" if len(names) > 8 else "")
        lines.append(f"• {text} — каналов: {len(names)} ({shown})")
    return "\n".join(lines)


def _clean_programme(p) -> dict:
    return {
        "start_utc": p.start_utc,
        "stop_utc": p.stop_utc,
        "title": clean_text(p.title or ""),
        "subtitle": clean_text(p.subtitle or ""),
        "series": p.series,
        "category": p.category,
        "description": clean_text(p.description or ""),
        "country": p.country,
        "year": p.year,
        "rating": p.rating,
        "image_url": p.image_url,
    }


def collect_source(store: KitStore, pack: dict, source: dict, fetcher=None,
                   days: int = 7, min_interval: float = DEFAULT_MIN_INTERVAL,
                   now: float | None = None, control: "BuildControl | None" = None, workers: int = 1,
                   only_channel_id: int | None = None) -> dict:
    """Собирает один источник (kit или xmltv), обновляет статус источника и возвращает сводку.

    workers — сколько каналов источника качается одновременно (у каждого своя пауза между запросами)."""
    now = time() if now is None else now
    polite = PoliteFetcher(inner=fetcher, min_interval=min_interval, control=control)
    errors: list[dict] = []
    channels_done = 0
    empty_channels = 0
    ignored_n = 0
    progs_done = 0
    ok = True
    cancelled = False
    state_lock = threading.Lock()

    try:
        if source["kind"] == "xmltv":
            try:
                channels_done, progs_done, errors = _collect_xmltv_source(store, pack, source, polite, now, control)
                ok = not errors
            except Exception as exc:  # noqa: BLE001
                ok = False
                errors.append({"url": polite.last_url or source["config"].get("url", ""), "error": explain_error(exc, polite.last_url or source["config"].get("url", ""))[0], "detail": f"{type(exc).__name__}: {exc}"[:300]})
        else:
            prov_key = source.get("provider_key") or ""
            provider = store.get_provider(prov_key)
            if not provider:
                ok = False
                errors.append({"url": "", "error": f"Провайдер '{prov_key}' не найден в базе"})
            elif is_chromium_provider(prov_key, provider.get("files")):
                ok = False
                errors.append({"url": "", "error": "unsupported: browser (источник требует Chromium)"})
            else:
                channels = store.all(
                    "SELECT * FROM channels WHERE source_id=? AND enabled=1 ORDER BY position, id",
                    (source["id"],),
                )
                if only_channel_id is not None:
                    channels = [c for c in channels if c["id"] == only_channel_id]
                if control is not None:
                    with control.lock:
                        control.channels_total = len(channels)
                tz_name = pack.get("tz") or "Europe/Kyiv"
                local = threading.local()
                made: list = []  # все запущенные рабочие, чтобы закрыть их соединения

                def worker_pair():
                    if not hasattr(local, "pair"):
                        pf = polite if not made else PoliteFetcher(inner=fetcher, min_interval=min_interval, control=control)
                        runner = KitScriptRunner(prov_key, provider["files"], fetcher=pf, tz_name=tz_name)
                        local.pair = (runner, pf)
                        with state_lock:
                            made.append(local.pair)
                    return local.pair

                def run_channel(ch):
                    """('ok'|'empty'|'error'|'stop', ошибка|None, временная ли)."""
                    nonlocal progs_done
                    runner, pf = worker_pair()
                    lowprio.pace()
                    try:
                        items = runner.run_schedule(ch, days=days)
                        dicts = [_clean_programme(p) for p in items]
                        if not dicts:
                            # сайт ответил, но передач нет: поменялась вёрстка, канал убран или неверный номер
                            return "empty", {
                                "channel": ch["name"],
                                "url": pf.last_url,
                                "error": "сайт ответил, но передач на странице не нашлось (канал убран, неверный номер или сменилась вёрстка — нужен новый скрипт)",
                            }, False
                        saved = store.replace_channel_programmes(ch["id"], dicts, now=now)
                        with state_lock:
                            progs_done += saved
                        store.mark_channel_check(ch["id"], "", now=time())
                        return "ok", None, False
                    except UnsupportedProviderError as exc:
                        return "stop", {"channel": ch["name"], "url": pf.last_url, "error": str(exc)}, False
                    except Exception as exc:  # noqa: BLE001
                        text, transient = explain_error(exc, pf.last_url)
                        return "error", {
                            "channel": ch["name"],
                            "url": pf.last_url,
                            "error": text,
                            "detail": f"{type(exc).__name__}: {exc}"[:300],
                        }, transient

                def process(batch, final=False):
                    """Прогон каналов в несколько потоков. Возвращает список (канал, ошибка) для повтора."""
                    nonlocal channels_done, empty_channels, ok
                    retry: list = []
                    stop_flag = False

                    def one(ch):
                        if stop_flag:
                            return ch, ("skip", None, False)
                        return ch, run_channel(ch)

                    def absorb(ch, res):
                        nonlocal channels_done, empty_channels, ok, stop_flag, ignored_n
                        kind, err, transient = res
                        if kind == "skip":
                            return
                        if kind in ("empty", "error") and not (transient and not final):
                            store.mark_channel_check(ch["id"], (err or {}).get("error", ""), now=time())
                            if ch.get("ignore_error"):
                                ignored_n += 1  # оператор знает про эту ошибку — не считаем её
                                if control is not None:
                                    control.channel_finished(True)
                                return
                        if kind == "ok":
                            channels_done += 1
                        elif kind == "empty":
                            empty_channels += 1
                            errors.append(err)
                        elif kind == "stop":
                            ok = False
                            errors.append(err)
                            stop_flag = True
                        elif transient and not final:
                            retry.append((ch, err))
                            return  # посчитаем при втором проходе
                        else:
                            errors.append(err)
                        if control is not None:
                            control.channel_finished(kind == "ok")

                    if workers <= 1 or len(batch) <= 1:
                        for ch in batch:
                            if stop_flag:
                                break
                            absorb(*one(ch))
                    else:
                        from concurrent.futures import ThreadPoolExecutor
                        ex = ThreadPoolExecutor(max_workers=min(workers, len(batch)), thread_name_prefix="kit-ch", initializer=lowprio.enter)
                        futures = [ex.submit(one, ch) for ch in batch]
                        cancel_exc = None
                        try:
                            for fut in futures:
                                try:
                                    absorb(*fut.result())
                                except BuildCancelled as exc:
                                    cancel_exc = exc
                                    break
                        finally:
                            for fut in futures:
                                fut.cancel()
                            ex.shutdown(wait=True)
                        if cancel_exc is not None:
                            raise cancel_exc
                    return retry

                try:
                    retry_later = process(channels)
                    if retry_later:
                        # сайт временно отказывал: ждём и пробуем ещё раз по этим каналам
                        if control is not None:
                            control.wait(RETRY_PASS_DELAY)
                        else:
                            sleep(RETRY_PASS_DELAY)
                        process([c for c, _ in retry_later], final=True)  # ошибки второго прохода process сам кладёт в errors
                    if errors and any(e.get("detail") for e in errors):
                        ok = False
                except BuildCancelled:
                    cancelled = True
                    ok = False
                finally:
                    for runner, _pf in made:
                        try:
                            runner.close()
                        except Exception:  # noqa: BLE001
                            pass
                    for _runner, pf in made[1:]:
                        pf.close()
                if channels and channels_done == 0 and not cancelled and not ignored_n:
                    ok = False  # ни один канал источника не дал программы — источник битый
    except BuildCancelled:
        cancelled = True
        ok = False
    finally:
        polite.close()

    if cancelled:
        errors.append({"url": "", "error": "остановлено вручную (кнопка «Стоп») — собранное до остановки сохранено"})
    last_err = summarize_errors(errors)
    if only_channel_id is not None:
        # обновление одного канала не должно подменять итоги источника (каналов 1, передач N)
        if not errors and not cancelled and channels_done:
            try:
                store.resolve_channel_errors(only_channel_id)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": ok, "channels": channels_done, "programmes": progs_done, "errors": errors, "cancelled": cancelled}
    store.update_source(
        source["id"],
        last_run_at=time(),
        last_ok=int(bool(ok)),
        last_error=last_err[:1500] if last_err else None,
        last_channels=channels_done,
        last_programmes=progs_done,
    )
    return {"ok": ok, "channels": channels_done, "programmes": progs_done, "errors": errors, "cancelled": cancelled}


def has_own_schedule(source: dict) -> bool:
    return bool((source.get("schedule_days") or "").strip() or (source.get("schedule_hours") or "").strip())


def collect_pack(store: KitStore, pack_id: int, out_dir, fetcher=None,
                 days: int = 7, min_interval: float = DEFAULT_MIN_INTERVAL,
                 now: float | None = None, scheduled: bool = False, progress=None,
                 control: "BuildControl | None" = None, workers: int = 1) -> dict:
    """Полный цикл набора: сбор по всем включённым источникам + генерация XMLTV."""
    _lower_priority()
    now = time() if now is None else now
    pack = store.get_pack(pack_id)
    if not pack:
        raise ValueError("Набор не найден")

    run_id = store.start_run(pack_id, source_id=None, now=now)
    sources = [s for s in store.list_sources(pack_id) if s["enabled"]]
    if scheduled:
        # по расписанию набора собираются только источники без собственного расписания
        sources = [s for s in sources if not has_own_schedule(s)]
    all_errors: list[dict] = []
    total_channels = 0
    total_progs = 0
    all_ok = True
    cancelled = False

    for n, src in enumerate(sources):
        if control is not None:
            if control.cancel.is_set():
                cancelled = True
                break
            control.begin_source(n, len(sources), src["id"], src["name"])
        if progress:
            progress(n / max(1, len(sources)), src["name"])
        try:
            res = collect_source(store, pack, src, fetcher=fetcher, days=days, min_interval=min_interval, now=now,
                                 control=control, workers=workers)
        except BuildCancelled:
            res = {"ok": False, "channels": 0, "programmes": 0, "errors": [{"url": "", "error": "остановлено вручную"}], "cancelled": True}
        total_channels += res["channels"]
        total_progs += res["programmes"]
        muted = bool(src.get("hide_errors"))
        if control is not None:
            control.source_id = 0
        if res.get("cancelled"):
            if control is not None and control.cancel.is_set():
                cancelled = True
            all_errors.extend({"source": src["name"], **e} for e in res["errors"])
            if cancelled:
                break
            all_ok = False  # источник пропущен вручную — остальные собираем дальше
            continue
        if not res["ok"] and not muted:
            all_ok = False
        if not res["ok"]:
            all_errors.extend({"source": src["name"], **({"muted": True} if muted else {}), **e} for e in res["errors"])

    if progress:
        progress(0.97, "файл XMLTV")
    if control is not None:
        control.stage = "файл XMLTV"
    store.prune(now=now)

    # Проверяем, есть ли вообще программы для XMLTV, чтобы при полном сбое не затереть рабочий файл пустым
    _, existing_progs = store.get_pack_programmes(pack_id, now=now)
    xml_path = out_dir / f"{pack['slug']}.xml"
    file_info = None
    if cancelled:
        pass                                     # после «Стоп» огромный файл не пересобираем — прежний остаётся как был
    elif existing_progs or not xml_path.is_file():
        try:
            file_info = write_pack_xmltv(store, pack, out_dir, now=now)
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            all_errors.append({"source": "xmltv", "url": str(xml_path), "error": f"{type(exc).__name__}: {exc}"[:300]})
    else:
        all_ok = False
        all_errors.append({"source": "xmltv", "url": str(xml_path), "error": "Нет передач после сбоя — прежний файл сохранён"})

    if cancelled:
        all_ok = False
        all_errors.append({"source": "", "url": "", "error": "Сбор остановлен вручную (кнопка «Стоп»). Прежний файл XMLTV оставлен без изменений."})
    else:
        store.update_pack(pack_id, last_build_at=time(), last_build_ok=all_ok)
    store.finish_run(run_id, ok=all_ok, channels=total_channels, programmes=total_progs, errors=all_errors)
    return {
        "run_id": run_id,
        "ok": all_ok,
        "cancelled": cancelled,
        "channels": total_channels,
        "programmes": total_progs,
        "errors": all_errors,
        "file": file_info,
    }


def parse_schedule_hours(raw: str) -> list[int]:
    per_day = parse_day_times(raw)
    if per_day is not None:
        return sorted({h for v in per_day.values() for h, _ in v})
    return sorted({h for h, _ in parse_schedule_times(raw)})


def parse_schedule_days(raw: str) -> set[int]:
    days = {int(p) for p in str(raw or "").replace(";", ",").split(",") if p.strip().isdigit() and 1 <= int(p.strip()) <= 7}
    return days or set(range(1, 8))


def last_pack_slot(now: float, tz_name: str, schedule_hours: str, schedule_days: str = "") -> float:
    """Последний наступивший момент расписания (часы + дни недели 1=пн…7=вс; пусто = каждый день)."""
    tz = resolve_zone(tz_name)
    local = datetime.fromtimestamp(now, tz)
    per_day = parse_day_times(schedule_hours)  # «1=9:30|2+5=10:30»: у каждого дня недели своё время
    times = parse_schedule_times(schedule_hours) if per_day is None else []
    days = parse_schedule_days(schedule_days) if per_day is None else set(per_day)
    slots = []
    for d in range(-7, 1):
        day = local.date() + timedelta(days=d)
        if day.isoweekday() not in days:
            continue
        for h, mi in (per_day[day.isoweekday()] if per_day is not None else times):
            slots.append(datetime.combine(day, datetime.min.time(), tz).replace(hour=h, minute=mi))
    past = [x for x in slots if x <= local]
    return max(past).timestamp() if past else 0.0
