from contextlib import asynccontextmanager
import json
import re
from pathlib import Path
from threading import Event, Thread

from . import actionlog
from .epgauto import AutoUpdate
from . import jobtrack
from .jobcal import Calendar as JobCalendar, calendar_router
from .extepg import ExtEpg
from .epgx import FIXED as EPGX_FIXED, Epgx
from .playerlist import PlayerList
from .epgx_api import epgx_router, public_routes as epgx_public
from .extepg_api import extepg_router, public_routes as extepg_public
from .activity import Presence
from .fleet import Fleet
from .health import Health
from .health_api import health_router
from .kit import KitService
from .kit.api import kit_public_routes, kit_router
from .newfilms import distribute
from .epgimport import Importer
from . import __version__, broken
import logging
from time import time
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from .admin import STATIC, admin_routes, serve, validate_settings
from .api_app import app_router
from .auth import Sessions
from .catalog import Scanner
from .config import SLUG, Config, SETTINGS
from .db import Database
from .engine import Supervisor
from .epg import EpgSnapshot, last_weekly_slot
from .stalker_epgall import StalkerEpgAll
from .stalker_epgsync import EpgSync
from .live import live_routes
from .media import Media
from .mlist import Playlists
from .mlist_api import mlist_router
from .notify import Notifier
from .stalker import Stalker
from .system import app_release, record_app_versions
from .linking import Linking
from .stalker_api import stalker_router
from .stalker_backup import StalkerBackup
from .stalker_edit import StalkerEdit
from .stalker_epg import StalkerEpgSite
from .naming import resolve
from .portal import PortalPool
from .schedule import Schedule
from .subscribers import Subscribers
from .syncmap import SyncMap, sync_router
from . import logos
from .viewers import Viewers

LOG = logging.getLogger("miptv")


class Services:
    def __init__(self, root, pool_factory=PortalPool, media_factory=Media, notify_factory=Notifier):
        cfg = self.config = Config(Path(root))
        self.db = cfg.db = Database(cfg.root / "data/miptv.db")
        try:
            validate_settings({key: cfg.get(key) for key in SETTINGS})
        except (ValueError, TypeError) as error:
            # Некорректная настройка не должна «класть» всю панель и каналы при запуске: пишем в журнал и поднимаемся.
            # Сохранение настроек в панели проверяется строго и подскажет, что исправить.
            LOG.error("Настройки не прошли проверку при запуске: %s", error)
        self.notify = notify_factory(cfg)
        self.schedule = Schedule(self.db)
        self.pool, self.media = pool_factory(cfg), media_factory(cfg)
        self.scanner = Scanner(self.db, cfg, self.pool, self.media, self.notify)
        self.scanner.on_done = lambda mode, started: distribute(self, started - 5)
        self.engine = Supervisor(self.db, cfg, self.schedule, self.pool, self.media, self.notify)
        self.epg = EpgSnapshot(self.db, cfg.root / "data/epg")
        self.extepg = ExtEpg(cfg, cfg.root / "data/extepg")
        self.kit = KitService(cfg.root)
        self.epgx = Epgx(cfg, cfg.root / "data/epgx", self.epgx_sources)
        self.playerlist = PlayerList(self)
        self.health = Health(self.db, cfg, self.engine)
        self.viewers = Viewers(self.db)
        self.importer = Importer(self.db)
        self.autoupdate = AutoUpdate(self)
        self.calendar = JobCalendar(self)
        jobtrack.setup(self.db, self.calendar.server_of)
        self.engine.on_change = lambda: self.epg.request(self.schedule)
        self.playlists = Playlists(cfg, self.db)
        self.sessions, self.subscribers = Sessions(self.db), Subscribers(self.db, cfg, self.playlists)
        self.stalker = Stalker(cfg, self.db)
        self.fleet = Fleet(cfg, self.db, self.stalker)
        self.extepg.fleet = self.fleet
        self.stalker.epgsite = StalkerEpgSite(self.stalker, self.kit.store)
        self.stalker.epgsite.kit = self.kit
        self.stalker.edit = StalkerEdit(self.stalker)
        self.stalker.backup = StalkerBackup(self.stalker)
        self.stalker.sync = EpgSync(self)
        self.stalker.epgall = StalkerEpgAll(self)
        self.epg.on_built = self.stalker.sync.request
        self.stalker.backup.enable()      # любая запись в базу портала сначала снимает резервную копию
        self.syncmap = SyncMap(self)
        self.presence = Presence()
        self.linking = Linking(self.db, cfg, self.subscribers, self.stalker, self.playlists)

    def epgx_sources(self):
        """Файлы XMLTV, которые можно нарезать для плеера: общий EPG панели, внешние EPG и наборы EPG KIT."""
        out = [{"id": "own", "name": "Наши телеканалы (общий EPG панели)", "path": self.epg.path("all", True)}]
        for key, name, (group, file) in EPGX_FIXED:
            out.append({"id": key, "name": name, "path": self.extepg.path(group, file)})
        if self.stalker.epgall.path.is_file():
            out.append({"id": "stalker-all", "name": "EPG сталкер портала отдельно (все каналы, что уходят в Stalker)", "path": self.stalker.epgall.path})
        if self.playerlist.xml_path.is_file():
            out.append({"id": "player", "name": "EPG Player (единый список: IPTVX + Stalker + кинозалы)", "path": self.playerlist.xml_path})
        if self.extepg.mlist_path().is_file():
            out.append({"id": "mlist", "name": "mlist EPG (общий гид mlist.bid, guide-….xml.gz)", "path": self.extepg.mlist_path()})
        try:
            for file in sorted(self.kit.out_dir.glob("*.xml.gz")):
                slug = file.name[:-7]
                key = "kit-" + re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-")
                if key != "kit-":
                    out.append({"id": key, "name": "EPG KIT: " + slug, "path": file})
        except OSError:
            pass
        return out



EPG_MAX_AGE = 900  # секунд: не реже раза в 15 минут EPG пересобирается, даже если событий не было


def configure_logs(config):
    handler = RotatingFileHandler(config.root / "logs/miptv.log", maxBytes=2_000_000,
                                  backupCount=4, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    return handler


def create_app(root="/opt/miptv", services=None):
    s = services or Services(root)

    @asynccontextmanager
    async def lifespan(app):
        handler = configure_logs(s.config)
        finished = Event()

        def maintain():
            # после перезапуска отложенная пересборка EPG (она жила в памяти) пропала бы — поэтому собираем заново сразу
            if not finished.wait(60):
                s.epg.request(s.schedule, delay=1)
            while not finished.wait(45):
                try:   # сторож каналов — отдельно: сбой ниже не должен мешать поднимать эфир
                    s.engine.revive()
                except Exception as exc:
                    LOG.error("Сбой сторожа каналов (%s)", type(exc).__name__)
                try:
                    for row in s.db.all("SELECT id FROM channels WHERE desired=1"):
                        if finished.is_set():
                            return
                        s.schedule.fill(row["id"])
                    # EPG публикуется раз в неделю: воскресенье 21:00 (часовой пояс — настройка EPG_TIMEZONE)
                    built = s.epg.info()["built_at"]
                    if built is None or built < last_weekly_slot(time(), s.config.get("EPG_TIMEZONE", "Europe/Berlin")):
                        s.epg.rebuild(s.schedule)
                    elif time() - built > EPG_MAX_AGE and not s.epg.pending:
                        # страховка: если событие пересборки потерялось (сбой базы, перезапуск), файл EPG не должен отставать от эфира
                        # дольше 15 минут (30.11 TOP Comedy: на сайте программа верная, в плейлисте — старая)
                        s.epg.request(s.schedule, delay=1)
                    hop = s.config.root / "data" / "hop.json"
                    if hop.is_file():
                        # «python -m miptv move-channels» перенёс каналы на другой сервер: идущие переключаем сразу
                        try:
                            ids = json.loads(hop.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            ids = []
                        hop.unlink(missing_ok=True)
                        for channel_id in ids if isinstance(ids, list) else []:
                            s.engine.hop(str(channel_id))
                    with s.db.write() as db:
                        db.execute("DELETE FROM sessions WHERE expires<=unixepoch()")
                        db.execute(
                            """DELETE FROM schedule WHERE state='played' AND ends<unixepoch()-366*86400
                               OR state='skipped' AND id < (SELECT coalesce(max(id),0)-20000 FROM schedule)"""
                        )
                except Exception as exc:
                    LOG.error("Сбой обслуживания (%s)", type(exc).__name__)

        def epg_auto():
            # раз в 5 минут: пора ли обновить списки каналов из EPG (дни и час задаются в панели у каждого канала)
            while not finished.wait(300):
                try:
                    s.autoupdate.tick()
                except Exception as exc:
                    LOG.error("Сбой автообновления EPG (%s)", type(exc).__name__)

        def external_epg():
            # раз в минуту: пора ли забрать внешние EPG (IPTVX в 9:00 и 18:00); качает по одному файлу и с низким приоритетом
            while not finished.wait(60):
                try:
                    s.extepg.tick()
                except Exception as exc:
                    LOG.error("Сбой обновления внешних EPG (%s)", type(exc).__name__)

        def kit_tick():
            # раз в минуту: пора ли собрать наборы EPG KIT по расписанию
            while not finished.wait(60):
                try:
                    s.kit.tick()
                except Exception as exc:
                    LOG.error("Сбой планировщика EPG KIT (%s)", type(exc).__name__)

        def epgsite_tick():
            # раз в минуту: у источников ЭПГ портала с расписанием наступил слот — просим Stalker перечитать файл
            while not finished.wait(60):
                try:
                    s.stalker.epgsite.tick(time())
                except Exception as exc:
                    LOG.error("Сбой расписания источников ЭПГ портала (%s)", type(exc).__name__)

        def stalker_all_tick():
            # раз в минуту: источники Stalker обновились или добавились каналы — пересобрать единый файл «EPG сталкер портала отдельно»
            while not finished.wait(60):
                try:
                    s.stalker.epgall.tick()
                except Exception as exc:
                    LOG.error("Сбой сборки единого EPG Stalker (%s)", type(exc).__name__)

        def epgx_tick():
            # раз в минуту: у включённого источника появился новый файл — нарезать для плеера (/epgx), с низким приоритетом
            while not finished.wait(60):
                try:
                    if s.extepg.mlist_path().is_file() and "mlist" not in s.epgx.state["sources"]:
                        s.epgx.set_enabled("mlist", True)      # первый раз включаем в EPG-центре сами
                    if s.playerlist.xml_path.is_file() and "player" not in s.epgx.state["sources"]:
                        s.epgx.set_enabled("player", True)     # EPG Player: первый раз включаем в EPG-центре сами
                    s.epgx.tick()
                    s.playerlist.tick()
                except Exception as exc:
                    LOG.error("Сбой нарезки EPG для плеера (%s)", type(exc).__name__)

        def health_samples():
            # раз в 30 секунд: нагрузка «Оператора», связь со «Сталкером», сколько каналов стоит — чтобы ночные сбои объяснялись цифрами
            while not finished.wait(30):
                try:
                    s.health.sample()
                except Exception as exc:
                    LOG.warning("Замер нагрузки не удался (%s)", type(exc).__name__)

        def fleet_samples():
            # раздел «Сервер»: раз в 5 с (пока он открыт) или раз в минуту — Оператор, Сталкер, Астра, Флюс
            while not finished.wait(5):
                try:
                    s.fleet.tick()
                except Exception as exc:
                    LOG.warning("Замер серверов не удался (%s)", type(exc).__name__)

        def playlist_notifications():
            while not finished.is_set():
                try:
                    s.playlists.daily_expirations(s.notify, s.config)
                except Exception:
                    LOG.warning("Не удалось подготовить уведомление об истечении ключей")
                finished.wait(30)

        def stalker_samples():
            # раз в минуту: онлайн портала Stalker и нагрузка его сервера — для графиков раздела «Сталкер портал»
            while not finished.wait(60):
                if not s.stalker.configured:
                    continue
                try:
                    s.stalker.sample()
                except Exception as exc:
                    LOG.warning("Замер «Сталкера» не удался (%s)", type(exc).__name__)
                try:
                    s.stalker.news_tick()
                except Exception as exc:
                    LOG.warning("Автосообщение «Сталкера» не отправлено (%s)", type(exc).__name__)

        def app_versions():
            # раз в 10 минут смотрим выпуски приложения: каждая новая версия попадает в «Новости приложения», даже если раздел не открывали
            while not finished.wait(600):
                try:
                    record_app_versions(s.db, app_release(s.config.get("APP_REPO")))
                except Exception as exc:
                    LOG.warning("Не удалось проверить выпуски приложения (%s)", type(exc).__name__)

        sampler = Thread(target=stalker_samples, daemon=True, name="stalker-samples")
        reminders = Thread(target=playlist_notifications, daemon=True, name="playlist-reminders")
        thread = Thread(target=maintain, daemon=True, name="maintenance")
        autoupdater = Thread(target=epg_auto, daemon=True, name="epg-auto")
        try:
            s.notify.thread.start()
            try:  # отметка перезапуска: по ней видно, что волна «упал мультиплексор» была из-за перезапуска панели
                last = s.db.one("SELECT MAX(at) AS at FROM health_samples")
                gap = time() - last["at"] if last and last["at"] else None
                note = ("с прошлого замера прошло %d с" % gap) if gap else "первый запуск"
                broken.record(s.db, "—", {}, "restart", detail="версия %s, %s" % (__version__, note))
            except Exception:
                LOG.warning("Не удалось записать перезапуск панели")
            try:  # правила «битых» смягчены: фильмы, упавшие лишь в самом конце или единично, возвращаются в эфир сами
                freed = broken.recheck(s.db)
                if freed:
                    LOG.info("Красный список пересмотрен: возвращено в эфир %d фильмов", freed)
            except Exception:
                LOG.warning("Не удалось пересмотреть красный список")
            s.engine.restore()
            thread.start()
            reminders.start()
            autoupdater.start()
            Thread(target=external_epg, daemon=True, name="extepg-tick").start()
            Thread(target=kit_tick, daemon=True, name="kit-tick").start()
            Thread(target=epgx_tick, daemon=True, name="epgx-tick").start()
            Thread(target=epgsite_tick, daemon=True, name="epgsite-tick").start()
            Thread(target=stalker_all_tick, daemon=True, name="stalker-all-tick").start()
            Thread(target=health_samples, daemon=True, name="health-samples").start()
            Thread(target=fleet_samples, daemon=True, name="fleet-samples").start()
            sampler.start()
            Thread(target=app_versions, daemon=True, name="app-versions").start()
            yield
        finally:
            finished.set()
            s.scanner.stop()
            s.engine.shutdown()
            s.notify.stop.set()
            if thread.ident:
                thread.join(timeout=2)
            if reminders.ident:
                reminders.join(timeout=2)
            s.playlists.pool.close()
            if s.scanner.thread:
                s.scanner.thread.join(timeout=2)
            LOG.removeHandler(handler)
            handler.close()

    app = FastAPI(title="miptv", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.services = s
    admin_router, require_admin = admin_routes(s)
    app.include_router(admin_router)
    app.include_router(mlist_router(s.playlists, require_admin))
    app.include_router(stalker_router(s.stalker, require_admin))
    app.include_router(sync_router(s, require_admin))
    app.include_router(app_router(s))
    app.include_router(extepg_router(s, require_admin))
    app.include_router(health_router(s, require_admin))
    app.include_router(extepg_public(s))
    app.include_router(epgx_router(s, require_admin))
    app.include_router(epgx_public(s))
    app.include_router(kit_router(s, require_admin))
    app.include_router(calendar_router(s, require_admin))
    app.include_router(kit_public_routes(s))
    app.include_router(live_routes(s.config, require_admin, s.viewers))

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        admin = getattr(request.state, "admin", None)
        if admin and request.method in ("POST", "PUT", "PATCH", "DELETE") and path.startswith("/api/admin/"):
            sub_path = path[len("/api/admin"):]
            if not actionlog.SKIP.match(sub_path):
                try:
                    label, detail = actionlog.describe(request.method, sub_path, s.kit)
                    ip = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or (request.client.host if request.client else "")
                    actionlog.record(s.db, admin, ip, request.method, sub_path, response.status_code,
                                     request.headers.get("X-Panel-Page", ""), label, detail)
                except Exception:  # noqa: BLE001 — журнал не должен ломать работу панели
                    pass
        if path.startswith(("/api/", "/admin")):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        preview_sources = " https: http:" if path in {"/admin", "/admin/", "/admin/player"} else ""
        pictures = "'self' data: https: http:" if path.startswith(("/epgx/view", "/kit/view")) else "'self' data:"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src " + pictures + "; "
            f"media-src 'self' blob:{preview_sources}; connect-src 'self'{preview_sources}; "
            "worker-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        errors = exc.errors()
        own = next((e["msg"].removeprefix("Value error, ") for e in errors if e.get("type") == "value_error"), None)
        names = {"slug": "Идентификатор", "epg_id": "Короткий ID для EPG", "name": "Название", "device": "MAC", "position": "Место в плейлисте",
                 "min_rating": "Рейтинг от", "max_rating": "Рейтинг до", "min_year": "Год от", "max_year": "Год до",
                 "min_minutes": "Длительность от", "max_minutes": "Длительность до"}
        fields = [".".join(map(str, e["loc"][1:])) for e in errors]
        shown = ", ".join(names.get(f, f) for f in fields if f)
        detail = own or ("Некорректные поля запроса" + (": " + shown if shown else ""))
        return JSONResponse({"detail": detail, "fields": fields}, 422)

    @app.get("/")
    def home(request: Request):
        return RedirectResponse(request.headers.get("X-Forwarded-Prefix", "").rstrip("/") + "/admin/")

    @app.get("/admin/static/{asset}")
    def static(asset: str, request: Request):
        if asset not in {"logo.jpg", "app.js", "common.js", "login.js", "style.css", "hls.min.js", "hls.LICENSE", "player.js",
                         "playlists.js", "countries.js", "channels.js", "viewers.js", "tvsettings.js", "series.js", "epgimport.js", "newfilms.js", "journal.js", "changelog.js", "stalker.js", "fleet.js", "pulse.js", "epgsettings.js", "epgplayer.js", "actions.js", "epgsite.js", "stalkeredit.js", "sync.js", "epg.js", "calendar.js", "kit.js", "health.js", "shell.js", "icons.svg", "i18n.js", "uk.json"}:
            return Response(status_code=404)
        return serve(asset, request)

    @app.get("/api/health")
    def health():
        status = s.db.one("SELECT 1 AS ok")
        return {"status": "ok" if status["ok"] == 1 else "error", "version": __version__}

    def epg_response(name, compressed):
        name = resolve(s.db, name) or name
        data = s.epg.read(name, compressed)
        if data is None:
            return Response(status_code=404)
        return Response(data, media_type="application/gzip" if compressed else "application/xml",
                        headers={"Cache-Control": "no-cache, must-revalidate"})

    @app.get("/logo/{name}")
    def logo_file(name: str):
        path = logos.find(s.config.root, name)
        if not path:
            return Response(status_code=404)
        media = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}[path.suffix[1:]]
        return FileResponse(path, media_type=media, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/epg.xml")
    @app.get("/epg.xml.gz")
    def epg(request: Request):
        return epg_response("all", request.url.path.endswith(".gz"))

    @app.get("/epg/{channel}.xml")
    @app.get("/epg/{channel}.xml.gz")
    def epg_channel(channel: str, request: Request):
        if not SLUG.fullmatch(channel):
            return Response(status_code=404)
        return epg_response(channel, request.url.path.endswith(".gz"))

    return app
