"""HTTP-маршруты разделов «Битые фильмы» и «Связь и нагрузка»: /api/admin/broken/..., /api/admin/health/..."""
from time import time

from fastapi import APIRouter, Depends, HTTPException

from . import broken, health


def health_router(services, require):
    router = APIRouter(prefix="/api/admin", dependencies=[Depends(require)])
    db = services.db

    @router.get("/broken")
    def broken_list():
        return broken.listing(db)

    @router.post("/broken/recheck")
    def broken_recheck():
        return {"freed": broken.recheck(db)}

    @router.post("/broken/{film_id}/clear", status_code=204)
    def broken_clear(film_id: int):
        broken.clear(db, film_id)

    @router.post("/broken/{film_id}/mark", status_code=204)
    def broken_mark(film_id: int):
        try:
            broken.mark(db, film_id)
        except KeyError:
            raise HTTPException(404, "Фильм не найден") from None

    @router.get("/health")
    def health_report(days: int = 7):
        return health.report(db, max(1, min(days, 30)))

    @router.get("/health/hour")
    def health_hour(at: int):
        start = at // 3600 * 3600
        rows = db.all("SELECT at,channel,title,kind,minute,code,detail FROM incidents WHERE at>=? AND at<? ORDER BY at LIMIT 400",
                      (start, start + 3600))
        for row in rows:
            row["kind_title"] = broken.KINDS.get(row["kind"], row["kind"])
        samples = db.all("SELECT at,load1,cpu_idle,iowait,steal,link_ms,playing,stale,lag FROM health_samples WHERE at>=? AND at<? ORDER BY at",
                         (start, start + 3600))
        return {"incidents": rows, "samples": samples}

    @router.get("/health/timeline")
    def health_timeline(days: int = 1):
        return health.timeline(db, max(1, min(days, 7)))

    @router.get("/health/incidents")
    def health_incidents(days: int = 1, kind: str = "", channel: str = "", limit: int = 300):
        result = health.incidents(db, max(1, min(days, 180)), kind[:20], channel[:80], limit)
        for row in result["rows"]:
            row["kind_title"] = broken.KINDS.get(row["kind"], row["kind"])
        for row in result["counts"]:
            row["kind_title"] = broken.KINDS.get(row["kind"], row["kind"])
        return result

    @router.get("/health/collect")
    def health_collect():
        return health.collect_info(db, services.config)

    return router
