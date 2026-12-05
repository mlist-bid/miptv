import base64
import csv
from contextlib import contextmanager
from datetime import datetime
from io import StringIO
import json
import socket
import sqlite3

from fastapi import HTTPException
import pytest

from miptv import mlist, mlist_probe
from miptv.mlist_api import Bulk, ListRequest
from miptv.mlist_db import Repository, TABLES

# Test-only SQLite mirror of the four legacy tables. As in the dump, login and
# key have a case-insensitive collation and no unique indexes.
SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, data_reg INTEGER NOT NULL DEFAULT 0,
    login TEXT NOT NULL COLLATE NOCASE, fio TEXT NOT NULL DEFAULT 'None', "key" TEXT NOT NULL COLLATE NOCASE,
    time TEXT NOT NULL, device INTEGER NOT NULL DEFAULT 1, email TEXT NOT NULL DEFAULT 'None',
    telegram TEXT NOT NULL DEFAULT 'None', note TEXT NOT NULL DEFAULT 'None', blocked INTEGER NOT NULL DEFAULT 0,
    geo_block TEXT NOT NULL DEFAULT '0', group_hide TEXT NOT NULL DEFAULT '0', DelDeviceOne INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 999);
INSERT INTO categories VALUES (0,'Другие',99),(7,'Sports',1);
CREATE TABLE channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL,
    id_group INTEGER NOT NULL DEFAULT 0, request INTEGER NOT NULL DEFAULT 0, hd INTEGER NOT NULL DEFAULT 0,
    adult INTEGER NOT NULL DEFAULT 0, catchup TEXT NOT NULL DEFAULT 'default',
    catchup_source TEXT NOT NULL DEFAULT 'None', catchup_days INTEGER NOT NULL DEFAULT 0,
    arc_time INTEGER NOT NULL DEFAULT 0, enable_tv_archive INTEGER NOT NULL DEFAULT 0,
    tvg_id TEXT NOT NULL DEFAULT 'None', tvg_logo TEXT NOT NULL DEFAULT 'None', group_logo TEXT NOT NULL DEFAULT 'None',
    hide INTEGER NOT NULL DEFAULT 0, geo_block TEXT NOT NULL DEFAULT '0', add_date INTEGER NOT NULL DEFAULT 0,
    last_mod INTEGER NOT NULL DEFAULT 0, hide_group INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE portals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL DEFAULT 'None',
    name_file TEXT NOT NULL DEFAULT '''None''', s INTEGER NOT NULL DEFAULT 0,
    e INTEGER NOT NULL DEFAULT 0, url TEXT NOT NULL DEFAULT 'None'
);
CREATE TABLE session (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, login TEXT NOT NULL,
    session_id INTEGER NOT NULL, ip TEXT NOT NULL, channel TEXT NOT NULL, country TEXT NOT NULL, agent TEXT NOT NULL
);
"""


@pytest.fixture
def playlists(services, tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"

    @contextmanager
    def connect():
        connection = sqlite3.connect(path, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    with connect() as db:
        db.executescript(SCHEMA)
        for table, columns in TABLES.items():
            assert set(columns) == {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}

    current = datetime(2030, 1, 30, 10, 0, 0)
    monkeypatch.setattr(mlist, "now", lambda: current)
    monkeypatch.setattr(mlist, "time", lambda: int(current.replace(tzinfo=mlist.BERLIN).timestamp()))
    service = services.playlists
    service.repo = Repository(connect, sqlite=True)
    service.configured = True
    return service


def user(service, login="tester", key="A12B34C", end="2030-01-31T18:32:04", **kwargs):
    return service.create("users", {"login": login, "key": key, "time": end, **kwargs}, "operator")


def session(service, row):
    _, row_id = service.repo.run(
        "INSERT INTO session(user_id,login,session_id,ip,channel,country,agent) VALUES(?,?,?,?,?,?,?)",
        (row["id"], row["login"], 1896210000, "192.0.2.2", "News", "DE", "Box"),
    )
    return row_id


def revision(service, table, row_id):
    return service.revision(table, service.repo.get(table, row_id))


def test_legacy_formats_and_filters(playlists):
    created = user(playlists, fio="  A&<>'\"  ", note="  ", geo_block="")
    saved = playlists.repo.get("users", created["id"])
    assert saved["fio"] == "A&amp;&lt;&gt;&#039;&quot;"
    assert created["fio"] == "A&<>'\""
    assert saved["note"] == saved["email"] == saved["telegram"] == "None"
    assert saved["geo_block"] == saved["group_hide"] == "0"
    assert saved["time"] == "2030-01-31 18:32:04"
    assert saved["device"] == saved["DelDeviceOne"] == 1
    assert saved["blocked"] == 0 and type(saved["data_reg"]) is int
    assert playlists.listing("users", ListRequest(q="&<>", status="3"))["total"] == 1
    assert playlists.listing("users", ListRequest(q="_"))["total"] == 0
    assert playlists.listing("users", ListRequest(status="expired"))["total"] == 0
    for bad in ({"fio": "A"}, {"device": 0}, {"fio": "Emoji 📺"}):
        with pytest.raises(HTTPException) as error:
            user(playlists, "second", "XXXXXXX", **bad)
        assert error.value.status_code == 422


def test_uniqueness_and_key_rotation(playlists):
    row = user(playlists)
    for login, key in (("TESTER", "ZZZZZZZ"), ("different", "a12b34c")):
        with pytest.raises(HTTPException) as error:
            user(playlists, login, key)
        assert error.value.status_code == 409
    second = user(playlists, "different", "ZZZZZZZ")
    with pytest.raises(HTTPException) as error:
        playlists.edit("users", second["id"], {"login": "TESTER"},
                       revision(playlists, "users", second["id"]), "operator")
    assert error.value.status_code == 409
    key = playlists.key()
    assert len(key) == 7 and key.isalnum() and key == key.upper()
    updated = playlists.edit("users", row["id"], {"key": key},
                             revision(playlists, "users", row["id"]), "operator")
    assert playlists.link(updated).endswith("/pl/" + key + ".m3u")


def test_channels_serials_and_summary(playlists):
    tv = playlists.create("channels", {"name": "", "url": "https://example.invalid/?a=1&b=2"},
                          "operator")
    channel = playlists.repo.get("channels", tv["id"])
    assert channel["name"] == "Не заполнено" and channel["group_name"] == "Другие"
    assert channel["catchup"] == "default"
    assert all(channel[key] == "None" for key in ("catchup_source", "tvg_id", "tvg_logo", "group_logo"))
    assert all(channel[key] == 0 for key in ("id_group", "hide", "hd", "adult", "enable_tv_archive",
                                            "catchup_days", "arc_time", "request", "hide_group"))
    assert channel["url"].endswith("a=1&amp;b=2")
    assert channel["add_date"] == channel["last_mod"] > 0
    token = revision(playlists, "channels", tv["id"])
    playlists.repo.run("UPDATE channels SET request=20 WHERE id=?", (tv["id"],))
    updated = playlists.edit("channels", tv["id"], {"geo_block": "US", "hide": 1, "catchup": "timeshift"},
                             token, "operator")
    assert updated["request"] == 20
    assert playlists.summary()["hidden"] == 1 and playlists.summary()["top"][0]["request"] == 20
    assert playlists.listing("channels", ListRequest(group="Другие", geo=True, hide=True))["total"] == 1
    assert {g["group_name"]: g["n"] for g in playlists.repo.groups()}["Другие"] == 1
    episode = playlists.create("portals", {"name": "Часть & сериал", "name_file": "test", "s": 1, "e": 2},
                               "operator")
    assert playlists.listing("portals", ListRequest(q="& сериал"))["items"] == [episode]
    assert episode["url"] == "None"


def test_bulk_preview_confirmation_and_stale_rows(playlists):
    first = user(playlists)
    second = user(playlists, "second", "ZG12345", "2029-12-01T00:00")
    ids = [first["id"], second["id"]]
    plan = Bulk(ids=ids, action="extend", value=1)
    preview = playlists.bulk("users", plan, "operator")
    assert [item["after"]["time"] for item in preview["changes"]] == [
        "2030-02-28 18:32:04", "2030-02-28 10:00:00"
    ]
    assert playlists.repo.get("users", first["id"])["time"] == first["time"]
    confirmed = plan.model_copy(update={"token": preview["token"]})
    assert playlists.bulk("users", confirmed, "operator") == {"changed": 2}
    with pytest.raises(HTTPException) as error:
        playlists.bulk("users", confirmed, "operator")
    assert error.value.status_code == 409
    block = Bulk(ids=ids, action="block")
    token = playlists.bulk("users", block, "operator")["token"]
    changed = revision(playlists, "users", second["id"])
    playlists.edit("users", second["id"], {"device": 2}, changed, "operator")
    with pytest.raises(HTTPException) as error:
        playlists.bulk("users", block.model_copy(update={"token": token}), "operator")
    assert error.value.status_code == 409
    assert playlists.summary()["blocked"] == 0
    token = playlists.bulk("users", block, "operator")["token"]
    assert playlists.bulk("users", block.model_copy(update={"token": token}), "operator")["changed"] == 2
    assert playlists.summary()["blocked"] == 2
    for action, value in [("unblock", None), ("device", 3)]:
        spec = Bulk(ids=ids, action=action, value=value)
        preview = playlists.bulk("users", spec, "operator")
        assert playlists.bulk("users", spec.model_copy(update={"token": preview["token"]}), "operator")["changed"] == 2
    assert playlists.summary()["blocked"] == 0


def test_batch_sql_guard_and_channel_groups(playlists):
    first = playlists.create("channels", {"name": "One"}, "operator")
    second = playlists.create("channels", {"name": "Two"}, "operator")
    ids = [first["id"], second["id"]]
    group = Bulk(ids=ids, action="group", value={"id_group": 7})
    preview = playlists.bulk("channels", group, "operator")
    change = group.model_copy(update={"token": preview["token"]})
    assert playlists.bulk("channels", change, "operator") == {"changed": 2}
    assert playlists.summary()["channels"] == 2
    captured = [playlists.repo.get("channels", row_id) for row_id in ids]
    playlists.repo.run("UPDATE channels SET hd=1 WHERE id=?", (second["id"],))
    with pytest.raises(HTTPException) as error:
        playlists.repo.update("channels", [(row, {"hide": 1}) for row in captured])
    assert error.value.status_code == 409
    assert playlists.summary()["hidden"] == 0


def test_audit_and_formula_safe_csv(playlists):
    row = user(playlists, note="=2+2")
    plan = Bulk(ids=[row["id"]], action="csv")
    preview = playlists.bulk("users", plan, "operator")
    output = playlists.bulk("users", plan.model_copy(update={"token": preview["token"]}), "operator")
    reader = csv.DictReader(StringIO(output["csv"].lstrip("\ufeff")))
    exported = next(reader)
    assert exported["note"] == "'=2+2"
    assert exported["key"] == row["key"]
    for entry in playlists.db.all("SELECT * FROM mlist_audit"):
        rendered = entry["before_json"] + entry["after_json"]
        assert row["key"] not in rendered
        assert "=2+2" not in rendered
        audit_row = json.loads(entry["after_json"] if entry["action"] == "create" else entry["before_json"])
        assert audit_row["key"] == row["key"][:2] + "***"


def test_admin_guard_disconnect_delete_and_qr(playlists, authorized):
    row = user(playlists)
    device = session(playlists, row)
    client, headers = authorized
    base = "/api/admin/playlists"
    identity = f"{base}/users/{row['id']}"
    confirmation = {"confirm": row["login"], "revision": revision(playlists, "users", row["id"])}
    client_without_cookie = client.cookies.pop("miptv_admin")
    assert client.get(identity).status_code == 401
    client.cookies.set("miptv_admin", client_without_cookie)
    assert client.post(f"{base}/users/search", json={"q": row["key"]}).status_code == 403
    found = client.post(f"{base}/users/search", json={"q": row["key"]}, headers=headers).json()
    assert found["items"][0]["id"] == row["id"]
    assert client.request("DELETE", identity, json=confirmation).status_code == 403
    assert client.request("DELETE", identity, json=confirmation | {"confirm": "нет"}, headers=headers).status_code == 422
    assert client.get(identity).status_code == 200
    image = client.get(identity + "/qr").json()["image"]
    assert image.startswith("data:image/svg+xml;base64,")
    assert b"<svg" in base64.b64decode(image.split(",")[1])
    assert client.post(identity + "/rotate", json=confirmation, headers=headers).status_code == 200
    assert client.request("DELETE", identity, json=confirmation, headers=headers).status_code == 409
    current = client.get(identity).json()
    assert current["row"]["key"] != row["key"]
    confirmation["revision"] = current["revision"]
    target = f"{base}/session/{device}"
    device_rev = client.get(target).json()["revision"]
    assert client.request("DELETE", target, json=confirmation | {"revision": device_rev}, headers=headers).status_code == 204
    assert client.get(target).status_code == 404
    assert client.request("DELETE", identity, json=confirmation, headers=headers).status_code == 204
    assert client.get(identity).status_code == 404


def test_app_reads_key_blocking_and_expiry_live(playlists, authorized):
    row = user(playlists)
    client, headers = authorized
    saved = client.post("/api/admin/subscribers", json={"login": "app-tester", "access": "playlist",
                        "mlist_user_id": row["id"], "expires": "2029-01-01"}, headers=headers).json()
    login = {"login": "app-tester", "password": saved["password"]}
    bearer = client.post("/api/app/login", json=login).json()["token"]
    auth = {"Authorization": "Bearer " + bearer}
    config = client.get("/api/app/config", headers=auth).json()
    assert config["playlist_url"] == playlists.link(row)
    assert config["expires"] == "2030-01-31"
    playlists.edit("users", row["id"], {"key": "IH54321"}, revision(playlists, "users", row["id"]), "operator")
    assert client.get("/api/app/config", headers=auth).json()["playlist_url"].endswith("/pl/IH54321.m3u")
    playlists.edit("users", row["id"], {"blocked": 1}, revision(playlists, "users", row["id"]), "operator")
    assert client.post("/api/app/login", json=login).status_code == 403
    assert client.get("/api/app/config", headers=auth).status_code == 403
    playlists.edit("users", row["id"], {"blocked": 0, "time": "2030-01-30 09:59:59"},
                   revision(playlists, "users", row["id"]), "operator")
    assert client.get("/api/app/config", headers=auth).status_code == 403


def test_disabled_playlists_keep_admin_available(authorized):
    client, headers = authorized
    assert client.get("/api/admin/playlists/status").json() == {"configured": False}
    assert client.get("/api/admin/playlists/summary").json() is None
    assert client.post("/api/admin/playlists/users/search", json={}, headers=headers).status_code == 503
    assert client.get("/api/admin/channels").status_code == 200


def test_daily_notification_is_deduplicated_and_has_no_keys(playlists, services, monkeypatch):
    row = user(playlists)
    user(playlists, "blocked", "XYZ1234", blocked=1)
    user(playlists, "later", "XYZ1235", "2030-02-08T10:00")
    messages = []
    monkeypatch.setattr(services.config, "get", lambda key: "enabled")
    for at in (datetime(2030, 1, 30, 9, 59), datetime(2030, 1, 30, 10), datetime(2030, 1, 30, 10, 1)):
        playlists.daily_expirations(messages.append, services.config, at)
    assert len(messages) == 1 and row["login"] in messages[0]
    assert "blocked" not in messages[0] and "later" not in messages[0] and row["key"] not in messages[0]


def test_stream_probe_never_connects_to_private_resolution(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
    ])
    def unexpected(*args):
        pytest.fail("opened a socket to a private address")
    monkeypatch.setattr(socket, "socket", unexpected)
    assert mlist_probe.probe("http://stream.invalid/path")["ok"] is False



def test_readonly_repository_blocks_writes():
    import pytest
    from fastapi import HTTPException
    from miptv.mlist_db import Repository
    repo = Repository(lambda: None, readonly=lambda: True)
    with pytest.raises(HTTPException) as err:
        repo.run("UPDATE users SET blocked=1 WHERE id=1")
    assert err.value.status_code == 403


def test_hls_preview_goes_through_server_and_hides_token(playlists, authorized, monkeypatch):
    from miptv import mlist_api
    admin, csrf = authorized
    services = playlists
    # канал создаём напрямую в тестовой общей базе
    with sqlite3.connect(services.config.root / "legacy.db") as db:
        db.execute("INSERT INTO channels(name,url) VALUES('t','http://stream.example/live/index.m3u8')")
        channel = db.execute("SELECT max(id) FROM channels").fetchone()[0]
    services.config.update({"PREVIEW_TOKEN": "SECRET"})
    seen = []

    def fake(url, *a, **k):
        seen.append(url)
        if "m3u8" in url:
            return 200, "application/x-mpegURL", b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\nseg1.ts\nhttp://other.example/x.ts\n'
        return 200, "video/mp2t", b"data"
    monkeypatch.setattr(mlist_api, "fetch", fake)
    answer = admin.get(f"/api/admin/playlists/channels/{channel}/hls")
    assert answer.status_code == 200, answer.text
    assert "SECRET" not in answer.text and "stream.example" in answer.text.replace("%2F", "/") 
    assert seen[0].endswith("index.m3u8?token=SECRET")
    link = [l for l in answer.text.splitlines() if "seg1.ts" in l][0]
    assert admin.get(link).status_code == 200 and seen[-1].endswith("seg1.ts?token=SECRET")
    assert admin.get(f"/api/admin/playlists/channels/{channel}/hls?u=http%3A%2F%2Fother.example%2Fx.ts").status_code == 400


def test_probe_and_fetch_really_talk_http(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = "token=T" in self.path
            self.send_response(200 if ok else 403)
            self.send_header("Content-Length", "7")
            self.end_headers()
            self.wfile.write(b"#EXTM3U")

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(mlist_probe, "public", lambda address: True)
    base = f"http://127.0.0.1:{server.server_port}/live/index.m3u8"
    try:
        assert mlist_probe.probe(mlist_probe.with_token(base, "T")) == {"ok": True, "message": "HTTP 200"}
        denied = mlist_probe.probe(base)
        assert denied["ok"] is False and "403" in denied["message"] and "токен" in denied["message"]
        status, _, body = mlist_probe.fetch(mlist_probe.with_token(base, "T"))
        assert status == 200 and body == b"#EXTM3U"
    finally:
        server.shutdown()


def test_hosts_and_overview_lists_group_by_host(playlists, authorized):
    admin, csrf = authorized
    with sqlite3.connect(playlists.config.root / "legacy.db") as db:
        db.execute("INSERT INTO channels(name,url) VALUES('a','http://h1.example:8555/a/video.m3u8')")
        db.execute("INSERT INTO channels(name,url) VALUES('b','http://h1.example:8555/b/video.m3u8')")
    hosts = admin.get("/api/admin/playlists/channels/hosts").json()
    assert any(item["host"] == "h1.example:8555" and item["channels"] == 2 for item in hosts)
    overview = admin.get("/api/admin/playlists/channels/overview").json()
    assert {item["host"] for item in overview if item["name"] in ("a", "b")} == {"h1.example:8555"}
    assert "token" not in str(overview).lower()


def test_token_only_goes_to_operator_hosts(monkeypatch):
    monkeypatch.setenv("MIPTV_TOKEN_HOSTS", "195.234.6.")
    assert mlist_probe.with_token("http://195.234.6.153:8555/a/video.m3u8", "T").endswith("?token=T")
    assert mlist_probe.with_token("http://other.example/a.m3u8", "T") == "http://other.example/a.m3u8"


def test_place_channel_inside_category(playlists):
    for name in ("a", "b", "c"):
        playlists.repo.run("INSERT INTO channels(name,url,id_group) VALUES(?,?,7)", (name, "http://x/" + name))
    ids = {row["name"]: row["id"] for row in playlists.repo.run("SELECT id,name FROM channels WHERE id_group=7", read=True)}
    playlists.place_channel(ids["c"], "operator", direction="up")
    names = [row["name"] for row in playlists.repo.select("channels", "id_group=7", sort="playlist")]
    assert names == ["a", "c", "b"]
    playlists.place_channel(ids["b"], "operator", position=1)
    names = [row["name"] for row in playlists.repo.select("channels", "id_group=7", sort="playlist")]
    assert names == ["b", "a", "c"] and playlists.channel_position(ids["b"])["position"] == 1
    with pytest.raises(HTTPException):
        playlists.place_channel(ids["b"], "operator", direction="up")


def test_place_channels_bulk(playlists):
    for name in ("a", "b", "c", "d", "e"):
        playlists.repo.run("INSERT INTO channels(name,url,id_group) VALUES(?,?,8)", (name, "http://x/" + name))
    ids = {row["name"]: row["id"] for row in playlists.repo.run("SELECT id,name FROM channels WHERE id_group=8", read=True)}
    names = lambda: [row["name"] for row in playlists.repo.select("channels", "id_group=8", sort="playlist")]
    playlists.place_channels([ids["d"], ids["e"]], "start", "operator")
    assert names() == ["d", "e", "a", "b", "c"]
    playlists.place_channels([ids["d"], ids["a"]], "end", "operator")
    assert names() == ["e", "b", "c", "d", "a"]
    playlists.place_channels([ids["c"], ids["a"]], "at", "operator", position=2)
    assert names() == ["e", "c", "a", "b", "d"]
    with pytest.raises(HTTPException):
        playlists.place_channels([ids["a"]], "at", "operator")


def test_category_crud_and_reorder(playlists):
    created = playlists.category_create("Кино для взрослых", "operator")
    assert created["id"] == 1  # первый свободный номер, как в PHP-админке
    with pytest.raises(HTTPException):
        playlists.category_create("кино для ВЗРОСЛЫХ", "operator")
    playlists.category_rename(created["id"], "Кинозалы", "operator")
    assert playlists.repo.categories()[-1]["name"] == "Кинозалы"
    order = [row["id"] for row in playlists.repo.categories()][::-1]
    playlists.category_reorder(order, "operator")
    assert [row["id"] for row in playlists.repo.categories()] == order
    with pytest.raises(HTTPException):
        playlists.category_reorder([1], "operator")
    playlists.repo.run("INSERT INTO channels(name,url,id_group) VALUES('x','http://x',1)")
    with pytest.raises(HTTPException):
        playlists.category_delete(1, "operator")
    playlists.repo.run("UPDATE channels SET id_group=0 WHERE id_group=1")
    playlists.category_delete(1, "operator")
    assert all(row["id"] != 1 for row in playlists.repo.categories())


def test_moves_write_playlist_order_and_sync_fills_only_empty_categories(playlists):
    playlists.repo.run("UPDATE channels SET id=id WHERE 0") if False else None
    with playlists.repo.connection() as db:
        db.execute("ALTER TABLE channels ADD COLUMN playlist_order INTEGER NULL")
    playlists.repo._porder = None
    for name in ("a", "b", "c"):
        playlists.repo.run("INSERT INTO channels(name,url,id_group) VALUES(?,?,7)", (name, "http://x/" + name))
    for name in ("x", "y"):
        playlists.repo.run("INSERT INTO channels(name,url,id_group,playlist_order) VALUES(?,?,8,?)", (name, "http://x/" + name, 2 if name == "x" else 1))
    ids = {row["name"]: row["id"] for row in playlists.repo.run("SELECT id,name FROM channels", read=True)}
    playlists.place_channel(ids["c"], "operator", direction="up")
    rows = playlists.repo.run("SELECT name, sort_order, playlist_order FROM channels WHERE id_group=7 ORDER BY playlist_order", read=True)
    assert [r["name"] for r in rows] == ["a", "c", "b"] and [r["playlist_order"] for r in rows] == [1, 2, 3] and [r["sort_order"] for r in rows] == [1, 2, 3]
    # порядок, выставленный раньше только в sort_order, переносится; категория, где оператор уже расставил playlist_order, не трогается
    playlists.repo.run("UPDATE channels SET playlist_order=NULL WHERE id_group=7")
    playlists.repo.run("UPDATE channels SET sort_order=0 WHERE id_group=8")
    result = playlists.sync_playlist_order("operator")
    assert result["synced"] == [7] and 8 in result["skipped"]
    rows = playlists.repo.run("SELECT name, playlist_order FROM channels WHERE id_group=7 ORDER BY playlist_order", read=True)
    assert [r["name"] for r in rows] == ["a", "c", "b"]
    assert playlists.repo.run("SELECT name FROM channels WHERE id_group=8 ORDER BY playlist_order", read=True)[0]["name"] == "y"
