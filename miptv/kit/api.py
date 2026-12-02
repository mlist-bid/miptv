"""HTTP-маршруты раздела «EPG KIT»: /api/admin/kit/... и публичная раздача /kit/<slug>.xml(.gz)."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from ..config import SLUG
from ..viewers import base_url
from .store import resolve_zone


class PackCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=64)
    tz: str = Field(default="Europe/Kyiv", max_length=64)
    enabled: bool = True
    schedule_hours: str = Field(default="9", max_length=32)
    stalker_prefix: str = Field(default="", max_length=41)
    group_name: str = Field(default="", max_length=80)


class PackUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=64)
    tz: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None
    schedule_hours: str | None = Field(default=None, max_length=32)
    stalker_prefix: str | None = Field(default=None, max_length=41)
    group_name: str | None = Field(default=None, max_length=80)
    schedule_days: str | None = Field(default=None, max_length=20)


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
    schedule_hours: str | None = Field(default=None, max_length=32)
    hide_errors: bool | None = None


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


class BulkChannels(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=5000)
    action: Literal["enable", "disable", "delete", "seen"]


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
        return {"providers": store.list_providers()}

    @router.get("/packs")
    def list_packs(request: Request):
        packs = store.list_packs()
        for p in packs:
            p["running"] = kit.is_pack_running(p["id"])
            p["file"] = _pack_file_info(kit, cfg, request, p)
            done = [r for r in store.list_runs(pack_id=p["id"], limit=8) if r.get("finished_at") is not None]
            r = done[0] if done else None
            shown = [e for e in (r.get("errors") or []) if not e.get("muted")] if r else []
            hidden = len((r.get("errors") or [])) - len(shown) if r else 0
            p["last_run"] = {
                "at": r["finished_at"], "scope": r.get("source_name") or "весь набор", "channels": r["channels"],
                "programmes": r["programmes"], "errors": len(shown), "hidden_errors": hidden, "ok": r.get("ok"),
            } if r else None
            if p.get("last_build_ok") == 0 and r and not shown and hidden:
                p["last_build_ok"] = 1  # остались только ошибки источников, которые вы скрыли
            p["new_channels"] = sum(
                (store.one("SELECT COUNT(*) AS n FROM catalog WHERE source_id=? AND is_new=1", (s["id"],)) or {"n": 0})["n"]
                for s in store.list_sources(p["id"]))
        return {"packs": packs}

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
        pack["running"] = kit.is_pack_running(pack_id)
        pack["file"] = _pack_file_info(kit, cfg, request, pack)
        return pack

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

    @router.post("/packs/{pack_id}/build")
    def build_pack(pack_id: int, days: int | None = Query(default=None, ge=1, le=21)):
        try:
            started = kit.start_pack_build(pack_id, days=days, background=True)
        except KeyError:
            raise HTTPException(404, "Набор не найден") from None
        if not started:
            raise HTTPException(409, "Сбор этого набора уже идёт")
        return {"started": True, "pack_id": pack_id}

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
        return src

    @router.delete("/sources/{source_id}", status_code=204)
    def delete_source(source_id: int):
        if not store.delete_source(source_id):
            raise HTTPException(404, "Источник не найден")

    @router.post("/sources/{source_id}/run")
    def run_source(source_id: int, days: int | None = Query(default=None, ge=1, le=21)):
        try:
            started = kit.start_source_run(source_id, days=days, background=True)
        except KeyError:
            raise HTTPException(404, "Источник не найден") from None
        if not started:
            raise HTTPException(409, "Сбор этого источника или набора уже идёт")
        return {"started": True, "source_id": source_id}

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
                "added_count": sum(1 for i in items if i["added"])}

    @router.post("/sources/{source_id}/catalog/add")
    def add_from_catalog(source_id: int, body: CatalogAdd):
        try:
            added = store.add_catalog_channels(source_id, body.ids)
        except KeyError:
            raise HTTPException(404, "Источник не найден") from None
        return {"added": len(added)}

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
        return {"channel": ch, "day": day, "tz": tz_name, "programmes": items}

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

    return router
