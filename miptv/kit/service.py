"""Высокоуровневый сервис EPG KIT: управление блокировками сборов, планировщик, выдача файлов."""
from __future__ import annotations

from pathlib import Path
import threading
from time import time

from .collect import collect_pack, collect_source, last_pack_slot
from .dsl import KitScriptRunner
from .importer import import_directory, import_zip
from .store import KitStore
from .xmltv import write_pack_xmltv


class KitService:
    def __init__(self, root: Path, fetcher=None, min_interval: float = 0.4):
        self.root = Path(root)
        self.store = KitStore(self.root / "data/epgkit.db")
        self.out_dir = self.root / "data/kit"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.fetcher = fetcher
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._active_packs: set[int] = set()
        self._active_sources: set[int] = set()

    def is_pack_running(self, pack_id: int) -> bool:
        with self._lock:
            return pack_id in self._active_packs

    def is_source_busy(self, source_id: int) -> bool:
        src = self.store.get_source(source_id)
        with self._lock:
            return source_id in self._active_sources or bool(src and src["pack_id"] in self._active_packs)

    def active_packs(self) -> list[int]:
        with self._lock:
            return sorted(self._active_packs)

    def xml_path(self, slug: str, compressed: bool = False) -> Path | None:
        if not slug or "/" in slug or "\\" in slug or ".." in slug:
            return None
        return self.out_dir / (slug + (".xml.gz" if compressed else ".xml"))

    def start_pack_build(self, pack_id: int, days: int = 7, background: bool = True) -> bool | dict:
        pack = self.store.get_pack(pack_id)
        if not pack:
            raise KeyError("Набор не найден")
        with self._lock:
            if pack_id in self._active_packs:
                return False
            self._active_packs.add(pack_id)

        def run():
            try:
                return collect_pack(
                    self.store, pack_id, self.out_dir,
                    fetcher=self.fetcher, days=days, min_interval=self.min_interval,
                )
            finally:
                with self._lock:
                    self._active_packs.discard(pack_id)

        if not background:
            return run()
        t = threading.Thread(target=run, daemon=True, name=f"kit-build-{pack_id}")
        t.start()
        return True

    def start_source_run(self, source_id: int, days: int = 7, background: bool = True) -> bool | dict:
        source = self.store.get_source(source_id)
        if not source:
            raise KeyError("Источник не найден")
        pack = self.store.get_pack(source["pack_id"])
        if not pack:
            raise KeyError("Набор не найден")
        with self._lock:
            if source["pack_id"] in self._active_packs or source_id in self._active_sources:
                return False
            self._active_sources.add(source_id)

        def run():
            run_id = self.store.start_run(pack["id"], source_id=source_id)
            try:
                res = collect_source(
                    self.store, pack, source,
                    fetcher=self.fetcher, days=days, min_interval=self.min_interval,
                )
                self.store.finish_run(run_id, ok=res["ok"], channels=res["channels"], programmes=res["programmes"], errors=res["errors"])
                return res
            finally:
                with self._lock:
                    self._active_sources.discard(source_id)

        if not background:
            return run()
        t = threading.Thread(target=run, daemon=True, name=f"kit-src-{source_id}")
        t.start()
        return True

    def rebuild_xml_only(self, pack_id: int) -> dict:
        pack = self.store.get_pack(pack_id)
        if not pack:
            raise KeyError("Набор не найден")
        info = write_pack_xmltv(self.store, pack, self.out_dir)
        self.store.update_pack(pack_id, last_build_at=time(), last_build_ok=True)
        return info

    def discover_source_channels(self, source_id: int, region: str | None = None) -> list[dict]:
        source = self.store.get_source(source_id)
        if not source:
            raise KeyError("Источник не найден")
        pack = self.store.get_pack(source["pack_id"])
        if source["kind"] != "kit":
            raise ValueError("Загрузка списка каналов доступна только для KIT-источников")
        prov = self.store.get_provider(source.get("provider_key") or "")
        if not prov:
            raise ValueError("Провайдер не найден")
        runner = KitScriptRunner(prov["key"], prov["files"], fetcher=self.fetcher, tz_name=pack.get("tz") or "Europe/Kyiv")
        try:
            reg = region or source["config"].get("region") or "1"
            items = runner.run_channels(region=reg)
        finally:
            runner.close()
        saved = []
        for idx, ch in enumerate(items):
            saved.append(self.store.upsert_channel(
                pack_id=pack["id"], source_id=source["id"],
                name=ch.name, source_number=ch.number, region=str(reg),
                icon_url=ch.icon_url, position=idx,
            ))
        return saved

    def import_dir(self, path: str, title: str | None = None, slug: str | None = None, pack_id: int | None = None) -> dict:
        return import_directory(self.store, path, title=title, slug=slug, pack_id=pack_id)

    def import_zip_bytes(self, payload: bytes, title: str | None = None, slug: str | None = None, pack_id: int | None = None) -> dict:
        return import_zip(self.store, payload, title=title, slug=slug, pack_id=pack_id)

    def tick(self, now: float | None = None) -> list[int]:
        """Раз в минуту проверяет, пора ли пересобрать включённые наборы по расписанию."""
        now = time() if now is None else now
        started = []
        # Не больше одного автосбора одновременно: сайты опрашиваются по очереди, эфир не нагружается.
        # Остальные наборы, чей час уже наступил, запустятся на следующих минутах.
        if self.active_packs():
            return started
        for pack in self.store.list_packs():
            if not pack["enabled"]:
                continue
            slot = last_pack_slot(now, pack.get("tz") or "Europe/Kyiv", pack.get("schedule_hours") or "9")
            last_at = pack.get("last_build_at") or 0
            if last_at < slot and self.start_pack_build(pack["id"], background=True):
                started.append(pack["id"])
                break
        return started
