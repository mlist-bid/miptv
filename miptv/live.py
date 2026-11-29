from hmac import compare_digest
from ipaddress import ip_address, ip_network

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse

from .auth import peer
from .config import SEGMENT, SLUG
from .naming import resolve
from .viewers import Viewers, base_url, playlist


def live_routes(config, admin, viewers=None):
    router = APIRouter()
    viewers = viewers or Viewers(config.db)

    def file(channel, name, headers=None):
        if not SLUG.fullmatch(channel) or (name != "index.m3u8" and not SEGMENT.fullmatch(name)):
            raise HTTPException(404, "Поток недоступен")
        channel = resolve(config.db, channel) or channel
        directory = config.root / "hls" / channel
        path = directory / name
        if directory.is_symlink() or path.is_symlink() or not path.is_file():
            raise HTTPException(404, "Нет сигнала")
        playlist = name == "index.m3u8"
        return FileResponse(path, media_type="application/vnd.apple.mpegurl" if playlist else "video/mp2t",
                            headers={"Cache-Control": "no-cache" if playlist else "private, max-age=30",
                                     **(headers or {})})

    def authorize(request, secret, channel=None):
        expected = config.get("LIVE_SECRET")
        master = bool(expected) and secret.isascii() and compare_digest(secret.encode(), expected.encode())
        viewer = None if master else viewers.find(secret)
        if not master and not viewer:
            raise HTTPException(404, "Поток недоступен")
        try:
            networks = config.get("LIVE_IPS").split()
            # Ограничение по IP касается общего секрета (Flussonic оператора); зрители подключаются из дома.
            if master and networks and not any(ip_address(peer(request)) in ip_network(item, strict=False) for item in networks):
                raise HTTPException(404, "Поток недоступен")
        except ValueError:
            raise HTTPException(404, "Поток недоступен") from None
        if viewer and request.method != "OPTIONS":
            if not viewers.allow(viewer, peer(request)):
                raise HTTPException(403, "Превышено число одновременных подключений")
            viewers.touch(viewer, peer(request), channel)
        origins = config.get("LIVE_CORS").split()
        origin = request.headers.get("Origin")
        headers = {"Vary": "Origin"}
        if "*" in origins:
            headers["Access-Control-Allow-Origin"] = "*"
        elif origin and origin in origins:
            headers["Access-Control-Allow-Origin"] = origin
        return headers

    @router.api_route("/live/{secret}/{channel}/{name}", methods=["GET", "HEAD", "OPTIONS"])
    def live(request: Request, secret: str, channel: str, name: str):
        headers = authorize(request, secret, channel if name == "index.m3u8" else None)
        if request.method == "OPTIONS":
            headers["Access-Control-Allow-Methods"] = "GET, HEAD, OPTIONS"
            headers["Access-Control-Allow-Headers"] = "Range"
            return Response(status_code=204, headers=headers)
        headers["Access-Control-Expose-Headers"] = "Content-Length, Content-Range"
        return file(channel, name, headers)

    @router.get("/playlist/{token}.m3u")
    def viewer_playlist(request: Request, token: str):
        viewer = viewers.find(token)
        if not viewer:
            raise HTTPException(404, "Плейлист недоступен")
        return Response(playlist(config.db, base_url(config, request), token, config.root), media_type="audio/x-mpegurl",
                        headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="miptv.m3u"'})

    @router.api_route("/admin/stream/{channel}/{name}", methods=["GET", "HEAD"], dependencies=[Depends(admin)])
    def preview(channel: str, name: str):
        return file(channel, name, {"Cache-Control": "no-store"})

    return router
