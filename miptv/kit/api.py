"""HTTP-маршруты раздела «EPG KIT»: /api/admin/kit/... и публичная раздача /kit/<slug>.xml(.gz)."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import Body, APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from time import time

from ..config import SLUG
from ..viewers import base_url
from .errtext import pack_status
from .stalker_match import detect_prefix, detect_prefix_by_pc, file_prefixes, load_pc_guide, match_channels, match_pc, pick_pc_file
from .store import resolve_zone, zone_term



def _is_aborted_run(r: dict) -> bool:
    """Сбор оборван (перезапуск панели при обновлении) или остановлен вручную: ничего не собрано,
    а настоящих ошибок нет — такая запись не должна становиться «последним сбором» набора."""
    if (r.get("programmes") or 0) or (r.get("channels") or 0):
        return False
    errs = r.get("errors") or []
    if not errs:
        return True  # закрыт сразу при старте панели: ни передач, ни каналов, ни ошибок
    return all(str(e.get("error") or "").startswith("остановлено") for e in errs)

class ProviderCreate(BaseModel):
    key: str = Field(min_length=1, max_length=80)
    title: str = Field(default="", max_length=120)


class ProviderSave(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    files: dict[str, str | None] = Field(default_factory=dict)


class ProviderTest(BaseModel):
    what: Literal["channels", "schedule"] = "channels"
    region: str = Field(default="1", max_length=200)
    number: str = Field(default="", max_length=200)
    name: str = Field(default="", max_length=200)
    days: int = Field(default=1, ge=1, le=3)
    probe: str = Field(default="", max_length=80)


PROVIDER_TEMPLATE_CHANNELS = """version="1.00"
[settings]
\tchar set = "UTF-8"
[url]
[page] arr[name]
\tvar = "Первый канал;Второй канал"
\tsplit = ";"
[page] arr[number]
\tvar = "1;2"
\tsplit = ";"
[container]
\tcycle = Arr.Length[name]
[number]
\tresult = Arr[number, Idx.Container]
[name]
\tresult = Arr[name, Idx.Container]
"""

PROVIDER_TEMPLATE_SCHEDULE = """version="1.00"
[settings]
\tupdate all days
\tchar set = "UTF-8"
[url]
\turl = "https://example.com/schedule/" + Channel.Number + "/" + Date(Date.Current, "yyyy-MM-dd")
[global]
\tstart = "<table"
[container] all
\tstart = "<tr"
[container] var[time]
\t!begin = "<td class=\\"time\\">"
\t!end = "</td>"
\ttrim spaces
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "<td class=\\"title\\">"
\t!end = "</td>"
\tremove xml tags
\tdecode html
\ttrim spaces
[title]
\tresult = Var[title]
"""


class _RecordingFetcher:
    """Обёртка над HttpxFetcher: запоминает адреса, коды/размеры и начало ответа — для окна «Проверить» в редакторе скриптов."""

    def __init__(self, inner, probe: str = ""):
        self.inner = inner
        self.probe = probe
        self.log: list[dict] = []

    def fetch(self, url, method="GET", headers=None, data=None, timeout=30.0, charset="utf-8", cookie_jar="default", blacklist=None, **kw):
        entry = {"url": url, "method": method}
        self.log.append(entry)
        try:
            body = self.inner.fetch(url, method=method, headers=headers, data=data, timeout=timeout, charset=charset,
                                    cookie_jar=cookie_jar, blacklist=blacklist)
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)[:300]
            resp = getattr(exc, "response", None)
            if resp is not None:
                try:
                    entry["head"] = resp.text[:600]
                except Exception:  # noqa: BLE001
                    pass
            raise
        finally:
            entry["sent"] = {k: (("скрыто, длина %d, начало %s…" % (len(str(v)), str(v)[:10])) if k.lower() == "authorization" else str(v)[:80]) for k, v in (headers or {}).items()}
        entry["bytes"] = len(body)
        entry["head"] = body[:600]
        if self.probe:  # кусок ответа вокруг искомой строки: видно, как сайт на самом деле отдаёт нужное поле
            at = body.find(self.probe)
            entry["probe_at"] = body[max(0, at - 250): at + 450] if at >= 0 else "(строка не найдена в ответе)"
        return body

    def close(self):
        self.inner.close()


def _provider_view(prov: dict) -> dict:
    from .dsl import is_chromium_provider
    return {
        "key": prov["key"], "title": prov["title"], "version": prov.get("version") or "",
        "files": prov["files"], "chromium": is_chromium_provider(prov["key"], prov["files"]),
    }


def run_provider_test(prov: dict, what: str, region: str, number: str, name: str, days: int, probe: str = "") -> dict:
    """Пробный запуск скрипта: ничего не сохраняет, показывает какие адреса открывались и что получилось."""
    from .dsl import HttpxFetcher, KitScriptRunner
    rec = _RecordingFetcher(HttpxFetcher(), probe)
    runner = KitScriptRunner(prov["key"], prov["files"], fetcher=rec)
    result: dict = {"what": what, "ok": True, "error": "", "items": [], "count": 0}
    try:
        if what == "channels":
            items = runner.run_channels(region=region or "1")
            result["count"] = len(items)
            result["items"] = [{"number": c.number, "name": c.name} for c in items[:60]]
        else:
            items = runner.run_schedule(channel={"number": number, "name": name, "region": region or "1"}, days=days)
            result["count"] = len(items)
            result["items"] = [{"start": datetime.fromtimestamp(p.start_utc).strftime("%d.%m %H:%M") + " UTC",
                                "title": p.title} for p in items[:80]]
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["error"] = str(exc)[:500]
    finally:
        runner.close()
    result["requests"] = rec.log[:12]
    if result["ok"] and not result["count"]:
        result["error"] = "Скрипт отработал, но ничего не нашёл. Посмотрите «Начало ответа» у адреса ниже: совпадают ли в нём ваши start/begin."
    return result


class PackCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=64)
    tz: str = Field(default="Europe/Kyiv", max_length=64)
    enabled: bool = True
    schedule_hours: str = Field(default="9", max_length=160)
    stalker_prefix: str = Field(default="", max_length=41)
    group_name: str = Field(default="", max_length=80)


class PackUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=64)
    tz: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None
    schedule_hours: str | None = Field(default=None, max_length=160)
    stalker_prefix: str | None = Field(default=None, max_length=41)
    group_name: str | None = Field(default=None, max_length=80)
    schedule_days: str | None = Field(default=None, max_length=20)
    time_shift: float | None = Field(default=None, ge=-24, le=24)
    shift_zone: str | None = Field(default=None, max_length=60)


class SourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["kit", "xmltv"]
    provider_key: str | None = Field(default=None, max_length=120)
    config: dict = Field(default_factory=dict)
    enabled: bool = True


class SourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    provider_key: str | None = Field(default=None, max_length=120)
    config: dict | None = None
    schedule_days: str | None = Field(default=None, max_length=20)
    schedule_hours: str | None = Field(default=None, max_length=160)
    hide_errors: bool | None = None
    time_shift: float | None = Field(default=None, ge=-24, le=24)


class ChannelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    source_number: str = Field(min_length=1, max_length=300)
    region: str | None = Field(default=None, max_length=20)
    slug: str | None = Field(default=None, max_length=64)


class ChannelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    slug: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None
    category: str | None = Field(default=None, max_length=80)
    icon_url: str | None = Field(default=None, max_length=500)
    is_new: bool | None = None
    position: int | None = Field(default=None, ge=0, le=100000)


class BulkChannels(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=5000)
    action: Literal["enable", "disable", "delete", "seen"]


class BulkSources(BaseModel):
    action: Literal["enable", "disable", "clear_errors", "hide_errors", "show_errors"]
    ids: list[int] | None = Field(default=None, max_length=2000)


class BulkAnySources(BaseModel):
    action: Literal["enable", "disable", "clear_errors", "hide_errors", "show_errors", "delete"]
    ids: list[int] = Field(max_length=3000)


class RemovedKey(BaseModel):
    pack_id: int
    provider_key: str = Field(max_length=200)


class BulkPacks(BaseModel):
    action: Literal["enable", "disable", "clear_errors", "hide_errors", "show_errors", "weekly", "schedule"]
    ids: list[int] | None = Field(default=None, max_length=2000)
    schedule_days: str | None = Field(default=None, max_length=20)
    schedule_hours: str | None = Field(default=None, max_length=160)


class BatchBuild(BaseModel):
    ids: list[int] | None = Field(default=None, max_length=2000)
    parallel: int = Field(default=2, ge=1, le=5)


class NoveltyItem(BaseModel):
    kind: str = Field(pattern="^(site|channel)$")
    id: int
    type: str = Field(default="new", pattern="^(new|renamed|idchange)$")


class NoveltyAct(BaseModel):
    items: list[NoveltyItem] = Field(default_factory=list, max_length=5000)
    filtered: dict | None = None       # {type, pack_id, q}: применить ко всем записям, подходящим под фильтр (не только на странице)


class CatalogAdd(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=5000)


def _pack_file_info(kit, cfg, request: Request, pack: dict) -> dict:
    base = base_url(cfg, request)
    slug = pack["slug"]
    xml_path = kit.xml_path(slug, False)
    gz_path = kit.xml_path(slug, True)
    xml_ok = bool(xml_path and xml_path.is_file())
    gz_ok = bool(gz_path and gz_path.is_file())
    info = {
        "xml_url": f"{base}/kit/{slug}.xml",
        "gz_url": f"{base}/kit/{slug}.xml.gz",
        "xml_exists": xml_ok,
        "gz_exists": gz_ok,
        "xml_size": xml_path.stat().st_size if xml_ok else None,
        "gz_size": gz_path.stat().st_size if gz_ok else None,
        "generated_at": xml_path.stat().st_mtime if xml_ok else None,
    }
    return info


def kit_router(services, require):
    router = APIRouter(prefix="/api/admin/kit", dependencies=[Depends(require)])
    kit = services.kit
    store = kit.store
    cfg = services.config

    @router.get("/search")
    def search_channels(q: str = ""):
        """Глобальный поиск канала по названию/ID по всем источникам (наборы KIT, IPTVX, EPG.one…)."""
        from .. import chsearch
        return chsearch.search(services, q)

    @router.get("/options")
    def get_options():
        return kit.options

    @router.put("/options")
    def put_options(body: dict):
        try:
            return kit.save_options(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("/providers")
    def list_providers():
        out = store.list_providers()
        for pr in out:
            pr["used"] = store.provider_usage(pr["key"])
        return {"providers": out}


    @router.post("/providers")
    def create_provider(body: ProviderCreate):
        key = body.key.strip()
        if not key or any(c in key for c in "/\\"):
            raise HTTPException(422, "Имя скрипта: без слэшей, например mysite.com")
        if store.get_provider(key):
            raise HTTPException(409, "Скрипт с таким именем уже есть")
        files = {"channels.ini": PROVIDER_TEMPLATE_CHANNELS, "schedule.ini": PROVIDER_TEMPLATE_SCHEDULE}
        return _provider_view(store.upsert_provider(key, body.title or key, files, version="1.00"))

    @router.get("/providers/{key}")
    def get_provider(key: str):
        prov = store.get_provider(key)
        if not prov:
            raise HTTPException(404, "Скрипт не найден")
        return _provider_view(prov)

    @router.put("/providers/{key}")
    def save_provider(key: str, body: ProviderSave):
        from .dsl import parse_ini
        prov = store.get_provider(key)
        if not prov:
            raise HTTPException(404, "Скрипт не найден")
        files = dict(prov["files"])
        for name, text in body.files.items():
            if not name or "/" in name or "\\" in name or len(name) > 64:
                raise HTTPException(422, f"Недопустимое имя файла: {name}")
            if text is None:
                files.pop(name, None)
                continue
            if len(text) > 400_000:
                raise HTTPException(422, f"Файл {name} слишком большой")
            if name.lower().endswith(".ini"):
                try:
                    parse_ini(text)
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(422, f"{name}: ошибка разбора — {exc}") from None
            files[name] = text
        saved = store.upsert_provider(key, body.title or prov["title"], files, version=prov.get("version") or "")
        return _provider_view(saved)

    @router.delete("/providers/{key}")
    def delete_provider(key: str):
        if store.provider_usage(key):
            raise HTTPException(409, "Скрипт используется источниками — сначала удалите их")
        store.delete_provider(key)
        return {"ok": True}

    @router.post("/providers/{key}/test")
    def test_provider(key: str, body: ProviderTest):
        prov = store.get_provider(key)
        if not prov:
            raise HTTPException(404, "Скрипт не найден")
        return run_provider_test(prov, body.what, body.region, body.number, body.name, body.days, body.probe)

    @router.get("/packs")
    def list_packs(request: Request):
        packs = store.list_packs()
        for p in packs:
            p["running"] = kit.is_pack_running(p["id"])
            p["file"] = _pack_file_info(kit, cfg, request, p)
            done = [r for r in store.list_runs(pack_id=p["id"], limit=8) if r.get("finished_at") is not None]
            # прерванный сбор («Стоп», перезапуск панели) ничего не собрал и не должен затирать итог настоящего сбора
            real = [x for x in done if not _is_aborted_run(x)]
            r = (real or done)[0] if (real or done) else None
            hidden_src = {x["name"] for x in store.list_sources(p["id"]) if x.get("hide_errors")}  # источник скрыт уже после сбора — его ошибки тоже не красные
            run_src = (r.get("source_name") or "") if r else ""  # сбор одного источника пишет ошибки без имени — берём имя из сбора
            shown = [e for e in (r.get("errors") or []) if not e.get("muted") and (e.get("source") or run_src) not in hidden_src] if r else []
            hidden = len((r.get("errors") or [])) - len(shown) if r else 0
            p["last_run"] = {
                "at": r["finished_at"], "scope": r.get("source_name") or "весь набор", "channels": r["channels"],
                "programmes": r["programmes"], "errors": len(shown), "hidden_errors": hidden, "ok": r.get("ok"),
            } if r else None
            if p.get("last_build_ok") == 0 and r and not shown and hidden:
                p["last_build_ok"] = 1  # остались только ошибки источников, которые вы скрыли
            p["status"] = pack_status(p["last_run"], p.get("last_build_ok"))  # ok — зелёная, warn — жёлтая, fail — красная
            if p["status"] == "fail" and r and not shown and run_src in hidden_src:
                p["status"] = "warn"  # последний сбор — одиночный источник с известной (скрытой) проблемой: не красное
                if p["last_run"]:
                    p["last_run"]["hidden_errors"] = max(p["last_run"]["hidden_errors"], 1)
            p["progress"] = kit.pack_progress(p["id"])
            st = store.get_stalker_pack(p["id"])
            p["stalker"] = {k: st[k] for k in ("prefix", "checked_at", "total", "found", "missing")} | {"extra": len(st["extra"])} if st else None
            srcs = store.list_sources(p["id"])
            p["errors_hidden"] = bool(srcs) and all(x.get("hide_errors") for x in srcs)
            p["new_channels"] = sum(
                (store.one("SELECT COUNT(*) AS n FROM catalog WHERE source_id=? AND is_new=1", (s["id"],)) or {"n": 0})["n"]
                for s in store.list_sources(p["id"]))
        return {"packs": packs, "batch": kit.batch_state()}

    @router.post("/packs", status_code=201)
    def create_pack(body: PackCreate, request: Request):
        try:
            pack = store.create_pack(
                title=body.title, slug=body.slug, tz=body.tz,
                enabled=body.enabled, schedule_hours=body.schedule_hours,
                stalker_prefix=body.stalker_prefix, group_name=body.group_name,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        pack["running"] = False
        pack["file"] = _pack_file_info(kit, cfg, request, pack)
        return pack

    @router.get("/novelties")
    def novelties(type: str = "", pack_id: int = 0, q: str = "", page: int = 1, size: int = 50, count_only: bool = False):
        if count_only:
            return {"count": len(store.novelties())}
        return store.novelties_page(type if type in ("new", "renamed", "idchange") else "", pack_id, q, page, size)

    @router.post("/novelties/add")
    def novelties_add(body: NoveltyAct):
        return {"added": store.add_novelties([i.model_dump() for i in body.items])}

    @router.post("/novelties/dismiss")
    def novelties_dismiss(body: NoveltyAct):
        items = [i.model_dump() for i in body.items]
        if body.filtered is not None:
            f = body.filtered
            pg = store.novelties_page(str(f.get("type") or ""), int(f.get("pack_id") or 0), str(f.get("q") or ""), 1, 200)
            rows = []
            for p in range(1, pg["pages"] + 1):
                rows += store.novelties_page(str(f.get("type") or ""), int(f.get("pack_id") or 0), str(f.get("q") or ""), p, 200)["items"]
            items = [{"kind": r["kind"], "id": r["id"], "type": r["type"]} for r in rows]
        return {"dismissed": store.dismiss_novelties(items)}

    @router.get("/shifts")
    def shifts_overview():
        return store.shifts_overview()

    @router.get("/packs/{pack_id}")
    def get_pack(pack_id: int, request: Request):
        pack = store.get_pack(pack_id)
        if not pack:
            raise HTTPException(404, "Набор не найден")
        sources = store.list_sources(pack_id)
        channels = store.list_channels(pack_id)
        missing = sum(1 for c in channels if c["no_programmes"] and c["enabled"])
        short = sum(1 for c in channels if c["short_programmes"] and c["enabled"])
        total_progs = sum(c["programmes_count"] or 0 for c in channels)
        pack["running"] = kit.is_pack_running(pack_id)
        pack["progress"] = kit.pack_progress(pack_id)
        for src in sources:
            src["running"] = kit.is_source_busy(src["id"])
            src["progress"] = kit.source_progress(src["id"])
        pack["sources"] = sources
        pack["stats"] = {
            "channels": len(channels),
            "enabled_channels": sum(1 for c in channels if c["enabled"]),
            "programmes": total_progs,
            "missing": missing,
            "short": short,
        }
        pack["file"] = _pack_file_info(kit, cfg, request, pack)
        return pack

    @router.patch("/packs/{pack_id}")
    def update_pack(pack_id: int, body: PackUpdate, request: Request):
        try:
            pack = store.update_pack(pack_id, **body.model_dump(exclude_unset=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not pack:
            raise HTTPException(404, "Набор не найден")
        if "time_shift" in body.model_fields_set or "shift_zone" in body.model_fields_set:
            rebuild_after_shift(pack_id)
        pack["running"] = kit.is_pack_running(pack_id)
        pack["file"] = _pack_file_info(kit, cfg, request, pack)
        return pack

    def rebuild_after_shift(pack_id: int):
        """Сдвиг времени применяется при выпуске файла: пересобираем только XML из уже собранного, без сбора с сайтов."""
        if kit.is_pack_running(pack_id):
            return
        try:
            kit.rebuild_xml_only(pack_id)
        except Exception:  # noqa: BLE001 — файла ещё может не быть: сдвиг сохранён и применится при следующем выпуске
            pass

    @router.delete("/packs/{pack_id}", status_code=204)
    def delete_pack(pack_id: int):
        pack = store.get_pack(pack_id)
        if not pack:
            raise HTTPException(404, "Набор не найден")
        if kit.is_pack_running(pack_id):
            raise HTTPException(409, "Дождитесь окончания текущего сбора набора")
        store.delete_pack(pack_id)
        for gz in (False, True):
            p = kit.xml_path(pack["slug"], gz)
            if p:
                p.unlink(missing_ok=True)

    @router.post("/packs/bulk")
    def bulk_packs(body: BulkPacks):
        """Все наборы сразу (или выбранные): включить, выключить, сбросить ошибки."""
        try:
            return {"changed": store.bulk_packs(body.action, body.ids, body.schedule_days, body.schedule_hours)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("/errors")
    def errors_journal():
        """Журнал ошибок: какие наборы и источники плохо собираются + удалённые источники (их можно вернуть)."""
        return {"packs": store.error_journal(), "removed": store.list_removed()}

    @router.post("/errors/ignore")
    def ignore_error_by_name(body: dict = Body(...)):
        n = store.ignore_errors_by_name(int(body.get("pack_id") or 0), str(body.get("source") or ""), str(body.get("channel") or ""), str(body.get("note") or ""))
        if not n:
            raise HTTPException(404, "Канал для этой ошибки не найден")
        return {"ignored": n}

    @router.get("/packs/{pack_id}/state")
    def pack_state(pack_id: int):
        pack = store.get_pack(pack_id)
        if not pack:
            raise HTTPException(404, "Набор не найден")
        return {"running": kit.is_pack_running(pack_id), "progress": kit.pack_progress(pack_id), "last_build_at": pack.get("last_build_at"), "last_build_ok": pack.get("last_build_ok")}

    @router.post("/sources/bulk")
    def bulk_sources_any(body: BulkAnySources):
        """Один раз для источников из любых наборов: отключить / включить / скрыть ошибки навсегда / удалить насовсем."""
        try:
            return {"changed": store.bulk_sources_any(body.action, body.ids)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("/errors/report")
    def errors_report():
        """Отчёт по всем ошибкам текстом (скачать и отдать на разбор): набор, источник, тип, что делать."""
        lines = ["ОТЧЁТ ПО ОШИБКАМ EPG KIT", ""]
        journal = store.error_journal()
        for p in journal:
            lines.append(f"## {p['pack']} (набор {p['pack_id']}){'' if p['enabled'] else ' — выключен'}")
            for s in p["sources"]:
                lines.append(f"- источник {s['id']} «{s['name']}»: каналов {s['channels']}; тип: {s['label']}; "
                             f"{'отключён' if not s['enabled'] else 'включён'}{'; ошибки скрыты' if s['hidden'] else ''}")
                lines.append(f"    ошибка: {' '.join(str(s['error']).split())[:400]}")
                lines.append(f"    что делать: {s['advice']}")
            for r in p["run_errors"]:
                lines.append(f"- по каналам, {r['source']}: {r['count']} — например, {r['sample']}")
            lines.append("")
        text = "\n".join(lines)
        return Response(text, media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="epgkit-errors.txt"'})

    @router.post("/removed/restore")
    def restore_removed(body: RemovedKey):
        return {"restored": store.unremove_source(body.pack_id, body.provider_key)}

    @router.get("/batch/history")
    def batch_history():
        return {"batches": kit.batch_history()}

    @router.get("/batch")
    def batch_state():
        return kit.batch_state()

    @router.post("/batch/build")
    def batch_build(body: BatchBuild):
        """Собрать несколько наборов (по умолчанию все включённые) по очереди, не больше N одновременно."""
        if not kit.start_batch(body.ids, body.parallel):
            raise HTTPException(409, "Пачка уже идёт")
        return kit.batch_state()

    @router.post("/batch/cancel")
    def batch_cancel():
        return {"cancelled": kit.cancel_batch()}

    @router.post("/packs/{pack_id}/sources/bulk")
    def bulk_sources(pack_id: int, body: BulkSources):
        """Источники набора: включить / выключить / сбросить ошибки / скрыть ошибки — все сразу или выбранные."""
        if not store.get_pack(pack_id):
            raise HTTPException(404, "Набор не найден")
        return {"changed": store.bulk_sources(pack_id, body.action, body.ids)}

    @router.post("/packs/{pack_id}/build")
    def build_pack(pack_id: int, days: int | None = Query(default=None, ge=1, le=21)):
        try:
            started = kit.start_pack_build(pack_id, days=days, background=True)
        except KeyError:
            raise HTTPException(404, "Набор не найден") from None
        if not started:
            raise HTTPException(409, "Сбор этого набора уже идёт")
        return {"started": True, "pack_id": pack_id}

    @router.post("/packs/{pack_id}/stop")
    def stop_pack(pack_id: int):
        """Остановить идущий сбор набора (в том числе запущенный в составе пачки). Собранное сохраняется."""
        return {"stopped": kit.stop_pack(pack_id)}

    @router.post("/sources/{source_id}/stop")
    def stop_source(source_id: int):
        """Остановить сбор одного источника (если идёт весь набор — он продолжит со следующего источника)."""
        return {"stopped": kit.stop_source(source_id)}

    @router.get("/data/check")
    def data_check():
        """Проверка данных: каналы, у которых передачи накладываются друг на друга (дубли, сбитые даты)."""
        rows = store.all(
            """SELECT p.id AS pack_id, p.title AS pack, c.id AS channel_id, c.name AS channel, COUNT(*) AS overlaps
               FROM (SELECT channel_id, start_utc,
                            LAG(stop_utc) OVER (PARTITION BY channel_id ORDER BY start_utc) AS pstop
                     FROM programmes) x
               JOIN channels c ON c.id = x.channel_id
               JOIN packs p ON p.id = c.pack_id
               WHERE x.pstop IS NOT NULL AND x.start_utc < x.pstop - 60
               GROUP BY c.id ORDER BY overlaps DESC LIMIT 300"""
        )
        packs: dict[int, dict] = {}
        for r in rows:
            e = packs.setdefault(r["pack_id"], {"pack_id": r["pack_id"], "pack": r["pack"], "channels": []})
            e["channels"].append({"id": r["channel_id"], "name": r["channel"], "overlaps": r["overlaps"]})
        return {"packs": list(packs.values()), "channels": len(rows)}

    @router.post("/packs/erase")
    def erase_packs(body: dict = Body(default={})):
        """Стереть собранную телепрограмму: {"ids":[…]} — выбранные наборы, {"all":true} — все. Каналы и источники остаются."""
        if body.get("all"):
            return kit.erase_programmes(None)
        ids = [int(i) for i in (body.get("ids") or []) if str(i).isdigit()]
        if not ids:
            raise HTTPException(422, "Не выбраны наборы")
        return kit.erase_programmes(ids)

    @router.post("/data/repair")
    def data_repair():
        return store.repair_data()

    @router.post("/packs/{pack_id}/sources", status_code=201)
    def create_source(pack_id: int, body: SourceCreate):
        if not store.get_pack(pack_id):
            raise HTTPException(404, "Набор не найден")
        try:
            return store.create_source(
                pack_id, name=body.name, kind=body.kind,
                provider_key=body.provider_key, config=body.config, enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.patch("/sources/{source_id}")
    def update_source(source_id: int, body: SourceUpdate):
        try:
            src = store.update_source(source_id, **body.model_dump(exclude_unset=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not src:
            raise HTTPException(404, "Источник не найден")
        if "time_shift" in body.model_fields_set:
            rebuild_after_shift(src["pack_id"])
        return src

    @router.delete("/sources/{source_id}", status_code=204)
    def delete_source(source_id: int):
        if not store.delete_source(source_id):
            raise HTTPException(404, "Источник не найден")

    def stalker_snapshot(force: bool):
        stalker = getattr(services, "stalker", None)
        if stalker is None or not getattr(stalker, "configured", False):
            raise HTTPException(503, "Портал Stalker не подключён к панели")
        try:
            return stalker.epg_channels(force=force)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(503, f"Stalker сейчас недоступен: {str(exc)[:200]}") from None

    def stalker_refresh_pack(pack: dict, snap: dict, prefix: str | None = None) -> dict:
        channels = store.list_channels(pack["id"])
        prefix = (prefix or "").strip() or detect_prefix([c["name"] for c in channels], snap["channels"], snap["prefixes"])
        found, extra = match_channels(channels, snap["channels"], prefix, snap["prefixes"])
        pc = pc_refresh_pack(pack, channels, snap, (prefix or "").strip())
        # название не совпало, но ID из файла ПК в Stalker есть — тоже считаем найденным (Армения: «Общественное ТВ» = H1)
        for r in pc.pop("rows", []):
            if r.get("stalker") and r["channel_id"] not in found:
                found.setdefault(r["channel_id"], []).append({**r["stalker"], "match": "pc"})
        # ручной выбор оператора сильнее любого автоподбора
        for cid, xid in store.stalker_picks(pack["id"]).items():
            rows = [r for r in snap["channels"] if r["xmltv_id"] == xid]
            if rows and any(c["id"] == cid for c in channels):
                found[cid] = [{**r, "match": "manual"} for r in rows]
        used = {x["id"] for rs in found.values() for x in rs}
        extra = [x for x in extra if x["id"] not in used]
        pfx = (prefix or "").strip()
        # вкладка «Каналы в Stalker»: только свой префикс (и ручной выбор); чужие страны видны в ячейке канала со знаком «?»
        manual = {r["id"] for rs in found.values() for r in rs if r.get("match") == "manual"}
        every = [r for r in snap["channels"] if (pfx and (r["xmltv_id"] or "").startswith(pfx)) or r["id"] in manual
                 or (not pfx and r["id"] in used)]
        every.sort(key=lambda r: (r.get("number") or 0, r["id"]))
        store.save_stalker_match(pack["id"], prefix, channels, found, extra, all_rows=every)
        info = store.get_stalker_pack(pack["id"])
        return {"pack": pack["title"], "prefix": prefix, "total": info["total"], "found": info["found"],
                "missing": info["missing"], "extra": len(info["extra"]), "pc": pc}

    def pc_refresh_pack(pack: dict, channels: list[dict], snap: dict, prefix: str) -> dict:
        """Сопоставление с TV Guide ПК: файл ПК подбирается по названиям, префикс — по числам (id) из файла."""
        guide = load_pc_guide()
        key, hit = pick_pc_file([c["name"] for c in channels], guide)
        if not key:
            store.save_pc_match(pack["id"], "", prefix, channels, [{"channel_id": c["id"], "pc_id": "", "pc_name": "", "xmltv_id": "", "stalker": None} for c in channels], 0)
            return {"file": "", "in_pc": 0, "in_stalker": 0}
        pc_channels = guide[key]
        by_pc = (pack.get("stalker_prefix") or "").strip() or detect_prefix_by_pc({c[0] for c in pc_channels}, snap["channels"], snap["prefixes"]) or prefix
        cache = pc_refresh_pack.__dict__.setdefault("cache", {})
        if cache.get("snap") is not snap:
            cache.clear()
            cache.update(snap=snap, fp=file_prefixes(guide, snap["channels"], snap["prefixes"]))
        rows = match_pc(channels, pc_channels, snap["channels"], by_pc, key, guide, cache["fp"])
        store.save_pc_match(pack["id"], key, by_pc, channels, rows, len(pc_channels))
        info = store.get_pc_pack(pack["id"])
        return {"file": f"mip_{key}.xml", "prefix": by_pc, "in_pc": info["in_pc"], "in_stalker": info["in_stalker"], "total": info["total"], "rows": rows}

    def pc_snapshot() -> dict:
        try:
            return stalker_snapshot(False)
        except HTTPException:
            return {"channels": [], "prefixes": []}  # без Stalker всё равно покажем id из файла ПК

    @router.post("/packs/{pack_id}/pc/refresh")
    def pc_refresh(pack_id: int):
        """Сопоставить каналы набора с TV Guide ПК (id из mip_*.xml → ID для Stalker). Ничего не меняет на Stalker."""
        pack = store.get_pack(pack_id)
        if not pack:
            raise HTTPException(404, "Набор не найден")
        snap = pc_snapshot()
        res = pc_refresh_pack(pack, store.list_channels(pack_id), snap, (store.get_stalker_pack(pack_id) or {}).get("prefix") or "")
        res.pop("rows", None)
        return res

    @router.post("/pc/refresh-all")
    def pc_refresh_all():
        snap = pc_snapshot()
        out = []
        for p in store.list_packs():
            r = pc_refresh_pack(p, store.list_channels(p["id"]), snap, (store.get_stalker_pack(p["id"]) or {}).get("prefix") or "")
            r.pop("rows", None)
            out.append({"pack": p["title"], **r})
        return {"packs": len(out), "in_pc": sum(r.get("in_pc", 0) for r in out), "in_stalker": sum(r.get("in_stalker", 0) for r in out), "results": out}

    @router.post("/packs/{pack_id}/pc/keep-only")
    def pc_keep_only(pack_id: int):
        """Отключить (не удалять) каналы набора, которых нет в файле TV Guide ПК. Только после сопоставления."""
        info = store.get_pc_pack(pack_id)
        if not info or not info.get("pc_key"):
            raise HTTPException(409, "Сначала нажмите «Сопоставить с TV Guide ПК»")
        matches = store.pc_matches(pack_id)
        ids = [c["id"] for c in store.list_channels(pack_id) if c["enabled"] and not any(m.get("pc_id") and m.get("pc_key") == info["pc_key"] for m in matches.get(c["id"], []))]
        return {"disabled": store.bulk_channels(pack_id, ids, "disable")}

    def auto_match():
        """Само раз в 6 часов: ID в Stalker и сопоставление с ПК для всех наборов (чтение, на Stalker ничего не пишется)."""
        try:
            snap = stalker_snapshot(False)
            for p in store.list_packs():
                stalker_refresh_pack(p, snap)
        except Exception:  # noqa: BLE001
            try:
                pc_refresh_all()
            except Exception:  # noqa: BLE001
                pass

    kit.match_hook = auto_match

    @router.post("/packs/{pack_id}/stalker/refresh")
    def stalker_refresh(pack_id: int, body: dict | None = Body(default=None)):
        """Обновить ID ЭПГ из Stalker для набора: найти префикс и пары каналов по названию. На Stalker ничего не пишется."""
        pack = store.get_pack(pack_id)
        if not pack:
            raise HTTPException(404, "Набор не найден")
        return stalker_refresh_pack(pack, stalker_snapshot(True), (body or {}).get("prefix"))

    @router.post("/stalker/refresh-all")
    def stalker_refresh_all():
        snap = stalker_snapshot(True)
        results = [stalker_refresh_pack(p, snap) for p in store.list_packs()]
        return {"packs": len(results), "found": sum(r["found"] for r in results), "missing": sum(r["missing"] for r in results),
                "results": results}

    @router.post("/sources/{source_id}/run")
    def run_source(source_id: int, days: int | None = Query(default=None, ge=1, le=21)):
        try:
            started = kit.start_source_run(source_id, days=days, background=True, rebuild=True)
        except KeyError:
            raise HTTPException(404, "Источник не найден") from None
        if not started:
            raise HTTPException(409, "Сбор этого источника или набора уже идёт")
        return {"started": True, "source_id": source_id}

    @router.get("/sources/{source_id}/state")
    def source_state(source_id: int):
        src = store.get_source(source_id)
        if not src:
            raise HTTPException(404, "Источник не найден")
        return {"running": kit.is_source_busy(source_id), "progress": kit.source_progress(source_id),
                "last_run_at": src.get("last_run_at"), "last_ok": src.get("last_ok"), "last_error": src.get("last_error"),
                "channels": src.get("last_channels"), "last_programmes": src.get("last_programmes")}

    @router.post("/channels/{channel_id}/run")
    def run_channel(channel_id: int):
        try:
            started = kit.start_channel_run(channel_id, background=True)
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0] if exc.args else "Канал не найден")) from None
        if not started:
            raise HTTPException(409, "Сбор этого источника или набора уже идёт — дождитесь или нажмите «Стоп»")
        return {"started": True, "channel_id": channel_id}

    @router.get("/channels/{channel_id}/state")
    def channel_state(channel_id: int):
        ch = store.get_channel(channel_id)
        if not ch:
            raise HTTPException(404, "Канал не найден")
        return {**kit.channel_state(channel_id), "checked_at": ch.get("checked_at"), "last_error": ch.get("last_error"),
                "ignore_error": bool(ch.get("ignore_error"))}

    @router.post("/channels/{channel_id}/stop")
    def stop_channel(channel_id: int):
        ch = store.get_channel(channel_id)
        if not ch:
            raise HTTPException(404, "Канал не найден")
        return {"stopped": kit.stop_source(ch["source_id"])}

    @router.post("/channels/{channel_id}/ignore-error")
    def ignore_channel_error(channel_id: int, body: dict = Body(default={})):
        ch = store.set_channel_ignore(channel_id, bool(body.get("ignore", True)), str(body.get("note") or ""))
        if not ch:
            raise HTTPException(404, "Канал не найден")
        return {"channel_id": channel_id, "ignore_error": bool(ch.get("ignore_error")), "note": ch.get("ignore_note") or ""}

    @router.post("/channels/{channel_id}/stalker-pick")
    def stalker_pick(channel_id: int, body: dict = Body(default={})):
        """Оператор выбрал, какой ID Stalker верный для канала (или xmltv_id пустой — снять выбор и заново подобрать)."""
        xid = str(body.get("xmltv_id") or "").strip()
        if not store.set_stalker_pick(channel_id, xid or None):
            raise HTTPException(404, "Такого варианта у канала нет: сначала нажмите «Проверить ID в Stalker»")
        return {"channel_id": channel_id, "xmltv_id": xid}

    @router.post("/sources/{source_id}/diagnose")
    def diagnose_source(source_id: int):
        try:
            return kit.diagnose_source(source_id)
        except KeyError:
            raise HTTPException(404, "Источник не найден") from None

    @router.post("/sources/{source_id}/catalog/scan")
    def scan_catalog(source_id: int, region: str | None = None):
        """Спросить у сайта полный список каналов. В набор ничего не добавляется."""
        if kit.is_source_busy(source_id):
            raise HTTPException(409, "Источник сейчас собирается, попробуйте позже")
        try:
            return kit.scan_source_catalog(source_id, region=region)
        except KeyError:
            raise HTTPException(404, "Источник не найден") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"Не удалось получить каналы с сайта: {exc}"[:300]) from None

    @router.get("/sources/{source_id}/catalog")
    def get_catalog(source_id: int):
        if not store.get_source(source_id):
            raise HTTPException(404, "Источник не найден")
        items = store.list_catalog(source_id)
        return {"items": items, "new_count": sum(1 for i in items if i["is_new"]),
                "renamed_count": sum(1 for i in items if i["is_renamed"]), "gone_count": sum(1 for i in items if i["gone"]),
                "added_count": sum(1 for i in items if i["added"])}

    @router.post("/sources/{source_id}/catalog/add")
    def add_from_catalog(source_id: int, body: CatalogAdd):
        try:
            added = store.add_catalog_channels(source_id, body.ids)
        except KeyError:
            raise HTTPException(404, "Источник не найден") from None
        return {"added": len(added)}

    @router.post("/sources/{source_id}/catalog/accept-rename")
    def accept_rename(source_id: int, body: CatalogAdd):
        return {"renamed": store.accept_catalog_renames(source_id, body.ids)}

    @router.post("/catalog/scan-all")
    def scan_all():
        """Пересканировать списки каналов у всех включённых сайтов-источников; итог — что нового и где."""
        if not kit.start_scan_all():
            raise HTTPException(409, "Уже идёт сканирование или сборка пачки")
        return kit.scan_all_state()

    @router.get("/catalog/scan-all")
    def scan_all_state():
        return kit.scan_all_state()

    @router.post("/sources/{source_id}/catalog/seen")
    def catalog_seen(source_id: int):
        store.clear_catalog_new(source_id)
        return {"ok": True}

    @router.post("/packs/{pack_id}/catalog/scan")
    def scan_pack_catalogs(pack_id: int):
        """«Проверить новые каналы»: спрашивает у сайтов всех включённых источников-сайтов набора их списки каналов."""
        if not store.get_pack(pack_id):
            raise HTTPException(404, "Набор не найден")
        if kit.is_pack_running(pack_id):
            raise HTTPException(409, "Набор сейчас собирается, попробуйте позже")
        total = new = failed = 0
        problems = []
        for src in store.list_sources(pack_id):
            if src["kind"] != "kit" or not src["enabled"]:
                continue
            try:
                info = kit.scan_source_catalog(src["id"])
                total += info["total"]
                new += info["new"]
            except Exception as exc:  # noqa: BLE001
                failed += 1
                problems.append(f"{src['name']}: {exc}"[:200])
        return {"total": total, "new": new, "failed": failed, "problems": problems}

    @router.post("/packs/{pack_id}/channels/bulk")
    def bulk_channels(pack_id: int, body: BulkChannels):
        if not store.get_pack(pack_id):
            raise HTTPException(404, "Набор не найден")
        try:
            return {"changed": store.bulk_channels(pack_id, body.ids, body.action)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/sources/{source_id}/channels", status_code=201)
    def add_channel(source_id: int, body: ChannelCreate):
        src = store.get_source(source_id)
        if not src:
            raise HTTPException(404, "Источник не найден")
        try:
            pos = len(store.all("SELECT id FROM channels WHERE pack_id=?", (src["pack_id"],)))
            return store.upsert_channel(
                pack_id=src["pack_id"], source_id=source_id, name=body.name,
                source_number=body.source_number.strip(),
                region=(body.region or src["config"].get("region") or "1"),
                position=pos, slug=body.slug or None,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.delete("/channels/{channel_id}", status_code=204)
    def delete_channel(channel_id: int):
        if not store.delete_channel(channel_id):
            raise HTTPException(404, "Канал не найден")

    @router.get("/packs/{pack_id}/channels")
    def list_channels(pack_id: int):
        if not store.get_pack(pack_id):
            raise HTTPException(404, "Набор не найден")
        channels = store.list_channels(pack_id)
        return {
            "channels": channels,
            "missing_count": sum(1 for c in channels if c["no_programmes"] and c["enabled"]),
            "short_count": sum(1 for c in channels if c["short_programmes"] and c["enabled"]),
            "new_count": sum(1 for c in channels if c.get("is_new")),
        }

    @router.patch("/channels/{channel_id}")
    def update_channel(channel_id: int, body: ChannelUpdate):
        try:
            ch = store.update_channel(channel_id, **body.model_dump(exclude_unset=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not ch:
            raise HTTPException(404, "Канал не найден")
        return ch

    @router.get("/channels/{channel_id}/guide")
    def channel_guide(channel_id: int, day: str | None = None):
        ch = store.get_channel(channel_id)
        if not ch:
            raise HTTPException(404, "Канал не найден")
        pack = store.get_pack(ch["pack_id"])
        tz_name = pack["tz"] if pack else "Europe/Kyiv"
        if not day:
            day = datetime.now(resolve_zone(tz_name)).strftime("%Y-%m-%d")
        try:
            items = store.get_channel_guide(channel_id, day, tz_name=tz_name)
        except ValueError:
            raise HTTPException(422, "Укажите дату в формате YYYY-MM-DD") from None
        shift = store.channel_shift(channel_id)
        zone = (store.get_pack(ch["pack_id"]) or {}).get("shift_zone") or ""
        pack_tz = (store.get_pack(ch["pack_id"]) or {}).get("tz") or "Europe/Kyiv"
        if shift or zone:
            items = [{**p, "start_utc": p["start_utc"] + shift + zone_term(pack_tz, zone, p["start_utc"]),
                      "stop_utc": p["stop_utc"] + shift + zone_term(pack_tz, zone, p["start_utc"])} for p in items]
        return {"channel": ch, "day": day, "tz": tz_name, "tz_shift_h": (shift + zone_term(pack_tz, zone, time())) / 3600, "programmes": items}

    @router.post("/import")
    async def import_kit(request: Request, title: str | None = None, slug: str | None = None, pack_id: int | None = None, group: str | None = None):
        ctype = (request.headers.get("content-type") or "").lower()
        body = await request.body()
        if not body:
            raise HTTPException(422, "Передайте ZIP-архив или JSON с путём к папке")
        try:
            if "application/json" in ctype:
                import json
                data = json.loads(body.decode("utf-8"))
                path = (data.get("path") or "").strip()
                if not path:
                    raise ValueError("Укажите путь к папке KIT на сервере")
                return kit.import_dir(
                    path,
                    title=data.get("title") or title,
                    slug=data.get("slug") or slug,
                    pack_id=data.get("pack_id") or pack_id,
                    group=data.get("group") or group,
                )
            return kit.import_zip_bytes(body, title=title, slug=slug, pack_id=pack_id, group=group)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, str(exc)) from None

    @router.get("/runs")
    def list_runs(pack: int | None = None, limit: int = Query(default=100, ge=1, le=500)):
        return {"runs": store.list_runs(pack_id=pack, limit=limit)}

    return router


def kit_public_routes(services):
    """Публичная раздача сгенерированных файлов /kit/<slug>.xml и /kit/<slug>.xml.gz."""
    router = APIRouter()
    kit = services.kit

    def serve_file(slug: str, compressed: bool):
        if not SLUG.fullmatch(slug):
            return Response(status_code=404)
        target = kit.xml_path(slug, compressed)
        if target is None or not target.is_file():
            return Response(status_code=404)
        media = "application/gzip" if compressed else "application/xml"
        return FileResponse(target, media_type=media, headers={"Cache-Control": "no-cache, must-revalidate"})

    @router.get("/kit/{slug}.xml")
    def get_xml(slug: str):
        return serve_file(slug, False)

    @router.get("/kit/{slug}.xml.gz")
    def get_xml_gz(slug: str):
        return serve_file(slug, True)

    from .view import view_routes
    router.include_router(view_routes(services))

    return router
