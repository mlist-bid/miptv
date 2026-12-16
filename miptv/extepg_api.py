"""HTTP-маршруты раздела «EPG»: /api/admin/extepg/... (для админа) и публичная раздача /iptvx/... (для плееров и Stalker)."""
import re
from time import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .epg import next_weekly_slot
from .fleet import SERVERS as fleet_servers
from .extepg import GROUPS, MEDIA
from .naming import epg_name
from .viewers import base_url

START = re.compile(rb'<programme start="(\d{14}) ')


class SettingsInput(BaseModel):
    key: str | None = Field(default=None, max_length=64)
    host: str | None = Field(default=None, max_length=32)
    fallback: str | None = Field(default=None, max_length=32)


class ViaInput(BaseModel):
    via: Literal["operator", "astra", "flyus"]


class ScheduleInput(BaseModel):
    group: Literal["epgone"] = "epgone"
    auto: bool | None = None
    serve: bool | None = None
    hours: list[int] | None = Field(default=None, max_length=6)
    days: list[int] | None = Field(default=None, max_length=7)


class RefreshInput(BaseModel):
    group: Literal["all", "iptvx", "free", "epgone"] = "all"
    name: str | None = Field(default=None, max_length=64)


def own_stats(services):
    """Что лежит в нашем общем EPG (файл /epg.xml): размер, сколько каналов и передач, за какой период."""
    target = services.epg.path("all", False)
    packed = services.epg.path("all", True)
    if not target.is_file():
        return {}
    cache = getattr(services.epg, "stats_cache", None)
    stamp = target.stat().st_mtime
    if cache and cache[0] == stamp:
        return cache[1]
    data = target.read_bytes()
    starts = START.findall(data)
    result = {"size": len(data), "size_gz": packed.stat().st_size if packed.is_file() else None,
              "channels": data.count(b"<channel "), "programmes": data.count(b"<programme "),
              "first": min(starts).decode() if starts else None, "last": max(starts).decode() if starts else None}
    services.epg.stats_cache = (stamp, result)
    return result


def extepg_router(services, require):
    router = APIRouter(prefix="/api/admin/extepg", dependencies=[Depends(require)])
    ext, db, cfg = services.extepg, services.db, services.config

    @router.get("/own")
    def own(request: Request):
        """Наш общий плейлист/EPG панели (то, что получает плеер по url-tvg): когда собран, из чего, по каналам."""
        base = base_url(cfg, request)
        info = services.epg.info()
        zone_name = cfg.get("EPG_TIMEZONE", "Europe/Berlin")
        rows = []
        for row in db.all("SELECT id,name,slug,epg_id,desired FROM channels ORDER BY position,id"):
            rows.append({"id": row["id"], "name": row["name"], "epg_id": epg_name(row), "running": bool(row["desired"]),
                         "updated": info["channels"].get(row["id"]), "url": f"{base}/epg/{row['id']}.xml"})
        return {"urls": {"gz": f"{base}/epg.xml.gz", "xml": f"{base}/epg.xml"}, "info": info, "stats": own_stats(services),
                "timezone": zone_name, "weekly_at": next_weekly_slot(time(), zone_name),
                "pending": bool(services.epg.pending), "last_done": services.epg.last_done or None,
                "rules": ["при любой смене фильма или изменении канала (события сливаются, не чаще раза в 2 минуты)",
                          "страховка: не реже раза в 15 минут",
                          "каждое воскресенье в 21:00 (" + zone_name + ")", "вручную кнопкой"],
                "channels": rows}

    @router.get("/state")
    def state(request: Request):
        return ext.summary(base_url(cfg, request))

    @router.put("/settings")
    def save(body: SettingsInput, request: Request):
        try:
            ext.save_settings(body.key, body.host, body.fallback)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return ext.summary(base_url(cfg, request))

    @router.put("/via")
    def via(body: ViaInput, request: Request):
        """С какого сервера скачивать внешние EPG. «Оператор» — прямо с панели (как раньше)."""
        if body.via != "operator" and not services.fleet.ssh_ready({"host": next(x["host"] for x in fleet_servers if x["id"] == body.via)}):
            raise HTTPException(422, "Доступ к этому серверу ещё не настроен (run-fleet-install.bat на ПК)")
        cfg.update({"EXTEPG_VIA": body.via})
        return ext.summary(base_url(cfg, request))

    @router.put("/schedule")
    def schedule(body: ScheduleInput, request: Request):
        try:
            ext.save_sched(body.group, body.auto, body.serve, body.hours, body.days)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return ext.summary(base_url(cfg, request))

    @router.post("/refresh")
    def refresh(body: RefreshInput, request: Request):
        group = None if body.group == "all" else body.group
        if body.name is not None and (group is None or body.name not in GROUPS[group]["files"]):
            raise HTTPException(422, "Неизвестный файл")
        if group == "iptvx" and not ext.key:
            raise HTTPException(422, "Сначала введите ключ IPTVX")
        if not ext.run(group, body.name):
            raise HTTPException(409, "Обновление уже идёт, подождите")
        return ext.summary(base_url(cfg, request))

    @router.get("/mlist")
    def mlist():
        return ext.check_mlist()

    @router.get("/mlist/coverage")
    def mlist_coverage():
        from .mlist_merge import coverage
        path = ext.mlist_path()
        return {"ok": True, **coverage(path)} if path.is_file() else {"ok": False, "error": "Копии файла ещё нет"}

    @router.get("/mlist/composition")
    def mlist_composition():
        from .mlist_merge import composition
        return composition(services)

    @router.post("/mlist/fetch")
    def mlist_fetch():
        return ext.fetch_mlist()

    @router.get("/site")
    def site():
        return ext.check_site()

    return router


def public_routes(services):
    """Раздача скачанных файлов с адреса панели: без ключа, ключ IPTVX наружу не показывается."""
    router = APIRouter()
    ext = services.extepg

    def send(group, name):
        target = ext.path(group, name)
        if target is None or not target.is_file():
            return Response(status_code=404)
        return FileResponse(target, media_type=MEDIA[target.suffix], headers={"Cache-Control": "no-cache, must-revalidate"})

    @router.get("/epgone/{name}")
    def epgone(name: str):
        if not ext.sched("epgone")["serve"]:
            raise HTTPException(404, "Раздача EPG.one выключена")
        return send("epgone", name)

    @router.get("/iptvx/free/{name}")
    def free(name: str):
        return send("free", name)

    @router.get("/iptvx/{name}")
    def subscription(name: str):
        return send("iptvx", name)

    return router
