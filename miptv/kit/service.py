"""Высокоуровневый сервис EPG KIT: управление блокировками сборов, планировщик, выдача файлов."""
from __future__ import annotations

from pathlib import Path
import threading
from .. import jobtrack
from ..jobtrack import error_summary
from time import time, sleep

from .. import __version__
from . import lowprio
from .collect import BuildControl, explain_error, PoliteFetcher, collect_pack, collect_source, has_own_schedule, last_pack_slot
from .dsl import KitScriptRunner
from .importer import import_directory, import_zip
from .store import KitStore
from .xmltv import write_pack_xmltv


DEFAULT_OPTIONS = {
    "default_tz": "Europe/Kyiv",       # для новых наборов
    "default_hours": "9",              # час автосбора для новых наборов
    "default_days": "",                # дни автосбора для новых наборов ("" = каждый день)
    "days_ahead": 7,                   # на сколько дней вперёд собирать (1–21)
    "request_pause": 0.4,              # пауза между запросами к сайту, секунд
    "channel_workers": 3,              # сколько каналов одного сайта качается одновременно (1 — по одному)
    "desc_mode": "full",               # full — описание в файле, none — без описаний
    "desc_chars": 0,                   # обрезать описание до N символов (0 — не обрезать)
    "desc_dot": False,                 # точка в конце описания
    "groups": [],                      # группы («папки») наборов на главной, в том числе пустые
}


def clean_options(raw: dict | None, base: dict | None = None) -> dict:
    out = dict(DEFAULT_OPTIONS)
    out.update(base or {})
    raw = raw or {}
    def num(key, lo, hi, cast):
        if key in raw and raw[key] not in (None, ""):
            try:
                out[key] = min(max(cast(raw[key]), lo), hi)
            except (TypeError, ValueError):
                raise ValueError(f"Неверное значение: {key}") from None
    num("days_ahead", 1, 21, int)
    num("request_pause", 0.1, 10.0, float)
    num("channel_workers", 1, 6, int)
    num("desc_chars", 0, 5000, int)
    if "default_tz" in raw and str(raw["default_tz"]).strip():
        out["default_tz"] = str(raw["default_tz"]).strip()[:64]
    if "default_hours" in raw and str(raw["default_hours"]).strip():
        from .store import normalize_schedule_times
        out["default_hours"] = normalize_schedule_times(raw["default_hours"])
    if "default_days" in raw:
        from .store import normalize_days
        out["default_days"] = normalize_days(raw["default_days"])
    if raw.get("desc_mode") in ("full", "none"):
        out["desc_mode"] = raw["desc_mode"]
    if "desc_dot" in raw:
        out["desc_dot"] = bool(raw["desc_dot"])
    if "groups" in raw:
        seen = []
        for g in raw["groups"] or []:
            g = str(g).strip()[:80]
            if g and g not in seen:
                seen.append(g)
        out["groups"] = seen
    return out


SCHEDULE_PARALLEL = 2  # автосбор по расписанию: не больше стольких одновременно (сервер и так занят каналами)
CATCHUP_SECONDS = 3 * 3600  # пропущенный слот (сервер был выключен/обновлялся) не «догоняем» позже, чем через 3 часа


class KitService:
    def __init__(self, root: Path, fetcher=None, min_interval: float = 0.4):
        self.root = Path(root)
        self.store = KitStore(self.root / "data/epgkit.db")
        self.out_dir = self.root / "data/kit"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.fetcher = fetcher
        self._options_path = self.root / "data/kit_options.json"
        self.options = self._load_options()
        self.store.options = self.options
        self.min_interval = min_interval if min_interval != 0.4 else self.options["request_pause"]
        self._lock = threading.Lock()
        self._active_packs: set[int] = set()
        self._active_sources: set[int] = set()
        self._batch: dict = {}
        try:  # сборы, оборванные перезапуском панели, не должны висеть «идёт» вечно
            with self.store.write() as db:
                db.execute("UPDATE runs SET finished_at=started_at, ok=0 WHERE finished_at IS NULL")
        except Exception:  # noqa: BLE001
            pass
        self._pack_progress: dict[int, dict] = {}
        self._controls: dict[int, BuildControl] = {}       # идущие сборы наборов (кнопка «Стоп», прогресс)
        self._src_controls: dict[int, BuildControl] = {}   # идущие сборы отдельных источников
        self._chan_runs: dict[int, int] = {}               # источник -> канал, если сейчас идёт обновление одного канала
        self._chan_result: dict[int, dict] = {}            # канал -> итог последнего обновления (до перезапуска панели)
        try:  # разовая чистка данных после обновления (кракозябры, \\u-коды, одновременные передачи)
            marker = self.root / "data/kit_repair.done"
            if not marker.exists():
                info = self.store.repair_data()
                marker.write_text(f"{__version__}\n{info}\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        self._scan: dict = {}
        self._scan_path = self.root / "data/kit_scan.json"
        self._history_path = self.root / "data/kit_batches.json"

    def _load_options(self) -> dict:
        try:
            import json
            return clean_options(json.loads(self._options_path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            return dict(DEFAULT_OPTIONS)

    def save_options(self, raw: dict) -> dict:
        import json
        new = clean_options(raw, base=self.options)
        self._options_path.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")
        self.options.clear()
        self.options.update(new)
        self.min_interval = new["request_pause"]
        return dict(self.options)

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

    RETRY_DELAYS = (300, 900)    # при сбое ночного/планового сбора: ещё две попытки — через 5 и через 15 минут

    def _retry_after_failure(self, pack_id, pack, result):
        """Плановый сбор набора почти ничего не собрал — повторяем (не больше двух раз), чтобы разовый сбой сайта не оставил набор без EPG."""
        tries = self.__dict__.setdefault("_retries", {})
        total = int((self.store.pack_counts().get(pack_id) or {}).get("channels") or 0) or int(result.get("channels") or 0)
        weak = (not result.get("ok", True)) and (int(result.get("channels") or 0) == 0 or int(result.get("channels") or 0) < 0.7 * max(total, 1))
        if not weak:
            tries.pop(pack_id, None)
            return
        attempt = tries.get(pack_id, 0)
        if attempt >= len(self.RETRY_DELAYS):
            tries.pop(pack_id, None)
            return
        tries[pack_id] = attempt + 1
        import threading
        timer = threading.Timer(self.RETRY_DELAYS[attempt], lambda: self.start_pack_build(pack_id, background=True, scheduled=True))
        timer.daemon = True
        timer.start()

    def start_pack_build(self, pack_id: int, days: int | None = None, background: bool = True, scheduled: bool = False) -> bool | dict:
        pack = self.store.get_pack(pack_id)
        if not pack:
            raise KeyError("Набор не найден")
        days = days or int(self.options["days_ahead"])
        with self._lock:
            if pack_id in self._active_packs:
                return False
            self._active_packs.add(pack_id)

        control = BuildControl(pack.get("title", ""))
        with self._lock:
            self._controls[pack_id] = control

        def run():
            try:
                with jobtrack.track(f"kit:{pack_id}", pack.get("title") or f"Набор {pack_id}", "kit", scheduled) as jt:
                    result = collect_pack(
                        self.store, pack_id, self.out_dir,
                        fetcher=self.fetcher, days=days, min_interval=self.min_interval, scheduled=scheduled,
                        control=control, workers=int(self.options.get("channel_workers", 3)),
                    )
                    jt.ok = bool(result.get("ok", True)) and not result.get("cancelled")
                    jt.channels, jt.programmes = result.get("channels"), result.get("programmes")
                    jt.note = f"каналов {result.get('channels', 0)}, передач {result.get('programmes', 0)}" + (" · остановлен" if result.get("cancelled") else "") + error_summary(result.get("errors"))
                if scheduled and not result.get("cancelled"):
                    self._retry_after_failure(pack_id, pack, result)
                if scheduled and not result.get("cancelled"):  # ежедневный автосбор заодно ищет новые каналы на сайтах (метка NEW), в набор они не добавляются
                    for src in self.store.list_sources(pack_id):
                        if src["kind"] == "kit" and src["enabled"]:
                            try:
                                self.scan_source_catalog(src["id"])
                            except Exception:  # noqa: BLE001
                                pass
                return result
            finally:
                with self._lock:
                    self._active_packs.discard(pack_id)
                    self._controls.pop(pack_id, None)

        if not background:
            return run()
        t = threading.Thread(target=lowprio.wrap(run), daemon=True, name=f"kit-build-{pack_id}")
        t.start()
        return True

    def start_source_run(self, source_id: int, days: int | None = None, background: bool = True, rebuild: bool = False) -> bool | dict:
        source = self.store.get_source(source_id)
        if not source:
            raise KeyError("Источник не найден")
        pack = self.store.get_pack(source["pack_id"])
        if not pack:
            raise KeyError("Набор не найден")
        days = days or int(self.options["days_ahead"])
        with self._lock:
            if source["pack_id"] in self._active_packs or source_id in self._active_sources:
                return False
            self._active_sources.add(source_id)
        control = BuildControl(pack.get("title", ""))
        control.begin_source(0, 1, source_id, source["name"])
        with self._lock:
            self._src_controls[source_id] = control

        def run():
            run_id = self.store.start_run(pack["id"], source_id=source_id)
            try:
                with jobtrack.track(f"kitsrc:{source_id}", f"{pack.get('title', '')} → {source['name']}", "kit", False) as jt:
                    res = collect_source(
                        self.store, pack, source,
                        fetcher=self.fetcher, days=days, min_interval=self.min_interval,
                        control=control, workers=int(self.options.get("channel_workers", 3)),
                    )
                    jt.ok = bool(res.get("ok"))
                    jt.channels, jt.programmes = res.get("channels"), res.get("programmes")
                    jt.note = f"каналов {res.get('channels', 0)}, передач {res.get('programmes', 0)}" + error_summary(res.get("errors"))
                self.store.finish_run(run_id, ok=res["ok"], channels=res["channels"], programmes=res["programmes"], errors=res["errors"])
                if rebuild:
                    try:
                        write_pack_xmltv(self.store, self.store.get_pack(pack["id"]), self.out_dir)
                    except Exception:  # noqa: BLE001
                        pass
                return res
            finally:
                with self._lock:
                    self._active_sources.discard(source_id)
                    self._src_controls.pop(source_id, None)

        if not background:
            return run()
        t = threading.Thread(target=lowprio.wrap(run), daemon=True, name=f"kit-src-{source_id}")
        t.start()
        return True

    def start_channel_run(self, channel_id: int, days: int | None = None, background: bool = True) -> bool:
        """Обновить телепрограмму одного канала и пересобрать XML набора (остальные каналы не трогаем)."""
        ch = self.store.get_channel(channel_id)
        if not ch:
            raise KeyError("Канал не найден")
        source = self.store.get_source(ch["source_id"])
        pack = self.store.get_pack(ch["pack_id"])
        if not source or not pack:
            raise KeyError("Источник не найден")
        if source["kind"] == "xmltv":
            return bool(self.start_source_run(source["id"], days=days, background=background, rebuild=True))
        days = days or int(self.options["days_ahead"])
        sid = source["id"]
        with self._lock:
            if source["pack_id"] in self._active_packs or sid in self._active_sources:
                return False
            self._active_sources.add(sid)
            self._chan_runs[sid] = channel_id
        control = BuildControl(pack.get("title", ""))
        control.begin_source(0, 1, sid, ch["name"])
        with self._lock:
            self._src_controls[sid] = control

        def run():
            try:
                res = collect_source(
                    self.store, pack, source, fetcher=self.fetcher, days=days, min_interval=self.min_interval,
                    control=control, workers=1, only_channel_id=channel_id,
                )
                try:
                    write_pack_xmltv(self.store, self.store.get_pack(pack["id"]), self.out_dir)
                except Exception:  # noqa: BLE001
                    pass
                err = "; ".join(str(e.get("error") or "") for e in res["errors"])[:300]
                self._chan_result[channel_id] = {"ok": bool(res["ok"] and not res["errors"]), "programmes": res["programmes"], "error": err, "at": time()}
                return res
            finally:
                with self._lock:
                    self._active_sources.discard(sid)
                    self._src_controls.pop(sid, None)
                    self._chan_runs.pop(sid, None)

        if not background:
            return run()
        threading.Thread(target=lowprio.wrap(run), daemon=True, name=f"kit-chan-{channel_id}").start()
        return True

    def channel_state(self, channel_id: int) -> dict:
        """Идёт ли обновление этого канала (процент) и чем кончилось последнее."""
        ch = self.store.get_channel(channel_id)
        sid = ch["source_id"] if ch else 0
        with self._lock:
            mine = self._chan_runs.get(sid) == channel_id
        prog = self.source_progress(sid) if mine else None
        return {"running": mine, "progress": prog, "result": self._chan_result.get(channel_id)}

    # ---------- сбор пачками: несколько наборов, по N одновременно ----------
    # ---------- «Пересканировать все»: новые и переименованные каналы по всем наборам ----------
    def scan_all_state(self) -> dict:
        import json
        with self._lock:
            if self._scan:
                return dict(self._scan)
        try:
            return json.loads(self._scan_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def start_scan_all(self) -> bool:
        with self._lock:
            if self._scan.get("running") or self._batch.get("running"):
                return False
            todo = []
            for pack in self.store.list_packs():
                for src in self.store.list_sources(pack["id"]):
                    if src["kind"] == "kit" and src["enabled"]:
                        todo.append((pack, src))
            self._scan = {"running": True, "started_at": time(), "total": len(todo), "done": 0, "current": "", "rows": []}
        threading.Thread(target=lowprio.wrap(self._run_scan_all), args=(todo,), daemon=True, name="kit-scan-all").start()
        return True

    def _run_scan_all(self, todo):
        import json
        try:
            for pack, src in todo:
                with self._lock:
                    self._scan["current"] = f"{pack['title']} · {src['name']}"
                row = {"pack_id": pack["id"], "pack": pack["title"], "source_id": src["id"], "source": src["name"],
                       "total": 0, "new": [], "renamed": [], "error": ""}
                try:
                    info = self.scan_source_catalog(src["id"])
                    row["total"] = info["total"]
                    items = self.store.list_catalog(src["id"])
                    row["new"] = [i["name"] for i in items if i["is_new"] and not i["added"]]
                    row["renamed"] = [{"from": i["prev_name"], "to": i["name"]} for i in items if i["is_renamed"]]
                except Exception as exc:  # noqa: BLE001
                    row["error"] = f"{exc}"[:200]
                with self._lock:
                    self._scan["rows"].append(row)
                    self._scan["done"] += 1
                sleep(0.5)
        finally:
            with self._lock:
                self._scan.update(running=False, finished_at=time(), current="")
                snap = dict(self._scan)
            try:
                self._scan_path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass

    def pack_progress(self, pack_id: int):
        with self._lock:
            control = self._controls.get(pack_id)
        return control.snapshot() if control else None

    def source_progress(self, source_id: int):
        """Живой прогресс источника: свой запуск или (если идёт весь набор) его текущий источник."""
        with self._lock:
            control = self._src_controls.get(source_id)
            if control is None:
                for c in self._controls.values():
                    if c.source_id == source_id:
                        control = c
                        break
        return control.snapshot() if control else None

    def erase_programmes(self, pack_ids: list[int] | None = None) -> dict:
        """Стереть собранную телепрограмму наборов (None — всех). Идущие сборы не трогаем: сначала «Стоп»."""
        with self._lock:
            busy = set(self._active_packs) | {self.store.get_source(i)["pack_id"] for i in self._active_sources if self.store.get_source(i)}
        targets = [p["id"] for p in self.store.list_packs()] if pack_ids is None else [int(i) for i in pack_ids]
        skipped = [i for i in targets if i in busy]
        todo = [i for i in targets if i not in busy]
        res = self.store.clear_programmes(todo) if todo else {"programmes_removed": 0}
        return {**res, "packs": len(todo), "skipped_running": skipped}

    def stop_pack(self, pack_id: int) -> bool:
        """Кнопка «Стоп» у набора (работает и когда набор собирается в составе пачки)."""
        with self._lock:
            control = self._controls.get(pack_id)
        if not control:
            return False
        control.stop()
        return True

    def stop_source(self, source_id: int) -> bool:
        """«Стоп» у источника: останавливает его сбор; набор продолжает со следующего источника."""
        with self._lock:
            control = self._src_controls.get(source_id)
            if control is None:
                for c in self._controls.values():
                    if c.source_id == source_id:
                        control = c
                        break
        if not control:
            return False
        if control in self._src_controls.values():
            control.stop()
        else:
            control.stop_source(source_id)
        return True

    def batch_state(self) -> dict:
        with self._lock:
            b = dict(self._batch)
            rows = []
            for r in b.get("rows", []):
                r = dict(r)
                if r["state"] == "run":
                    ctl = self._controls.get(r["id"])
                    r.update(ctl.snapshot() if ctl else {"percent": 0, "what": ""})
                rows.append(r)
            b["rows"] = rows
            b.pop("items", None)
            return b

    def batch_history(self) -> list:
        import json
        try:
            return json.loads(self._history_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return []

    def _save_history(self, batch: dict):
        import json
        keep = {k: batch.get(k) for k in ("started_at", "finished_at", "total", "done", "failed", "warned", "parallel", "cancel")}
        keep["rows"] = [{k: r.get(k) for k in ("id", "title", "state", "channels", "programmes", "errors", "error", "at")} for r in batch.get("rows", [])]
        try:
            self._history_path.write_text(json.dumps(([keep] + self.batch_history())[:30], ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def start_batch(self, pack_ids: list[int] | None = None, parallel: int = 2) -> bool:
        """Собирает наборы по очереди, но не больше `parallel` одновременно (по умолчанию 2: сервер слабый). False — пачка уже идёт."""
        parallel = max(1, min(int(parallel), 5))
        with self._lock:
            if self._batch.get("running"):
                return False
            enabled = [p["id"] for p in self.store.list_packs() if p["enabled"]]
            queue = [i for i in (pack_ids if pack_ids is not None else enabled) if self.store.get_pack(i)]
            self._batch = {"running": True, "total": len(queue), "done": 0, "failed": 0, "parallel": parallel,
                           "started_at": time(), "current": [], "cancel": False,
                           "rows": [{"id": i, "title": (self.store.get_pack(i) or {}).get("title", str(i)), "state": "wait"} for i in queue]}
        threading.Thread(target=lowprio.wrap(self._run_batch), args=(queue, parallel), daemon=True, name="kit-batch").start()
        return True

    def cancel_batch(self) -> bool:
        with self._lock:
            if not self._batch.get("running"):
                return False
            self._batch["cancel"] = True
            for pid in list(self._batch.get("current", [])):
                ctl = self._controls.get(pid)
                if ctl:
                    ctl.stop()   # «Остановить пачку» останавливает и уже идущие наборы
            return True

    def _run_batch(self, queue: list[int], parallel: int):
        todo, todo_lock = list(queue), threading.Lock()

        def worker():
            while True:
                with todo_lock, self._lock:
                    if self._batch.get("cancel") or not todo:
                        return
                    pack_id = todo.pop(0)
                    self._batch["current"].append(pack_id)
                    for r in self._batch["rows"]:
                        if r["id"] == pack_id:
                            r["state"] = "run"
                ok, item = False, {"id": pack_id, "title": (self.store.get_pack(pack_id) or {}).get("title", str(pack_id))}
                try:
                    res = self.start_pack_build(pack_id, background=False)
                    ok = bool(res) and bool(res.get("ok")) if isinstance(res, dict) else res is not False
                    if isinstance(res, dict):
                        item.update(channels=res.get("channels"), programmes=res.get("programmes"), errors=len(res.get("errors") or []))
                        if res.get("cancelled"):
                            item["error"] = "остановлено вручную"
                except Exception as exc:  # noqa: BLE001 — один набор не должен останавливать остальные
                    ok = False
                    item["error"] = f"{type(exc).__name__}: {exc}"[:200]
                item.update(ok=ok, at=time())
                got = bool(item.get("programmes"))
                # зелёная — всё скачано; жёлтая — скачано, но с ошибками; красная — не скачано ничего
                state = "done" if ok else ("warn" if got and not item.get("error") else "fail")
                with self._lock:
                    for r in self._batch["rows"]:
                        if r["id"] == pack_id:
                            r.update(item, state=state)
                    self._batch["current"] = [i for i in self._batch["current"] if i != pack_id]
                    self._batch["done"] += 1
                    self._batch["failed"] += 1 if state == "fail" else 0
                    self._batch["warned"] = self._batch.get("warned", 0) + (1 if state == "warn" else 0)

        try:
            threads = [threading.Thread(target=worker, daemon=True, name=f"kit-batch-{n}") for n in range(parallel)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            with self._lock:
                self._batch.update(running=False, finished_at=time(), current=[])
                for r in self._batch.get("rows", []):
                    if r["state"] == "wait":
                        r["state"] = "skip"  # пачку остановили — этот набор не запускался
                snapshot = dict(self._batch)
            self._save_history(snapshot)

    def rebuild_xml_only(self, pack_id: int) -> dict:
        pack = self.store.get_pack(pack_id)
        if not pack:
            raise KeyError("Набор не найден")
        info = write_pack_xmltv(self.store, pack, self.out_dir)
        self.store.update_pack(pack_id, last_build_at=time(), last_build_ok=True)
        return info

    def scan_source_catalog(self, source_id: int, region: str | None = None) -> dict:
        """Спрашивает у сайта полный список его каналов и запоминает в каталоге (в набор ничего не добавляется)."""
        source = self.store.get_source(source_id)
        if not source:
            raise KeyError("Источник не найден")
        pack = self.store.get_pack(source["pack_id"])
        if source["kind"] != "kit":
            raise ValueError("Список каналов с сайта доступен только для источников-сайтов (скрипт KIT)")
        prov = self.store.get_provider(source.get("provider_key") or "")
        if not prov:
            raise ValueError("Провайдер не найден")
        runner = KitScriptRunner(prov["key"], prov["files"], fetcher=self.fetcher, tz_name=pack.get("tz") or "Europe/Kyiv")
        try:
            reg = region or source["config"].get("region") or "1"
            items = runner.run_channels(region=reg)
        finally:
            runner.close()
        info = self.store.save_catalog(
            source_id, [{"number": ch.number, "name": ch.name, "icon_url": ch.icon_url} for ch in items], region=str(reg))
        return info

    def diagnose_source(self, source_id: int) -> dict:
        """Проверка «сайт вообще доступен?»: заново открывает адреса, на которых источник падал в последних сборах."""
        source = self.store.get_source(source_id)
        if not source:
            raise KeyError("Источник не найден")
        urls: list[str] = []
        if source["kind"] == "xmltv" and source["config"].get("url"):
            urls.append(source["config"]["url"])
        for run in self.store.list_runs(pack_id=source["pack_id"], limit=6):
            for e in run.get("errors") or []:
                if e.get("source") == source["name"] and str(e.get("url") or "").startswith("http") and e["url"] not in urls:
                    urls.append(e["url"])
        urls = urls[:4]
        if not urls:
            return {"checks": [], "verdict": "В последних сборах нет адресов с ошибкой — нажмите «Проверить», чтобы источник собрался заново.", "level": "info"}
        polite = PoliteFetcher(inner=self.fetcher, min_interval=1.0, retries=0)
        checks = []
        for url in urls:
            try:
                body = polite.fetch(url, timeout=20)
                checks.append({"url": url, "ok": True, "text": f"отвечает, получено {len(body or '')} символов"})
            except Exception as exc:  # noqa: BLE001
                text, temp = explain_error(exc, url)
                checks.append({"url": url, "ok": False, "text": text, "temporary": temp})
        good = sum(1 for c in checks if c["ok"])
        if good == len(checks):
            verdict, level = "Сайт отвечает: прошлая ошибка, скорее всего, была временной или скачалось криво. Нажмите «Проверить» — источник соберётся заново.", "ok"
        elif good:
            verdict, level = "Часть адресов открывается, часть нет — сайт нестабилен или у части каналов поменялись адреса. Повторите «Проверить» позже; если не проходит несколько дней — уберите эти каналы.", "warn"
        elif any(c.get("temporary") for c in checks):
            verdict, level = "Сайт сейчас не отвечает (похоже на временный сбой). Подождите и нажмите «Проверить» ещё раз. Источник пока не удаляйте.", "warn"
        else:
            verdict, level = "Адреса не открываются (404/403/сайт изменился или закрылся). Если так несколько дней подряд — источник устарел: отключите, скройте ошибки или удалите его.", "bad"
        return {"checks": checks, "verdict": verdict, "level": level}

    def import_dir(self, path: str, title: str | None = None, slug: str | None = None, pack_id: int | None = None,
                   group: str | None = None) -> dict:
        return import_directory(self.store, path, title=title, slug=slug, pack_id=pack_id, group=group)

    def import_zip_bytes(self, payload: bytes, title: str | None = None, slug: str | None = None, pack_id: int | None = None,
                         group: str | None = None) -> dict:
        return import_zip(self.store, payload, title=title, slug=slug, pack_id=pack_id, group=group)

    def tick(self, now: float | None = None) -> list[int]:
        """Раз в минуту проверяет, пора ли собрать набор или отдельный источник по расписанию."""
        now = time() if now is None else now
        started = []
        hook = getattr(self, "match_hook", None)  # сверка со Stalker и TV Guide ПК: после запуска и затем раз в 6 часов, сама
        if hook and now - getattr(self, "_match_at", 0) > 6 * 3600:
            self._match_at = now
            import threading
            threading.Thread(target=hook, daemon=True).start()
        # Автосбор: не больше SCHEDULE_PARALLEL наборов/источников одновременно, остальные — на следующих минутах.
        if self._batch.get("running"):
            return started
        free = SCHEDULE_PARALLEL - len(self.active_packs()) - len(self._active_sources)
        if free <= 0:
            return started
        busy = set(self.active_packs())
        for pack in self.store.list_packs():
            if not pack["enabled"] or pack["id"] in busy:
                continue
            tz = pack.get("tz") or "Europe/Kyiv"
            slot = last_pack_slot(now, tz, pack.get("schedule_hours") or "9", pack.get("schedule_days") or "")
            last_at = pack.get("last_build_at") or 0
            if last_at < slot and now - slot <= CATCHUP_SECONDS and self.start_pack_build(pack["id"], background=True, scheduled=True):
                started.append(pack["id"])
                free -= 1
                if free <= 0:
                    return started
                continue
            # источники со своим расписанием («этот — 2 раза в неделю»)
            for src in self.store.list_sources(pack["id"]):
                if not src["enabled"] or not has_own_schedule(src):
                    continue
                s_slot = last_pack_slot(now, tz, src.get("schedule_hours") or pack.get("schedule_hours") or "9",
                                        src.get("schedule_days") or "")
                if (src.get("last_run_at") or 0) < s_slot and now - s_slot <= CATCHUP_SECONDS and self.start_source_run(src["id"], background=True, rebuild=True):
                    started.append(-src["id"])
                    free -= 1
                    if free <= 0:
                        return started
        return started
        for pack in self.store.list_packs():
            if not pack["enabled"]:
                continue
            tz = pack.get("tz") or "Europe/Kyiv"
            slot = last_pack_slot(now, tz, pack.get("schedule_hours") or "9", pack.get("schedule_days") or "")
            last_at = pack.get("last_build_at") or 0
            if last_at < slot and self.start_pack_build(pack["id"], background=True, scheduled=True):
                started.append(pack["id"])
                return started
            # источники со своим расписанием («этот — 2 раза в неделю»)
            for src in self.store.list_sources(pack["id"]):
                if not src["enabled"] or not has_own_schedule(src):
                    continue
                s_slot = last_pack_slot(now, tz, src.get("schedule_hours") or pack.get("schedule_hours") or "9",
                                        src.get("schedule_days") or "")
                if (src.get("last_run_at") or 0) < s_slot and self.start_source_run(src["id"], background=True, rebuild=True):
                    started.append(-src["id"])
                    return started
        return started
