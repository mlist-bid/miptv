"""Проверка наборов EPG KIT «как в ките»: для каждого источника-сайта спрашиваем у сайта список каналов
выбранного региона и сверяем с каналами набора. Ничего не меняет в базе.

    python -m miptv.kit.audit [/opt/miptv/data/epgkit.db] [--pack ID]
Строки: OK — все каналы набора найдены на сайте; БЕЗ-КАНАЛОВ/НЕТ-НА-САЙТЕ — расхождение; СКРИПТ-НЕ-РАБОТАЕТ — ошибка скрипта
или сайт не открылся; БРАУЗЕР — нужен Chromium (на сервере не поддерживается).
"""
from __future__ import annotations

from pathlib import Path
import sys

from .dsl import KitScriptRunner
from .store import KitStore


def audit(store: KitStore, only_pack: int | None = None, fetcher=None, out=print) -> dict:
    stats = {"ok": 0, "bad": 0, "browser": 0}
    for pack in store.list_packs():
        if only_pack and pack["id"] != only_pack:
            continue
        chans = store.list_channels(pack["id"])
        for src in store.list_sources(pack["id"]):
            if src["kind"] != "kit":
                continue
            mine = [c for c in chans if c["source_id"] == src["id"]]
            tag = f"#{pack['id']} {pack['title']} / {src['name']}"
            if "unsupported" in str(src.get("last_error") or ""):
                stats["browser"] += 1
                out(f"БРАУЗЕР  {tag}: каналов {len(mine)} (нужен Chromium)")
                continue
            prov = store.get_provider(src.get("provider_key") or "")
            if not prov:
                stats["bad"] += 1
                out(f"НЕТ-СКРИПТА  {tag}")
                continue
            by_reg: dict[str, list[dict]] = {}
            for c in mine:
                by_reg.setdefault(str(c.get("region") or src["config"].get("region") or "1"), []).append(c)
            if not by_reg:
                by_reg[str(src["config"].get("region") or "1")] = []
            for reg, items in by_reg.items():
                runner = KitScriptRunner(prov["key"], prov["files"], fetcher=fetcher, tz_name=pack.get("tz") or "Europe/Kyiv")
                try:
                    site = {str(ch.number) for ch in runner.run_channels(region=reg)}
                except Exception as exc:  # noqa: BLE001
                    stats["bad"] += 1
                    out(f"СКРИПТ-НЕ-РАБОТАЕТ  {tag} [регион {reg}]: {str(exc)[:120]}")
                    continue
                finally:
                    runner.close()
                if not site:
                    stats["bad"] += 1
                    out(f"БЕЗ-КАНАЛОВ  {tag} [регион {reg}]: сайт/скрипт не вернул ни одного канала (в наборе {len(items)})")
                    continue
                missing = [c["name"] for c in items if str(c["source_number"]) not in site]
                if missing:
                    stats["bad"] += 1
                    out(f"НЕТ-НА-САЙТЕ  {tag} [регион {reg}]: {len(missing)} из {len(items)}: " + "; ".join(missing[:5]))
                else:
                    stats["ok"] += 1
                    out(f"OK  {tag} [регион {reg}]: каналов {len(items)}, на сайте {len(site)}")
    out(f"ИТОГО: нормально {stats['ok']}, проблемы {stats['bad']}, нужен браузер {stats['browser']}")
    return stats


if __name__ == "__main__":
    args = [a for a in sys.argv[1:]]
    only = None
    if "--pack" in args:
        i = args.index("--pack"); only = int(args[i + 1]); del args[i:i + 2]
    db = Path(args[0]) if args else Path("/opt/miptv/data/epgkit.db")
    audit(KitStore(db), only)
