"""Фоновый сбор телепрограммы (KIT-скрипты и XMLTV), ретраи, паузы и планировщик."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import os
import re
import threading
from time import monotonic, sleep, time
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

from .dsl import DslError, HttpxFetcher, KitScriptRunner, UnsupportedProviderError, is_chromium_provider
from .store import KitStore, resolve_zone
from .xmltv import write_pack_xmltv

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

DEFAULT_MIN_INTERVAL = 0.4
DEFAULT_TIMEOUT = 30.0
DEFAULT_RETRIES = 2
XMLTV_TS_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\s*([+-]\d{4}))?$")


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

    def __init__(self, inner=None, min_interval: float = DEFAULT_MIN_INTERVAL, retries: int = DEFAULT_RETRIES):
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
        sleep(delay)
        return True

    def _pace(self):
        if self.min_interval > 0 and self.last_call > 0:
            gap = self.min_interval - (monotonic() - self.last_call)
            if gap > 0:
                sleep(gap)
        self.last_call = monotonic()

    def fetch(self, url: str, method: str = "GET", headers: dict[str, str] | None = None,
              data: str | None = None, timeout: float = DEFAULT_TIMEOUT, charset: str = "utf-8",
              cookie_jar: str = "default", blacklist: set[str] | None = None):
        self.last_url = url
        last_exc = None
        transient_attempt = 0
        for attempt in range(self.retries + 1 + len(TRANSIENT_DELAYS)):
            self._pace()
            try:
                if callable(self.inner) and not hasattr(self.inner, "fetch"):
                    res = self.inner(url, method=method, headers=headers, data=data, timeout=timeout, charset=charset)
                else:
                    res = self.inner.fetch(
                        url, method=method, headers=headers, data=data, timeout=timeout,
                        charset=charset, cookie_jar=cookie_jar, blacklist=blacklist,
                    )
                self.transient_streak = 0
                return res
            except DslError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if self._backoff(exc, transient_attempt):
                    transient_attempt += 1
                    continue
                if attempt >= self.retries:
                    break
                sleep(min(0.5 * (attempt + 1), 1.5))
        if last_exc is not None and explain_error(last_exc, url)[1]:
            self.transient_streak += 1
        raise last_exc

    def fetch_bytes(self, url: str, timeout: float = DEFAULT_TIMEOUT) -> bytes:
        self.last_url = url
        last_exc = None
        transient_attempt = 0
        for attempt in range(self.retries + 1 + len(TRANSIENT_DELAYS)):
            self._pace()
            try:
                if callable(self.inner) and not hasattr(self.inner, "fetch"):
                    res = self.inner(url, method="GET", headers={}, data=None, timeout=timeout, charset="")
                    return res if isinstance(res, bytes) else res.encode("utf-8")
                if hasattr(self.inner, "fetch_bytes"):
                    return self.inner.fetch_bytes(url, timeout=timeout)
                if httpx is None:
                    raise DslError("Модуль httpx не установлен")
                with httpx.Client(follow_redirects=True, headers={"User-Agent": "miptv-epgkit/1.0"}) as client:
                    resp = client.get(url, timeout=timeout)
                    resp.raise_for_status()
                    return resp.content
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if self._backoff(exc, transient_attempt):
                    transient_attempt += 1
                    continue
                if attempt >= self.retries:
                    break
                sleep(min(0.5 * (attempt + 1), 1.5))
        raise last_exc

    def close(self):
        if self.own_inner and hasattr(self.inner, "close"):
            self.inner.close()


def _parse_xmltv_ts(raw: str) -> float | None:
    m = XMLTV_TS_RE.match((raw or "").strip())
    if not m:
        return None
    y, mo, d, h, mi, s, off = m.groups()
    if off:
        sign = 1 if off[0] == "+" else -1
        oh, om = int(off[1:3]), int(off[3:5])
        tz = timezone(timedelta(hours=sign * oh, minutes=sign * om))
    else:
        tz = timezone.utc
    return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=tz).timestamp()


def _collect_xmltv_source(store: KitStore, pack: dict, source: dict, fetcher: PoliteFetcher, now: float) -> tuple[int, int, list[dict]]:
    url = (source["config"].get("url") or "").strip()
    if not url:
        return 0, 0, [{"url": "", "error": "Не указан URL XMLTV"}]
    raw = fetcher.fetch_bytes(url, timeout=DEFAULT_TIMEOUT)
    if url.lower().endswith(".gz") or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    root = ET.fromstring(raw)

    # Существующие каналы этого источника (по source_number -> channel row)
    existing = {
        c["source_number"]: c
        for c in store.all("SELECT * FROM channels WHERE source_id=?", (source["id"],))
    }
    ch_map: dict[str, dict] = {}
    for pos, ch_el in enumerate(root.findall("channel")):
        cid = (ch_el.attrib.get("id") or "").strip()
        if not cid:
            continue
        disp = ch_el.findtext("display-name") or cid
        icon_el = ch_el.find("icon")
        icon_url = icon_el.attrib.get("src", "") if icon_el is not None else ""
        if cid in existing:
            ch = existing[cid]
        else:
            ch = store.upsert_channel(
                pack_id=pack["id"], source_id=source["id"],
                name=disp, source_number=cid, icon_url=icon_url, position=pos,
            )
            existing[cid] = ch
        ch_map[cid] = ch

    by_channel: dict[int, list[dict]] = {}
    for p_el in root.findall("programme"):
        cid = (p_el.attrib.get("channel") or "").strip()
        ch = ch_map.get(cid)
        if not ch or not ch["enabled"]:
            continue
        start_ts = _parse_xmltv_ts(p_el.attrib.get("start", ""))
        stop_ts = _parse_xmltv_ts(p_el.attrib.get("stop", ""))
        if start_ts is None:
            continue
        if stop_ts is None or stop_ts <= start_ts:
            stop_ts = start_ts + 3600
        title = (p_el.findtext("title") or "").strip()
        if not title:
            continue
        icon_el = p_el.find("icon")
        rating_el = p_el.find("rating/value")
        year_txt = (p_el.findtext("date") or "").strip()
        year_val = int(year_txt[:4]) if len(year_txt) >= 4 and year_txt[:4].isdigit() else None
        by_channel.setdefault(ch["id"], []).append({
            "start_utc": start_ts,
            "stop_utc": stop_ts,
            "title": title,
            "subtitle": (p_el.findtext("sub-title") or "").strip(),
            "category": ", ".join((c.text or "").strip() for c in p_el.findall("category") if (c.text or "").strip()),
            "description": (p_el.findtext("desc") or "").strip(),
            "country": (p_el.findtext("country") or "").strip(),
            "year": year_val,
            "rating": (rating_el.text or "").strip() if rating_el is not None else "",
            "image_url": icon_el.attrib.get("src", "") if icon_el is not None else "",
        })

    total_progs = 0
    for ch_id, items in by_channel.items():
        total_progs += store.replace_channel_programmes(ch_id, items, now=now)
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


def collect_source(store: KitStore, pack: dict, source: dict, fetcher=None,
                   days: int = 7, min_interval: float = DEFAULT_MIN_INTERVAL,
                   now: float | None = None) -> dict:
    """Собирает один источник (kit или xmltv), обновляет статус источника и возвращает сводку."""
    now = time() if now is None else now
    polite = PoliteFetcher(inner=fetcher, min_interval=min_interval)
    errors: list[dict] = []
    channels_done = 0
    empty_channels = 0
    progs_done = 0
    ok = True

    try:
        if source["kind"] == "xmltv":
            try:
                channels_done, progs_done, errors = _collect_xmltv_source(store, pack, source, polite, now)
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
                runner = KitScriptRunner(prov_key, provider["files"], fetcher=polite, tz_name=pack.get("tz") or "Europe/Kyiv")
                def run_channel(ch):
                    """('ok'|'empty'|'error'|'stop', ошибка|None, временная ли)."""
                    nonlocal progs_done
                    try:
                        items = runner.run_schedule(ch, days=days)
                        dicts = [
                            {
                                "start_utc": p.start_utc,
                                "stop_utc": p.stop_utc,
                                "title": p.title,
                                "subtitle": p.subtitle,
                                "series": p.series,
                                "category": p.category,
                                "description": p.description,
                                "country": p.country,
                                "year": p.year,
                                "rating": p.rating,
                                "image_url": p.image_url,
                            }
                            for p in items
                        ]
                        if not dicts:
                            # сайт ответил, но передач нет: поменялась вёрстка, канал убран или неверный номер
                            return "empty", {
                                "channel": ch["name"],
                                "url": polite.last_url,
                                "error": "сайт ответил, но передач на странице не нашлось (канал убран, неверный номер или сменилась вёрстка — нужен новый скрипт)",
                            }, False
                        progs_done += store.replace_channel_programmes(ch["id"], dicts, now=now)
                        return "ok", None, False
                    except UnsupportedProviderError as exc:
                        return "stop", {"channel": ch["name"], "url": polite.last_url, "error": str(exc)}, False
                    except Exception as exc:  # noqa: BLE001
                        text, transient = explain_error(exc, polite.last_url)
                        return "error", {
                            "channel": ch["name"],
                            "url": polite.last_url,
                            "error": text,
                            "detail": f"{type(exc).__name__}: {exc}"[:300],
                        }, transient

                try:
                    retry_later = []
                    for ch in channels:
                        kind, err, transient = run_channel(ch)
                        if kind == "ok":
                            channels_done += 1
                        elif kind == "empty":
                            empty_channels += 1
                            errors.append(err)
                        elif kind == "stop":
                            ok = False
                            errors.append(err)
                            break
                        else:
                            if transient:
                                retry_later.append((ch, err))
                            else:
                                errors.append(err)
                    if retry_later:
                        # сайт временно отказывал: ждём и пробуем ещё раз по этим каналам
                        sleep(RETRY_PASS_DELAY)
                        for ch, first_err in retry_later:
                            kind, err, _ = run_channel(ch)
                            if kind == "ok":
                                channels_done += 1
                            else:
                                errors.append(err or first_err)
                    if errors and any(e.get("detail") for e in errors):
                        ok = False
                finally:
                    runner.close()
                if channels and channels_done == 0:
                    ok = False  # ни один канал источника не дал программы — источник битый
    finally:
        polite.close()

    last_err = summarize_errors(errors)
    store.update_source(
        source["id"],
        last_run_at=time(),
        last_ok=int(bool(ok)),
        last_error=last_err[:1500] if last_err else None,
        last_channels=channels_done,
        last_programmes=progs_done,
    )
    return {"ok": ok, "channels": channels_done, "programmes": progs_done, "errors": errors}


def has_own_schedule(source: dict) -> bool:
    return bool((source.get("schedule_days") or "").strip() or (source.get("schedule_hours") or "").strip())


def collect_pack(store: KitStore, pack_id: int, out_dir, fetcher=None,
                 days: int = 7, min_interval: float = DEFAULT_MIN_INTERVAL,
                 now: float | None = None, scheduled: bool = False, progress=None) -> dict:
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

    for n, src in enumerate(sources):
        if progress:
            progress(n / max(1, len(sources)), src["name"])
        res = collect_source(store, pack, src, fetcher=fetcher, days=days, min_interval=min_interval, now=now)
        total_channels += res["channels"]
        total_progs += res["programmes"]
        muted = bool(src.get("hide_errors"))
        if not res["ok"] and not muted:
            all_ok = False
        if not res["ok"]:
            all_errors.extend({"source": src["name"], **({"muted": True} if muted else {}), **e} for e in res["errors"])

    if progress:
        progress(0.97, "файл XMLTV")
    store.prune(now=now)

    # Проверяем, есть ли вообще программы для XMLTV, чтобы при полном сбое не затереть рабочий файл пустым
    _, existing_progs = store.get_pack_programmes(pack_id, now=now)
    xml_path = out_dir / f"{pack['slug']}.xml"
    file_info = None
    if existing_progs or not xml_path.is_file():
        try:
            file_info = write_pack_xmltv(store, pack, out_dir, now=now)
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            all_errors.append({"source": "xmltv", "url": str(xml_path), "error": f"{type(exc).__name__}: {exc}"[:300]})
    else:
        all_ok = False
        all_errors.append({"source": "xmltv", "url": str(xml_path), "error": "Нет передач после сбоя — прежний файл сохранён"})

    store.update_pack(pack_id, last_build_at=time(), last_build_ok=all_ok)
    store.finish_run(run_id, ok=all_ok, channels=total_channels, programmes=total_progs, errors=all_errors)
    return {
        "run_id": run_id,
        "ok": all_ok,
        "channels": total_channels,
        "programmes": total_progs,
        "errors": all_errors,
        "file": file_info,
    }


def parse_schedule_hours(raw: str) -> list[int]:
    hours = []
    for part in str(raw or "9").split(","):
        p = part.strip()
        if p.isdigit() and 0 <= int(p) <= 23:
            hours.append(int(p))
    return sorted(set(hours)) or [9]


def parse_schedule_days(raw: str) -> set[int]:
    days = {int(p) for p in str(raw or "").replace(";", ",").split(",") if p.strip().isdigit() and 1 <= int(p.strip()) <= 7}
    return days or set(range(1, 8))


def last_pack_slot(now: float, tz_name: str, schedule_hours: str, schedule_days: str = "") -> float:
    """Последний наступивший момент расписания (часы + дни недели 1=пн…7=вс; пусто = каждый день)."""
    tz = resolve_zone(tz_name)
    local = datetime.fromtimestamp(now, tz)
    hours = parse_schedule_hours(schedule_hours)
    days = parse_schedule_days(schedule_days)
    slots = []
    for d in range(-7, 1):
        day = local.date() + timedelta(days=d)
        if day.isoweekday() not in days:
            continue
        for h in hours:
            slots.append(datetime.combine(day, datetime.min.time(), tz).replace(hour=h))
    past = [x for x in slots if x <= local]
    return max(past).timestamp() if past else 0.0
