"""«EPG сталкер портала отдельно»: один XMLTV-файл (xml.gz) ровно с тем, что сейчас лежит в Stalker.

Каналы — все включённые каналы портала с ID ЭПГ, ID такой же, как в Stalker (itv.xmltv_id, с префиксом источника). Передачи читаются
из таблицы epg самого Stalker (только SELECT, ничего не пишется): так в EPG-центре видно, до какого числа программа есть
именно на портале, а не в исходных файлах панели. Окно: от «сейчас минус 3 часа» на WINDOW_DAYS суток вперёд.
Пересборка раз в час (не чаще), после импорта EPG в Stalker и по кнопке. Публикуется в EPG-центре как источник «stalker-all».
"""
import gzip
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import sleep, time
from xml.sax.saxutils import escape, quoteattr

LOG = logging.getLogger(__name__)
SOURCE_ID = "stalker-all"
TITLE = "EPG сталкер портала отдельно"
MIN_GAP = 3 * 3600   # сборка тяжёлая (~1,3 млн передач): раз в 3 часа; кнопка «Собрать сейчас» — в любой момент
WINDOW_BACK_H = 7 * 24   # архив: неделя назад
WINDOW_DAYS = 14         # вперёд — всё, что есть в Stalker (до двух недель)
STEP_H = 4  # окно читаем кусками, чтобы не грузить MySQL одним большим запросом
LIMIT_MS = 120000


def to_dt(value):
    """База отдаёт время строкой «YYYY-MM-DD HH:MM:SS» (см. stalker.plain), в тестах — datetime."""
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def xml_time(moment, offset):
    moment = to_dt(moment)
    return (moment - timedelta(seconds=offset)).strftime("%Y%m%d%H%M%S +0000")


class StalkerEpgAll:
    def __init__(self, services):
        self.s = services
        self.dir = Path(services.config.root) / "data" / "stalker-epg-all"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "stalker-all.xml.gz"
        self.state_path = self.dir / "state.json"
        self.lock = threading.Lock()
        self.running = False
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}

    def due(self):
        return not self.path.is_file() or self.state.get("v") != 3 or time() - self.state.get("built_at", 0) >= MIN_GAP

    def query(self, sql, args=()):
        return self.s.stalker.db.all(sql.replace("SELECT ", f"SELECT /*+ MAX_EXECUTION_TIME({LIMIT_MS}) */ ", 1), args)

    def build(self, force=False):
        if not self.lock.acquire(blocking=False):
            return self.status()
        try:
            if not force and not self.due():
                return self.status()
            self.running = True
            started = time()
            from .kit import lowprio
            lowprio.enter()   # самый низкий приоритет процессора и диска: эфир и панель важнее
            db = self.s.stalker.db
            offset = int(db.value("SELECT TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(), NOW())") or 0)
            now = datetime.utcnow() + timedelta(seconds=offset)  # «сейчас» по часам Stalker
            channels = db.all("SELECT id, number, name, xmltv_id FROM itv WHERE status=1 AND xmltv_id<>'' ORDER BY number, id")
            if not channels:
                raise RuntimeError("В Stalker нет включённых каналов с ID ЭПГ")
            by_id = {c["id"]: c for c in channels}
            # когда каналу заканчивается программа на Stalker (по всей таблице от вчера и дальше)
            last = {}
            try:
                for r in self.query("SELECT ch_id, MAX(time_to) AS t FROM epg WHERE time >= %s GROUP BY ch_id", (now - timedelta(days=1),)):
                    last[r["ch_id"]] = r["t"]
            except Exception as exc:  # noqa: BLE001 — не критично: возьмём конец окна
                LOG.warning("EPG Stalker отдельно: «программа до» не посчиталась (%s)", type(exc).__name__)
            tmp = self.path.with_suffix(".tmp")
            body = self.dir / "body.tmp"
            programmes, with_programme = 0, set()
            begin, end = now - timedelta(hours=WINDOW_BACK_H), now + timedelta(days=WINDOW_DAYS)
            with gzip.open(body, "wt", encoding="utf-8", compresslevel=1) as prog:
                cursor = begin
                while cursor < end:
                    nxt = min(cursor + timedelta(hours=STEP_H), end)
                    for r in self.query("SELECT ch_id, time, time_to, name FROM epg WHERE time >= %s AND time < %s ORDER BY ch_id, time", (cursor, nxt)):
                        channel = by_id.get(r["ch_id"])
                        if not channel or not r["time"]:
                            continue
                        stop = r["time_to"] or r["time"]
                        prog.write(f'<programme start="{xml_time(r["time"], offset)}" stop="{xml_time(stop, offset)}" channel={quoteattr(channel["xmltv_id"])}>'
                                   f'<title>{escape(r["name"] or "")}</title></programme>\n')
                        programmes += 1
                        with_programme.add(r["ch_id"])
                    cursor = nxt
                    lowprio.pace()
                    sleep(0.2)  # не грузим базу портала
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
                out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="miptv stalker-all">\n')
                seen = set()
                for c in channels:
                    if c["xmltv_id"] in seen:
                        continue
                    seen.add(c["xmltv_id"])
                    out.write(f'<channel id={quoteattr(c["xmltv_id"])}><display-name>{escape(c["name"] or c["xmltv_id"])}</display-name></channel>\n')
                with gzip.open(body, "rt", encoding="utf-8") as prog:
                    while data := prog.read(1 << 20):
                        out.write(data)
                out.write("</tv>\n")
            body.unlink(missing_ok=True)
            tmp.replace(self.path)
            self.state = {"built_at": time(), "seconds": round(time() - started, 1), "channels": len(seen), "programmes": programmes,
                          "with_programme": len(with_programme), "size": self.path.stat().st_size, "error": "",
                          "v": 3, "published": self.state.get("published", False), "window": f"{WINDOW_BACK_H // 24} сут. назад … {WINDOW_DAYS} сут. вперёд",
                          "slice_pending": True}
            self.save()
            self.publish()
            self.slice_now()
            return self.status()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("EPG сталкер портала отдельно: сборка не удалась (%s)", type(exc).__name__)
            self.state["error"] = f"{type(exc).__name__}: {exc}"[:200]
            self.state["built_at"] = max(self.state.get("built_at", 0), time() - MIN_GAP + 300)  # повтор через 5 минут
            self.save()
            return self.status()
        finally:
            self.running = False
            self.lock.release()

    def publish(self):
        """Первый раз включаем источник в EPG-центре, дальше его нарезкой управляет сам EPG-центр."""
        if self.state.get("published"):
            return
        try:
            self.s.epgx.set_enabled(SOURCE_ID, True)
            self.state["published"] = True
            self.save()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("EPG сталкер портала отдельно: не включился в EPG-центре (%s)", type(exc).__name__)

    def slice_now(self):
        """Сразу нарезать новый файл в EPG-центре (иначе он ждёт часовой интервал и на сайте остаётся старая версия)."""
        if not self.state.get("slice_pending"):
            return
        try:
            if self.s.epgx.run(only=SOURCE_ID, force=True):
                self.state["slice_pending"] = False
                self.save()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("EPG сталкер портала отдельно: нарезка в EPG-центре не запустилась (%s)", type(exc).__name__)

    def build_async(self, force=False):
        threading.Thread(target=self.build, args=(force,), daemon=True).start()

    def tick(self):
        if self.state.get("slice_pending") and not self.lock.locked():
            self.slice_now()   # прошлый запуск нарезки был занят другим источником — повторяем
        if not self.lock.locked() and self.due() and time() - self.state.get("built_at", 0) >= 300:
            self.build()

    def save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)

    def status(self):
        st = dict(self.state)
        st.update(id=SOURCE_ID, title=TITLE, running=self.running, exists=self.path.is_file(),
                  url="/epgx/view/" + SOURCE_ID + "/", file="/api/admin/stalker/epgall/file")
        return st
