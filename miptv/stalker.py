"""Раздел «Сталкер портал»: дополнительная оболочка над порталом Stalker оператора (сервер «Сталкер»).

ПРАВИЛА (владелец, 27.11):
- на сервере «Сталкер» ничего существующего не меняем: ни файлы, ни настройки, ни структуру базы, ни службы;
- действия с абонентами идут через встроенный REST API самого портала (портал сам выполняет свою логику);
- в базу портала панель пишет только НОВЫЕ строки (свои тарифы, пакеты, каналы) и правит/удаляет только то,
  что создала сама (таблица stalker_own); исключение — поля serial/device_id у абонента MIP Player, созданного панелью;
- каждое изменение — в журнал stalker_ops с копией «до», чтобы его можно было откатить кнопкой.
Подключение: туннель службы miptv-stalker на «Операторе» (127.0.0.1:3317 → MySQL портала, 127.0.0.1:3398 → его apache).
"""
from base64 import b64encode
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from hashlib import md5, sha256
import json
import logging
from pathlib import Path
import re
import secrets
from threading import BoundedSemaphore, Lock
from time import time
from urllib import error as urlerror, parse, request as urlrequest

from fastapi import HTTPException

LOG = logging.getLogger("miptv.stalker")
DB_KEYS = ("STALKER_DB_HOST", "STALKER_DB_PORT", "STALKER_DB_USER", "STALKER_DB_PASSWORD", "STALKER_DB_NAME")
API_KEYS = ("STALKER_API_URL", "STALKER_API_HOST", "STALKER_API_LOGIN", "STALKER_API_PASSWORD")
MIP_PREFIX = "4D:49:50"
MIP_MARK = "MIP Player"            # начало комментария абонента в Stalker
KINO_PREFIX = "59:41:49"           # служебные логины кинозалов (как у прежних «TEST Djan Kino»)
KINO_MARK = "Видеоклуб · кинозал miptv"
KINO_TARIFF = "VideoClub"
KINO_START = 51
PANEL_MARK = "создано в панели MIP"
DEFAULT_TARIFF = "Plan_1"
MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
LOGIN = re.compile(r"[0-9A-Za-z_.@+-]{2,64}")
ONLINE = "keep_alive > NOW() - INTERVAL 240 SECOND"   # как в админке портала: watchdog_timeout(120)×2
USER_COLUMNS = ("id", "login", "fname", "mac", "ls", "status", "tariff_plan_id", "expire_billing_date", "created",
                "last_active", "keep_alive", "ip", "stb_type", "version", "comment", "phone", "country",
                "now_playing_type", "now_playing_content", "serial_number", "account_balance", "hw_version")


def identity(mac):
    """Серийный номер и ID устройства по MAC — тот же алгоритм, что в плеере (subscribers.derive_identity)."""
    mac = mac.upper()
    serial = md5(mac.encode()).hexdigest().upper()[:13]
    return {"serial_number": serial, "device_id": sha256(mac.encode()).hexdigest().upper(),
            "device_id2": sha256(serial.encode()).hexdigest().upper()}


def plain(value):
    if isinstance(value, (datetime, date)):
        text = value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
        return None if text.startswith("0000") else text
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if hasattr(value, "is_integer") and not isinstance(value, float):   # Decimal
        return float(value)
    return value


def row_plain(row):
    return {key: plain(value) for key, value in row.items()} if row else row


class StalkerDB:
    def __init__(self, config):
        self.settings = {key: config.env.get(key, "") for key in DB_KEYS}
        self.configured = all(self.settings[k] for k in ("STALKER_DB_USER", "STALKER_DB_PASSWORD", "STALKER_DB_NAME"))
        self.slots = BoundedSemaphore(4)

    @contextmanager
    def connection(self):
        if not self.configured:
            raise HTTPException(503, "Портал Stalker не подключён (запустите run-stalker-setup.bat)")
        if not self.slots.acquire(timeout=5):
            raise HTTPException(503, "База портала занята, повторите")
        connection = None
        try:
            import pymysql
            try:
                connection = pymysql.connect(
                    host=self.settings["STALKER_DB_HOST"] or "127.0.0.1", port=int(self.settings["STALKER_DB_PORT"] or 3317),
                    user=self.settings["STALKER_DB_USER"], password=self.settings["STALKER_DB_PASSWORD"],
                    database=self.settings["STALKER_DB_NAME"], charset="utf8mb4", autocommit=True,
                    connect_timeout=5, read_timeout=20, write_timeout=10, cursorclass=pymysql.cursors.DictCursor)
            except pymysql.MySQLError as error:
                raise HTTPException(503, "Нет связи с базой портала Stalker (служба miptv-stalker на «Операторе»): "
                                    + str(error.args[-1] if error.args else error)[:120]) from None
            yield connection
        finally:
            if connection is not None:
                connection.close()
            self.slots.release()

    def all(self, sql, args=()):
        with self.connection() as c, c.cursor() as cur:
            cur.execute(sql, args)
            return [row_plain(r) for r in cur.fetchall()]

    def one(self, sql, args=()):
        rows = self.all(sql, args)
        return rows[0] if rows else None

    def value(self, sql, args=()):
        row = self.one(sql, args)
        return next(iter(row.values())) if row else None

    def execute(self, sql, args=()):
        with self.connection() as c, c.cursor() as cur:
            cur.execute(sql, args)
            return cur.lastrowid, cur.rowcount


class StalkerAPI:
    """Встроенный REST API v1 портала (через туннель). Портал сам применяет свою логику."""

    def __init__(self, config, opener=None):
        self.settings = {key: config.env.get(key, "") for key in API_KEYS}
        self.configured = all(self.settings[k] for k in ("STALKER_API_URL", "STALKER_API_LOGIN", "STALKER_API_PASSWORD"))
        self.opener = opener or (lambda req: urlrequest.urlopen(req, timeout=20))

    def call(self, method, path, data=None):
        if not self.configured:
            raise HTTPException(503, "API портала Stalker не подключён (запустите run-stalker-setup.bat)")
        url = self.settings["STALKER_API_URL"].rstrip("/") + "/" + path.lstrip("/")
        body = parse.urlencode(data or {}, doseq=True).encode() if data is not None else None
        auth = b64encode((self.settings["STALKER_API_LOGIN"] + ":" + self.settings["STALKER_API_PASSWORD"]).encode()).decode()
        headers = {"Authorization": "Basic " + auth, "Accept": "application/json"}
        if self.settings["STALKER_API_HOST"]:
            headers["Host"] = self.settings["STALKER_API_HOST"]
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urlrequest.Request(url, data=body, method=method, headers=headers)
        try:
            with self.opener(req) as response:
                payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
        except urlerror.HTTPError as error:
            raise HTTPException(502, f"Портал ответил ошибкой {error.code}") from None
        except (urlerror.URLError, TimeoutError, OSError, ValueError) as error:
            raise HTTPException(503, f"Нет связи с API портала: {error}"[:200]) from None
        if payload.get("status") != "OK":
            raise HTTPException(400, "Портал отказал: " + str(payload.get("error") or "неизвестная ошибка"))
        return payload.get("results")


class Stalker:
    def __init__(self, config, database, db_factory=StalkerDB, api_factory=StalkerAPI):
        self.config, self.local = config, database
        self.db, self.api = db_factory(config), api_factory(config)
        self.stats_path = Path(config.root) / "data/stalker-stats.json"
        self.cache, self.cache_lock = {}, Lock()

    @property
    def configured(self):
        return self.db.configured

    # ---------- служебное ----------
    def cached(self, key, seconds, build):
        with self.cache_lock:
            hit = self.cache.get(key)
            if hit and hit[0] > time():
                return hit[1]
        value = build()
        with self.cache_lock:
            self.cache[key] = (time() + seconds, value)
        return value

    def forget(self):
        with self.cache_lock:
            self.cache.clear()

    def log(self, admin, action, kind, target, title, before=None, after=None):
        with self.local.write() as db:
            cur = db.execute("INSERT INTO stalker_ops(at,admin,action,kind,target,title,before_json,after_json) "
                             "VALUES(?,?,?,?,?,?,?,?)", (time(), admin, action, kind, str(target), title,
                                                          json.dumps(before, ensure_ascii=False, default=str),
                                                          json.dumps(after, ensure_ascii=False, default=str)))
            return cur.lastrowid

    def own(self, kind, ref, add=True):
        with self.local.write() as db:
            if add:
                db.execute("INSERT OR IGNORE INTO stalker_own(kind,ref,at) VALUES(?,?,?)", (kind, str(ref), time()))
            else:
                db.execute("DELETE FROM stalker_own WHERE kind=? AND ref=?", (kind, str(ref)))

    def owned(self, kind):
        return {r["ref"] for r in self.local.all("SELECT ref FROM stalker_own WHERE kind=?", (kind,))}

    def require_own(self, kind, ref):
        if str(ref) not in self.owned(kind):
            raise HTTPException(403, "Это создано не нашей панелью — в Stalker оно только для просмотра")

    # ---------- статус ----------
    def status(self):
        result = {"db": self.db.configured, "api": self.api.configured, "db_ok": False, "api_ok": False,
                  "stats_at": None, "error": None}
        stats = self.server_raw()
        result["stats_at"] = stats.get("at") if stats else None
        if self.db.configured:
            try:
                self.db.value("SELECT 1")
                result["db_ok"] = True
            except HTTPException as error:
                result["error"] = error.detail
        if self.api.configured:
            try:
                self.cached("api-ping", 60, lambda: self.api.call("GET", "tariffs"))
                result["api_ok"] = True
            except HTTPException as error:
                result["error"] = result["error"] or error.detail
        return result

    # ---------- справочники ----------
    def tariffs(self):
        def build():
            plans = self.db.all("SELECT id, external_id, name, user_default, days_to_expires FROM tariff_plan ORDER BY id")
            counts = {r["tariff_plan_id"]: r for r in self.db.all(
                f"SELECT tariff_plan_id, COUNT(*) users, SUM(status=0) active, SUM({ONLINE}) online "
                "FROM users GROUP BY tariff_plan_id")}
            links = self.db.all("SELECT plan_id, package_id, optional FROM package_in_plan")
            own = self.owned("tariff")
            for plan in plans:
                c = counts.get(plan["id"], {})
                plan.update(users=int(c.get("users") or 0), active=int(c.get("active") or 0),
                            online=int(c.get("online") or 0), own=str(plan["id"]) in own,
                            packages=[{"id": l["package_id"], "optional": bool(l["optional"])} for l in links
                                      if l["plan_id"] == plan["id"]])
            none = counts.get(0, {})
            return {"plans": plans, "without_plan": int(none.get("users") or 0)}
        return self.cached("tariffs", 30, build)

    def packages(self):
        def build():
            rows = self.db.all("SELECT p.id, p.external_id, p.name, p.type, p.all_services, p.service_type, p.price, "
                               "COUNT(s.id) services FROM services_package p LEFT JOIN service_in_package s "
                               "ON s.package_id=p.id GROUP BY p.id ORDER BY p.id")
            own = self.owned("package")
            for row in rows:
                row["own"] = str(row["id"]) in own
            return rows
        return self.cached("packages", 30, build)

    def genres(self):
        return self.cached("genres", 300, lambda: self.db.all(
            "SELECT g.id, g.title, g.number, COUNT(i.id) channels FROM tv_genre g LEFT JOIN itv i ON i.tv_genre_id=g.id "
            "GROUP BY g.id ORDER BY g.number, g.id"))

    def package_channels(self, package_id):
        package = self.db.one("SELECT id, name, type, all_services FROM services_package WHERE id=%s", (package_id,))
        if not package:
            raise HTTPException(404, "Пакет не найден")
        rows = self.db.all("SELECT i.id, i.number, i.name, i.status, i.tv_genre_id FROM service_in_package s "
                           "JOIN itv i ON i.id=s.service_id WHERE s.package_id=%s AND s.type='tv' ORDER BY i.number LIMIT 3000",
                           (package_id,)) if package["type"] == "tv" else []
        return {"package": package, "channels": rows}

    # ---------- каналы ----------
    def channels(self, q="", genre=None, package=None, status=None, limit=100, offset=0, epg=""):
        where, args = ["1=1"], []
        if q:
            if q.isdigit():
                where.append("(i.number=%s OR i.id=%s)")
                args += [int(q), int(q)]
            else:
                where.append("(i.name LIKE %s OR i.xmltv_id LIKE %s)")
                args += [f"%{q}%", f"%{q}%"]
        if genre:
            where.append("i.tv_genre_id=%s")
            args.append(genre)
        if package:
            where.append("i.id IN (SELECT service_id FROM service_in_package WHERE package_id=%s AND type='tv')")
            args.append(package)
        if status in (0, 1):
            where.append("i.status=%s")
            args.append(status)
        if epg == "-":                       # без ID ЭПГ
            where.append("(i.xmltv_id IS NULL OR i.xmltv_id='')")
        elif epg == "*":                     # с любым ID ЭПГ
            where.append("(i.xmltv_id IS NOT NULL AND i.xmltv_id<>'')")
        elif epg:                            # по префиксу источника (Ital_, albania_ …)
            where.append("LEFT(i.xmltv_id, %s)=%s")
            args += [len(epg), epg]
        sql = " AND ".join(where)
        total = self.db.value(f"SELECT COUNT(*) FROM itv i WHERE {sql}", args)
        rows = self.db.all(f"SELECT i.id, i.number, i.name, i.status, i.tv_genre_id, g.title genre, i.xmltv_id, i.logo, "
                           "i.hd, i.censored, i.enable_tv_archive, i.tv_archive_duration, i.modified, "
                           "(SELECT COUNT(*) FROM ch_links l WHERE l.ch_id=i.id) links, "
                           "(SELECT COUNT(*) FROM users u WHERE u.now_playing_type=1 AND u.now_playing_content=i.name "
                           f"AND u.{ONLINE}) watching "
                           f"FROM itv i LEFT JOIN tv_genre g ON g.id=i.tv_genre_id WHERE {sql} "
                           "ORDER BY i.number LIMIT %s OFFSET %s", args + [limit, offset])
        own = self.owned("channel")
        for row in rows:
            row["own"] = str(row["id"]) in own
        return {"total": int(total or 0), "rows": rows}

    def channel(self, channel_id):
        row = self.db.one("SELECT * FROM itv WHERE id=%s", (channel_id,))
        if not row:
            raise HTTPException(404, "Канал не найден")
        row["links"] = self.db.all("SELECT id, priority, url, status, use_http_tmp_link, flussonic_tmp_link, "
                                   "nginx_secure_link, user_agent_filter FROM ch_links WHERE ch_id=%s ORDER BY priority",
                                   (channel_id,))
        row["packages"] = self.db.all("SELECT p.id, p.name FROM service_in_package s JOIN services_package p "
                                      "ON p.id=s.package_id WHERE s.service_id=%s AND s.type='tv'", (str(channel_id),))
        row["own"] = str(channel_id) in self.owned("channel")
        return row

    def create_channel(self, admin, data):
        if self.db.value("SELECT COUNT(*) FROM itv WHERE number=%s", (data["number"],)):
            raise HTTPException(409, f"Номер {data['number']} уже занят другим каналом")
        if self.db.value("SELECT COUNT(*) FROM itv WHERE name=%s", (data["name"],)):
            raise HTTPException(409, "Канал с таким названием уже есть")
        cmd = data["url"]
        channel_id, _ = self.db.execute(
            "INSERT INTO itv(name, number, cmd, tv_genre_id, xmltv_id, logo, status, hd, censored, base_ch, "
            "enable_tv_archive, tv_archive_duration, descr, modified) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())",
            (data["name"], data["number"], cmd, data["genre"], data["xmltv_id"], data["logo"], 1 if data["enabled"] else 0,
             1 if data["hd"] else 0, 1 if data["censored"] else 0, 0, 1 if data["archive"] else 0,
             data["archive_hours"] or None, data["descr"] or None))
        link_id, _ = self.db.execute(
            "INSERT INTO ch_links(ch_id, priority, url, status, use_http_tmp_link, user_agent_filter, monitoring_url, changed) "
            "VALUES(%s,0,%s,1,0,'','',NOW())", (channel_id, cmd))
        package_rows = []
        for package_id in data["packages"]:
            row_id, _ = self.db.execute("INSERT INTO service_in_package(service_id, package_id, type, options, modified) "
                                        "VALUES(%s,%s,'tv','',NOW())", (str(channel_id), package_id))
            package_rows.append(row_id)
        self.own("channel", channel_id)
        self.forget()
        after = {"itv": channel_id, "ch_links": [link_id], "service_in_package": package_rows}
        self.log(admin, "create", "channel", channel_id, f"Канал «{data['name']}» (№{data['number']})", None, after)
        return self.channel(channel_id)

    def update_channel(self, admin, channel_id, data):
        before = self.channel(channel_id)
        if data.get("links") is not None:
            data["links"] = [dict(l) for l in data["links"]]
            enabled = [l for l in data["links"] if l.get("url") and l.get("status", True)]
            data["url"] = (enabled or data["links"] or [{"url": data["url"]}])[0]["url"] or data["url"]
        self.db.execute("UPDATE itv SET name=%s, number=%s, cmd=%s, tv_genre_id=%s, xmltv_id=%s, logo=%s, status=%s, hd=%s, "
                        "censored=%s, enable_tv_archive=%s, tv_archive_duration=%s, descr=%s, modified=NOW() WHERE id=%s",
                        (data["name"], data["number"], data["url"], data["genre"], data["xmltv_id"], data["logo"],
                         1 if data["enabled"] else 0, 1 if data["hd"] else 0, 1 if data["censored"] else 0,
                         1 if data["archive"] else 0, data["archive_hours"] or None, data["descr"] or None, channel_id))
        if data.get("number") != before.get("number") and self.db.value(
                "SELECT COUNT(*) FROM itv WHERE number=%s AND id<>%s", (data["number"], channel_id)):
            raise HTTPException(409, f"Номер {data['number']} уже занят другим каналом")
        links = data.get("links")
        if links is None:      # старая форма: одна ссылка — меняем только основную (с наименьшим приоритетом)
            first = before["links"][0]["id"] if before["links"] else None
            links = [{"id": first, "url": data["url"], "status": 1, "priority": 0}] + \
                [dict(l) for l in before["links"][1:]]
        keep = set()
        for index, link in enumerate(links):
            if not (link.get("url") or "").strip():
                continue
            if link.get("id") and any(l["id"] == link["id"] for l in before["links"]):
                self.db.execute("UPDATE ch_links SET url=%s, status=%s, priority=%s, changed=NOW() WHERE id=%s AND ch_id=%s",
                                (link["url"].strip(), 1 if link.get("status", 1) else 0, link.get("priority", index), link["id"], channel_id))
                keep.add(link["id"])
            else:
                new_id, _ = self.db.execute("INSERT INTO ch_links(ch_id, priority, url, status, use_http_tmp_link, user_agent_filter, "
                                            "monitoring_url, changed) VALUES(%s,%s,%s,%s,0,'','',NOW())",
                                            (channel_id, link.get("priority", index), link["url"].strip(), 1 if link.get("status", 1) else 0))
                keep.add(new_id)
        for link in before["links"]:
            if link["id"] not in keep:
                self.db.execute("DELETE FROM ch_links WHERE id=%s AND ch_id=%s", (link["id"], channel_id))
        current = {p["id"] for p in before["packages"]}
        wanted = set(data["packages"])
        for package_id in wanted - current:
            self.db.execute("INSERT INTO service_in_package(service_id, package_id, type, options, modified) "
                            "VALUES(%s,%s,'tv','',NOW())", (str(channel_id), package_id))
        for package_id in current - wanted:
            self.db.execute("DELETE FROM service_in_package WHERE service_id=%s AND package_id=%s AND type='tv'",
                            (str(channel_id), package_id))
        self.forget()
        self.log(admin, "update", "channel", channel_id, f"Канал «{data['name']}» изменён", before, data)
        return self.channel(channel_id)

    def delete_channel(self, admin, channel_id):
        before = self.channel(channel_id)
        before["service_rows"] = self.db.all("SELECT * FROM service_in_package WHERE service_id=%s AND type='tv'",
                                             (str(channel_id),))
        self.db.execute("DELETE FROM service_in_package WHERE service_id=%s AND type='tv'", (str(channel_id),))
        self.db.execute("DELETE FROM ch_links WHERE ch_id=%s", (channel_id,))
        self.db.execute("DELETE FROM itv WHERE id=%s", (channel_id,))
        self.own("channel", channel_id, add=False)
        self.forget()
        self.log(admin, "delete", "channel", channel_id, f"Канал «{before['name']}» удалён", before, None)

    # ---------- тарифы и пакеты (новые) ----------
    def create_tariff(self, admin, data):
        if self.db.value("SELECT COUNT(*) FROM tariff_plan WHERE name=%s OR external_id=%s", (data["name"], data["external_id"])):
            raise HTTPException(409, "Тариф с таким названием или внешним ID уже есть")
        plan_id, _ = self.db.execute("INSERT INTO tariff_plan(external_id, name, user_default, days_to_expires) "
                                     "VALUES(%s,%s,0,%s)", (data["external_id"], data["name"], data["days"]))
        rows = []
        for package_id in data["packages"]:
            row_id, _ = self.db.execute("INSERT INTO package_in_plan(package_id, plan_id, optional, modified) "
                                        "VALUES(%s,%s,%s,NOW())", (package_id, plan_id, 1 if package_id in data["optional"] else 0))
            rows.append(row_id)
        self.own("tariff", plan_id)
        self.forget()
        self.log(admin, "create", "tariff", plan_id, f"Тариф «{data['name']}»", None, {"tariff_plan": plan_id, "package_in_plan": rows})
        return {"id": plan_id}

    def update_tariff(self, admin, plan_id, data):
        before = {"plan": self.db.one("SELECT * FROM tariff_plan WHERE id=%s", (plan_id,)),
                  "links": self.db.all("SELECT * FROM package_in_plan WHERE plan_id=%s", (plan_id,))}
        self.db.execute("UPDATE tariff_plan SET name=%s, external_id=%s, days_to_expires=%s WHERE id=%s",
                        (data["name"], data["external_id"], data["days"], plan_id))
        self.db.execute("DELETE FROM package_in_plan WHERE plan_id=%s", (plan_id,))
        for package_id in data["packages"]:
            self.db.execute("INSERT INTO package_in_plan(package_id, plan_id, optional, modified) VALUES(%s,%s,%s,NOW())",
                            (package_id, plan_id, 1 if package_id in data["optional"] else 0))
        self.forget()
        self.log(admin, "update", "tariff", plan_id, f"Тариф «{data['name']}» изменён", before, data)

    def delete_tariff(self, admin, plan_id):
        users = self.db.value("SELECT COUNT(*) FROM users WHERE tariff_plan_id=%s", (plan_id,))
        if users:
            raise HTTPException(409, f"На тарифе {users} абонентов — сначала переведите их на другой тариф")
        before = {"plan": self.db.one("SELECT * FROM tariff_plan WHERE id=%s", (plan_id,)),
                  "links": self.db.all("SELECT * FROM package_in_plan WHERE plan_id=%s", (plan_id,))}
        self.db.execute("DELETE FROM package_in_plan WHERE plan_id=%s", (plan_id,))
        self.db.execute("DELETE FROM tariff_plan WHERE id=%s", (plan_id,))
        self.own("tariff", plan_id, add=False)
        self.forget()
        self.log(admin, "delete", "tariff", plan_id, f"Тариф «{before['plan']['name']}» удалён", before, None)

    def set_default_tariff(self, admin, plan_id):
        plans = self.db.all("SELECT * FROM tariff_plan")
        if not any(p["id"] == plan_id for p in plans):
            raise HTTPException(404, "Тариф не найден")
        self.db.execute("UPDATE tariff_plan SET user_default=(id=%s)", (plan_id,))
        self.forget()
        name = next(p["name"] for p in plans if p["id"] == plan_id)
        self.log(admin, "update", "tariff_default", plan_id, f"Тариф по умолчанию в Stalker → «{name}»", {"plans": plans}, None)

    def update_package(self, admin, package_id, data):
        package = self.db.one("SELECT * FROM services_package WHERE id=%s", (package_id,))
        if not package:
            raise HTTPException(404, "Пакет не найден")
        before = {"package": package, "services": self.db.all("SELECT * FROM service_in_package WHERE package_id=%s", (package_id,))}
        self.db.execute("UPDATE services_package SET name=%s, external_id=%s, description=%s WHERE id=%s",
                        (data["name"], data["external_id"], data["description"], package_id))
        added = removed = 0
        if package["type"] == "tv" and data.get("channels") is not None:
            current = {str(s["service_id"]) for s in before["services"] if s["type"] == "tv"}
            wanted = {str(c) for c in data["channels"]}
            for channel_id in wanted - current:
                self.db.execute("INSERT INTO service_in_package(service_id, package_id, type, options, modified) "
                                "VALUES(%s,%s,'tv','',NOW())", (channel_id, package_id))
                added += 1
            for channel_id in current - wanted:
                self.db.execute("DELETE FROM service_in_package WHERE package_id=%s AND service_id=%s AND type='tv'",
                                (package_id, channel_id))
                removed += 1
        self.forget()
        self.log(admin, "update", "package", package_id, f"Пакет «{data['name']}»: +{added} / −{removed} каналов", before, None)
        return {"added": added, "removed": removed}

    def package_detail(self, package_id):
        package = self.db.one("SELECT * FROM services_package WHERE id=%s", (package_id,))
        if not package:
            raise HTTPException(404, "Пакет не найден")
        ids = [r["service_id"] for r in self.db.all("SELECT service_id FROM service_in_package WHERE package_id=%s AND type='tv'",
                                                     (package_id,))]
        return {"package": package, "channel_ids": [int(i) for i in ids if str(i).isdigit()]}

    def create_package(self, admin, data):
        if self.db.value("SELECT COUNT(*) FROM services_package WHERE name=%s OR external_id=%s", (data["name"], data["external_id"])):
            raise HTTPException(409, "Пакет с таким названием или внешним ID уже есть")
        package_id, _ = self.db.execute("INSERT INTO services_package(external_id, name, description, type, all_services, "
                                        "service_type, rent_duration, price) VALUES(%s,%s,%s,'tv',0,'periodic',0,0)",
                                        (data["external_id"], data["name"], data["description"]))
        rows = []
        for channel_id in data["channels"]:
            row_id, _ = self.db.execute("INSERT INTO service_in_package(service_id, package_id, type, options, modified) "
                                        "VALUES(%s,%s,'tv','',NOW())", (str(channel_id), package_id))
            rows.append(row_id)
        self.own("package", package_id)
        self.forget()
        self.log(admin, "create", "package", package_id, f"Пакет «{data['name']}» ({len(rows)} каналов)", None,
                 {"services_package": package_id, "service_in_package": rows})
        return {"id": package_id}

    def delete_package(self, admin, package_id):
        if self.db.value("SELECT COUNT(*) FROM package_in_plan WHERE package_id=%s", (package_id,)):
            raise HTTPException(409, "Пакет входит в тариф — сначала уберите его из тарифа")
        before = {"package": self.db.one("SELECT * FROM services_package WHERE id=%s", (package_id,)),
                  "services": self.db.all("SELECT * FROM service_in_package WHERE package_id=%s", (package_id,))}
        self.db.execute("DELETE FROM service_in_package WHERE package_id=%s", (package_id,))
        self.db.execute("DELETE FROM services_package WHERE id=%s", (package_id,))
        self.own("package", package_id, add=False)
        self.forget()
        self.log(admin, "delete", "package", package_id, f"Пакет «{before['package']['name']}» удалён", before, None)

    # ---------- абоненты ----------
    def users(self, q="", scope="", tariff=None, limit=50, offset=0):
        where, args = ["1=1"], []
        q = (q or "").strip()
        if q:
            like = f"%{q}%"
            where.append("(login LIKE %s OR mac LIKE %s OR fname LIKE %s OR comment LIKE %s OR ls LIKE %s OR ip LIKE %s)")
            args += [like, like.upper() if MAC.fullmatch(q.upper()) else like, like, like, like, like]
        if scope == "mip":
            where.append(f"(mac LIKE %s OR comment LIKE %s)")
            args += [MIP_PREFIX + ":%", MIP_MARK + "%"]
        elif scope == "online":
            where.append(ONLINE)
        elif scope == "blocked":
            where.append("status=1")
        elif scope == "expiring":
            where.append("expire_billing_date > NOW() AND expire_billing_date < NOW() + INTERVAL 7 DAY")
        elif scope == "expired":
            where.append("expire_billing_date > '2000-01-01' AND expire_billing_date < NOW()")
        elif scope == "all":
            pass
        elif scope == "kino":
            where.append("(fname LIKE %s OR fname LIKE %s OR comment LIKE %s)")
            args += ["%Djan Kino%", "Кинозал%", KINO_MARK + "%"]
        if tariff is not None:
            where.append("tariff_plan_id=%s")
            args.append(tariff)
        if not q and not scope and tariff is None:  # «Показать всех» — scope=all
            return {"total": None, "rows": [], "hint": "Введите логин, MAC, имя или выберите фильтр"}
        sql = " AND ".join(where)
        total = self.db.value(f"SELECT COUNT(*) FROM users WHERE {sql}", args)
        rows = self.db.all(f"SELECT {', '.join(USER_COLUMNS[:15])}, ({ONLINE}) online FROM users WHERE {sql} "
                           "ORDER BY id DESC LIMIT %s OFFSET %s", args + [limit, offset])
        return {"total": int(total or 0), "rows": [self.user_view(r) for r in rows]}

    def user_view(self, row):
        row = dict(row)
        row["mip"] = (row.get("mac") or "").upper().startswith(MIP_PREFIX) or (row.get("comment") or "").startswith(MIP_MARK)
        row["online"] = bool(row.get("online"))
        row["own"] = str(row["id"]) in self.owned("user")
        return row

    def user(self, user_id):
        row = self.db.one(f"SELECT {', '.join(USER_COLUMNS)}, ({ONLINE}) online FROM users WHERE id=%s", (user_id,))
        if not row:
            raise HTTPException(404, "Абонент не найден")
        row = self.user_view(row)
        row["packages"] = self.db.all("SELECT s.package_id id, p.name FROM user_package_subscription s "
                                      "JOIN services_package p ON p.id=s.package_id WHERE s.user_id=%s", (user_id,))
        row["groups"] = self.db.all("SELECT g.id, g.name FROM stb_in_group s JOIN stb_groups g ON g.id=s.stb_group_id "
                                    "WHERE s.mac=%s", (row["mac"],)) if row.get("mac") else []
        row["history"] = self.local.all("SELECT id, at, admin, action, title, undone FROM stalker_ops "
                                        "WHERE kind='user' AND target=? ORDER BY id DESC LIMIT 20", (str(user_id),))
        return row

    def user_snapshot(self, user_id):
        return {"users": self.db.one("SELECT * FROM users WHERE id=%s", (user_id,)),
                "user_package_subscription": self.db.all("SELECT * FROM user_package_subscription WHERE user_id=%s", (user_id,))}

    def free_mac(self, prefix=MIP_PREFIX):
        for _ in range(64):
            mac = prefix + ":" + secrets.token_bytes(3).hex(":").upper()
            if not self.db.value("SELECT COUNT(*) FROM users WHERE mac=%s", (mac,)):
                return mac
        raise HTTPException(500, "Не удалось подобрать свободный MAC")

    def suggest_login(self):
        for _ in range(32):
            login = "mip" + "".join(secrets.choice("0123456789") for _ in range(7))
            if not self.db.value("SELECT COUNT(*) FROM users WHERE login=%s", (login,)):
                return login
        raise HTTPException(500, "Не удалось подобрать логин")

    def plan_external(self, plan_id):
        plan = self.db.one("SELECT id, external_id, name FROM tariff_plan WHERE id=%s", (plan_id,))
        if not plan:
            raise HTTPException(400, "Нет такого тарифа")
        return plan

    def default_plan(self):
        plan = self.db.one("SELECT id FROM tariff_plan WHERE name=%s", (DEFAULT_TARIFF,))
        return plan["id"] if plan else None

    def create_user(self, admin, data, kind="other"):
        """Новый абонент в портал через его API. kind: mip — абонент приложения MIP Player (MAC 4D:49:50),
        kino — служебный логин кинозала (MAC 59:41:49, тариф VideoClub), other — любое устройство (MAC вводит оператор)."""
        login = data["login"].strip()
        if not LOGIN.fullmatch(login):
            raise HTTPException(400, "Логин: 2–64 символа, латиница, цифры, . _ @ + -")
        if self.db.value("SELECT COUNT(*) FROM users WHERE login=%s", (login,)):
            raise HTTPException(409, "Такой логин уже есть в портале")
        prefix = {"mip": MIP_PREFIX, "kino": KINO_PREFIX}.get(kind)
        mac = (data.get("mac") or "").strip().upper()
        if not mac and prefix:
            mac = self.free_mac(prefix)
        if mac and not MAC.fullmatch(mac):
            raise HTTPException(400, "Некорректный MAC")
        if mac and self.db.value("SELECT COUNT(*) FROM users WHERE mac=%s", (mac,)):
            raise HTTPException(409, "Такой MAC уже есть в портале")
        plan = self.plan_external(data["tariff"])
        stamp = datetime.now().strftime("%d.%m.%Y %H:%M")
        head = {"mip": MIP_MARK, "kino": KINO_MARK}.get(kind)
        note = (data.get("comment") or "").strip()
        comment = " · ".join(x for x in (head, f"{PANEL_MARK} {stamp} ({admin})", note) if x)
        fields = {"login": login, "password": data["password"], "full_name": data.get("name") or login,
                  "tariff_plan": plan["external_id"], "status": 0 if data.get("blocked") else 1, "comment": comment,
                  "account_number": (data.get("account_number") or "").strip() or login}
        if mac:
            fields["stb_mac"] = mac
        if data.get("phone"):
            fields["phone"] = data["phone"]
        if data.get("end_date"):
            fields["end_date"] = data["end_date"]
        self.api.call("POST", "accounts", fields)
        row = self.db.one("SELECT id FROM users WHERE login=%s", (login,))
        if not row:
            raise HTTPException(502, "Портал не создал абонента — проверьте журнал портала")
        ids = identity(mac) if mac and kind in ("mip", "kino") else {}
        if ids:
            self.db.execute("UPDATE users SET serial_number=%s, device_id=%s, device_id2=%s, comment=%s WHERE id=%s",
                            (ids["serial_number"], ids["device_id"], ids["device_id2"], comment, row["id"]))
        else:
            self.db.execute("UPDATE users SET comment=%s WHERE id=%s", (comment, row["id"]))
        self.own("user", row["id"])
        self.forget()
        title = {"mip": "Абонент MIP Player", "kino": "Служебный логин кинозала"}.get(kind, "Абонент")
        self.log(admin, "create", "user", row["id"], f"{title} «{login}» ({mac or 'без MAC'}, {plan['name']})", None,
                 {"login": login, "mac": mac, "tariff": plan["name"], "end_date": data.get("end_date"), "kind": kind})
        return self.user(row["id"]) | {"identity": {"mac": mac, **ids}}

    def plan_by_name(self, name):
        row = self.db.one("SELECT id FROM tariff_plan WHERE name=%s", (name,))
        if not row:
            raise HTTPException(409, f"В портале нет тарифа «{name}»")
        return row["id"]

    def create_kino(self, admin):
        """Служебный логин кинозала: «Кинозал N» (N продолжает нумерацию, не меньше 51), логин kinozalN + 10 случайных
        букв/цифр, пароль = логин, тариф VideoClub, MAC/серийный/ID создаются сразу."""
        names = self.db.all("SELECT fname FROM users WHERE fname LIKE %s OR fname LIKE %s", ("%Djan Kino%", "Кинозал%"))
        numbers = [int(m.group(1)) for r in names for m in [re.search(r"(?:Djan Kino|Кинозал)\s+(\d+)", r["fname"] or "")] if m]
        number = max(numbers + [KINO_START - 1]) + 1
        alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        login = f"kinozal{number}" + "".join(secrets.choice(alphabet) for _ in range(10))
        created = self.create_user(admin, {"login": login, "password": login, "name": f"Кинозал {number}",
                                           "tariff": self.plan_by_name(KINO_TARIFF), "comment": ""}, kind="kino")
        ids = created["identity"]
        return {"number": number, "login": login, "mac": ids["mac"], "serial": ids["serial_number"],
                "device_id": ids["device_id"], "device_id2": ids["device_id2"], "stalker_id": created["id"]}

    def delete_by_login(self, admin, login):
        row = self.db.one("SELECT id FROM users WHERE login=%s", (login,))
        if not row:
            raise HTTPException(404, "В портале нет такого логина")
        self.delete_user(admin, row["id"])
        return {"deleted": login}

    def update_user(self, admin, user_id, data):
        current = self.db.one("SELECT * FROM users WHERE id=%s", (user_id,))
        if not current:
            raise HTTPException(404, "Абонент не найден")
        before = self.user_snapshot(user_id)
        sets, args, notes = [], [], []
        if "tariff" in data and data["tariff"] is not None:
            plan = self.plan_external(data["tariff"])
            self.api_account_update(current, {"tariff_plan": plan["external_id"]})
            notes.append(f"тариф → {plan['name']}")
        if "end_date" in data:
            end = data["end_date"]
            if end:
                self.api_account_update(current, {"end_date": end})
                notes.append(f"срок до {end}")
            else:
                sets.append("expire_billing_date='0000-00-00 00:00:00'")
                notes.append("срок снят")
        if "blocked" in data and data["blocked"] is not None:
            self.api_account_update(current, {"status": 0 if data["blocked"] else 1})
            notes.append("заблокирован" if data["blocked"] else "разблокирован")
        if data.get("password"):
            self.api_account_update(current, {"password": data["password"]})
            notes.append("новый пароль")
        if "name" in data and data["name"] is not None:
            sets.append("fname=%s")
            args.append(data["name"][:64])
            notes.append("имя")
        if "comment" in data and data["comment"] is not None:
            sets.append("comment=%s")
            args.append(data["comment"])
            notes.append("комментарий")
        if "phone" in data and data["phone"] is not None:
            sets.append("phone=%s")
            args.append(data["phone"][:64])
        if sets:
            self.db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=%s", args + [user_id])
        self.forget()
        self.log(admin, "update", "user", user_id, f"«{current['login']}»: " + ", ".join(notes or ["без изменений"]),
                 before, {k: v for k, v in data.items() if k != "password"})
        return self.user(user_id)

    def api_account_update(self, current, fields):
        """Изменение через API портала (портал сам шлёт приставке события блокировки и т. п.)."""
        self.api.call("PUT", "users/" + api_key(current), fields)

    def reset_device(self, admin, user_id):
        before = self.user_snapshot(user_id)
        if not before["users"]:
            raise HTTPException(404, "Абонент не найден")
        self.db.execute("UPDATE users SET serial_number='', device_id='', device_id2='', stb_type='', access_token='' "
                        "WHERE id=%s", (user_id,))
        self.log(admin, "update", "user", user_id, f"«{before['users']['login']}»: отвязано устройство", before, None)
        return self.user(user_id)

    def delete_user(self, admin, user_id):
        before = self.user_snapshot(user_id)
        if not before["users"]:
            raise HTTPException(404, "Абонент не найден")
        self.api.call("DELETE", "users/" + api_key(before["users"]))
        self.own("user", user_id, add=False)
        self.forget()
        self.log(admin, "delete", "user", user_id, f"Абонент «{before['users']['login']}» удалён", before, None)

    # ---------- сообщения ----------
    def send_message(self, admin, target, text, ttl=0, need_confirm=False):
        if target == "all":
            macs = None
        elif target == "online":
            macs = [r["mac"] for r in self.db.all(f"SELECT mac FROM users WHERE {ONLINE} AND mac<>''")]
        elif target.startswith("tariff:"):
            macs = [r["mac"] for r in self.db.all("SELECT mac FROM users WHERE tariff_plan_id=%s AND mac<>''",
                                                  (int(target[7:]),))]
        elif target.startswith("user:"):
            row = self.db.one("SELECT mac FROM users WHERE id=%s", (int(target[5:]),))
            macs = [row["mac"]] if row and row["mac"] else []
        else:
            raise HTTPException(400, "Неизвестные получатели")
        fields = {"event": "send_msg", "msg": text, "need_confirm": 1 if need_confirm else 0}
        if ttl:
            fields["ttl"] = ttl
        if macs is None:
            self.api.call("POST", "send_event", fields)
            sent = "всем"
        else:
            if not macs:
                raise HTTPException(400, "Нет получателей")
            for chunk in range(0, len(macs), 50):
                self.api.call("POST", "send_event/" + ",".join(macs[chunk:chunk + 50]), fields)
            sent = f"{len(macs)} приставкам"
        self.log(admin, "message", "message", target, f"Сообщение {sent}: {text[:80]}", None, {"text": text})
        return {"sent": sent}

    # ---------- откат ----------
    def ops(self, limit=200):
        return self.local.all("SELECT id, at, admin, action, kind, target, title, undone FROM stalker_ops "
                              "ORDER BY id DESC LIMIT ?", (limit,))

    def undo(self, admin, op_id):
        op = self.local.one("SELECT * FROM stalker_ops WHERE id=?", (op_id,))
        if not op:
            raise HTTPException(404, "Запись журнала не найдена")
        if op["undone"]:
            raise HTTPException(409, "Это действие уже откатано")
        before, after = json.loads(op["before_json"] or "null"), json.loads(op["after_json"] or "null")
        kind, action = op["kind"], op["action"]
        if kind == "message":
            raise HTTPException(409, "Отправленное сообщение вернуть нельзя")
        if kind == "user" and action == "create":
            self.delete_user(admin, int(op["target"]))
        elif kind == "user" and action in ("update", "delete"):
            self.restore_user(before, deleted=action == "delete")
        elif kind == "channel" and action == "create":
            self.delete_channel(admin, int(op["target"]))
        elif kind == "channel" and action in ("update", "delete"):
            self.restore_channel(before, action)
        elif kind in ("tariff", "package") and action == "create":
            (self.delete_tariff if kind == "tariff" else self.delete_package)(admin, int(op["target"]))
        elif kind == "tariff" and action in ("update", "delete"):
            self.restore_rows("tariff_plan", [before["plan"]], replace=True)
            self.db.execute("DELETE FROM package_in_plan WHERE plan_id=%s", (before["plan"]["id"],))
            self.restore_rows("package_in_plan", before["links"])
            self.own("tariff", before["plan"]["id"])
        elif kind == "epgids" and action == "update":
            self.epgsite.undo_ids(before)
        elif kind == "epgsrc" and action == "create":
            self.epgsite.undo_source(op["target"])
        elif kind == "epgtoggle":
            self.epgsite.undo_toggle(before)
        elif kind == "epgrefresh":
            self.epgsite.undo_refresh(before)
        elif kind == "genre":
            self.edit.undo_genre(action, op["target"], before)
        elif kind == "chbulk":
            self.edit.undo_bulk(before)
        elif kind == "backup":
            raise HTTPException(409, "Восстановление откатывается восстановлением из другой копии (копия «перед восстановлением» есть в списке)")
        elif kind == "tariff_default":
            for plan in before["plans"]:
                self.db.execute("UPDATE tariff_plan SET user_default=%s WHERE id=%s", (plan["user_default"], plan["id"]))
        elif kind == "package" and action == "update":
            self.restore_rows("services_package", [before["package"]], replace=True)
            self.db.execute("DELETE FROM service_in_package WHERE package_id=%s", (before["package"]["id"],))
            self.restore_rows("service_in_package", before["services"])
        elif kind == "package" and action == "delete":
            self.restore_rows("services_package", [before["package"]])
            self.restore_rows("service_in_package", before["services"])
            self.own("package", before["package"]["id"])
        else:
            raise HTTPException(409, "Это действие откатить нельзя")
        with self.local.write() as db:
            db.execute("UPDATE stalker_ops SET undone=? WHERE id=?", (time(), op_id))
        self.forget()
        self.log(admin, "undo", kind, op["target"], "Откат: " + op["title"], None, {"op": op_id})

    def restore_rows(self, table, rows, replace=False):
        """Вернуть строки из копии «до». replace=True: строка с этим id есть — обновляем её поля (без удаления строки)."""
        if table not in {"users", "user_package_subscription", "tariff_plan", "package_in_plan", "services_package",
                         "service_in_package", "itv", "ch_links", "tv_genre", "epg_setting"}:
            raise HTTPException(400, "Таблица не разрешена")
        for row in rows or []:
            if not row:
                continue
            cols = list(row)
            values = ["0000-00-00 00:00:00" if v is None and c in DATE_ZERO else v for c, v in row.items()]
            exists = replace and self.db.value(f"SELECT COUNT(*) FROM `{table}` WHERE id=%s", (row["id"],))
            if exists:
                pairs = [(c, v) for c, v in zip(cols, values) if c != "id"]
                self.db.execute(f"UPDATE `{table}` SET {', '.join('`' + c + '`=%s' for c, _ in pairs)} WHERE id=%s",
                                [v for _, v in pairs] + [row["id"]])
            else:
                self.db.execute(f"INSERT IGNORE INTO `{table}` ({', '.join('`' + c + '`' for c in cols)}) "
                                f"VALUES ({', '.join(['%s'] * len(cols))})", values)

    def restore_user(self, before, deleted=False):
        """Откат по абоненту. После правки возвращаем только поля, которые меняет панель (живые поля вроде keep_alive
        не трогаем); после удаления — всю строку и подписки на пакеты."""
        users = before.get("users")
        if not users:
            raise HTTPException(409, "Нет копии абонента для отката")
        if deleted:
            if self.db.value("SELECT COUNT(*) FROM `users` WHERE id=%s", (users["id"],)):
                raise HTTPException(409, "Абонент с этим номером уже есть в портале")
            self.restore_rows("users", [users])
            self.restore_rows("user_package_subscription", before.get("user_package_subscription"))
            return
        if not self.db.value("SELECT COUNT(*) FROM `users` WHERE id=%s", (users["id"],)):
            raise HTTPException(409, "Абонента уже нет в портале")
        self.restore_rows("users", [{k: users.get(k) for k in ("id",) + PANEL_USER_FIELDS if k in users}], replace=True)

    def restore_channel(self, before, action):
        channel_id = before["id"]
        itv = {k: v for k, v in before.items() if k not in {"links", "packages", "own", "service_rows"}}
        self.restore_rows("itv", [itv], replace=True)
        self.db.execute("DELETE FROM ch_links WHERE ch_id=%s", (channel_id,))
        for link in before.get("links", []):
            self.db.execute("INSERT INTO ch_links(id, ch_id, priority, url, status, use_http_tmp_link, flussonic_tmp_link, "
                            "nginx_secure_link, user_agent_filter, monitoring_url, changed) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'',NOW())",
                            (link["id"], channel_id, link["priority"], link["url"], link["status"], link["use_http_tmp_link"],
                             link["flussonic_tmp_link"], link["nginx_secure_link"], link["user_agent_filter"]))
        self.db.execute("DELETE FROM service_in_package WHERE service_id=%s AND type='tv'", (str(channel_id),))
        for package in before.get("packages", []):
            self.db.execute("INSERT INTO service_in_package(service_id, package_id, type, options, modified) "
                            "VALUES(%s,%s,'tv','',NOW())", (str(channel_id), package["id"]))
        self.own("channel", channel_id)

    # ---------- статистика портала ----------
    def overview(self):
        def build():
            q = self.db.one
            totals = q(f"SELECT COUNT(*) total, SUM(status=0) active, SUM(status=1) blocked, SUM({ONLINE}) online, "
                       "SUM(keep_alive > NOW() - INTERVAL 10 MINUTE) online10, "
                       "SUM(status=0 AND (expire_billing_date >= NOW() OR expire_billing_date < '2000-01-01')) valid, "
                       "SUM(last_active > NOW() - INTERVAL 1 DAY) day, SUM(last_active > NOW() - INTERVAL 7 DAY) week, "
                       "SUM(last_active > NOW() - INTERVAL 30 DAY) month, "
                       "SUM(expire_billing_date > NOW() AND expire_billing_date < NOW() + INTERVAL 7 DAY) expiring7, "
                       "SUM(expire_billing_date > NOW() AND expire_billing_date < NOW() + INTERVAL 30 DAY) expiring30, "
                       "SUM(expire_billing_date > '2000-01-01' AND expire_billing_date < NOW()) expired, "
                       "SUM(created > NOW() - INTERVAL 1 DAY) new1, SUM(created > NOW() - INTERVAL 7 DAY) new7, "
                       "SUM(created > NOW() - INTERVAL 30 DAY) new30 FROM users")
            mip = q(f"SELECT COUNT(*) total, SUM(status=0) active, SUM({ONLINE}) online FROM users "
                    "WHERE mac LIKE %s OR comment LIKE %s", (MIP_PREFIX + ":%", MIP_MARK + "%"))
            kino = q(f"SELECT COUNT(*) total, SUM({ONLINE}) online FROM users WHERE fname LIKE %s OR fname LIKE %s OR comment LIKE %s",
                     ("%Djan Kino%", "Кинозал%", KINO_MARK + "%"))
            devices = self.db.all(f"SELECT IF(stb_type='', '—', stb_type) name, COUNT(*) total, SUM({ONLINE}) online "
                                  "FROM users GROUP BY name ORDER BY online DESC, total DESC LIMIT 15")
            tariffs = self.db.all(f"SELECT IFNULL(t.name, 'без тарифа') name, COUNT(*) total, SUM(u.status=0) active, "
                                  f"SUM(u.{ONLINE}) online FROM users u LEFT JOIN tariff_plan t ON t.id=u.tariff_plan_id "
                                  "GROUP BY u.tariff_plan_id ORDER BY total DESC")
            watching = self.db.all(f"SELECT now_playing_content name, COUNT(*) viewers FROM users WHERE {ONLINE} "
                                   "AND now_playing_type=1 AND now_playing_content<>'' GROUP BY now_playing_content "
                                   "ORDER BY viewers DESC LIMIT 15")
            video = self.db.all(f"SELECT IF(now_playing_content='', 'фильм (название не передано)', now_playing_content) name, "
                                f"COUNT(*) viewers FROM users WHERE {ONLINE} AND now_playing_type=2 GROUP BY name "
                                "ORDER BY viewers DESC LIMIT 10")
            activity = self.db.all(f"SELECT now_playing_type kind, COUNT(*) n FROM users WHERE {ONLINE} GROUP BY now_playing_type")
            countries = self.db.all(f"SELECT IF(country='', '—', country) name, COUNT(*) total, SUM({ONLINE}) online "
                                    "FROM users GROUP BY name ORDER BY total DESC LIMIT 12")
            versions = self.db.all(f"SELECT IF(hw_version='', '—', hw_version) name, COUNT(*) n FROM users WHERE {ONLINE} "
                                   "GROUP BY name ORDER BY n DESC LIMIT 10")
            days = self.db.all("SELECT DATE(created) day, COUNT(*) n FROM users WHERE created > NOW() - INTERVAL 30 DAY "
                               "GROUP BY day ORDER BY day")
            content = q("SELECT (SELECT COUNT(*) FROM itv) channels, (SELECT COUNT(*) FROM itv WHERE status=1) channels_on, "
                        "(SELECT COUNT(*) FROM video) video, (SELECT COUNT(*) FROM video WHERE accessed=1) video_on, "
                        "(SELECT COUNT(*) FROM tariff_plan) tariffs, (SELECT COUNT(*) FROM services_package) packages, "
                        "(SELECT COUNT(*) FROM media_category) categories, (SELECT COUNT(*) FROM storages) storages")
            num = lambda d: {k: (int(v) if v is not None and not isinstance(v, str) else v) for k, v in (d or {}).items()}
            return {"at": time(), "totals": num(totals), "mip": num(mip), "kino": num(kino),
                    "devices": [num(r) for r in devices], "tariffs": [num(r) for r in tariffs],
                    "watching": [num(r) for r in watching], "video": [num(r) for r in video],
                    "activity": {int(r["kind"] or 0): int(r["n"]) for r in activity},
                    "countries": [num(r) for r in countries], "versions": [num(r) for r in versions],
                    "days": [{"day": r["day"], "n": int(r["n"])} for r in days], "content": num(content),
                    "history": self.history(), "mip_prefix": MIP_PREFIX}
        return self.cached("overview", 20, build)

    def vclub(self):
        def build():
            cats = self.db.all("SELECT c.id, c.category_name name, c.num, COUNT(v.id) films, SUM(v.accessed=1) published, "
                               "MAX(v.added) last_added FROM media_category c LEFT JOIN video v ON v.category_id=c.id "
                               "GROUP BY c.id ORDER BY c.num")
            latest = self.db.all("SELECT id, name, o_name, year, category_id, accessed, added, "
                                 "(series<>'' AND series<>'a:0:{}') is_series FROM video ORDER BY id DESC LIMIT 30")
            top = self.db.all("SELECT id, name, year, count FROM video ORDER BY count DESC LIMIT 15")
            storages = self.db.all("SELECT id, storage_name, storage_ip, status, max_online FROM storages")
            return {"categories": cats, "latest": latest, "top": top, "storages": storages}
        return self.cached("vclub", 60, build)

    def vclub_search(self, q):
        like = f"%{q}%"
        return self.db.all("SELECT id, name, o_name, year, category_id, accessed, added, count, rating_imdb, rating_kinopoisk "
                           "FROM video WHERE name LIKE %s OR o_name LIKE %s ORDER BY id DESC LIMIT 100", (like, like))


    # ---------- расширенная статистика (лёгкие запросы, кэш) ----------
    def popular(self, days=30):
        days = max(1, min(int(days), 90))
        def build():
            top = self.db.all("SELECT p.itv_id id, i.number, i.name, COUNT(*) starts, COUNT(DISTINCT p.uid) viewers "
                              "FROM played_itv p LEFT JOIN itv i ON i.id=p.itv_id "
                              "WHERE p.playtime > NOW() - INTERVAL %s DAY GROUP BY p.itv_id ORDER BY starts DESC LIMIT 30", (days,))
            video = self.db.all("SELECT v.id, v.name, v.year, COUNT(*) starts FROM played_video p JOIN video v ON v.id=p.video_id "
                                "WHERE p.playtime > NOW() - INTERVAL %s DAY GROUP BY p.video_id ORDER BY starts DESC LIMIT 20", (days,))
            hours = self.db.all("SELECT HOUR(playtime) h, COUNT(*) n FROM played_itv WHERE playtime > NOW() - INTERVAL 7 DAY "
                                "GROUP BY h ORDER BY h")
            daily = self.db.all("SELECT DATE(playtime) day, COUNT(*) n, COUNT(DISTINCT uid) viewers FROM played_itv "
                                "WHERE playtime > NOW() - INTERVAL %s DAY GROUP BY day ORDER BY day", (days,))
            online = self.db.all("SELECT UNIX_TIMESTAMP(time) at, users_online FROM users_activity "
                                 "WHERE time > NOW() - INTERVAL %s DAY ORDER BY id", (min(days, 30),))
            points = []
            for row in online[::max(1, len(online) // 400)]:
                try:
                    points.append([int(row["at"]), int(json.loads(row["users_online"]).get("total", 0))])
                except (ValueError, TypeError, AttributeError):
                    pass
            cities = self.db.all(f"SELECT IFNULL(c.name, '—') city, u.country, COUNT(*) total, SUM(u.{ONLINE}) online "
                                 "FROM users u LEFT JOIN cities c ON c.id=u.city_id WHERE u.city_id>0 "
                                 "GROUP BY u.city_id, u.country ORDER BY total DESC LIMIT 25")
            countries = self.db.all(f"SELECT IF(u.country='', '—', u.country) code, IFNULL(n.name, '') name, COUNT(*) total, "
                                    f"SUM(u.{ONLINE}) online FROM users u LEFT JOIN countries n ON n.iso2=u.country "
                                    "GROUP BY u.country ORDER BY total DESC LIMIT 30")
            locale = self.db.all("SELECT user_locale name, COUNT(*) n FROM played_itv WHERE playtime > NOW() - INTERVAL %s DAY "
                                 "GROUP BY user_locale ORDER BY n DESC LIMIT 8", (days,))
            return {"days": days, "channels": top, "video": video, "hours": hours, "daily": daily, "online": points,
                    "cities": cities, "countries": countries, "locale": locale}
        return self.cached(f"popular-{days}", 600, build)

    def kino_stats(self, days=30):
        days = max(1, min(int(days), 90))
        def build():
            channels = self.db.all(f"SELECT i.id, i.number, i.name, i.status, "
                                   f"(SELECT COUNT(*) FROM users u WHERE u.{ONLINE} AND u.now_playing_type=1 "
                                   "AND u.now_playing_content=i.name) watching FROM itv i "
                                   "WHERE i.name LIKE %s OR i.cmd LIKE %s ORDER BY i.number", ("%ShowTime%", "%KinoZal_ShowTime%"))
            ids = [c["id"] for c in channels if "skyshowtime" not in (c["name"] or "").lower()]
            channels = [c for c in channels if c["id"] in ids]
            if not ids:
                return {"days": days, "channels": [], "daily": [], "hours": []}
            marks = ",".join(["%s"] * len(ids))
            counts = {r["itv_id"]: r for r in self.db.all(
                f"SELECT itv_id, COUNT(*) starts, COUNT(DISTINCT uid) viewers, MAX(playtime) last FROM played_itv "
                f"WHERE itv_id IN ({marks}) AND playtime > NOW() - INTERVAL %s DAY GROUP BY itv_id", ids + [days])}
            week = {r["itv_id"]: r["n"] for r in self.db.all(
                f"SELECT itv_id, COUNT(*) n FROM played_itv WHERE itv_id IN ({marks}) AND playtime > NOW() - INTERVAL 7 DAY "
                "GROUP BY itv_id", ids)}
            for c in channels:
                row = counts.get(c["id"], {})
                c.update(starts=int(row.get("starts") or 0), viewers=int(row.get("viewers") or 0), last=row.get("last"),
                         week=int(week.get(c["id"]) or 0))
            channels.sort(key=lambda c: -c["starts"])
            daily = self.db.all(f"SELECT DATE(playtime) day, COUNT(*) n, COUNT(DISTINCT uid) viewers FROM played_itv "
                                f"WHERE itv_id IN ({marks}) AND playtime > NOW() - INTERVAL %s DAY GROUP BY day ORDER BY day", ids + [days])
            hours = self.db.all(f"SELECT HOUR(playtime) h, COUNT(*) n FROM played_itv WHERE itv_id IN ({marks}) "
                                "AND playtime > NOW() - INTERVAL %s DAY GROUP BY h ORDER BY h", ids + [days])
            return {"days": days, "channels": channels, "daily": daily, "hours": hours}
        return self.cached(f"kino-{days}", 300, build)

    def epg(self):
        def build():
            sources = self.db.all("SELECT id, uri, updated, id_prefix, status, lang_code, etag FROM epg_setting ORDER BY updated DESC")
            # каналы считаем по настоящему префиксу источника (VseTV_4_, VseTV_Wild_ — разные), а не по слову до первого «_»;
            # канал относится к самому длинному подходящему префиксу
            prefixes = sorted({(s["id_prefix"] or "") for s in sources if s["id_prefix"]}, key=len, reverse=True)
            used = {p: 0 for p in prefixes}
            for r in self.db.all("SELECT xmltv_id FROM itv WHERE xmltv_id<>''"):
                xid = r["xmltv_id"] or ""
                for p in prefixes:
                    if xid.startswith(p):
                        used[p] += 1
                        break
            for s in sources:
                s["disabled"] = (s["uri"] or "").startswith("-") or bool(s["status"])
                s["uri"] = (s["uri"] or "").lstrip("-")
                s["channels"] = used.get(s["id_prefix"] or "", 0)
                s.pop("etag", None)
            coverage = self.db.one("SELECT COUNT(*) total, SUM(status=1) enabled, SUM(xmltv_id<>'') with_id FROM itv")
            return {"sources": sources, "coverage": {k: int(v or 0) for k, v in (coverage or {}).items()}}
        return self.cached("epg", 600, build)

    def epg_missing(self):
        """Тяжёлая сверка с таблицей epg (миллионы строк) — отдельно от списка источников, страница по ней не ждёт."""
        def build():
            covered = self.db.value("SELECT COUNT(DISTINCT ch_id) FROM epg WHERE time BETWEEN NOW() AND NOW() + INTERVAL 1 DAY")
            missing = self.db.all("SELECT i.id, i.number, i.name, i.xmltv_id FROM itv i WHERE i.status=1 AND i.xmltv_id<>'' "
                                  "AND NOT EXISTS (SELECT 1 FROM epg e WHERE e.ch_id=i.id AND e.time BETWEEN NOW() "
                                  "AND NOW() + INTERVAL 1 DAY) ORDER BY i.number LIMIT 1000")
            return {"covered_now": int(covered or 0), "missing": missing}
        return self.cached("epg-missing", 600, build)

    def epg_channels(self, force=False):
        """Каналы портала с ID ЭПГ и префиксы его источников — только чтение (для сверки с EPG KIT)."""
        if force:
            with self.cache_lock:
                self.cache.pop("epg-ids", None)

        def build():
            prefixes = [(r["id_prefix"] or "") for r in self.db.all("SELECT id_prefix FROM epg_setting")]
            rows = self.db.all("SELECT id, number, name, xmltv_id, status FROM itv WHERE xmltv_id<>''")
            return {"prefixes": sorted({p for p in prefixes if p}), "channels": rows}
        return self.cached("epg-ids", 300, build)

    # ---------- автосообщение о новых каналах (раз в день) ----------
    def news_settings(self):
        rows = {r["key"]: r["value"] for r in self.local.all("SELECT key, value FROM settings WHERE key LIKE 'STALKER_NEWS_%'")}
        return {"enabled": rows.get("STALKER_NEWS_ENABLED") == "1", "hour": int(rows.get("STALKER_NEWS_HOUR") or 18),
                "text": rows.get("STALKER_NEWS_TEXT") or NEWS_TEXT, "last_id": int(rows.get("STALKER_NEWS_LAST_ID") or 0),
                "last_day": rows.get("STALKER_NEWS_LAST_DAY") or "", "last_result": rows.get("STALKER_NEWS_RESULT") or ""}

    def save_news(self, values):
        with self.local.write() as db:
            for key, value in values.items():
                db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           ("STALKER_NEWS_" + key, str(value)))

    def news_update(self, admin, enabled, hour, text):
        current = self.news_settings()
        values = {"ENABLED": "1" if enabled else "0", "HOUR": str(hour), "TEXT": text}
        if enabled and not current["last_id"]:
            values["LAST_ID"] = str(self.db.value("SELECT MAX(id) FROM itv") or 0)   # прежние каналы не объявляем
        self.save_news(values)
        self.log(admin, "settings", "news", "news", "Автосообщение о новых каналах: " + ("включено" if enabled else "выключено"), None, values)
        return self.news_preview()

    def news_preview(self):
        settings = self.news_settings()
        fresh = self.db.all("SELECT id, number, name FROM itv WHERE id>%s AND status=1 ORDER BY number LIMIT 50",
                            (settings["last_id"],)) if settings["last_id"] else []
        return settings | {"pending": fresh}

    def news_tick(self, now=None):
        settings = self.news_settings()
        now = now or datetime.now()
        today = now.strftime("%Y-%m-%d")
        if not settings["enabled"] or now.hour != settings["hour"] or settings["last_day"] == today:
            return None
        fresh = self.db.all("SELECT id, number, name FROM itv WHERE id>%s AND status=1 ORDER BY number LIMIT 30",
                            (settings["last_id"],))
        values = {"LAST_DAY": today}
        if fresh:
            names = ", ".join(f"{c['number']} {re.sub(r'<[^>]+>', '', c['name'])}" for c in fresh[:12])
            more = f" и ещё {len(fresh) - 12}" if len(fresh) > 12 else ""
            text = settings["text"].replace("{channels}", names + more).replace("{count}", str(len(fresh)))
            self.api.call("POST", "send_event", {"event": "send_msg", "msg": text, "ttl": 86400})
            values |= {"LAST_ID": str(max(c["id"] for c in fresh)), "RESULT": f"{today}: объявлено каналов {len(fresh)}"}
            self.log("автосообщение", "message", "message", "all", f"Автосообщение: новые каналы ({len(fresh)})", None, {"text": text})
        else:
            values["RESULT"] = f"{today}: новых каналов нет — сообщение не отправлялось"
        self.save_news(values)
        return values

    # ---------- сервер «Сталкер» ----------
    def server_raw(self):
        try:
            return json.loads(self.stats_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def history(self, hours=24):
        rows = self.local.all("SELECT at, online, cpu, load1, mem_used, rx, tx FROM stalker_samples WHERE at>? ORDER BY at",
                              (int(time()) - hours * 3600,))
        return rows

    def sample(self):
        """Раз в минуту: онлайн портала + нагрузка сервера в свою таблицу (для графиков), хранится 7 дней."""
        stats = self.server_raw() or {}
        online = None
        if self.db.configured:
            try:
                online = int(self.db.value(f"SELECT COUNT(*) FROM users WHERE {ONLINE}") or 0)
            except HTTPException:
                online = None
        mem = stats.get("mem") or {}
        used = (1 - (mem.get("available") or 0) / mem["total"]) * 100 if mem.get("total") else None
        net = stats.get("net") or {}
        rx = sum(v.get("rx", 0) for v in net.values()) if net else None
        tx = sum(v.get("tx", 0) for v in net.values()) if net else None
        fresh = stats.get("at") and time() - stats["at"] < 180
        with self.local.write() as db:
            db.execute("INSERT OR REPLACE INTO stalker_samples(at, online, cpu, load1, mem_used, rx, tx) VALUES(?,?,?,?,?,?,?)",
                       (int(time()) // 60 * 60, online, stats.get("cpu") if fresh else None,
                        (stats.get("load") or [None])[0] if fresh else None, used if fresh else None,
                        rx if fresh else None, tx if fresh else None))
            db.execute("DELETE FROM stalker_samples WHERE at<?", (int(time()) - 7 * 86400,))

    def server(self):
        stats = self.server_raw()
        tables = []
        if self.db.configured:
            try:
                tables = self.cached("tables", 600, lambda: self.db.all(
                    "SELECT table_name name, table_rows `rows`, ROUND((data_length+index_length)/1048576,1) mb, engine "
                    "FROM information_schema.tables WHERE table_schema=DATABASE() ORDER BY (data_length+index_length) DESC LIMIT 15"))
            except HTTPException:
                tables = []
        errors = (stats or {}).get("errors") or {}
        return {"stats": stats, "tables": tables, "history": self.history(24), "advice": advice(stats, tables),
                "explain": {"nginx": explain(errors.get("nginx")), "apache": explain(errors.get("apache"))}}


def api_key(user):
    """Ресурс users API портала ищет абонента по логину или по MAC (код RESTCommandUsers)."""
    key = user.get("login") or user.get("mac")
    if not key:
        raise HTTPException(409, "У абонента нет ни логина, ни MAC — изменить через API нельзя")
    return parse.quote(str(key), safe=":")


PANEL_USER_FIELDS = ("status", "tariff_plan_id", "expire_billing_date", "fname", "comment", "phone", "password",
                     "serial_number", "device_id", "device_id2", "stb_type", "access_token", "login", "mac", "ls")
NEWS_TEXT = "В портал добавлены новые каналы: {channels}. Если их не видно — перезагрузите портал (приставку)."

ERROR_HINTS = (
    (r"upstream timed out", "Портал (apache/PHP) долго не отвечал nginx. Бывает при тяжёлых запросах или перегрузке; если повторяется часто — проверить нагрузку MySQL и php-fpm."),
    (r"Connection refused|connect\(\) failed", "nginx не смог подключиться к apache (порт 98). Если строк много подряд — apache был недоступен; сейчас смотрите «Службы»."),
    (r"client intended to send too large body", "Приставка/клиент прислал слишком большой запрос — обычно безвредно."),
    (r"SSL_do_handshake|SSL routines", "Ошибка защищённого соединения у клиента — обычно старые приставки или сканеры, безвредно."),
    (r"limiting requests|limiting connections", "Сработало ограничение частоты запросов nginx — кто-то шлёт слишком много запросов (бот/сканер)."),
    (r"access forbidden by rule|directory index .* is forbidden", "Запрос к закрытому адресу (админка, служебные папки) с чужого IP — защита сработала, это нормально."),
    (r"open\(\) .* failed \(2: No such file", "Запрошен несуществующий файл (часто логотип канала или постер) — проверить имя файла логотипа в канале."),
    (r"PHP (Fatal|Parse) error", "Ошибка в PHP портала — если повторяется, сообщить тому, кто обслуживает Stalker."),
    (r"PHP (Warning|Notice|Deprecated)", "Предупреждение PHP (старый код портала на PHP 5.6) — обычно не влияет на работу."),
    (r"MySQL server has gone away|Too many connections|Lost connection", "Проблема связи портала с MySQL — проверить нагрузку и число подключений к базе."),
    (r"AH01630|client denied by server configuration", "Apache отклонил запрос по своим правилам доступа — защита, обычно нормально."),
    (r"mod_fcgid|proxy_fcgi|AH01071", "Ошибка связи apache с PHP-FPM — если много, проверить службу php5.6-fpm."),
    (r"script .* not found|File does not exist", "Запрошен несуществующий скрипт/файл — чаще всего сканеры уязвимостей, безвредно."),
)


def explain(lines):
    """Короткие пояснения к последним строкам журналов ошибок (по шаблонам)."""
    found = {}
    for line in lines or []:
        for pattern, hint in ERROR_HINTS:
            if re.search(pattern, line, re.I):
                found.setdefault(hint, 0)
                found[hint] += 1
                break
        else:
            found.setdefault("Прочие записи — прочитайте строку: в ней указан адрес запроса и причина.", 0)
            found["Прочие записи — прочитайте строку: в ней указан адрес запроса и причина."] += 1
    return [{"hint": hint, "count": count} for hint, count in found.items()]


DATE_ZERO = {"now_playing_start", "time_last_play_tv", "time_last_play_video", "last_change_status", "last_start",
             "last_active", "keep_alive", "last_watchdog", "created", "expire_billing_date"}


def advice(stats, tables):
    """Рекомендации по серверу «Сталкер». Только советы — панель сама на сервере ничего не чистит и не меняет."""
    tips = []
    if not stats:
        return [{"level": "warn", "text": "Нет свежей статистики сервера: проверьте службу miptv-stalker на «Операторе»."}]
    if time() - stats.get("at", 0) > 300:
        tips.append({"level": "warn", "text": "Статистика старше 5 минут — служба miptv-stalker, похоже, не может достучаться до «Сталкера»."})
    cores = stats.get("cores") or 1
    load = (stats.get("load") or [0])[0]
    if load > cores * 0.8:
        tips.append({"level": "bad", "text": f"Высокая нагрузка: {load:.1f} при {cores} ядрах."})
    mem = stats.get("mem") or {}
    if mem.get("total") and (mem.get("available") or 0) / mem["total"] < 0.15:
        tips.append({"level": "bad", "text": "Свободной памяти меньше 15%."})
    if mem.get("swap_total") and (1 - (mem.get("swap_free") or 0) / mem["swap_total"]) > 0.2:
        tips.append({"level": "warn", "text": "Используется больше 20% подкачки (swap) — серверу не хватает памяти."})
    for disk in stats.get("disks") or []:
        if disk.get("size") and disk["used"] / disk["size"] > 0.85:
            tips.append({"level": "bad", "text": f"Диск {disk['mount']} заполнен больше чем на 85%."})
    for name, state in (stats.get("services") or {}).items():
        if state not in ("active", "unknown", "inactive") or (state == "inactive" and name in ("nginx", "apache2", "mysql", "php5.6-fpm")):
            tips.append({"level": "bad", "text": f"Служба {name}: {state}. Перезапуск — только вручную оператором."})
    logs = stats.get("logs") or {}
    if (logs.get("apache_access") or 0) > 300 * 1048576:
        tips.append({"level": "info", "text": f"Журнал посещений apache за сутки уже {logs['apache_access'] // 1048576} МБ "
                     "(он ротируется ежедневно). Можно отключить журнал для запросов приставок, если он не нужен."})
    big = {t["name"]: t for t in tables or []}
    if "auths" in big and (big["auths"].get("mb") or 0) > 1000:
        tips.append({"level": "info", "text": f"Таблица входов auths занимает {big['auths']['mb']:.0f} МБ "
                     f"({big['auths']['rows']} строк). Старые записи входов можно чистить в самом Stalker."})
    if "epg" in big and (big["epg"].get("mb") or 0) > 300:
        tips.append({"level": "info", "text": f"Телепрограмма (epg) занимает {big['epg']['mb']:.0f} МБ — проверьте глубину хранения ЭПГ в Stalker."})
    if "events" in big and (big["events"].get("rows") or 0) > 300000:
        tips.append({"level": "info", "text": f"В таблице событий events {big['events']['rows']} строк (в основном update_epg) — "
                     "Stalker чистит их сам по задачам cron; если растёт, проверьте задачу очистки."})
    if (stats.get("errors") or {}).get("nginx") and len(stats["errors"]["nginx"]) >= 10:
        tips.append({"level": "info", "text": "В журнале ошибок nginx много свежих записей — см. «Последние записи»."})
    if not tips:
        tips.append({"level": "good", "text": "Всё в порядке: нагрузка, память, диски и службы в норме."})
    return tips
