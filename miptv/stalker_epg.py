"""«Сайт ЭПГ портала»: источники ЭПГ в Stalker, каналы по префиксу и перенос ID на наборы EPG KIT.

Чтение — всегда. Запись в Stalker (поле itv.xmltv_id и таблица epg_setting) — только при включённом переключателе
«Запись в Stalker», по одному источнику за раз, с копией «до» в журнале панели (Сталкер → Журнал и откат)."""
import html
import json
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from fastapi import HTTPException

from .kit.collect import last_pack_slot
from .kit.stalker_match import _BRACKETS, _QUALITY, _TAG, norm
from .kit.store import transliterate_slug

WRITE_KEY = "STALKER_EPG_WRITE"
MAX_BATCH = 600
ID_OK = re.compile(r"^[^\s<>'\"]{1,100}$")


def _latin(name):
    """Название латиницей без HD/SD: «9 Канал» и «9 Kanal» дают одно и то же."""
    text = _BRACKETS.sub(" ", _TAG.sub(" ", html.unescape(name or "")))
    return "".join(w for w in transliterate_slug(text, "").split("-") if w and w not in _QUALITY)


def guess(name, kit, translit):
    """Подбор канала набора, когда точного совпадения нет: транслит → слова целиком → похожее название (≥0.8, единственное)."""
    key = _latin(name)
    if key and key in translit:
        return translit[key], "translit"
    words = set(norm(name, True).split())
    if words:
        hits = [c for c in kit if words <= set(norm(c["name"], True).split()) or set(norm(c["name"], True).split()) <= words]
        hits = [c for c in hits if norm(c["name"], True)]
        if len(hits) == 1:
            return hits[0], "words"
    if len(key) >= 4:
        scored = sorted(((SequenceMatcher(None, key, _latin(c["name"])).ratio(), c) for c in kit), key=lambda t: -t[0])
        if scored and scored[0][0] >= 0.8 and (len(scored) == 1 or scored[1][0] < scored[0][0] - 0.05):
            return scored[0][1], "fuzzy"
    return None, ""


def hours_ago(stamp):
    try:
        return max(0.0, (datetime.now() - datetime.strptime(str(stamp)[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600)
    except ValueError:
        return None


class StalkerEpgSite:
    def __init__(self, service, store):
        self.service, self.store = service, store

    # ---------- режим записи ----------
    def write_enabled(self):
        row = self.service.local.one("SELECT value FROM settings WHERE key=?", (WRITE_KEY,))
        return row is None or row["value"] == "1"      # владелец разрешил запись 09.12; выключается переключателем

    def set_write(self, admin, on):
        with self.service.local.write() as db:
            db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (WRITE_KEY, "1" if on else "0"))
        self.service.log(admin, "settings", "epgsite_write", "write", "Запись ЭПГ в Stalker: " + ("включена" if on else "выключена"), None, {"on": on})
        return {"write": on}

    def need_write(self):
        if not self.write_enabled():
            raise HTTPException(403, "Запись в Stalker выключена. Включите переключатель «Запись в Stalker» вверху страницы.")

    # ---------- чтение ----------
    def source(self, source_id):
        for s in self.service.epg()["sources"]:
            if s["id"] == source_id:
                return s
        raise HTTPException(404, "Источник не найден")

    def packs(self):
        out = []
        for p in self.store.list_packs():
            if p.get("enabled"):
                out.append({"id": p["id"], "title": p["title"], "slug": p["slug"], "group": p.get("group_name") or "",
                            "prefix": p.get("stalker_prefix") or "", "channels": p.get("channels_count", 0)})
        return sorted(out, key=lambda p: (p["group"].lower(), p["title"].lower()))

    def used_slugs(self) -> list[str]:
        """Какие наборы EPG KIT уже прописаны в Stalker. Лёгкий запрос к одной таблице (в отличие от sources(),
        который считает покрытие по огромным таблицам портала и на холодном кэше занимает минуты)."""
        def build():
            out = []
            for r in self.service.db.all("SELECT uri, status FROM epg_setting"):
                uri = r["uri"] or ""
                if uri.startswith("-") or r["status"]:
                    continue
                m = re.search(r"/kit/([^/?#]+?)\.xml(?:\.gz)?(?:[?#]|$)", uri)
                if m:
                    out.append(m.group(1))
            return sorted(set(out))
        return self.service.cached("epg-used", 60, build)

    def sources(self, force=False):
        if force:
            with self.service.cache_lock:
                self.service.cache.pop("epg", None)
                self.service.cache.pop("epg-missing", None)
                self.service.cache.pop("epg-ids", None)
        data = self.service.epg()
        rows = []
        for s in data["sources"]:
            host = (urlsplit(s["uri"]).hostname or "").lower()
            age = hours_ago(s["updated"])
            state = "disabled" if s["disabled"] else "unknown" if age is None else "fresh" if age < 24 else "aging" if age < 48 else "stale"
            rows.append({"id": s["id"], "uri": s["uri"], "prefix": s["id_prefix"] or "", "channels": s["channels"], "updated": s["updated"],
                         "age_hours": None if age is None else round(age, 1), "state": state, "disabled": s["disabled"],
                         "local": host in ("localhost", "127.0.0.1", "::1")})
        pend = self.pending()
        for r in rows:
            r["pending"] = bool(pend.get(r["id"]))
            r["schedule"] = self.schedule(r["id"])
            m = re.search(r"/kit/([^/?#]+?)\.xml(?:\.gz)?(?:[?#]|$)", r["uri"])
            r["kit_slug"] = m.group(1) if m else ""
        for r in rows:   # localhost-источник, у которого тот же префикс уже подключён из панели (набор EPG KIT) — «заменён»
            r["replaced_by"] = ""
            if r["local"] and r["prefix"]:
                other = next((o for o in rows if o["prefix"] == r["prefix"] and o["kit_slug"] and not o["disabled"]), None)
                if other:
                    r["replaced_by"] = other["uri"]
        used = {r["kit_slug"] for r in rows if r["kit_slug"] and not r["disabled"]}
        packs = self.packs()
        for p in packs:
            p["used"] = p["slug"] in used
        return {"sources": rows, "write": self.write_enabled(), "coverage": data["coverage"], "packs": packs, "auto": self.auto()}

    def stalker_channels(self, source):
        prefix = source["id_prefix"] or ""
        if not prefix:
            return []
        return self.service.db.all(
            "SELECT i.id, i.number, i.name, i.status, i.xmltv_id, g.title genre FROM itv i LEFT JOIN tv_genre g ON g.id=i.tv_genre_id "
            "WHERE BINARY LEFT(i.xmltv_id, %s)=BINARY %s ORDER BY i.number, i.id LIMIT 3000", (len(prefix), prefix))

    def channels(self, source_id):
        source = self.source(source_id)
        return {"source": {"id": source["id"], "uri": source["uri"], "prefix": source["id_prefix"] or ""},
                "channels": self.stalker_channels(source)}

    def plan(self, source_id, pack_id, prefix=""):
        """Какой новый ID получит каждый канал источника при переносе на набор EPG KIT."""
        source = self.source(source_id)
        pack = self.store.get_pack(pack_id)
        if not pack:
            raise HTTPException(404, "Набор EPG KIT не найден")
        new_prefix = (prefix or source["id_prefix"] or pack.get("stalker_prefix") or "").strip()
        kit = self.store.all("SELECT id, slug, name FROM channels WHERE pack_id=? AND enabled=1 ORDER BY name COLLATE NOCASE", (pack_id,))
        by_id = {c["id"]: c for c in kit}
        exact, loose = {}, {}
        for c in kit:
            exact.setdefault(norm(c["name"]), c)
            loose.setdefault(norm(c["name"], True), c)
        translit = {}
        for c in kit:
            translit.setdefault(_latin(c["name"]), c)
        stored = {}
        for cid, hits in self.store.stalker_matches(pack_id).items():
            for h in hits:
                if cid in by_id:
                    stored.setdefault(h["itv_id"], (by_id[cid], "id"))
        rows = []
        for ch in self.stalker_channels(source):
            pick, how = stored.get(ch["id"], (None, ""))
            if not pick:
                pick, how = (exact.get(norm(ch["name"])), "name") if exact.get(norm(ch["name"])) else (loose.get(norm(ch["name"], True)), "loose")
                if not pick:
                    pick, how = guess(ch["name"], kit, translit)
            new_id = new_prefix + pick["slug"] if pick else ""
            rows.append({"itv_id": ch["id"], "number": ch["number"], "name": ch["name"], "status": ch["status"], "current": ch["xmltv_id"],
                         "kit_id": pick["id"] if pick else None, "slug": pick["slug"] if pick else "", "kit_name": pick["name"] if pick else "", "new_id": new_id, "how": how,
                         "same": bool(new_id) and new_id == ch["xmltv_id"]})
        return {"source": {"id": source["id"], "uri": source["uri"], "prefix": source["id_prefix"] or ""},
                "pack": {"id": pack["id"], "title": pack["title"], "slug": pack["slug"]}, "new_prefix": new_prefix, "rows": rows,
                "candidates": [{"id": c["id"], "name": c["name"], "slug": c["slug"], "new_id": new_prefix + c["slug"]} for c in kit],
                "found": sum(1 for r in rows if r["new_id"]), "total": len(rows)}

    # ---------- запись (только при включённом переключателе) ----------
    def apply(self, admin, source_id, items):
        self.need_write()
        source = self.source(source_id)
        prefix = source["id_prefix"] or ""
        if not prefix:
            raise HTTPException(422, "У источника нет префикса")
        if not items or len(items) > MAX_BATCH:
            raise HTTPException(422, f"Выберите от 1 до {MAX_BATCH} каналов")
        before, after = [], []
        for item in items:
            new_id = (item["new_id"] or "").strip()
            if not ID_OK.fullmatch(new_id):
                raise HTTPException(422, f"Недопустимый ID: {new_id[:40]!r}")
            row = self.service.db.one("SELECT id, xmltv_id FROM itv WHERE id=%s", (item["itv_id"],))
            if not row or not (row["xmltv_id"] or "").startswith(prefix):
                raise HTTPException(409, f"Канал {item['itv_id']} не относится к источнику {prefix} — обновите страницу")
            if row["xmltv_id"] != new_id:
                before.append({"id": row["id"], "xmltv_id": row["xmltv_id"]})
                after.append({"id": row["id"], "xmltv_id": new_id})
        if not after:
            return {"changed": 0}
        for row in after:
            self.service.db.execute("UPDATE itv SET xmltv_id=%s WHERE id=%s", (row["xmltv_id"], row["id"]))
        op = self.service.log(admin, "update", "epgids", f"src{source_id}", f"ЭПГ ID у каналов: {len(after)} шт. ({prefix}* → {after[0]['xmltv_id']}…)",
                              {"rows": before}, {"rows": after})
        self.service.forget()
        return {"changed": len(after), "op": op}

    def add_source(self, admin, uri, prefix):
        self.need_write()
        parts = urlsplit(uri)
        if parts.scheme not in ("http", "https") or not parts.hostname or len(uri) > 255:
            raise HTTPException(422, "Нужен адрес вида https://…")
        if not prefix or re.search(r"\s", prefix) or len(prefix) > 50:
            raise HTTPException(422, "Префикс: без пробелов, до 50 символов")
        same = self.service.db.one("SELECT id FROM epg_setting WHERE uri=%s AND id_prefix=%s", (uri, prefix))
        if same:
            return {"id": same["id"], "existed": True}   # повторный запуск миграции: второй раз не добавляем
        values = {"uri": uri, "id_prefix": prefix, "status": self.on_value()}
        try:
            template = self.service.db.one("SELECT * FROM epg_setting WHERE uri NOT LIKE '-%%' ORDER BY id DESC LIMIT 1") or {}
        except Exception:  # noqa: BLE001
            template = {}
        for key, value in template.items():      # остальные колонки — как у соседнего источника (строгий режим MySQL не принимает пустые)
            if key not in values and key not in ("id", "updated", "etag") and value is not None:
                values[key] = value
        cols = list(values)
        try:
            new_id, _ = self.service.db.execute("INSERT INTO epg_setting (" + ", ".join(f"`{c}`" for c in cols) + ") VALUES (" + ", ".join(["%s"] * len(cols)) + ")",
                                                tuple(values[c] for c in cols))
        except HTTPException:
            raise
        except Exception as error:  # noqa: BLE001
            raise HTTPException(502, "Stalker не принял новый источник (в базе ничего не изменено): " + str(error)[:200]) from None
        self.service.log(admin, "create", "epgsrc", new_id, f"Источник ЭПГ: {prefix} ← {uri}", None, {"uri": uri, "id_prefix": prefix})
        self.service.forget()
        return {"id": new_id}

    # ---------- включить / выключить источник, перечитать, расписание ----------
    def on_value(self):
        """Какое значение status у ВКЛЮЧЁННЫХ источников: берём самое частое среди свежих (не гадаем)."""
        rows = self.service.db.all("SELECT status, COUNT(*) n FROM epg_setting WHERE updated > NOW() - INTERVAL 2 DAY AND uri NOT LIKE '-%%' GROUP BY status ORDER BY n DESC LIMIT 1")
        return int(rows[0]["status"] or 0) if rows else 0

    def set_enabled(self, admin, source_id, on):
        self.need_write()
        source = self.source(source_id)
        want = self.on_value() if on else (1 if self.on_value() == 0 else 0)
        row = self.service.db.one("SELECT id, status FROM epg_setting WHERE id=%s", (source_id,))
        self.service.db.execute("UPDATE epg_setting SET status=%s WHERE id=%s", (want, source_id))
        self.service.log(admin, "update", "epgtoggle", source_id, f"Источник ЭПГ {'включён' if on else 'выключен'}: {source['uri']}", {"rows": [row]}, {"status": want})
        self.service.forget()
        return {"enabled": bool(on)}

    def refresh_now(self, admin, source_id, who=None):
        """Просим Stalker перечитать источник: сбрасываем etag — при ближайшем плановом обновлении Stalker скачает файл заново."""
        self.need_write()
        source = self.source(source_id)
        if self._sched_table():     # Stalker скачает файл сам через ~2 минуты (его планировщик), расписание потом вернём
            try:
                prev = self.pending().get(int(source_id)) or {}
                if not prev.get("sched"):
                    cur = self.service.db.one("SELECT id, uri, updated, status FROM epg_setting WHERE id=%s", (source_id,))
                    def remember(saved, sid=int(source_id), updated=str((cur or {}).get("updated") or "")):
                        self._kv_put(f"STALKER_EPG_PEND_{sid}", {"since": time.time(), "updated": updated, "slug": "",
                                                                 "was_on": True, "auto_off": False, "sched": saved})
                    self.trigger_stalker(who or admin, {"id": source_id, "uri": source["uri"]}, remember)
                return {"requested": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            except Exception:  # noqa: BLE001 — не вышло: прежний способ
                pass
        row = self.service.db.one("SELECT id, etag FROM epg_setting WHERE id=%s", (source_id,))
        self.service.db.execute("UPDATE epg_setting SET etag=NULL WHERE id=%s", (source_id,))
        self.service.log(who or admin, "update", "epgrefresh", source_id, f"Перечитать источник ЭПГ: {source['uri']}", {"rows": [row]}, None)
        self.service.forget()
        return {"requested": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

    def schedule(self, source_id):
        row = self.service.local.one("SELECT value FROM settings WHERE key=?", (f"STALKER_EPG_SCHED_{int(source_id)}",))
        try:
            saved = json.loads(row["value"]) if row else {}
        except ValueError:
            saved = {}
        return {"auto": bool(saved.get("auto", False)), "days": saved.get("days") or list(range(1, 8)), "hours": saved.get("hours") or [6],
                "last": saved.get("last")}

    def save_schedule(self, admin, source_id, auto, days, hours):
        self.source(source_id)
        days = sorted({int(d) for d in days if 1 <= int(d) <= 7}) or list(range(1, 8))
        hours = sorted({int(h) for h in hours if 0 <= int(h) <= 23})
        if auto and not hours:
            raise HTTPException(422, "Укажите хотя бы один час (0–23)")
        value = {**self.schedule(source_id), "auto": bool(auto), "days": days, "hours": hours or [6]}
        self._put_schedule(source_id, value)
        return self.schedule(source_id)

    def _put_schedule(self, source_id, value):
        with self.service.local.write() as db:
            db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (f"STALKER_EPG_SCHED_{int(source_id)}", json.dumps(value)))

    def has_own_schedule(self, source_id):
        """У источника есть своё расписание в Stalker: тогда панель сама его не трогает — обновляет только Stalker
        по своему времени. Временная строка, которую поставила панель (до этого расписания не было), не в счёт."""
        if not self._sched_table():
            return False
        saved = (self.pending().get(int(source_id)) or {}).get("sched")
        if saved and not saved.get("had"):
            return False
        return bool(self.service.db.one("SELECT source_id FROM admin_epg_schedule WHERE source_id=%s", (int(source_id),)))

    def tick(self, now):
        """Раз в минуту: у источников с расписанием наступил слот — просим Stalker перечитать файл."""
        if not self.service.db.configured or not self.write_enabled():
            return 0
        done = self.kit_tick(now)
        for s in self.service.epg()["sources"]:
            plan = self.schedule(s["id"])
            if not plan["auto"] or s["disabled"] or self.has_own_schedule(s["id"]):
                continue
            slot = last_pack_slot(now, "Europe/Berlin", ",".join(map(str, plan["hours"])), ",".join(map(str, plan["days"])))
            if slot and slot > float(plan["last"] or 0):
                self.refresh_now("расписание", s["id"], who="расписание")
                self._put_schedule(s["id"], {**plan, "last": now})
                done += 1
        return done

    # ---------- авто-обновление Stalker после сборки набора EPG KIT ----------
    AUTO_KEY = "STALKER_EPG_AUTO"

    def auto(self):
        """Общие настройки: on_build — после выпуска набора сразу просить Stalker перечитать его источник;
        auto_off — после того как Stalker перечитал, выключать источник в Stalker (до следующего обновления)."""
        row = self.service.local.one("SELECT value FROM settings WHERE key=?", (self.AUTO_KEY,))
        try:
            saved = json.loads(row["value"]) if row else {}
        except ValueError:
            saved = {}
        return {"on_build": bool(saved.get("on_build", True)), "auto_off": bool(saved.get("auto_off", True))}

    def save_auto(self, admin, on_build, auto_off):
        value = {"on_build": bool(on_build), "auto_off": bool(auto_off)}
        with self.service.local.write() as db:
            db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (self.AUTO_KEY, json.dumps(value)))
        self.service.log(admin, "settings", "epgsite_auto", "auto", f"Авто-обновление Stalker после сборки: {'вкл' if on_build else 'выкл'}, "
                         f"выключать источник после обновления: {'да' if auto_off else 'нет'}", None, value)
        return value

    def _kv_get(self, key):
        row = self.service.local.one("SELECT value FROM settings WHERE key=?", (key,))
        try:
            return json.loads(row["value"]) if row else None
        except ValueError:
            return None

    def _kv_put(self, key, value):
        with self.service.local.write() as db:
            db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    def _kv_del(self, key):
        with self.service.local.write() as db:
            db.execute("DELETE FROM settings WHERE key=?", (key,))

    def _light_toggle(self, who, row, on):
        """Включить/выключить источник в Stalker без тяжёлых запросов (то же, что set_enabled, запись в журнал и откат те же)."""
        want = self.on_value() if on else (1 if self.on_value() == 0 else 0)
        before = self.service.db.one("SELECT id, status FROM epg_setting WHERE id=%s", (row["id"],))
        self.service.db.execute("UPDATE epg_setting SET status=%s WHERE id=%s", (want, row["id"]))
        self.service.log(who, "update", "epgtoggle", row["id"], f"Источник ЭПГ {'включён' if on else 'выключен'}: {row['uri']}", {"rows": [before]}, {"status": want})
        self.service.forget()

    def _light_refresh(self, who, row):
        before = self.service.db.one("SELECT id, etag FROM epg_setting WHERE id=%s", (row["id"],))
        self.service.db.execute("UPDATE epg_setting SET etag=NULL WHERE id=%s", (row["id"],))
        self.service.log(who, "update", "epgrefresh", row["id"], f"Перечитать источник ЭПГ: {row['uri']}", {"rows": [before]}, None)
        self.service.forget()

    def pending(self):
        """Источники, которые мы попросили перечитать и ещё не выключили: {id: {...}}."""
        rows = self.service.local.all("SELECT key, value FROM settings WHERE key LIKE 'STALKER_EPG_PEND_%'")
        out = {}
        for r in rows:
            try:
                out[int(r["key"].rsplit("_", 1)[1])] = json.loads(r["value"])
            except (ValueError, TypeError):
                continue
        return out

    def kit_sources(self, slug):
        """Источники Stalker, которые читают набор EPG KIT <slug> (лёгкий запрос к одной таблице)."""
        out = []
        for r in self.service.db.all("SELECT id, uri, status, updated FROM epg_setting"):
            uri = r["uri"] or ""
            if uri.startswith("-"):
                continue
            m = re.search(r"/kit/([^/?#]+?)\.xml(?:\.gz)?(?:[?#]|$)", uri)
            if m and m.group(1) == slug:
                out.append(r)
        return out

    SCHED_TZ = "Europe/Helsinki"     # часовой пояс PHP на сервере Stalker (cron портала считает минуты по нему)
    SCHED_WAIT = 20 * 60             # столько ждём, пока Stalker выполнит запрошенное обновление; потом расписание возвращаем

    def _sched_table(self):
        try:
            return bool(self.service.db.one("SHOW TABLES LIKE 'admin_epg_schedule'"))
        except Exception:  # noqa: BLE001 — нет доступа/таблицы: работаем по-старому (включить + сбросить etag)
            return False

    def _plain(self, row):
        return {k: (v if isinstance(v, (int, float, str, type(None))) else str(v)) for k, v in (row or {}).items()}

    def trigger_stalker(self, who, row, remember=None):
        """Просим собственный планировщик Stalker (cron каждую минуту, run-epg-schedule.php) скачать источник через 2 минуты:
        ставим в admin_epg_schedule ближайшую минуту. Прежнее расписание запоминаем (возвращаем в finish_pending).
        Включать/выключать источник не нужно — планировщик Stalker сам включает его на время загрузки и возвращает статус."""
        sid = int(row["id"])
        at = datetime.now(ZoneInfo(self.SCHED_TZ)) + timedelta(minutes=2)
        minute, bit = at.strftime("%H:%M"), 1 << (at.isoweekday() - 1)
        before = self.service.db.one("SELECT * FROM admin_epg_schedule WHERE source_id=%s", (sid,))
        saved = {"had": True, "run_time": before.get("run_time"), "weekdays": int(before.get("weekdays") or 0)} if before else {"had": False}
        saved = json.loads(json.dumps(saved, default=str))
        if remember:
            remember(saved)
        if before:
            self.service.db.execute("UPDATE admin_epg_schedule SET run_time=%s, weekdays=%s, last_run=NULL WHERE source_id=%s",
                                    (minute, saved["weekdays"] | bit, sid))
        else:
            self.service.db.execute("INSERT INTO admin_epg_schedule (source_id, run_time, weekdays) VALUES (%s,%s,%s)", (sid, minute, bit))
        self.service.log(who, "update", "epgschedule", sid, f"Запуск обновления ЭПГ в Stalker в {minute}: {row['uri']}", None,
                         {"run_time": minute, "before": self._plain(before)})
        self.service.forget()
        return saved

    def restore_schedule(self, who, sid, saved):
        """Возвращаем расписание источника в Stalker таким, каким оно было до нашей просьбы."""
        if not saved:
            return
        if saved.get("had"):
            self.service.db.execute("UPDATE admin_epg_schedule SET run_time=%s, weekdays=%s WHERE source_id=%s",
                                    (saved.get("run_time"), int(saved.get("weekdays") or 0), int(sid)))
        else:
            self.service.db.execute("DELETE FROM admin_epg_schedule WHERE source_id=%s", (int(sid),))
        self.service.log(who, "update", "epgschedule", sid, "Расписание ЭПГ в Stalker возвращено как было", None, saved)
        self.service.forget()

    def sync_pack(self, slug, now):
        """Набор перестроен: включаем его источник в Stalker (если выключен), сбрасываем etag — Stalker скачает файл заново.
        Перед любой записью панель сама снимает копию базы портала (StalkerBackup); не вышло — изменение не выполняется."""
        cfg = self.auto()
        done = []
        for src in self.kit_sources(slug):
            was_on = int(src["status"] or 0) == self.on_value()
            prev = self.pending().get(int(src["id"]))
            if prev and (prev.get("sched") or now - float(prev.get("since") or 0) < self.SCHED_WAIT):
                continue    # прошлую просьбу Stalker ещё не выполнил (старую просьбу без запуска планировщика повторяем)
            if self.has_own_schedule(src["id"]):
                continue    # время задано в самом Stalker — обновит он сам
            sched = None
            if self._sched_table():
                try:
                    def remember(saved, src=src, was_on=was_on, slug=slug):
                        self._kv_put(f"STALKER_EPG_PEND_{int(src['id'])}", {"since": now, "updated": str(src["updated"] or ""), "slug": slug,
                                                                          "was_on": was_on, "auto_off": False, "sched": saved})
                    sched = self.trigger_stalker("авто после сборки", src, remember)
                except Exception:  # noqa: BLE001 — таблицу не удалось изменить: идём старым путём
                    sched = None
            if sched is None:
                if cfg["auto_off"] and not was_on:
                    self._light_toggle("авто после сборки", src, True)
                self._light_refresh("авто после сборки", src)
            self._kv_put(f"STALKER_EPG_PEND_{int(src['id'])}", {"since": now, "updated": str(src["updated"] or ""), "slug": slug, "was_on": was_on,
                                                                "auto_off": cfg["auto_off"] and sched is None, "sched": sched})
            done.append(int(src["id"]))
        return done

    def finish_pending(self, now):
        """Stalker перечитал источник (поле updated изменилось) — выключаем его до следующего обновления (если так настроено)."""
        pend = self.pending()
        if not pend:
            return 0
        done = 0
        for sid, info in pend.items():
            row = self.service.db.one("SELECT id, updated, status, uri FROM epg_setting WHERE id=%s", (sid,))
            if not row:
                self._kv_del(f"STALKER_EPG_PEND_{sid}")
                continue
            if str(row["updated"] or "") == info.get("updated", ""):
                if info.get("sched") and now - float(info.get("since") or now) > self.SCHED_WAIT:
                    self.restore_schedule("авто (не дождались Stalker)", sid, info["sched"])    # Stalker не успел: расписание всё равно возвращаем
                    info["sched"] = None
                    self._kv_put(f"STALKER_EPG_PEND_{sid}", info)
                continue
            if info.get("sched"):
                self.restore_schedule("авто после обновления", sid, info["sched"])
            if info.get("auto_off") and int(row["status"] or 0) == self.on_value():
                self._light_toggle("авто после обновления", row, False)
            self._kv_del(f"STALKER_EPG_PEND_{sid}")
            done += 1
        return done

    def kit_tick(self, now):
        """Раз в минуту: у набора появился новый файл XMLTV → просим Stalker перечитать; Stalker перечитал → выключаем источник."""
        if not self.service.db.configured or not self.write_enabled():
            return 0
        n = self.finish_pending(now)
        if not self.auto()["on_build"] or getattr(self, "kit", None) is None:
            return n
        for pack in self.store.list_packs():
            if not pack.get("enabled"):
                continue
            path = self.kit.xml_path(pack["slug"], False)
            if not path or not path.is_file():
                continue
            mtime = path.stat().st_mtime
            key = f"STALKER_EPG_KITSYNC_{pack['slug']}"
            seen = self._kv_get(key)
            if seen is None:                      # первый запуск: запоминаем, ничего не трогаем
                self._kv_put(key, mtime)
                continue
            if mtime > float(seen) + 1:
                sources = self.kit_sources(pack["slug"])
                if self.sync_pack(pack["slug"], now) or all(self.has_own_schedule(x["id"]) for x in sources):
                    self._kv_put(key, mtime)
                    n += 1
        return n

    # ---------- черновик переноса (хранится в панели, в Stalker не пишется) ----------
    def draft(self, source_id):
        row = self.service.local.one("SELECT value FROM settings WHERE key=?", (f"STALKER_EPG_DRAFT_{int(source_id)}",))
        try:
            return json.loads(row["value"]) if row else None
        except ValueError:
            return None

    def save_draft(self, admin, source_id, draft):
        self.source(source_id)
        draft = {"pack": draft.get("pack"), "prefix": str(draft.get("prefix") or "")[:50], "fmt": "xml" if draft.get("fmt") == "xml" else "gz",
                 "ids": {str(k): str(v)[:100] for k, v in list((draft.get("ids") or {}).items())[:3000] if ID_OK.fullmatch(str(v))},
                 "migrated_at": draft.get("migrated_at"), "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        with self.service.local.write() as db:
            db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (f"STALKER_EPG_DRAFT_{int(source_id)}", json.dumps(draft, ensure_ascii=False)))
        return draft

    def undo_ids(self, before):
        for row in (before or {}).get("rows", []):
            self.service.db.execute("UPDATE itv SET xmltv_id=%s WHERE id=%s", (row["xmltv_id"], row["id"]))

    def undo_toggle(self, before):
        for row in (before or {}).get("rows", []):
            self.service.db.execute("UPDATE epg_setting SET status=%s WHERE id=%s", (row["status"], row["id"]))

    def undo_refresh(self, before):
        for row in (before or {}).get("rows", []):
            self.service.db.execute("UPDATE epg_setting SET etag=%s WHERE id=%s", (row["etag"], row["id"]))

    def undo_source(self, target):
        self.service.db.execute("DELETE FROM epg_setting WHERE id=%s", (int(target),))
