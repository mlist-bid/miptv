"""Импорт конфигурации и скриптов из программы «КИТ Интернет телепрограмма» (папка или ZIP-архив)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from .dsl import is_chromium_provider
from .store import KitStore, transliterate_slug


def _read_text_smart(raw: bytes) -> str:
    from .dsl import smart_decode
    return smart_decode(raw)


def _guess_tz(tz_offset: str, auto_dst: bool, hint: str = "") -> str:
    low = (hint or "").lower()
    if "ital" in low or "rome" in low:
        return "Europe/Rome"
    if "ukrain" in low or "kyiv" in low or "kiev" in low or "ua" in low:
        return "Europe/Kyiv"
    try:
        off = int(float(tz_offset))
    except (TypeError, ValueError):
        return "Europe/Kyiv"
    if auto_dst:
        return {1: "Europe/Berlin", 2: "Europe/Kyiv", 3: "Europe/Istanbul", 0: "Europe/London"}.get(off, "Europe/Kyiv")
    if off == 0:
        return "UTC"
    # Etc/GMT знак инвертирован по POSIX
    sign = "-" if off > 0 else "+"
    return f"Etc/GMT{sign}{abs(off)}"


def _parse_settings_xml(raw: bytes, hint: str = "") -> dict:
    out = {"tz": _guess_tz("2", True, hint), "schedule_hours": "9", "max_duration": 8}
    try:
        root = ET.fromstring(raw.decode("utf-8-sig", errors="replace"))
        el = root.find("Set")
        if el is None:
            return out
        tz_off = el.attrib.get("timeZone", "2")
        auto_dst = el.attrib.get("autoSummerTime", "True").lower() == "true"
        out["tz"] = _guess_tz(tz_off, auto_dst, hint)
        hour = el.attrib.get("startAutoUpd", "9").strip()
        if hour.isdigit() and 0 <= int(hour) <= 23:
            out["schedule_hours"] = hour
        max_dur = el.attrib.get("maxDuration", "8").strip()
        if max_dur.isdigit():
            out["max_duration"] = int(max_dur)
    except ET.ParseError:
        pass
    return out


SCRIPT_MARKS = ("schedule.ini", "channels.ini")


def _is_script_dir(path: Path) -> bool:
    """Папка одного скрипта сайта: внутри лежат schedule.ini и/или channels.ini."""
    return path.is_dir() and any((path / m).is_file() for m in SCRIPT_MARKS)


def _has_script_children(path: Path) -> bool:
    return path.is_dir() and any(_is_script_dir(c) for c in path.iterdir() if c.is_dir())


def _find_kit_root(base: Path) -> Path:
    if (base / "epg.db").is_file() or (base / "Providers").is_dir() or (base / "settings.xml").is_file():
        return base
    for child in sorted(base.iterdir()):
        if child.is_dir():
            if (child / "epg.db").is_file() or (child / "Providers").is_dir() or (child / "settings.xml").is_file():
                return child
            for sub in sorted(child.iterdir()):
                if sub.is_dir() and ((sub / "epg.db").is_file() or (sub / "Providers").is_dir()):
                    return sub
    # просто папка(и) со скриптами сайтов, без epg.db и Providers
    if _is_script_dir(base) or _has_script_children(base):
        return base
    for child in sorted(base.iterdir()):
        if child.is_dir() and (_is_script_dir(child) or _has_script_children(child)):
            return child
    return base


def _script_dirs(root: Path, fallback_key: str) -> list[tuple[str, Path]]:
    """Где лежат скрипты сайтов: Providers/<сайт>/…, либо папки <сайт>/… прямо в корне, либо сама папка одного сайта."""
    providers = root / "Providers"
    if providers.is_dir():
        return [(d.name, d) for d in sorted(providers.iterdir()) if d.is_dir()]
    kids = [(d.name, d) for d in sorted(root.iterdir()) if _is_script_dir(d)] if root.is_dir() else []
    if kids:
        return kids
    if _is_script_dir(root):
        return [(fallback_key, root)]
    return []


def _read_region_map(db_path: Path) -> dict[str, str]:
    """{id региона в KIT: number региона для адреса сайта} из provider.db провайдера."""
    if not db_path.is_file() or db_path.stat().st_size > 30 * 1024 * 1024:
        return {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            return {str(r[0]): str(r[1]) for r in conn.execute("SELECT id, number FROM region") if r[1] is not None}
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


def _stored_region_map(store: KitStore, key: str) -> dict[str, str]:
    prov = store.get_provider(key)
    try:
        return json.loads((prov or {}).get("files", {}).get("regions.map") or "{}")
    except ValueError:
        return {}


def _extract_version(files: dict[str, str]) -> str:
    for name in ("schedule.ini", "channels.ini", "provider.ini"):
        m = re.search(r'version\s*=\s*"([^"]+)"', files.get(name, ""), re.I)
        if m:
            return m.group(1)
    return ""


def import_directory(store: KitStore, directory: str | Path, title: str | None = None,
                     slug: str | None = None, pack_id: int | None = None,
                     group: str | None = None, replace: bool = False) -> dict:
    """Импортирует папку KIT: settings.xml, Providers/*, epg.db. Повторный импорт дополняет, а не дублирует."""
    raw_path = Path(directory)
    if not raw_path.is_dir():
        raise ValueError(f"Папка не найдена: {directory}")
    root = _find_kit_root(raw_path)

    folder_hint = title or raw_path.name
    if folder_hint == "КИТ Интернет телепрограмма" and raw_path.parent.name:
        folder_hint = raw_path.parent.name

    settings_info = {"tz": _guess_tz("2", True, folder_hint), "schedule_hours": "9"}
    settings_path = root / "settings.xml"
    if settings_path.is_file():
        settings_info = _parse_settings_xml(settings_path.read_bytes(), hint=folder_hint)

    # 1. Импорт провайдеров из Providers/*
    imported_providers = []
    fallback_key = transliterate_slug(slug or title or raw_path.name, fallback="provider")
    for key, pdir in _script_dirs(root, fallback_key):
        files = {}
        for f in sorted(pdir.iterdir()):
            if f.is_file() and f.suffix.lower() in (".ini", ".txt"):
                files[f.name] = _read_text_smart(f.read_bytes())
        if not files:
            continue
        version = _extract_version(files)
        # provider.db KIT хранит регионы провайдера: id_region у каналов — это id из этой таблицы, а в адрес сайта
        # подставляется number региона («ru», «hy», «2»…). Без этой таблицы канал уходит на неверный адрес.
        regmap = _read_region_map(pdir / "provider.db")
        if regmap:
            files["regions.map"] = json.dumps(regmap, ensure_ascii=False)
        store.upsert_provider(key, key, files, version=version)
        imported_providers.append(key)

    # Только скрипты сайтов (нет epg.db и не просили набор): набор не создаём — скрипты появятся в «Скрипты сайтов»
    if imported_providers and pack_id is None and not (root / "epg.db").is_file() and not title and not slug:
        return {"restored": None, "pack": None, "providers_imported": len(imported_providers), "providers": imported_providers,
                "sources_count": 0, "channels_processed": 0}

    # 2. Создаём или находим набор
    pack = None
    if pack_id is not None:
        pack = store.get_pack(pack_id)
        if not pack:
            raise ValueError("Указанный набор не найден")
    else:
        pack_title = (title or folder_hint or "KIT").strip()
        target_slug = slug or transliterate_slug(pack_title, fallback="kit")
        pack = store.get_pack_by_slug(target_slug)
        if pack is None:
            pack = store.create_pack(
                title=pack_title,
                slug=target_slug,
                tz=settings_info["tz"],
                schedule_hours=settings_info["schedule_hours"],
                group_name=(group or "").strip(),
            )

    saved = None
    if replace:
        saved = store.snapshot_kit_state(pack["id"])  # выключенные каналы/источники и свои названия переживут замену
        store.clear_kit_content(pack["id"])

    # 3. Читаем epg.db (список категорий и каналы)
    db_path = root / "epg.db"
    channels_added = 0
    sources_map: dict[str, dict] = {}
    removed = store.removed_keys(pack["id"])
    existing_sources = {s["provider_key"]: s for s in store.list_sources(pack["id"]) if s["kind"] == "kit" and s["provider_key"]}

    if db_path.is_file():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            lists = {}
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='list'").fetchone():
                for r in conn.execute("SELECT id, value FROM list"):
                    lists[r["id"]] = r["value"] or ""

            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel'").fetchone():
                cols = {c[1] for c in conn.execute("PRAGMA table_info(channel)")}
                icon_col = "icon" if "icon" in cols else ("icon_url" if "icon_url" in cols else "''")
                rows = conn.execute(
                    f"SELECT id, idx, name, number, provider, id_list, id_region, {icon_col} AS icon_url FROM channel ORDER BY idx, id"
                ).fetchall()
                for pos, r in enumerate(rows):
                    prov_key = (r["provider"] or "").strip()
                    if not prov_key or prov_key in removed:  # удалённый вами источник заново не создаём
                        continue
                    regmap = _stored_region_map(store, prov_key)
                    reg_num = regmap.get(str(r["id_region"]), str(r["id_region"] or "1"))
                    if prov_key not in sources_map:
                        if prov_key in existing_sources:
                            src = existing_sources[prov_key]
                        else:
                            prov_obj = store.get_provider(prov_key)
                            files = prov_obj["files"] if prov_obj else {}
                            unsupported = is_chromium_provider(prov_key, files)
                            src = store.create_source(
                                pack["id"],
                                name=prov_key,
                                kind="kit",
                                provider_key=prov_key,
                                config={"region": reg_num},
                                enabled=not unsupported,
                            )
                            if unsupported:
                                store.update_source(
                                    src["id"],
                                    last_ok=0,
                                    last_error="unsupported: browser (требуется Chromium)",
                                )
                            existing_sources[prov_key] = src
                        sources_map[prov_key] = src
                    src = sources_map[prov_key]
                    cat = lists.get(r["id_list"], "")
                    store.upsert_channel(
                        pack_id=pack["id"],
                        source_id=src["id"],
                        name=r["name"] or r["number"] or f"Канал {r['id']}",
                        source_number=str(r["number"] or ""),
                        region=reg_num,
                        icon_url=r["icon_url"] or "",
                        category=cat,
                        position=int(r["idx"] if r["idx"] is not None else pos),
                    )
                    channels_added += 1
        finally:
            conn.close()

    restored = store.restore_kit_state(pack["id"], saved) if saved else None
    return {
        "restored": restored,
        "pack": store.get_pack(pack["id"]),
        "providers_imported": len(imported_providers),
        "providers": imported_providers,
        "sources_count": len(store.list_sources(pack["id"])),
        "channels_processed": channels_added,
    }


def import_zip(store: KitStore, payload: bytes, title: str | None = None,
               slug: str | None = None, pack_id: int | None = None, group: str | None = None,
               replace: bool = False) -> dict:
    """Распаковывает ZIP-архив KIT во временную папку (с защитой от path traversal) и импортирует его."""
    max_total = 150 * 1024 * 1024
    with tempfile.TemporaryDirectory(prefix="epgkit-zip-") as tmp:
        tmp_root = Path(tmp).resolve()
        total = 0
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                target = (tmp_root / info.filename).resolve()
                if not target.is_relative_to(tmp_root):
                    raise ValueError("Небезопасный путь внутри архива")
                # Нам нужны только settings.xml, epg.db и текстовые скрипты в Providers/*
                low = info.filename.lower().replace("\\", "/")
                if not (
                    low.endswith("/settings.xml") or low == "settings.xml"
                    or low.endswith("/epg.db") or low == "epg.db"
                    or low.endswith(".ini") or low.endswith(".txt")
                    or ("/providers/" in f"/{low}" and low.endswith("/provider.db"))
                ):
                    continue
                total += info.file_size
                if total > max_total:
                    raise ValueError("Архив слишком большой (>150 МБ)")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    dst.write(src.read())
        return import_directory(store, tmp_root, title=title, slug=slug, pack_id=pack_id, group=group, replace=replace)
