"""HTTP-маршруты раздела «Сталкер портал» (/api/admin/stalker/...)."""
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field


class UserCreate(BaseModel):
    login: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=4, max_length=64)
    name: str = Field(default="", max_length=64)
    tariff: int
    end_date: date | None = None
    mac: str = Field(default="", max_length=17)
    phone: str = Field(default="", max_length=64)
    comment: str = Field(default="", max_length=500)
    account_number: str = Field(default="", max_length=64)
    blocked: bool = False


class UserChange(BaseModel):
    tariff: int | None = None
    end_date: date | None = None
    clear_end: bool = False
    blocked: bool | None = None
    password: str = Field(default="", max_length=64)
    name: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=2000)
    phone: str | None = Field(default=None, max_length=64)


class LinkData(BaseModel):
    id: int | None = None
    url: str = Field(default="", max_length=255)
    status: bool = True
    priority: int = Field(default=0, ge=0, le=999)


class ChannelData(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    number: int = Field(ge=1, le=99999)
    url: str = Field(min_length=4, max_length=128)
    genre: int = 0
    xmltv_id: str = Field(default="", max_length=128)
    logo: str = Field(default="", max_length=128)
    enabled: bool = True
    hd: bool = False
    censored: bool = False
    archive: bool = False
    archive_hours: int | None = Field(default=None, ge=0, le=24 * 60)
    descr: str = Field(default="", max_length=2000)
    packages: list[int] = Field(default_factory=list, max_length=100)
    links: list[LinkData] | None = Field(default=None, max_length=20)


class PackageEdit(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=2000)
    channels: list[int] | None = Field(default=None, max_length=5000)


class NewsData(BaseModel):
    enabled: bool
    hour: int = Field(ge=0, le=23)
    text: str = Field(min_length=10, max_length=500)


class TariffData(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=64)
    days: int = Field(default=0, ge=0, le=999)
    packages: list[int] = Field(default_factory=list, max_length=200)
    optional: list[int] = Field(default_factory=list, max_length=200)


class PackageData(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=2000)
    channels: list[int] = Field(default_factory=list, max_length=5000)


class Message(BaseModel):
    target: str = Field(min_length=3, max_length=40, pattern=r"^(all|online|tariff:\d+|user:\d+)$")
    text: str = Field(min_length=1, max_length=1000)
    ttl: int = Field(default=0, ge=0, le=30 * 86400)
    need_confirm: bool = False


class EpgItem(BaseModel):
    itv_id: int
    new_id: str = Field(max_length=100)


class EpgApply(BaseModel):
    items: list[EpgItem] = Field(max_length=600)
    confirm: bool = False


class EpgWrite(BaseModel):
    on: bool


class EpgDraft(BaseModel):
    pack: int | None = None
    prefix: str = Field(default="", max_length=50)
    fmt: str = Field(default="gz", max_length=3)
    ids: dict[str, str] = Field(default_factory=dict)
    migrated_at: str | None = Field(default=None, max_length=30)


class GenreData(BaseModel):
    title: str | None = Field(default=None, max_length=100)
    number: int | None = Field(default=None, ge=0, le=100000)


class BulkChannels(BaseModel):
    ids: list[int] = Field(max_length=1000)
    genre: int | None = None
    enabled: bool | None = None


class EpgAuto(BaseModel):
    on_build: bool = True
    auto_off: bool = True


class EpgToggle(BaseModel):
    on: bool


class EpgSchedule(BaseModel):
    auto: bool = False
    days: list[int] = Field(default_factory=list, max_length=7)
    hours: list[int] = Field(default_factory=list, max_length=24)


class EpgSource(BaseModel):
    uri: str = Field(max_length=255)
    prefix: str = Field(max_length=50)


def stalker_router(service, require):
    router = APIRouter(prefix="/api/admin/stalker", dependencies=[Depends(require)])

    def admin(session):
        return session.get("owner") or "admin"

    @router.get("/status")
    def status():
        return service.status()

    @router.get("/overview")
    def overview():
        return service.overview()

    @router.get("/server")
    def server():
        return service.server()

    @router.get("/tariffs")
    def tariffs():
        return service.tariffs()

    @router.post("/tariffs")
    def tariff_create(body: TariffData, session=Depends(require)):
        return service.create_tariff(admin(session), body.model_dump())

    @router.put("/tariffs/{plan_id}")
    def tariff_update(plan_id: int, body: TariffData, session=Depends(require)):
        service.update_tariff(admin(session), plan_id, body.model_dump())
        return {"ok": True}

    @router.put("/tariffs/default/{plan_id}")
    def tariff_default(plan_id: int, session=Depends(require)):
        service.set_default_tariff(admin(session), plan_id)
        return {"ok": True}

    @router.delete("/tariffs/{plan_id}")
    def tariff_delete(plan_id: int, session=Depends(require)):
        service.delete_tariff(admin(session), plan_id)
        return {"ok": True}

    @router.get("/packages")
    def packages():
        return service.packages()

    @router.get("/packages/{package_id}")
    def package(package_id: int):
        return service.package_channels(package_id)

    @router.get("/packages/{package_id}/detail")
    def package_detail(package_id: int):
        return service.package_detail(package_id)

    @router.put("/packages/{package_id}")
    def package_update(package_id: int, body: PackageEdit, session=Depends(require)):
        return service.update_package(admin(session), package_id, body.model_dump())

    @router.post("/packages")
    def package_create(body: PackageData, session=Depends(require)):
        return service.create_package(admin(session), body.model_dump())

    @router.delete("/packages/{package_id}")
    def package_delete(package_id: int, session=Depends(require)):
        service.delete_package(admin(session), package_id)
        return {"ok": True}

    @router.get("/genres")
    def genres():
        return service.genres()

    @router.get("/channels")
    def channels(q: str = Query("", max_length=100), genre: int | None = None, package: int | None = None,
                 status: int | None = Query(None, ge=0, le=1), limit: int = Query(100, ge=1, le=500),
                 offset: int = Query(0, ge=0), epg: str = Query("", max_length=100)):
        return service.channels(q.strip(), genre, package, status, limit, offset, epg.strip())

    @router.get("/channels/{channel_id}")
    def channel(channel_id: int):
        return service.channel(channel_id)

    @router.post("/channels")
    def channel_create(body: ChannelData, session=Depends(require)):
        return service.create_channel(admin(session), body.model_dump())

    @router.put("/channels/{channel_id}")
    def channel_update(channel_id: int, body: ChannelData, session=Depends(require)):
        return service.update_channel(admin(session), channel_id, body.model_dump())

    @router.delete("/channels/{channel_id}")
    def channel_delete(channel_id: int, session=Depends(require)):
        service.delete_channel(admin(session), channel_id)
        return {"ok": True}

    @router.get("/users")
    def users(q: str = Query("", max_length=100),
              scope: Literal["", "all", "mip", "online", "blocked", "expiring", "expired", "kino"] = "",
              tariff: int | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        return service.users(q, scope, tariff, limit, offset)

    @router.get("/users/new")
    def user_template():
        return {"login": service.suggest_login(), "mac": service.free_mac(), "tariff": service.default_plan(),
                "prefix": "4D:49:50"}

    @router.get("/free-mac")
    def free_mac(prefix: Literal["4D:49:50", "59:41:49", "00:1A:79"] = "4D:49:50"):
        return {"mac": service.free_mac(prefix)}

    @router.get("/users/{user_id}")
    def user(user_id: int):
        return service.user(user_id)

    @router.post("/users")
    def user_create(body: UserCreate, session=Depends(require)):
        data = body.model_dump()
        data["end_date"] = body.end_date.isoformat() if body.end_date else None
        return service.create_user(admin(session), data, kind="other")

    @router.put("/users/{user_id}")
    def user_update(user_id: int, body: UserChange, session=Depends(require)):
        data = {k: v for k, v in body.model_dump().items() if k not in {"end_date", "clear_end"}}
        if body.clear_end:
            data["end_date"] = None
        elif body.end_date:
            data["end_date"] = body.end_date.isoformat()
        if not data.get("password"):
            data.pop("password", None)
        return service.update_user(admin(session), user_id, data)

    @router.post("/users/{user_id}/reset-device")
    def user_reset(user_id: int, session=Depends(require)):
        return service.reset_device(admin(session), user_id)

    @router.delete("/users/{user_id}")
    def user_delete(user_id: int, session=Depends(require)):
        service.delete_user(admin(session), user_id)
        return {"ok": True}

    @router.post("/messages")
    def message(body: Message, session=Depends(require)):
        return service.send_message(admin(session), body.target, body.text, body.ttl, body.need_confirm)

    @router.post("/kino")
    def kino_create(session=Depends(require)):
        return service.create_kino(admin(session))

    @router.delete("/kino/{login}")
    def kino_delete(login: str, session=Depends(require)):
        return service.delete_by_login(admin(session), login)

    @router.get("/popular")
    def popular(days: int = Query(30, ge=1, le=90)):
        return service.popular(days)

    @router.get("/kino-stats")
    def kino_stats(days: int = Query(30, ge=1, le=90)):
        return service.kino_stats(days)

    @router.get("/epg")
    def epg():
        return service.epg()

    @router.get("/epg/missing")
    def epg_missing():
        return service.epg_missing()

    @router.get("/epgdups")
    def epg_dups():
        data = service.sync.scan()
        data.pop("stale", None)
        data["channels"] = data["channels"][:40]
        return data

    @router.post("/epgdups/clean")
    def epg_dups_clean(session=Depends(require)):
        service.epgsite.need_write()
        return service.sync.clean(admin(session))

    @router.get("/epgall")
    def epgall():
        return service.epgall.status()

    @router.post("/epgall/rebuild")
    def epgall_rebuild(session=Depends(require)):
        service.epgall.build_async(force=True)
        return service.epgall.status() | {"running": True}

    @router.get("/epgall/file")
    def epgall_file():
        if not service.epgall.path.is_file():
            raise HTTPException(404, "Файл ещё не собран")
        return FileResponse(service.epgall.path, media_type="application/gzip", filename="stalker-all.xml.gz")

    @router.get("/epgsite/used")
    def epgsite_used():
        return {"slugs": service.epgsite.used_slugs()}

    @router.get("/epgsite")
    def epgsite(refresh: bool = False):
        return service.epgsite.sources(refresh)

    @router.put("/epgsite/auto")
    def epgsite_auto(body: EpgAuto, session=Depends(require)):
        return service.epgsite.save_auto(admin(session), body.on_build, body.auto_off)

    @router.put("/epgsite/write")
    def epgsite_write(body: EpgWrite, session=Depends(require)):
        return service.epgsite.set_write(admin(session), body.on)

    @router.post("/epgsite/source")
    def epgsite_add(body: EpgSource, session=Depends(require)):
        return service.epgsite.add_source(admin(session), body.uri.strip(), body.prefix.strip())

    @router.get("/epgsite/{source_id}/channels")
    def epgsite_channels(source_id: int):
        return service.epgsite.channels(source_id)

    @router.put("/epgsite/{source_id}/enabled")
    def epgsite_enabled(source_id: int, body: EpgToggle, session=Depends(require)):
        return service.epgsite.set_enabled(admin(session), source_id, body.on)

    @router.post("/epgsite/{source_id}/refresh")
    def epgsite_refresh(source_id: int, session=Depends(require)):
        return service.epgsite.refresh_now(admin(session), source_id)

    @router.put("/epgsite/{source_id}/schedule")
    def epgsite_schedule(source_id: int, body: EpgSchedule, session=Depends(require)):
        return service.epgsite.save_schedule(admin(session), source_id, body.auto, body.days, body.hours)

    @router.get("/backups")
    def backups():
        return {"backups": service.backup.list()}

    @router.post("/backups")
    def backup_make(session=Depends(require)):
        return {"name": service.backup.snapshot("вручную")}

    @router.post("/backups/{name}/restore")
    def backup_restore(name: str, session=Depends(require)):
        return {"restored": service.backup.restore(admin(session), name)}

    @router.post("/genres")
    def genre_create(body: GenreData, session=Depends(require)):
        return service.edit.create_genre(admin(session), body.title, body.number)

    @router.put("/genres/{genre_id}")
    def genre_update(genre_id: int, body: GenreData, session=Depends(require)):
        return service.edit.update_genre(admin(session), genre_id, body.title, body.number)

    @router.delete("/genres/{genre_id}")
    def genre_delete(genre_id: int, session=Depends(require)):
        return service.edit.delete_genre(admin(session), genre_id)

    @router.post("/channels/bulk")
    def channels_bulk(body: BulkChannels, session=Depends(require)):
        return service.edit.bulk(admin(session), body.ids, body.genre, body.enabled)

    @router.get("/epgsite/{source_id}/draft")
    def epgsite_draft(source_id: int):
        return {"draft": service.epgsite.draft(source_id)}

    @router.put("/epgsite/{source_id}/draft")
    def epgsite_draft_save(source_id: int, body: EpgDraft, session=Depends(require)):
        return {"draft": service.epgsite.save_draft(admin(session), source_id, body.model_dump())}

    @router.get("/epgsite/{source_id}/plan")
    def epgsite_plan(source_id: int, pack: int, prefix: str = Query("", max_length=50)):
        return service.epgsite.plan(source_id, pack, prefix.strip())

    @router.post("/epgsite/{source_id}/apply")
    def epgsite_apply(source_id: int, body: EpgApply, session=Depends(require)):
        if not body.confirm:
            raise HTTPException(422, "Нужно подтверждение")
        return service.epgsite.apply(admin(session), source_id, [i.model_dump() for i in body.items])

    @router.get("/news")
    def news():
        return service.news_preview()

    @router.put("/news")
    def news_save(body: NewsData, session=Depends(require)):
        return service.news_update(admin(session), body.enabled, body.hour, body.text)

    @router.get("/vclub")
    def vclub():
        return service.vclub()

    @router.get("/vclub/search")
    def vclub_search(q: str = Query(min_length=2, max_length=100)):
        return service.vclub_search(q)

    @router.get("/ops")
    def ops():
        return service.ops()

    @router.post("/ops/{op_id}/undo")
    def undo(op_id: int, session=Depends(require)):
        service.undo(admin(session), op_id)
        return {"ok": True}

    return router
