"""mlist EPG для EPG-центра: копия файла mlist_epg.xml.gz со Stalker + собственные каналы панели (ShowTime и др. из общего EPG панели).

Каналы и передачи из файла Stalker остаются как есть; каналы панели добавляются, если такого ID в файле ещё нет.
"""
import gzip
import logging
import xml.etree.ElementTree as ET
from time import time

LOG = logging.getLogger(__name__)
MIN_GAP = 3600


def merge(base, extra, out):
    """Сливает два XMLTV-файла в out (xml.gz). Возвращает (каналов, передач, добавлено_из_extra)."""
    tmp = out.with_suffix(".tmp")
    seen, channels, programmes, added = set(), 0, 0, 0
    body = out.with_suffix(".body")
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as head:
        head.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="miptv mlist">\n')
        with gzip.open(body, "wt", encoding="utf-8", compresslevel=1) as prog:
            for path, is_extra in ((base, False), (extra, True)):
                if not path or not path.is_file():
                    continue
                mine = set()
                with gzip.open(path, "rb") as src:
                    for _event, el in ET.iterparse(src, events=("end",)):
                        if el.tag == "channel":
                            cid = el.get("id") or ""
                            if cid and cid not in seen:
                                seen.add(cid)
                                mine.add(cid)
                                head.write(ET.tostring(el, encoding="unicode") + "\n")
                                channels += 1
                                added += is_extra
                            el.clear()
                        elif el.tag == "programme":
                            if (el.get("channel") or "") in mine:
                                prog.write(ET.tostring(el, encoding="unicode") + "\n")
                                programmes += 1
                            el.clear()
        with gzip.open(body, "rt", encoding="utf-8") as prog:
            while data := prog.read(1 << 20):
                head.write(data)
        head.write("</tv>\n")
    body.unlink(missing_ok=True)
    tmp.replace(out)
    return channels, programmes, added


def tick(services):
    """Раз в минуту из серверного цикла: пересобрать, если изменилась копия mlist или общий EPG панели (не чаще раза в час)."""
    ext = services.extepg
    base, out = ext.mlist_path(), ext.mlist_path().with_name("mlist_all.xml.gz")
    if not base.is_file():
        return
    own = services.epg.path("all", True)
    newest = max(base.stat().st_mtime, own.stat().st_mtime if own.is_file() else 0)
    if out.is_file() and (out.stat().st_mtime >= newest or time() - out.stat().st_mtime < MIN_GAP):
        return
    channels, programmes, added = merge(base, own, out)
    LOG.info("mlist EPG: %s каналов, %s передач (из панели добавлено каналов: %s)", channels, programmes, added)


_COMPOSITION = {}


def channel_ids(path):
    ids = set()
    with gzip.open(path, "rb") as src:
        for _event, el in ET.iterparse(src, events=("end",)):
            if el.tag == "channel":
                ids.add(el.get("id") or "")
            el.clear()
    return ids


def composition(services):
    """Из чего, судя по ID каналов, собран файл mlist_epg.xml.gz на Stalker: сколько каналов каждого набора/источника в нём есть.

    Сам файл собирается не на панели и не на Stalker (ни cron, ни скриптов там нет) — это видно только по составу."""
    ext = services.extepg
    base = ext.mlist_path()
    if not base.is_file():
        return {"ok": False, "error": "Копии файла ещё нет"}
    candidates = [("Общий EPG панели (наши каналы, ShowTime)", services.epg.path("all", True)),
                  ("IPTVX Lite (epg_lite)", ext.path("iptvx", "epg_lite.xml.gz"))]
    candidates += [("EPG KIT: " + f.name.removesuffix(".xml.gz"), f) for f in sorted(services.kit.out_dir.glob("*.xml.gz"))]
    key = (base.stat().st_mtime, tuple((str(p), p.stat().st_mtime) for _n, p in candidates if p and p.is_file()))
    if _COMPOSITION.get("key") == key:
        return _COMPOSITION["value"]
    mlist = channel_ids(base)
    rows = []
    for name, path in candidates:
        if not path or not path.is_file():
            continue
        ids = channel_ids(path)
        if not ids:
            continue
        hit = len(ids & mlist)
        rows.append({"name": name, "channels": len(ids), "in_mlist": hit, "share": round(hit * 100 / len(ids))})
    rows.sort(key=lambda r: (-r["in_mlist"], r["name"]))
    covered = set()
    for _name, path in candidates:
        if path and path.is_file():
            covered |= channel_ids(path) & mlist
    value = {"ok": True, "total": len(mlist), "explained": len(covered), "sources": rows}
    _COMPOSITION.update(key=key, value=value)
    return value


_COVERAGE = {}


def coverage(path):
    """По файлу гида: сколько каналов, когда у каналов кончается программа (самый ранний/поздний конец), сколько уже без программы."""
    from datetime import datetime, timedelta, timezone
    key = (str(path), path.stat().st_mtime)
    if _COVERAGE.get("key") == key:
        return _COVERAGE["value"]
    ends, channels = {}, set()

    def moment(text):
        try:
            base = datetime.strptime(text[:14], "%Y%m%d%H%M%S")
            zone = text[15:20].strip()
            shift = timedelta(hours=int(zone[1:3]), minutes=int(zone[3:5])) * (-1 if zone[:1] == "-" else 1) if len(zone) == 5 else timedelta()
            return (base - shift).replace(tzinfo=timezone.utc).timestamp()
        except (ValueError, IndexError):
            return None
    with gzip.open(path, "rb") as src:
        for _event, el in ET.iterparse(src, events=("end",)):
            if el.tag == "channel":
                channels.add(el.get("id") or "")
            elif el.tag == "programme":
                stop = moment(el.get("stop") or "")
                ch = el.get("channel") or ""
                if stop and stop > ends.get(ch, 0):
                    ends[ch] = stop
            el.clear()
    import time as _time
    now = _time.time()
    values = sorted(ends.values())
    value = {"channels": len(channels), "with_programme": len(ends), "without_programme": len(channels - set(ends)),
             "ended": sum(1 for v in values if v < now), "next_day": sum(1 for v in values if v < now + 86400),
             "earliest_end": values[0] if values else None, "latest_end": values[-1] if values else None,
             "median_end": values[len(values) // 2] if values else None}
    _COVERAGE.update(key=key, value=value)
    return value
