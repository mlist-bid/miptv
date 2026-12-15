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
