import base64
from io import BytesIO
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from . import logos
from .mlist import decode
from .viewers import base_url
from .mlist_probe import token_applies, explain, fetch, probe, with_token

ListTable = Literal["users", "channels", "portals", "session"]
EditTable = Literal["users", "channels", "portals"]
BulkTable = Literal["users", "channels"]


class ListRequest(BaseModel):
    q: str = Field("", max_length=255)
    status: Literal["", "active", "3", "7", "30", "expired", "blocked", "watching", "idle"] = ""
    sort: str = Field("", max_length=32)
    desc: bool = False
    limit: int = Field(25, ge=1, le=100)
    offset: int = Field(0, ge=0, le=1_000_000)
    user_id: int | None = None
    group: str | None = Field(None, max_length=255)
    hd: bool | None = None
    adult: bool | None = None
    enable_tv_archive: bool | None = None
    hide: bool | None = None
    geo: bool | None = None
    epg: bool | None = None  # True — у канала прописан ID ЭПГ, False — не прописан


class Change(BaseModel):
    fields: dict[str, str | int | None]
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class Confirmation(BaseModel):
    confirm: str = Field(max_length=255)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class CategoryName(BaseModel):
    name: str = Field(max_length=255)


class CategoryOrder(BaseModel):
    order: list[int] = Field(max_length=500)


class Move(BaseModel):
    direction: Literal["up", "down"] | None = None
    position: int | None = Field(None, ge=1, le=100000)


class MoveMany(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=100)
    mode: Literal["start", "end", "at"]
    position: int | None = Field(None, ge=1, le=100000)


class Bulk(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=50)
    action: Literal["extend", "block", "unblock", "device", "csv", "hide", "show", "group"]
    value: int | str | dict[str, str | int] | None = None
    token: str = Field("", pattern=r"^(?:[0-9]{10}\.[0-9a-f]{64})?$")


def mlist_router(service, require):
    router = APIRouter(prefix="/api/admin/playlists", dependencies=[Depends(require)])

    @router.get("/status")
    def status():
        return {"configured": service.configured}

    @router.get("/summary")
    def summary():
        return service.summary() if service.configured else None

    @router.get("/groups")
    def groups():
        return [decode(row) for row in service.repo.groups()]

    @router.get("/audit")
    def audit(offset: int = Query(0, ge=0, le=1_000_000)):
        rows = service.db.all("SELECT * FROM mlist_audit ORDER BY id DESC LIMIT 51 OFFSET ?", (offset,))
        for row in rows:
            row["before"] = json.loads(row.pop("before_json"))
            row["after"] = json.loads(row.pop("after_json"))
        return {"items": rows[:50], "more": len(rows) > 50}

    @router.post("/key")
    def key():
        return {"key": service.key()}

    @router.get("/channels/hosts")
    def stream_hosts():
        """Все адреса потоков из базы плейлистов, сгруппированные по хосту:порту (только чтение). Для массовой проверки с токеном."""
        from urllib.parse import urlsplit
        hosts = {}
        for row in service.repo.run("SELECT id,name,url FROM channels ORDER BY id", read=True):
            url = decode(row)["url"] or ""
            try:
                parts = urlsplit(url)
                key = f"{parts.hostname}:{parts.port or (443 if parts.scheme == 'https' else 80)}" if parts.hostname else None
            except ValueError:
                key = None
            if not key:
                continue
            item = hosts.setdefault(key, {"host": key, "scheme": parts.scheme, "channels": 0, "sample_id": row["id"], "sample_name": row["name"]})
            item["channels"] += 1
        return sorted(hosts.values(), key=lambda item: -item["channels"])

    @router.get("/channels/overview")
    def channels_overview():
        """Короткий список всех каналов (id, название, хост:порт) для проверки всего плейлиста; только чтение."""
        from urllib.parse import urlsplit
        items = []
        try:
            rows = service.repo.run("SELECT ch.id,ch.name,ch.url,c.name AS group_name FROM channels ch LEFT JOIN categories c ON c.id=ch.id_group ORDER BY ch.id", read=True)
        except Exception:  # noqa: BLE001 — в базе колонка группы может называться иначе
            rows = service.repo.run("SELECT id,name,url FROM channels ORDER BY id", read=True)
        for row in rows:
            row = decode(row)
            try:
                parts = urlsplit(row["url"] or "")
                host = f"{parts.hostname}:{parts.port or (443 if parts.scheme == 'https' else 80)}" if parts.hostname else ""
            except ValueError:
                host = ""
            items.append({"id": row["id"], "name": row["name"], "group": row.get("group_name") or "", "host": host})
        return items

    @router.post("/{table}/search")
    def search(table: ListTable, query: ListRequest):
        return service.listing(table, query)

    @router.post("/{table}/bulk")
    def bulk(table: BulkTable, body: Bulk, admin=Depends(require)):
        return service.bulk(table, body, admin["owner"])

    @router.post("/{table}", status_code=201)
    def create(table: EditTable, body: dict[str, str | int | None], admin=Depends(require)):
        return service.create(table, body, admin["owner"])

    @router.get("/{table}/{row_id}")
    def detail(table: ListTable, row_id: int):
        stored = service.repo.get(table, row_id)
        row = decode(stored)
        if table == "users":
            row["playlist_url"] = service.link(row)
        return {"row": row, "revision": service.revision(table, stored)}

    @router.put("/{table}/{row_id}")
    def edit(table: EditTable, row_id: int, body: Change, admin=Depends(require)):
        if table == "users" and "key" in body.fields:
            raise HTTPException(422, "Используйте действие «Перевыпустить ключ»")
        return service.edit(table, row_id, body.fields, body.revision, admin["owner"])

    @router.delete("/{table}/{row_id}", status_code=204)
    def delete(table: ListTable, row_id: int, body: Confirmation, admin=Depends(require)):
        service.delete(table, row_id, body.confirm, body.revision, admin["owner"])

    @router.post("/users/{row_id}/rotate")
    def rotate(row_id: int, body: Confirmation, admin=Depends(require)):
        before = decode(service.repo.get("users", row_id))
        if body.confirm != before["login"]:
            raise HTTPException(422, "Введите логин абонента точно")
        return service.edit("users", row_id, {"key": service.key()}, body.revision, admin["owner"], action="rotate")

    @router.get("/users/{row_id}/qr")
    def qr(row_id: int):
        import qrcode
        from qrcode.image.svg import SvgPathFillImage

        link = service.link(decode(service.repo.get("users", row_id)))
        output = BytesIO()
        qrcode.make(link, image_factory=SvgPathFillImage).save(output)
        return {"image": "data:image/svg+xml;base64," + base64.b64encode(output.getvalue()).decode("ascii")}

    @router.post("/categories")
    def category_create(body: CategoryName, admin=Depends(require)):
        return service.category_create(body.name, admin["owner"])

    @router.post("/categories/reorder")
    def category_reorder(body: CategoryOrder, admin=Depends(require)):
        service.category_reorder(body.order, admin["owner"])
        return {"ok": True}

    @router.put("/categories/{category_id}")
    def category_rename(category_id: int, body: CategoryName, admin=Depends(require)):
        return service.category_rename(category_id, body.name, admin["owner"])

    @router.delete("/categories/{category_id}", status_code=204)
    def category_delete(category_id: int, admin=Depends(require)):
        service.category_delete(category_id, admin["owner"])

    @router.post("/channels/{row_id}/move")
    def move_channel(row_id: int, body: Move, admin=Depends(require)):
        return service.place_channel(row_id, admin["owner"], direction=body.direction, position=body.position)

    @router.post("/channels/move-many")
    def move_many(body: MoveMany, admin=Depends(require)):
        return service.place_channels(body.ids, body.mode, admin["owner"], body.position)

    @router.post("/channels/sync-order")
    def sync_order(admin=Depends(require)):
        return service.sync_playlist_order(admin["owner"])

    @router.get("/channels/{row_id}/position")
    def channel_position(row_id: int):
        return service.channel_position(row_id)

    @router.post("/logo")
    async def upload_logo(request: Request):
        """Картинка с компьютера кладётся на сервер панели; возвращается ссылка для поля «Логотип канала»."""
        try:
            name = logos.save(service.config.root, await request.body())
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return {"url": f"{base_url(service.config, request)}/logo/{name}"}

    @router.get("/logo-suggest")
    def logo_suggest(request: Request, name: str = Query("", max_length=255)):
        key = logos.match(name)
        return {"url": f"{base_url(service.config, request)}/logo/{key}.png" if key else ""}

    @router.post("/channels/{row_id}/probe")
    def stream_probe(row_id: int):
        url = decode(service.repo.get("channels", row_id))["url"]
        if not service.config.get("PREVIEW_TOKEN") and "token=" not in url:
            return {"ok": False, "message": "Не задан главный токен: Настройки → «Главный токен каналов»"}
        return probe(with_token(url, service.config.get("PREVIEW_TOKEN")))

    @router.get("/channels/{row_id}/stream-url")
    def stream_url(row_id: int):
        url = decode(service.repo.get("channels", row_id))["url"]
        token = service.config.get("PREVIEW_TOKEN")
        if not token and "token=" not in url and token_applies(url):
            raise HTTPException(409, "Не задан главный токен: Настройки → «Главный токен каналов»")
        return {"url": with_token(url, token)}

    @router.get("/channels/{row_id}/hls")
    def hls_preview(row_id: int, request: Request, u: str = ""):
        """Серверный предпросмотр: берём плейлист/сегменты с сервера потока и отдаём браузеру (у потока нет CORS).
        Адрес и токен в браузер не попадают: переписанные ссылки ведут обратно сюда."""
        from urllib.parse import quote, urljoin, urlsplit
        import re
        original = decode(service.repo.get("channels", row_id))["url"]
        token = service.config.get("PREVIEW_TOKEN")
        if not token and "token=" not in original and token_applies(original):
            raise HTTPException(409, "Не задан главный токен: Настройки → «Главный токен каналов»")
        target = with_token(u or original, token)
        base, want = urlsplit(original), urlsplit(target)
        if (want.hostname, want.port or (443 if want.scheme == "https" else 80)) != \
                (base.hostname, base.port or (443 if base.scheme == "https" else 80)):
            raise HTTPException(400, "Адрес не принадлежит каналу")
        try:
            status, ctype, body = fetch(target)
        except Exception as error:  # noqa: BLE001
            raise HTTPException(502, explain(error)) from None
        if status >= 400:
            raise HTTPException(502, f"Сервер потока ответил HTTP {status}")
        if body[:7] == b"#EXTM3U" or want.path.lower().endswith(".m3u8"):
            def route(link):
                return request.url.path + "?u=" + quote(urljoin(target, link.strip()), safe="")
            lines = []
            for line in body.decode("utf-8", "replace").splitlines():
                if line.startswith("#"):
                    line = re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + route(m.group(1)) + '"', line)
                elif line.strip():
                    line = route(line)
                lines.append(line)
            return Response("\n".join(lines) + "\n", media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
        return Response(body, media_type=ctype or "application/octet-stream", headers={"Cache-Control": "no-store"})

    return router

