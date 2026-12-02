"""Пакетный импорт папок KIT в EPG KIT панели.

Запуск на сервере (после бэкапа data/epgkit.db):
    python -m miptv.kit.batch_import /opt/miptv/work/kit-import [/opt/miptv/data/epgkit.db]
В папке лежат архивы *.zip и manifest.json: [{"file": "001.zip", "title": "UKRAINE", "group": ""}, ...].
Название набора берётся из manifest как есть (так названа папка), group — группа на главной.
С ключом --replace каналы и KIT-источники найденных наборов пересоздаются заново (название, группа, включённость остаются).
Повторный запуск без ключа дополняет наборы, а не дублирует (набор ищется по короткому имени из названия).
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

from .importer import import_zip
from .store import KitStore


def run(folder: Path, db_path: Path, replace: bool = False) -> int:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    store = KitStore(db_path)
    failed = 0
    for item in manifest:
        zpath = folder / item["file"]
        title = item["title"]
        group = item.get("group") or ""
        try:
            res = import_zip(store, zpath.read_bytes(), title=title, group=group, replace=replace)
            pack = res["pack"]
            if group and not pack.get("group_name"):
                store.update_pack(pack["id"], group_name=group)
            print(f"OK   {group + ' / ' if group else ''}{title}: скриптов {res['providers_imported']}, "
                  f"каналов {res['channels_processed']}, источников {res['sources_count']} (набор #{pack['id']}, файл {pack['slug']})")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {title}: {exc}")
    return failed


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--replace"]
    base = Path(args[0])
    db = Path(args[1]) if len(args) > 1 else Path("/opt/miptv/data/epgkit.db")
    sys.exit(1 if run(base, db, replace="--replace" in sys.argv) else 0)
