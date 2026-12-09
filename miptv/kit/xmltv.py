"""Генерация и проверка XMLTV-файлов для наборов EPG KIT."""
from __future__ import annotations

from datetime import datetime
import gzip
from pathlib import Path
import re
from time import time
from xml.etree.ElementTree import Element, SubElement, tostring
import zlib

from .store import KitStore, resolve_zone, zone_term

ILLEGAL_XML = re.compile(r"[^\x09\x0a\x0d\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


class XmltvError(Exception):
    """Ошибка генерации или проверки XMLTV."""


def clean_xml_text(value: str | None) -> str:
    return ILLEGAL_XML.sub("", value or "")


def format_xmltv_time(ts: float, tz_name: str) -> str:
    tz = resolve_zone(tz_name)
    dt = datetime.fromtimestamp(ts, tz)
    return dt.strftime("%Y%m%d%H%M%S %z")


def build_xmltv_bytes(store: KitStore, pack: dict, now: float | None = None) -> tuple[bytes, int, int]:
    """Собирает XMLTV в байтах (UTF-8). Возвращает (payload, channels_count, programmes_count)."""
    now = time() if now is None else now
    tz_name = pack.get("tz") or "Europe/Kyiv"
    channels, programmes = store.get_pack_programmes(pack["id"], now=now)

    root = Element("tv", {"generator-info-name": "miptv-epgkit"})
    prefix = (pack.get("stalker_prefix") or "").strip()
    id_to_slug = {}
    for ch in channels:
        slug = ch["slug"]
        if prefix and not slug.startswith(prefix):
            slug = prefix + slug  # префикс набора добавляется к ID каждого канала на выходе
        id_to_slug[ch["id"]] = slug
        ch_el = SubElement(root, "channel", id=slug)
        SubElement(ch_el, "display-name").text = clean_xml_text(ch["name"])
        if ch.get("icon_url"):
            SubElement(ch_el, "icon", src=clean_xml_text(ch["icon_url"]))

    prog_count = 0
    zone = pack.get("shift_zone") or ""
    shifts = store.shift_seconds(pack["id"]) if hasattr(store, "shift_seconds") else {}
    for pr in programmes:
        slug = id_to_slug.get(pr["channel_id"])
        if not slug:
            continue
        shift = shifts.get(pr["channel_id"], 0) + zone_term(tz_name, zone, pr["start_utc"])
        start_s = format_xmltv_time(pr["start_utc"] + shift, tz_name)
        stop_s = format_xmltv_time(pr["stop_utc"] + shift, tz_name)
        if start_s == stop_s:
            continue
        p_el = SubElement(root, "programme", start=start_s, stop=stop_s, channel=slug)
        title_text = clean_xml_text(pr["title"])
        if pr.get("series") and pr["series"] not in title_text:
            title_text = f"{title_text} {clean_xml_text(pr['series'])}".strip()
        SubElement(p_el, "title", {"lang": "ru"}).text = title_text
        if pr.get("subtitle"):
            SubElement(p_el, "sub-title", {"lang": "ru"}).text = clean_xml_text(pr["subtitle"])
        opts = getattr(store, "options", None) or {}
        desc_mode = opts.get("desc_mode", "short")
        desc_parts = []
        if desc_mode == "none":
            pass
        elif pr.get("country"):
            desc_parts.append(clean_xml_text(pr["country"]))
        if desc_mode != "none" and pr.get("year"):
            desc_parts.append(str(pr["year"]))
        if desc_mode != "none" and pr.get("description"):
            desc_parts.append(clean_xml_text(pr["description"]))
        if desc_parts:
            desc_text = ". ".join(p for p in desc_parts if p)
            limit = int(opts.get("desc_chars") or 0)
            if limit > 0 and len(desc_text) > limit:
                desc_text = desc_text[:limit].rstrip()
            if opts.get("desc_dot") and desc_text and desc_text[-1] not in ".!?…":
                desc_text += "."
            SubElement(p_el, "desc", {"lang": "ru"}).text = desc_text
        if pr.get("category"):
            for cat in str(pr["category"]).split(","):
                c = clean_xml_text(cat.strip())
                if c:
                    SubElement(p_el, "category", {"lang": "ru"}).text = c
        if pr.get("country"):
            SubElement(p_el, "country").text = clean_xml_text(pr["country"])
        if pr.get("year"):
            SubElement(p_el, "date").text = str(pr["year"])
        if pr.get("rating"):
            r_el = SubElement(p_el, "rating")
            SubElement(r_el, "value").text = clean_xml_text(pr["rating"])
        if pr.get("image_url"):
            SubElement(p_el, "icon", src=clean_xml_text(pr["image_url"]))
        prog_count += 1

    payload = tostring(root, encoding="utf-8", xml_declaration=True)
    return payload, len(channels), prog_count


def verify_xmltv_file(path: Path, gzipped: bool = False) -> None:
    """Проверяет, что XMLTV записан полностью и закрыт тегом </tv>."""
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzipped else None
    head, tail = b"", b""
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            data = stream.decompress(chunk) if stream else chunk
            if stream and stream.unused_data:
                raise XmltvError("после конца gzip-архива есть лишние данные")
            if len(head) < 400:
                head = (head + data)[:400]
            tail = (tail + data)[-64:]
    if stream and not stream.eof:
        raise XmltvError("gzip-архив обрезан")
    if b"<tv" not in head:
        raise XmltvError("это не XMLTV (отсутствует <tv>)")
    if not tail.rstrip().endswith(b"</tv>"):
        raise XmltvError("XMLTV обрезан (нет закрывающего </tv>)")


def write_pack_xmltv(store: KitStore, pack: dict, directory: Path, now: float | None = None) -> dict:
    """Генерирует <slug>.xml и <slug>.xml.gz во временные файлы, проверяет </tv> и атомарно заменяет."""
    directory.mkdir(parents=True, exist_ok=True)
    payload, ch_count, prog_count = build_xmltv_bytes(store, pack, now=now)
    gz_payload = gzip.compress(payload, mtime=0)

    xml_target = directory / f"{pack['slug']}.xml"
    gz_target = directory / f"{pack['slug']}.xml.gz"
    xml_tmp = directory / f".{pack['slug']}.xml.tmp"
    gz_tmp = directory / f".{pack['slug']}.xml.gz.tmp"
    try:
        xml_tmp.write_bytes(payload)
        verify_xmltv_file(xml_tmp, gzipped=False)
        gz_tmp.write_bytes(gz_payload)
        verify_xmltv_file(gz_tmp, gzipped=True)
        xml_tmp.replace(xml_target)
        gz_tmp.replace(gz_target)
    finally:
        xml_tmp.unlink(missing_ok=True)
        gz_tmp.unlink(missing_ok=True)

    return {
        "xml_path": str(xml_target),
        "gz_path": str(gz_target),
        "xml_size": len(payload),
        "gz_size": len(gz_payload),
        "channels": ch_count,
        "programmes": prog_count,
    }
