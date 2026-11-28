"""Раздел «Сталкер портал»: логика без настоящего портала (база и API портала — подставные)."""
import json

import pytest
from fastapi import HTTPException

from miptv.db import Database
from miptv.stalker import MIP_PREFIX, Stalker, advice, identity


class FakeConfig:
    def __init__(self, root):
        self.root = root
        self.env = {}


class FakeDB:
    """Очень маленькая «база портала»: только то, что трогает панель."""
    configured = True

    def __init__(self):
        self.users = {10: {"id": 10, "login": "old", "mac": "00:1A:79:00:00:01", "status": 0, "tariff_plan_id": 5,
                           "fname": "Старый", "comment": None, "phone": "", "expire_billing_date": None}}
        self.plans = {5: {"id": 5, "external_id": "1", "name": "Plan_1"}, 14: {"id": 14, "external_id": "10", "name": "VideoClub"}}
        self.itv = {1: {"id": 1, "name": "Первый", "number": 1}}
        self.links, self.services, self.next_id = {}, {}, 100
        self.log = []

    def value(self, sql, args=()):
        row = self.one(sql, args)
        return next(iter(row.values())) if row else None

    def one(self, sql, args=()):
        rows = self.all(sql, args)
        return rows[0] if rows else None

    def all(self, sql, args=()):
        self.log.append(sql)
        if sql.startswith("SELECT COUNT(*) FROM users WHERE login="):
            return [{"n": sum(u["login"] == args[0] for u in self.users.values())}]
        if sql.startswith("SELECT COUNT(*) FROM users WHERE mac="):
            return [{"n": sum(u["mac"] == args[0] for u in self.users.values())}]
        if sql.startswith("SELECT id FROM users WHERE login="):
            return [{"id": u["id"]} for u in self.users.values() if u["login"] == args[0]]
        if sql.startswith("SELECT id, external_id, name FROM tariff_plan WHERE id="):
            return [self.plans[args[0]]] if args[0] in self.plans else []
        if sql.startswith("SELECT * FROM users WHERE id="):
            return [dict(self.users[args[0]])] if args[0] in self.users else []
        if sql.startswith("SELECT * FROM user_package_subscription"):
            return []
        if "FROM users WHERE id=%s" in sql:     # карточка абонента
            u = self.users.get(args[0])
            return [dict(u, online=0)] if u else []
        if "FROM user_package_subscription" in sql or "FROM stb_in_group" in sql:
            return []
        if sql.startswith(("SELECT COUNT(*) FROM users WHERE id=", "SELECT COUNT(*) FROM `users` WHERE id=")):
            return [{"n": int(args[0] in self.users)}]
        if sql.startswith("SELECT COUNT(*) FROM itv WHERE number="):
            return [{"n": sum(c["number"] == args[0] for c in self.itv.values())}]
        if sql.startswith("SELECT COUNT(*) FROM itv WHERE name="):
            return [{"n": sum(c["name"] == args[0] for c in self.itv.values())}]
        if sql.startswith("SELECT * FROM itv WHERE id="):
            return [dict(self.itv[args[0]])] if args[0] in self.itv else []
        if "FROM ch_links WHERE ch_id" in sql:
            return [l for l in self.links.values() if l["ch_id"] == args[0]]
        if "FROM service_in_package s JOIN services_package" in sql:
            return [{"id": s["package_id"], "name": "пакет"} for s in self.services.values() if s["service_id"] == args[0]]
        if sql.startswith("SELECT * FROM service_in_package WHERE service_id"):
            return [s for s in self.services.values() if s["service_id"] == args[0]]
        if sql.startswith("SELECT fname FROM users WHERE"):
            return [{"fname": u["fname"]} for u in self.users.values()]
        if sql.startswith("SELECT id FROM tariff_plan WHERE name="):
            return [{"id": p["id"]} for p in self.plans.values() if p["name"] == args[0]]
        if sql.startswith("SELECT MAX(id) FROM itv"):
            return [{"m": max(self.itv)}]
        if sql.startswith("SELECT id, number, name FROM itv WHERE id>"):
            return [dict(c) for k, c in sorted(self.itv.items()) if k > args[0]]
        if sql.startswith("SELECT mac FROM users WHERE"):
            return [{"mac": u["mac"]} for u in self.users.values() if u["mac"]]
        raise AssertionError("неожиданный запрос: " + sql)

    def execute(self, sql, args=()):
        self.log.append(sql)
        if sql.startswith("UPDATE users SET serial_number"):
            self.users[args[-1]].update(serial_number=args[0], comment=args[3])
            return None, 1
        if sql.startswith("UPDATE users SET"):
            user = self.users[args[-1]]
            cols = [part.split("=")[0].strip("` ") for part in sql[len("UPDATE users SET "):sql.index(" WHERE")].split(", ")]
            for col, value in zip(cols, args):
                user[col] = value
            return None, 1
        if sql.startswith("UPDATE `users` SET"):
            user = self.users[args[-1]]
            cols = [part.split("=")[0].strip("` ") for part in sql[len("UPDATE `users` SET "):sql.index(" WHERE")].split(", ")]
            user.update(dict(zip(cols, args)))
            return None, 1
        if sql.startswith("INSERT INTO itv"):
            self.next_id += 1
            self.itv[self.next_id] = {"id": self.next_id, "name": args[0], "number": args[1]}
            return self.next_id, 1
        if sql.startswith("INSERT INTO ch_links"):
            self.next_id += 1
            self.links[self.next_id] = {"id": self.next_id, "ch_id": args[0], "url": args[1]}
            return self.next_id, 1
        if sql.startswith("INSERT INTO service_in_package"):
            self.next_id += 1
            self.services[self.next_id] = {"id": self.next_id, "service_id": args[0], "package_id": args[1]}
            return self.next_id, 1
        if sql.startswith("DELETE FROM service_in_package WHERE service_id"):
            self.services = {k: v for k, v in self.services.items() if v["service_id"] != args[0]}
            return None, 1
        if sql.startswith("DELETE FROM ch_links WHERE ch_id"):
            self.links = {k: v for k, v in self.links.items() if v["ch_id"] != args[0]}
            return None, 1
        if sql.startswith("DELETE FROM itv WHERE id"):
            self.itv.pop(args[0], None)
            return None, 1
        raise AssertionError("неожиданная запись: " + sql)


class FakeAPI:
    configured = True

    def __init__(self, db):
        self.db, self.calls = db, []

    def call(self, method, path, data=None):
        self.calls.append((method, path, data))
        if method == "POST" and path == "accounts":
            new_id = max(self.db.users) + 1
            self.db.users[new_id] = {"id": new_id, "login": data["login"], "mac": data["stb_mac"], "status": 1 - data["status"],
                                     "tariff_plan_id": 5, "fname": data["full_name"], "comment": data["comment"],
                                     "phone": "", "expire_billing_date": None}
        if method == "PUT" and path.startswith("users/"):
            user = next(u for u in self.db.users.values() if u["login"] == path[6:])
            if "status" in data:
                user["status"] = 1 - data["status"]
        if method == "DELETE" and path.startswith("users/"):
            user = next(u for u in self.db.users.values() if u["login"] == path[6:])
            del self.db.users[user["id"]]
        return True


@pytest.fixture
def portal(tmp_path):
    (tmp_path / "data").mkdir()
    local = Database(tmp_path / "data/miptv.db")
    fake = FakeDB()
    service = Stalker(FakeConfig(tmp_path), local, db_factory=lambda cfg: fake, api_factory=lambda cfg: FakeAPI(fake))
    return service, fake


def test_create_mip_user_marks_comment_mac_and_identity(portal):
    service, fake = portal
    created = service.create_user("operator", {"login": "mip1234567", "password": "pass1234", "name": "", "tariff": 5,
                                               "mac": "", "end_date": "2027-01-31", "comment": "тест"}, kind="mip")
    user = fake.users[created["id"]]
    assert user["mac"].startswith(MIP_PREFIX + ":")
    assert user["comment"].startswith("MIP Player · создано в панели MIP") and user["comment"].endswith("тест")
    assert user["serial_number"] == identity(user["mac"])["serial_number"]
    method, path, data = service.api.calls[0]
    assert (method, path) == ("POST", "accounts") and data["tariff_plan"] == "1" and data["end_date"] == "2027-01-31"
    assert data["account_number"] == "mip1234567"
    assert service.ops()[0]["action"] == "create"


def test_duplicate_login_is_refused_before_api(portal):
    service, fake = portal
    with pytest.raises(HTTPException) as error:
        service.create_user("operator", {"login": "old", "password": "pass1234", "tariff": 5})
    assert error.value.status_code == 409 and not service.api.calls


def test_block_goes_through_portal_api_and_can_be_undone(portal):
    service, fake = portal
    service.update_user("operator", 10, {"blocked": True, "comment": "долг"})
    assert ("PUT", "users/old", {"status": 0}) in service.api.calls
    assert fake.users[10]["status"] == 1 and fake.users[10]["comment"] == "долг"
    op = service.ops()[0]
    service.undo("operator", op["id"])
    assert fake.users[10]["status"] == 0 and fake.users[10]["comment"] is None
    with pytest.raises(HTTPException):
        service.undo("operator", op["id"])        # второй раз нельзя


def test_channel_create_undo_and_delete_existing_is_journaled(portal):
    service, fake = portal
    data = {"name": "miptv Комедия", "number": 900, "url": "ffmpeg http://x/1.m3u8", "genre": 4, "xmltv_id": "", "logo": "",
            "enabled": True, "hd": False, "censored": False, "archive": False, "archive_hours": None, "descr": "", "packages": [7]}
    created = service.create_channel("operator", data)
    assert created["own"] and created["packages"] == [{"id": 7, "name": "пакет"}]
    with pytest.raises(HTTPException):
        service.create_channel("operator", data | {"name": "другое"})   # номер занят
    op = next(o for o in service.ops() if o["kind"] == "channel")
    service.undo("operator", op["id"])
    assert created["id"] not in fake.itv and not fake.links and not fake.services
    service.delete_channel("operator", 1)                 # канал портала: удаление разрешено, с копией «до»
    op = service.ops()[0]
    assert 1 not in fake.itv and op["action"] == "delete" and op["kind"] == "channel"


def test_message_to_user_uses_send_event(portal):
    service, fake = portal
    service.send_message("operator", "user:10", "Оплатите", 0, False)
    assert service.api.calls[-1][:2] == ("POST", "send_event/00:1A:79:00:00:01")
    assert service.api.calls[-1][2]["event"] == "send_msg"


def test_advice_flags_load_disk_and_service():
    stats = {"at": 10**10, "cores": 4, "load": [5, 1, 1], "mem": {"total": 100, "available": 50, "swap_total": 0},
             "disks": [{"mount": "/", "size": 100, "used": 90, "free": 10}], "services": {"nginx": "failed"}, "logs": {}}
    texts = " ".join(t["text"] for t in advice(stats, []))
    assert "Высокая нагрузка" in texts and "Диск /" in texts and "nginx" in texts


def test_stalker_section_without_connection(authorized):
    admin, csrf = authorized
    status = admin.get("/api/admin/stalker/status").json()
    assert status["db"] is False and status["db_ok"] is False
    assert admin.get("/api/admin/stalker/overview").status_code == 503
    assert admin.get("/api/admin/stalker/ops").json() == []
    assert admin.get("/admin/static/stalker.js").status_code == 200
    page = admin.get("/admin/").text
    assert 'id="stalker-nav"' in page and "#stalker/users" in page


def test_kino_login_continues_numbering_password_equals_login(portal):
    service, fake = portal
    fake.users[11] = {"id": 11, "login": "x1", "mac": "", "status": 0, "tariff_plan_id": 14, "fname": "TEST Djan Kino 55",
                      "comment": None, "phone": "", "expire_billing_date": None}
    created = service.create_kino("operator")
    assert created["number"] == 56 and created["login"].startswith("kinozal56") and len(created["login"]) == 19
    method, path, data = service.api.calls[-1]
    assert data["password"] == created["login"] and data["tariff_plan"] == "10" and data["full_name"] == "Кинозал 56"
    user = fake.users[created["stalker_id"]]
    assert user["mac"].startswith("59:41:49:") and user["comment"].startswith("Видеоклуб · кинозал miptv")
    assert created["serial"] == identity(created["mac"])["serial_number"]


def test_new_channels_message_once_a_day(portal):
    from datetime import datetime
    service, fake = portal
    service.news_update("operator", True, 18, "Новые каналы: {channels}")
    assert service.news_settings()["last_id"] == 1                      # прежние каналы не объявляются
    fake.itv[5] = {"id": 5, "name": "Новый <b>HD</b>", "number": 777}
    assert service.news_tick(datetime(2026, 11, 28, 17, 0)) is None     # не тот час
    sent = service.news_tick(datetime(2026, 11, 28, 18, 5))
    assert sent["LAST_ID"] == "5" and service.api.calls[-1][2]["msg"] == "Новые каналы: 777 Новый HD"
    assert service.news_tick(datetime(2026, 11, 28, 18, 30)) is None    # второй раз за день — нет


def test_app_subscriber_gets_stalker_logins_and_expiry_sync(services, tmp_path):
    from miptv.linking import Linking
    from miptv.subscribers import SubscriberInput
    fake = FakeDB()
    services.stalker = Stalker(FakeConfig(tmp_path), services.db, db_factory=lambda cfg: fake, api_factory=lambda cfg: FakeAPI(fake))
    services.stalker.default_plan = lambda: 5
    linking = Linking(services.db, services.config, services.subscribers, services.stalker, services.playlists)
    saved = services.subscribers.save(SubscriberInput(login="ivan", access="portal", expires="2027-01-31"))
    result = linking.create_stalker("operator", saved["id"], None, 2)
    assert len(result["created"]) == 2 and all(r["login"].startswith("mipplayer") and r["mac"].startswith("4D:49:50")
                                               for r in result["created"])
    first = result["created"][0]
    calls = [c for c in services.stalker.api.calls if c[1] == "accounts"]
    assert calls[0][2]["password"] == first["login"] and calls[0][2]["end_date"] == "2027-01-31"
    row = services.db.one("SELECT * FROM subscribers WHERE id=?", (saved["id"],))
    assert services.subscribers.identity(row)["mac"] == first["mac"]       # приложение входит первым логином
    services.subscribers.save(SubscriberInput(login="ivan", access="portal", expires="2027-03-01", active=False,
                                              mac=first["mac"], portal_login=first["login"], serial=first["serial"],
                                              device_id=first["device_id"], device_id2=first["device_id2"]), saved["id"])
    notes = linking.sync("operator", saved["id"])
    assert len(notes) == 2
    puts = [c for c in services.stalker.api.calls if c[0] == "PUT"]
    assert {"end_date": "2027-03-01"} in [c[2] for c in puts] and {"status": 0} in [c[2] for c in puts]


def test_remote_film_goes_through_ssh_worker(tmp_path):
    import json as _json
    from base64 import b64decode
    from miptv.media import Media, MediaInfo, worker_paths
    class Cfg:
        root = tmp_path
        def get(self, key, default=""): return default
        def media_env(self): return {}
    cfg = Cfg()
    spawned = []
    media = Media(cfg, spawn=lambda args, **kw: spawned.append(args) or "proc")
    info = MediaInfo(5000, "h264", 1920, 1080, [{"codec": "ac3", "language": "rus", "title": "", "russian": True}], 0, "aac")
    from miptv.media import MediaError
    with pytest.raises(MediaError):                      # ключа сервера эфира нет — честная ошибка, без запуска
        media.film("http://x/1.mkv", info, 0, None, 0, name="c1", remote="stalker")
    key, hosts = worker_paths(cfg, "stalker")
    key.parent.mkdir(parents=True)
    key.write_text("k"); hosts.write_text("h")
    assert media.film("http://x/1.mkv", info, 10, None, 0, name="c1", remote="stalker") == "proc"
    args = spawned[-1]
    assert args[0] == "ssh" and "root@5.9.79.186" in args and args[-1].startswith("film ")
    sent = _json.loads(b64decode(args[-1][5:]))
    assert sent[-1] == "pipe:1" and "http://x/1.mkv" in sent and "-c:v" in sent


def test_move_channels_between_servers(authorized, services):
    admin, csrf = authorized
    with services.db.write() as db:
        db.execute("INSERT INTO channels(id,name,rules,mode) VALUES('k1','Канал 1','{}','film_library')")
    assert admin.post("/api/admin/channels/servers/move", headers=csrf, json={"ids": ["k1"], "server": "stalker"}).status_code == 409
    key = services.config.root / "data/worker/stalker"
    key.mkdir(parents=True)
    (key / "key").write_text("k"); (key / "known_hosts").write_text("h")
    result = admin.post("/api/admin/channels/servers/move", headers=csrf, json={"ids": ["k1"], "server": "stalker"}).json()
    assert result["moved"] == ["k1"]
    servers = admin.get("/api/admin/servers").json()
    assert servers["by_channel"]["k1"] == "stalker" and servers["stalker"]["ready"] is True
