import pytest
import json
from fastapi.testclient import TestClient
from miptv.server import create_app
from miptv.mlist_probe import with_token
from miptv.subscribers import MAC, mac_for_login


def test_with_token_appends_once():
    assert with_token("http://f.example/ch/index.m3u8", "abc") == "http://f.example/ch/index.m3u8?token=abc"
    assert with_token("http://f.example/ch?x=1", "a b") == "http://f.example/ch?x=1&token=a%20b"
    assert with_token("http://f.example/ch?token=old", "new") == "http://f.example/ch?token=old"
    assert with_token("http://f.example/ch", "") == "http://f.example/ch"


def test_mac_by_login_is_stable_and_valid():
    first = mac_for_login("Ivan")
    assert first == mac_for_login(" ivan ")
    assert MAC.fullmatch(first) and first.startswith("59:41:49:")
    assert mac_for_login("ivan", 1) != first


def test_prefix_rewrites_paths_behind_proxy(admin_client):
    client, _ = admin_client
    plain = client.get("/admin/").text
    assert 'href="/admin/static/style.css"' in plain
    behind = client.get("/admin/", headers={"X-Forwarded-Prefix": "/panel"}).text
    assert 'href="/panel/admin/static/style.css"' in behind and '"/admin/static' not in behind
    script = client.get("/admin/static/common.js", headers={"X-Forwarded-Prefix": "/panel"})
    assert script.status_code == 200 and "/panel/api/admin" in script.text
    assert "/evil" not in client.get("/admin/", headers={"X-Forwarded-Prefix": "//evil.example"}).text


def test_subscriber_gets_mac_from_login_and_service_login(authorized):
    admin, csrf = authorized
    saved = admin.post("/api/admin/subscribers", headers=csrf, json={"login": "petya", "access": "portal"})
    assert saved.status_code == 201, saved.text
    row = admin.get("/api/admin/subscribers").json()[0]
    assert row["mac"] == mac_for_login("petya") and row["portal_login"] == "petya"
    assert row["serial"] and row["device_id"] and row["device_id2"]
    devices = '[{"login":"service1","mac":"","serial":"","device_id":"","device_id2":""}]'
    assert admin.put("/api/admin/settings", headers=csrf, json={"SERVICE_DEVICES": devices}).status_code == 422
    assert admin.put("/api/admin/settings", headers=csrf, json={"SERVICE_DEVICES": "[{}]"}).status_code == 200


def test_service_login_connects_with_password_then_stores_only_device(authorized, monkeypatch):
    from miptv import portal
    admin, csrf = authorized
    seen = []
    monkeypatch.setattr(portal.Portal, "authorize", lambda self, login, password: seen.append((login, password, self.device.mac)))
    monkeypatch.setattr(portal.Portal, "verify", lambda self: 31)
    result = admin.post("/api/admin/settings/connect-service-device", headers=csrf, json={"login": "service1", "password": "secret-pass"})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["mac"] == mac_for_login("service1") and body["serial"] and body["device_id"] and body["device_id2"]
    assert seen == [("service1", "secret-pass", body["mac"])]
    device = {k: body[k] for k in ("login", "mac", "serial", "device_id", "device_id2")}
    assert admin.put("/api/admin/settings", headers=csrf, json={"SERVICE_DEVICES": json.dumps([device])}).status_code == 200
    stored = admin.get("/api/admin/settings").json()["SERVICE_DEVICES"]
    assert "secret-pass" not in stored and body["mac"] in stored


def test_system_release_and_controls(authorized):
    admin, csrf = authorized
    info = admin.get("/api/admin/system").json()
    assert info["disk"]["total_gb"] > 0 and "own" in info
    assert admin.post("/api/admin/channels/preset-genres", headers=csrf).status_code == 409
    assert admin.post("/api/admin/channels/control-all/stop", headers=csrf).json() == {"changed": 0}


def test_notices_reach_only_chosen_subscribers(authorized, services):
    from fastapi.testclient import TestClient
    from miptv.server import create_app
    admin, csrf = authorized
    users = {}
    for login, active in (("a1", True), ("b2", True), ("c3", False)):
        users[login] = admin.post("/api/admin/subscribers", headers=csrf,
                                  json={"login": login, "access": "playlist", "active": active}).json()
    app = TestClient(create_app(services=services))

    def notices_for(login):
        token = app.post("/api/app/login", json={"login": login, "password": users[login]["password"]})
        if token.status_code != 200:
            return None
        auth = {"Authorization": "Bearer " + token.json()["token"]}
        return app.get("/api/app/notices?lang=uk", headers=auth).json(), auth

    sent = admin.post("/api/admin/notices", headers=csrf, json={
        "kind": "maintenance", "title_ru": "Тех. работы", "body_ru": "Скоро вернёмся", "title_uk": "Тех. роботи",
        "body_uk": "Скоро повернемось", "audience": "selected", "logins": ["a1"]})
    assert sent.status_code == 201, sent.text
    first, auth = notices_for("a1")
    assert first[0]["title"] == "Тех. роботи"
    assert notices_for("b2")[0] == []
    assert app.post(f"/api/app/notices/{first[0]['id']}/read", headers=auth).status_code == 204
    assert app.get("/api/app/notices", headers=auth).json() == []
    row = admin.get("/api/admin/notices").json()[0]
    assert row["recipients"] == 1 and row["seen"] == 1


def test_language_assets_are_served(admin_client):
    client, _ = admin_client
    assert client.get("/admin/static/i18n.js").status_code == 200
    data = client.get("/admin/static/uk.json").json()
    assert data["exact"]["Настройки"] == "Налаштування" and "Сохранить" in data["exact"]


def test_derive_and_custom_password(authorized):
    admin, csrf = authorized
    derived = admin.post("/api/admin/subscribers/derive", headers=csrf, json={"login": "Vasya"}).json()
    assert derived["mac"].startswith("59:41:49:") and derived["device_id"]
    saved = admin.post("/api/admin/subscribers", headers=csrf, json={"login": "vasya", "access": "portal", "password": "my-pass-1"})
    assert saved.status_code == 201 and saved.json()["password"] == "my-pass-1"



def test_pool_prefers_selected_service_device(services):
    pool = services.pool
    devices = services.config.json("SERVICE_DEVICES", [])
    second = devices[1]["mac"]
    with pool.lease(prefer=second) as client:
        assert client.device.mac == second
    import pytest
    from miptv.portal import PortalError
    with pytest.raises(PortalError):
        with pool.lease(prefer="нет такого"):
            pass


def test_channel_matching_counts_and_static_page(authorized):
    client, headers = authorized
    assert client.get("/admin/static/channels.js").status_code == 200
    body = {"id": "top8", "name": "Лучшее 8+", "min_rating": 8}
    assert client.post("/api/admin/channels", json=body, headers=headers).status_code == 201
    saved = client.get("/api/admin/channels/top8/matching").json()
    preview = client.post("/api/admin/channels/matching", json=body, headers=headers).json()
    assert saved == preview and saved["films"] == 0
    status = [row for row in client.get("/api/admin/channels").json() if row["id"] == "top8"][0]
    assert status["device_mac"] is None and status["rules"]["min_rating"] == 8


def test_epg_snapshot_per_channel_rename_and_pool(authorized):
    client, headers = authorized
    body = {"id": "first", "name": "Первый", "manual_only": True}
    assert client.post("/api/admin/channels", json=body, headers=headers).status_code == 201
    one = client.get("/epg/first.xml")
    assert one.status_code == 200 and b'id="first"' in one.content
    assert client.get("/epg/first.xml.gz").status_code == 200 and client.get("/epg.xml.gz").status_code == 200
    info = client.get("/api/admin/epg/info").json()
    assert info["built_at"] and info["next_at"] > info["built_at"] and "21:00" in info["rule"]
    renamed = client.post("/api/admin/channels/first/rename", json={"new_id": "mine"}, headers=headers)
    assert renamed.status_code == 200 and renamed.json() == {"id": "first", "slug": "mine"}
    assert client.get("/epg/mine.xml").status_code == 200 and b'id="mine"' in client.get("/epg/mine.xml").content
    assert client.get("/epg/first.xml").status_code == 200  # старая ссылка по внутреннему коду не ломается
    assert client.post("/api/admin/channels/first/rename", json={"new_id": "Bad id"}, headers=headers).status_code == 422
    pool = client.get("/api/admin/channels/first/pool").json()
    assert pool == {"total": 0, "items": [], "ordered": False}
    links = client.get("/api/admin/channels/first/links").json()
    assert links["epg_xml"] == "/epg/mine.xml"


def _device(mac, login):
    return {"login": login, "mac": mac, "serial": "S" + login, "device_id": "D" + login, "device_id2": "E" + login}


def test_slug_epg_id_and_mac_exclusivity(authorized):
    client, headers = authorized
    devices = json.dumps([_device("59:41:49:00:00:01", "one"), _device("59:41:49:00:00:02", "two")])
    assert client.put("/api/admin/settings", json={"SERVICE_DEVICES": devices}, headers=headers).status_code == 200
    body = {"id": "genre-16", "name": "Исторический", "manual_only": True, "slug": "history", "epg_id": "hist", "device": "two"}
    assert client.post("/api/admin/channels", json=body, headers=headers).status_code == 201
    row = client.get("/api/admin/channels").json()[0]
    assert row["id"] == "genre-16" and row["slug"] == "history" and row["epg_id"] == "hist"
    xml = client.get("/epg/history.xml").content
    assert b'id="hist"' in xml
    # тот же MAC другому каналу нельзя, даже записанный по MAC вместо логина
    other = {"id": "second", "name": "Второй", "manual_only": True, "device": "59:41:49:00:00:02"}
    taken = client.post("/api/admin/channels", json=other, headers=headers)
    assert taken.status_code == 409 and "Исторический" in taken.json()["detail"]
    assert client.post("/api/admin/channels", json=other | {"device": "one"}, headers=headers).status_code == 409
    assert client.post("/api/admin/channels", json=other | {"device": ""}, headers=headers).status_code == 201
    # идентификатор и EPG-id уникальны, а редактировать канал со своим же MAC можно
    clash = client.post("/api/admin/channels", json={"id": "third", "name": "Т", "manual_only": True, "slug": "hist"}, headers=headers)
    assert clash.status_code == 409
    again = client.put("/api/admin/channels/genre-16", json=body | {"name": "История"}, headers=headers)
    assert again.status_code == 200
    # смена идентификатора на ходу не требует остановки и не трогает внутренний код
    assert client.post("/api/admin/channels/genre-16/rename", json={"new_id": "istoriya"}, headers=headers).json()["slug"] == "istoriya"
    state = {item["mac"]: item for item in client.get("/api/admin/settings/devices-status").json()}
    assert state["59:41:49:00:00:02"]["channels"][0]["name"] == "История"


def test_viewers_playlist_and_live_token(authorized, services):
    client, headers = authorized
    secret = "s" * 32
    client.put("/api/admin/settings", json={"LIVE_SECRET": secret, "LIVE_IPS": "10.9.9.9", "PUBLIC_URL": "https://panel.example"}, headers=headers)
    channel = {"id": "kino", "name": "Кино", "manual_only": True, "slug": "kinozal", "epg_id": "kino-tv"}
    client.post("/api/admin/channels", json=channel, headers=headers)
    client.post("/api/admin/channels/kino/control/stop", headers=headers)
    with services.db.write() as conn:
        conn.execute("UPDATE channels SET desired=1 WHERE id='kino'")
    made = client.post("/api/admin/viewers", json={"name": "Иван"}, headers=headers)
    token = made.json()["token"]
    anon = TestClient(create_app(services=services), client=("203.0.113.5", 40000))
    text = anon.get(f"/playlist/{token}.m3u").text
    assert 'url-tvg="https://panel.example/epg.xml.gz"' in text and 'tvg-id="kino-tv"' in text
    assert f"https://panel.example/live/{token}/kinozal/index.m3u8" in text
    output = services.config.root / "hls" / "kino"
    output.mkdir(parents=True, exist_ok=True)
    (output / "index.m3u8").write_text("#EXTM3U\n", encoding="ascii")
    # зритель ходит не из сети Flussonic и по адресу-идентификатору
    assert anon.get(f"/live/{token}/kinozal/index.m3u8").status_code == 200
    assert anon.get(f"/live/{secret}/kinozal/index.m3u8").status_code == 404  # общий секрет — только из разрешённых сетей
    stats = client.get("/api/admin/viewers").json()
    assert stats["stats"]["watching"] == 1 and stats["items"][0]["last_channel"] == "kinozal"
    # выключили токен — доступа нет, остальные не затронуты
    viewer_id = made.json()["id"]
    assert client.put(f"/api/admin/viewers/{viewer_id}", json={"active": False}, headers=headers).status_code == 200
    assert anon.get(f"/live/{token}/kinozal/index.m3u8").status_code == 404
    assert anon.get(f"/playlist/{token}.m3u").status_code == 404
    mine = client.get("/api/admin/playlist.m3u")
    assert mine.status_code == 200 and f"/live/{secret}/kinozal/" in mine.text


def test_channel_without_pinned_mac_is_not_assigned_even_if_device_has_no_login(authorized):
    client, headers = authorized
    devices = json.dumps([_device("59:41:49:00:00:01", "")])
    assert client.put("/api/admin/settings", json={"SERVICE_DEVICES": devices}, headers=headers).status_code == 200
    for name in ("a", "b"):
        assert client.post("/api/admin/channels", json={"id": name, "name": name, "manual_only": True}, headers=headers).status_code == 201
    state = client.get("/api/admin/settings/devices-status").json()[0]
    assert state["channels"] == [] and state["using"] == []
    pinned = {"id": "c", "name": "c", "manual_only": True, "device": "59:41:49:00:00:01"}
    assert client.post("/api/admin/channels", json=pinned, headers=headers).status_code == 201
    assert [c["id"] for c in client.get("/api/admin/settings/devices-status").json()[0]["channels"]] == ["c"]


def test_viewer_connection_limit(authorized, services):
    client, headers = authorized
    client.put("/api/admin/settings", json={"LIVE_SECRET": "s" * 32}, headers=headers)
    client.post("/api/admin/channels", json={"id": "k", "name": "K", "manual_only": True}, headers=headers)
    out = services.config.root / "hls" / "k"
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.m3u8").write_text("#EXTM3U\n", encoding="ascii")
    made = client.post("/api/admin/viewers", json={"name": "Один", "max_connections": 1}, headers=headers).json()
    one = TestClient(create_app(services=services), client=("203.0.113.1", 1))
    two = TestClient(create_app(services=services), client=("203.0.113.2", 1))
    url = f"/live/{made['token']}/k/index.m3u8"
    assert one.get(url).status_code == 200 and one.get(url).status_code == 200
    assert two.get(url).status_code == 403
    assert client.put(f"/api/admin/viewers/{made['id']}", json={"max_connections": 2}, headers=headers).status_code == 200
    assert two.get(url).status_code == 200
    assert client.get("/api/admin/viewers").json()["items"][0]["connections"] == 2


def test_channel_categories_keep_ukrainian_out_of_world_cinema(authorized, services):
    client, headers = authorized
    with services.db.write() as conn:
        for index, category in enumerate(("Мировое кино", "Украинское кино")):
            conn.execute("INSERT INTO films(portal_id,title,original_title,year,minutes,cmd,hd,category,added,folded_title) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)", (str(index), f"Ф{index}", "", 2020, 90, "x", 1, category, 1, f"ф{index}"))
        conn.execute("INSERT INTO genres(name) VALUES('Драма')")
        conn.execute("INSERT INTO film_genres SELECT f.id,g.id FROM films f,genres g")
    legacy = {"id": "legacy", "name": "Старый"}
    assert client.post("/api/admin/channels", json=legacy, headers=headers).status_code == 201
    ukr = {"id": "ukr", "name": "Укр", "categories": ["Украинское кино"]}
    assert client.post("/api/admin/channels", json=ukr, headers=headers).status_code == 201
    allc = {"id": "everything", "name": "Все", "categories": []}
    assert client.post("/api/admin/channels", json=allc, headers=headers).status_code == 201
    count = lambda cid: client.get(f"/api/admin/channels/{cid}/matching").json()["films"]
    assert (count("legacy"), count("ukr"), count("everything")) == (1, 1, 2)
    made = client.post("/api/admin/channels/preset-genres", json={"category": "Украинское кино"}, headers=headers).json()
    assert made["created"] == 1
    ids = [c["id"] for c in client.get("/api/admin/channels").json()]
    assert any(i.startswith("c") and "-genre-" in i for i in ids)
    assert client.post("/api/admin/channels/preset-category", json={"category": "Украинское кино"}, headers=headers).json()["created"] == 1
    assert client.post("/api/admin/channels/preset-genres", json={"category": "Нет такой"}, headers=headers).status_code == 409
    info = client.get("/api/admin/catalog/info").json()["categories"]
    assert {c["name"] for c in info} == {"Мировое кино", "Украинское кино"}


def test_scan_role_is_first_mac_by_default_and_visible(authorized):
    client, headers = authorized
    devices = json.dumps([_device("59:41:49:00:00:01", "one"), _device("59:41:49:00:00:02", "two")])
    assert client.put("/api/admin/settings", json={"SERVICE_DEVICES": devices}, headers=headers).status_code == 200
    state = client.get("/api/admin/settings/devices-status").json()
    assert [item["scan"] for item in state] == [True, False]
    assert client.put("/api/admin/settings", json={"SCAN_DEVICE": "59:41:49:00:00:02"}, headers=headers).status_code == 200
    state = client.get("/api/admin/settings/devices-status").json()
    assert [item["scan"] for item in state] == [False, True]


def test_scan_mac_cannot_be_pinned_to_channel(authorized):
    client, headers = authorized
    devices = json.dumps([_device("59:41:49:00:00:01", "one"), _device("59:41:49:00:00:02", "two")])
    assert client.put("/api/admin/settings", json={"SERVICE_DEVICES": devices}, headers=headers).status_code == 200
    body = {"id": "x", "name": "x", "manual_only": True, "device": "59:41:49:00:00:01"}
    assert client.post("/api/admin/channels", json=body, headers=headers).status_code == 409
    body["device"] = "59:41:49:00:00:02"
    assert client.post("/api/admin/channels", json=body, headers=headers).status_code == 201


def test_health_reports_version(authorized):
    client, _ = authorized
    data = client.get("/api/health").json()
    assert data["status"] == "ok" and data["version"] == "1.174.21"


def test_channel_identifier_is_normalized_and_errors_are_specific(authorized):
    client, headers = authorized
    body = {"id": "x", "name": "Фантастика МИП ТВ", "manual_only": True, "slug": " Fantastika MIP "}
    made = client.post("/api/admin/channels", json=body, headers=headers)
    assert made.status_code == 201
    assert client.get("/api/admin/channels").json()[0]["slug"] == "fantastika-mip"
    bad = client.post("/api/admin/channels", json=body | {"id": "y", "slug": "Фантастика"}, headers=headers)
    assert bad.status_code == 422 and "латиниц" in bad.json()["detail"]
    rating = client.post("/api/admin/channels", json=body | {"id": "z", "slug": "z", "min_rating": 11}, headers=headers)
    assert rating.status_code == 422 and "Рейтинг от" in rating.json()["detail"]


def test_check_single_service_device(authorized, monkeypatch):
    client, headers = authorized
    client.put("/api/admin/settings", json={"PORTAL_URL": "http://portal.invalid/c/"}, headers=headers)
    from miptv.portal import Portal, PortalError
    identity = {"mac": "59:41:49:00:00:09", "serial": "S", "device_id": "D", "device_id2": "E"}
    monkeypatch.setattr(Portal, "verify", lambda self: 12)
    ok = client.post("/api/admin/settings/test-service-device", json=identity, headers=headers).json()
    assert ok["ok"] and "Доступ есть" in ok["message"]
    def refuse(self):
        raise PortalError("User not exist")
    monkeypatch.setattr(Portal, "verify", refuse)
    no = client.post("/api/admin/settings/test-service-device", json=identity, headers=headers).json()
    assert not no["ok"] and no["message"].startswith("Доступа нет")


def test_epg_info_per_channel_and_day_logs(authorized, services):
    client, headers = authorized
    body = {"id": "daily", "name": "Сутки", "manual_only": True}
    assert client.post("/api/admin/channels", json=body, headers=headers).status_code == 201
    rebuilt = client.post("/api/admin/epg/rebuild", headers=headers).json()
    assert rebuilt["all_at"] and rebuilt["channels"]["daily"] and rebuilt["error"] is None
    from time import time as now
    with services.db.write() as db:
        db.execute("INSERT INTO channel_log(channel,at,message) VALUES('daily',?,?)", (now() - 60, "В эфире «Фильм» · 1024x424 h264"))
        db.execute("INSERT INTO channel_log(channel,at,message) VALUES('daily',?,?)", (now() - 90000, "вчерашнее"))
    rows = client.get("/api/admin/logs/day", headers=headers).json()
    assert [r["message"] for r in rows] == ["В эфире «Фильм» · 1024x424 h264"] and rows[0]["name"] == "Сутки"
    assert client.get("/api/admin/logs/day?channel_id=nope", headers=headers).json() == []


def test_logs_search_by_film_and_problems(authorized, services):
    client, headers = authorized
    client.post("/api/admin/channels", json={"id": "j", "name": "Ж", "manual_only": True}, headers=headers)
    from time import time as now
    with services.db.write() as db:
        for age, text in ((60, "В эфире «Стражи Галактики»"), (120, "Пропуск «Поле»: ffmpeg завершился с кодом 183"),
                          (180, "HLS-мультиплексор завершился"), (200000, "старое")):
            db.execute("INSERT INTO channel_log(channel,at,message) VALUES('j',?,?)", (now() - age, text))
    rows = client.get("/api/admin/logs/search", headers=headers).json()
    assert [r["kind"] for r in rows] == ["info", "problem", "restart"]
    assert [r["message"] for r in client.get("/api/admin/logs/search?q=Стражи", headers=headers).json()] == ["В эфире «Стражи Галактики»"]
    assert [r["kind"] for r in client.get("/api/admin/logs/search?problems=true", headers=headers).json()] == ["problem"]
    assert client.get("/api/admin/logs/search?q=%25", headers=headers).json() == []
    assert len(client.get("/api/admin/logs/search?hours=72", headers=headers).json()) == 4


def test_unpinned_lease_does_not_steal_pinned_mac(services):
    import pytest
    from miptv.portal import NoFreeDevice, PortalDown
    devices = services.config.json("SERVICE_DEVICES", [])
    first, second = devices[0]["mac"].casefold(), devices[1]["mac"].casefold()
    with services.db.write() as conn:
        conn.execute("INSERT INTO channels(id,name,rules,mode,position,desired) VALUES('fixed','Fixed',?,'auto',1,1)",
                     (json.dumps({"device": second}),))
        conn.execute("INSERT INTO channels(id,name,rules,mode,position,desired) VALUES('free','Free','{}','auto',2,1)")
    pool = services.pool
    # канал «авто» берёт только первый MAC, второй закреплён за «fixed»
    with pool.lease(owner="free", timeout=0) as client:
        assert client.device.mac.casefold() == first
        with pytest.raises(NoFreeDevice):
            with pool.lease(owner="free2", timeout=0):
                pass
    # закреплённый канал свой MAC получает всегда
    with pool.lease(owner="fixed", prefer=second, timeout=0) as client:
        assert client.device.mac.casefold() == second
    assert issubclass(NoFreeDevice, PortalDown)


def test_pin_channel_to_mac_endpoint(authorized):
    client, headers = authorized
    devices = json.dumps([_device("59:41:49:00:00:01", "one"), _device("59:41:49:00:00:02", "two"), _device("59:41:49:00:00:03", "three")])
    assert client.put("/api/admin/settings", json={"SERVICE_DEVICES": devices}, headers=headers).status_code == 200
    for name in ("a", "b"):
        assert client.post("/api/admin/channels", json={"id": name, "name": name, "manual_only": True}, headers=headers).status_code == 201
    ok = client.post("/api/admin/channels/a/pin", json={"device": "59:41:49:00:00:02"}, headers=headers)
    assert ok.status_code == 200
    assert client.get("/api/admin/channels").json()[0]["rules"]["device"] == "59:41:49:00:00:02"
    # чужой MAC, MAC сканера и несуществующий — отказ
    assert client.post("/api/admin/channels/b/pin", json={"device": "two"}, headers=headers).status_code == 409
    assert client.post("/api/admin/channels/b/pin", json={"device": "59:41:49:00:00:01"}, headers=headers).status_code == 409
    assert client.post("/api/admin/channels/b/pin", json={"device": "нет"}, headers=headers).status_code == 422
    # снять закрепление
    assert client.post("/api/admin/channels/a/pin", json={"device": ""}, headers=headers).status_code == 200
    assert client.get("/api/admin/settings/devices-status").json()[1]["channels"] == []


def test_many_service_devices_and_bad_setting_do_not_block_startup():
    import json
    from miptv.admin import validate_settings
    devices = [{"login": f"mac{i}", "mac": "00:1A:79:%02X:%02X:%02X" % (i // 65536, i // 256 % 256, i % 256), "serial": "S" * 32,
                "device_id": "D" * 64, "device_id2": "E" * 64} for i in range(120)]
    value = json.dumps(devices)
    assert len(value) > 12000
    validate_settings({"SERVICE_DEVICES": value})
    import pytest
    with pytest.raises(ValueError):
        validate_settings({"PAYMENT_MESSAGE": "x" * 12001})


def test_admin_scripts_parse_as_modules():
    """Админка грузит скрипты как ES-модули: синтаксическая ошибка в любом ломает всю панель (пустая страница)."""
    import shutil, subprocess, tempfile
    from pathlib import Path
    import miptv.admin as admin_package
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node не установлен")
    for script in sorted((Path(admin_package.__file__).parent / "static").glob("*.js")):
        if script.name.endswith(".min.js"):
            continue
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "module.mjs"
            copy.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
            done = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True)
            assert done.returncode == 0, f"{script.name}: {done.stderr[:400]}"


def test_drafts_roundtrip(authorized):
    admin, csrf = authorized
    assert admin.get("/api/admin/drafts/franchise").json()["data"] == ""
    assert admin.put("/api/admin/drafts/franchise", headers=csrf, json={"data": "[1,2]"}).status_code == 200
    assert admin.get("/api/admin/drafts/franchise").json()["data"] == "[1,2]"
    assert admin.get("/api/admin/drafts/BAD NAME").status_code in (404, 422)


def test_new_subscriber_draft_login_equals_password(authorized):
    admin, csrf = authorized
    draft = admin.get("/api/admin/subscribers/draft").json()
    assert draft["login"] == draft["password"] and draft["login"].isdigit() and len(draft["login"]) == 8
    assert draft["portal_url"] and draft["playlist_base"].endswith("/pl/") and draft["connections"] == 3
    saved = admin.post("/api/admin/subscribers", headers=csrf, json={
        "login": draft["login"], "password": draft["password"], "access": "portal"}).json()
    assert saved["login"] == draft["login"] and saved["password"] == draft["password"]
    assert admin.get("/api/admin/subscribers/draft").json()["login"] != draft["login"]


def test_playlist_digit_key():
    from miptv.mlist import Playlists
    fake = Playlists.__new__(Playlists)
    fake.repo = type("R", (), {"count": lambda *a: 0})()
    key = fake.key(digits=True)
    assert key.isdigit() and len(key) == 12


def test_app_news_keeps_every_version(authorized, monkeypatch):
    import miptv.admin as admin_module
    admin, _ = authorized
    current = {"release": {"version": "1.0", "date": "2026-11-28", "notes": "Добавлено\n- вход", "tv": "t", "phone": "p"}, "beta": None}
    monkeypatch.setattr(admin_module, "app_release", lambda repo: current)
    first = admin.get("/api/admin/app-news").json()
    assert first["release"]["version"] == "1.0" and [r["version"] for r in first["history"]] == ["1.0"]
    current["release"] = {"version": "1.0.1", "date": "2026-11-29", "notes": "Исправлено", "tv": "t", "phone": "p"}
    second = admin.get("/api/admin/app-news").json()
    assert {r["version"] for r in second["history"]} == {"1.0", "1.0.1"}


def test_feedback_from_app_reaches_admin(authorized, services):
    from fastapi.testclient import TestClient
    from miptv.server import create_app
    admin, csrf = authorized
    made = admin.post("/api/admin/subscribers", headers=csrf, json={"login": "f1", "access": "playlist", "active": True}).json()
    app = TestClient(create_app(services=services))
    token = app.post("/api/app/login", json={"login": "f1", "password": made["password"], "device": "TV box"}).json()["token"]
    auth = {"Authorization": "Bearer " + token}
    assert app.post("/api/app/feedback", headers=auth, json={"kind": "bogus", "text": "x"}).status_code == 422
    assert app.post("/api/app/feedback", headers=auth, json={"kind": "channel"}).status_code == 422
    sent = app.post("/api/app/feedback", headers=auth, json={"kind": "channel", "target": "Первый", "text": "нет звука", "version": "1.0.3"})
    assert sent.status_code == 201, sent.text
    assert app.post("/api/app/feedback", json={"kind": "other", "text": "x"}).status_code == 401
    data = admin.get("/api/admin/feedback").json()
    assert data["new"] == 1 and data["items"][0]["login"] == "f1" and data["items"][0]["kind_name"] == "Не работает канал"
    assert data["items"][0]["device"] == "TV box"
    row = data["items"][0]["id"]
    assert admin.post(f"/api/admin/feedback/{row}/status", headers=csrf, json={"status": "done"}).status_code == 200
    assert admin.get("/api/admin/feedback?status=new").json()["items"] == []
    assert admin.delete(f"/api/admin/feedback/{row}", headers=csrf).status_code == 204


def test_error_log_from_app_reaches_admin(authorized, services):
    from fastapi.testclient import TestClient
    from miptv.server import create_app
    admin, csrf = authorized
    made = admin.post("/api/admin/subscribers", headers=csrf, json={"login": "l1", "access": "both", "active": True}).json()
    app = TestClient(create_app(services=services))
    token = app.post("/api/app/login", json={"login": "l1", "password": made["password"], "device": "VS KM6"}).json()["token"]
    auth = {"Authorization": "Bearer " + token}
    assert app.post("/api/app/logs", json={"report": "x"}).status_code == 401
    assert app.post("/api/app/logs", headers=auth, json={"report": ""}).status_code == 422
    sent = app.post("/api/app/logs", headers=auth, json={"report": "miptv Diagnostic Report\nline", "version": "1.0.4"})
    assert sent.status_code == 201, sent.text
    data = admin.get("/api/admin/logs").json()
    assert data["new"] == 1 and data["items"][0]["login"] == "l1" and "report" not in data["items"][0]
    row = data["items"][0]["id"]
    assert admin.get(f"/api/admin/logs/{row}").json()["report"].startswith("miptv Diagnostic Report")
    assert admin.post(f"/api/admin/logs/{row}/status", headers=csrf, json={"status": "done"}).status_code == 200
    assert admin.get("/api/admin/logs?status=new").json()["items"] == []
    assert admin.delete(f"/api/admin/logs/{row}", headers=csrf).status_code == 204


def test_app_favorites_travel_between_devices(authorized, services):
    from fastapi.testclient import TestClient
    from miptv.server import create_app
    admin, csrf = authorized
    made = admin.post("/api/admin/subscribers", headers=csrf, json={"login": "fav1", "access": "playlist", "active": True}).json()
    app = TestClient(create_app(services=services))

    def sign_in(device):
        token = app.post("/api/app/login", json={"login": "fav1", "password": made["password"], "device": device}).json()["token"]
        return {"Authorization": "Bearer " + token}

    tv, phone = sign_in("TV"), sign_in("Phone")
    assert app.get("/api/app/favorites", headers=tv).json() == []
    assert app.get("/api/app/favorites").status_code == 401
    first = app.put("/api/app/favorites/fav_a1", headers=tv, json={"baseRev": 0, "data": {"items": [{"name": "Первый"}]}})
    assert first.status_code == 200 and first.json()["rev"] == 1
    seen = app.get("/api/app/favorites", headers=phone).json()
    assert seen == [{"id": "fav_a1", "rev": 1, "data": {"items": [{"name": "Первый"}]}}]
    # устаревшая ревизия — конфликт, в ответе текущая запись
    stale = app.put("/api/app/favorites/fav_a1", headers=phone, json={"baseRev": 0, "data": {"items": []}})
    assert stale.status_code == 409 and stale.json()["current"]["rev"] == 1
    ok = app.put("/api/app/favorites/fav_a1", headers=phone, json={"baseRev": 1, "data": {"items": [{"name": "Первый"}, {"name": "Второй"}]}})
    assert ok.json()["rev"] == 2
    assert app.put("/api/app/favorites/bad key!", headers=tv, json={"baseRev": 0, "data": {}}).status_code == 422


def test_problem_report_brings_log_and_links_subscriber(authorized, services):
    from fastapi.testclient import TestClient
    from miptv.server import create_app
    admin, csrf = authorized
    made = admin.post("/api/admin/subscribers", headers=csrf, json={"login": "fl1", "access": "playlist", "active": True}).json()
    app = TestClient(create_app(services=services))
    token = app.post("/api/app/login", json={"login": "fl1", "password": made["password"], "device": "VS KM6"}).json()["token"]
    auth = {"Authorization": "Bearer " + token}
    sent = app.post("/api/app/feedback", headers=auth, json={"kind": "sound", "target": "2+2 HD", "text": "", "log": "LOG LINE"})
    assert sent.status_code == 201, sent.text
    assert app.post("/api/app/feedback", headers=auth, json={"kind": "message", "text": "привет"}).status_code == 201
    items = admin.get("/api/admin/feedback").json()["items"]
    sound = next(r for r in items if r["kind"] == "sound")
    assert sound["log_id"] and sound["subscriber_exists"] and sound["kind_name"] == "Плохой звук на канале"
    assert admin.get(f"/api/admin/logs/{sound['log_id']}").json()["report"] == "LOG LINE"
    assert next(r for r in items if r["kind"] == "message")["log_id"] is None


def test_logo_match_and_upload(tmp_path):
    from miptv import logos
    assert logos.match("ShowTime. TOP Comedy") == "top-comedy"
    assert logos.match("ShowTime. VHS Мульт") == "vhs-mult"
    assert logos.match("Первый канал") is None
    name = logos.save(tmp_path, b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    assert logos.find(tmp_path, name).is_file()
    with pytest.raises(ValueError):
        logos.save(tmp_path, b"<svg onload=alert(1)>")
    assert logos.find(tmp_path, "../x.png") is None


def test_speed_test_saves_result_and_percent_sets_epg_limit(authorized, monkeypatch):
    from miptv.kit import throttle
    admin, csrf = authorized
    monkeypatch.setattr("miptv.admin.speed_test", lambda: {"at": 1796000000, "down_mbit": 900.0, "up_mbit": 450.0})
    first = admin.get("/api/admin/system/speed").json()
    assert first["down_mbit"] == "" and first["limit_mbit"] == 0
    done = admin.post("/api/admin/system/speed/test", headers=csrf).json()
    assert done["down_mbit"] == "900.0" and done["up_mbit"] == "450.0"
    saved = admin.put("/api/admin/system/speed/percent", headers=csrf, json={"pct": 20}).json()
    assert saved["limit_mbit"] == 180.0 and throttle.limit_mbit() == 180.0
    assert admin.put("/api/admin/system/speed/percent", headers=csrf, json={"pct": 1}).status_code == 422
    admin.put("/api/admin/system/speed/percent", headers=csrf, json={"pct": 100})
    assert throttle.limit_mbit() == 0


def test_throttle_paces_total_download_rate():
    from time import monotonic
    from miptv.kit import throttle
    throttle.set_limit(8)  # 8 Мбит/с = 1 МБ/с
    t0 = monotonic()
    throttle.pace(100_000)
    throttle.pace(100_000)  # второй вызов ждёт окончания «времени» первого (≈0,1 с)
    waited = monotonic() - t0
    throttle.set_limit(0)
    assert 0.05 < waited < 1.0


def test_epg_proxy_rules_and_endpoints():
    from miptv.kit import proxy
    proxy.set_rules("http://u:p@px.test:3128", proxy.parse_hosts("bnt.bg\nhttps://pinkx.eu/"))
    assert proxy.proxy_for("www.bnt.bg") and proxy.proxy_for("pinkx.eu") and not proxy.proxy_for("example.com")
    proxy.set_rules("http://px.test:3128", ["*"])
    assert proxy.proxy_for("anything.org")
    proxy.set_rules("", [])
    assert proxy.proxy_for("bnt.bg") == ""


def test_proxy_settings_api_hides_password_and_applies_rules(authorized):
    from miptv.kit import proxy
    admin, csrf = authorized
    got = admin.put("/api/admin/system/proxy", headers=csrf, json={"url": "http://user:secret@px.test:3128", "hosts": "bnt.bg, pinkx.eu"}).json()
    assert got["url_set"] and "secret" not in got["url_masked"] and got["hosts"].split() == ["bnt.bg", "pinkx.eu"]
    assert proxy.proxy_for("www.bnt.bg") == "http://user:secret@px.test:3128"
    assert admin.put("/api/admin/system/proxy", headers=csrf, json={"url": "socks5://x", "hosts": ""}).status_code == 422
    admin.put("/api/admin/system/proxy", headers=csrf, json={"url": "", "clear": True, "hosts": ""})
    assert proxy.proxy_for("bnt.bg") == ""


def test_ukrainian_proxies_failover_and_hidden_password(authorized, monkeypatch):
    from miptv.kit import proxy
    admin, csrf = authorized
    got = admin.put("/api/admin/system/proxy", headers=csrf, json={
        "ua_urls": "http://u:secret1@ua1.test:18888\nhttp://u:secret2@ua2.test:18888", "ua_hosts": "api-prosto-player.prosto.tv"}).json()
    assert "secret" not in str(got) and len(got["ua_urls_masked"]) == 2 and got["ua_hosts"] == "api-prosto-player.prosto.tv"
    monkeypatch.setattr(proxy, "alive", lambda url, ttl=30.0: "ua2" in url)      # первый не отвечает — берётся второй
    assert proxy.proxy_for("api-prosto-player.prosto.tv").endswith("@ua2.test:18888")
    assert proxy.proxy_for("example.com") == ""
    monkeypatch.setattr(proxy, "alive", lambda url, ttl=30.0: True)
    assert proxy.proxy_for("api-prosto-player.prosto.tv").endswith("@ua1.test:18888")
    assert admin.put("/api/admin/system/proxy", headers=csrf, json={"ua_urls": "socks5://x", "ua_hosts": ""}).status_code == 422
    admin.put("/api/admin/system/proxy", headers=csrf, json={"ua_urls": "", "ua_hosts": "", "ua_clear": True})
    assert proxy.proxy_for("api-prosto-player.prosto.tv") == ""


def test_fleet_monitoring_rates_key_line_and_endpoints(authorized, monkeypatch):
    from miptv import fleet, fleet_agent
    admin, csrf = authorized
    # авторизованная выдача: четыре сервера, у «Астры» и «Флюса» доступ ещё не настроен
    got = admin.get("/api/admin/system/fleet").json()
    assert [s["id"] for s in got] == ["operator", "stalker", "astra", "flyus"]
    assert [s["access"] for s in got if s["id"] in ("astra", "flyus")] == [False, False]
    assert admin.get("/api/admin/system/fleet/nope/history").status_code == 404
    assert admin.post("/api/admin/system/fleet/stalker/speed", headers=csrf).status_code == 409
    # ключ: только отчёт, только с адреса «Оператора», без терминала; строка помещается в лимит sshd
    line = fleet.key_line("ssh-ed25519 AAAAkey")
    assert line.startswith('restrict,from="194.26.203.2",command="echo ') and line.endswith(" ssh-ed25519 AAAAkey miptv-fleet") and len(line) < 8000
    # скорости считаются по двум снимкам
    snap = fleet_agent.snapshot()
    later = {**snap, "t": snap["t"] + 5, "net": {"eth0": {"rx": 5_000_000, "tx": 1_000_000, "rxp": 500, "txp": 100, "rxe": 0, "txe": 0, "mbit": 1000, "up": True}}}
    first = {**snap, "net": {"eth0": {"rx": 0, "tx": 0, "rxp": 0, "txp": 0, "rxe": 0, "txe": 0, "mbit": 1000, "up": True}}}
    service = fleet.Fleet.__new__(fleet.Fleet)
    view = service.derive(fleet.BY_ID["astra"], later, first, 12)
    assert round(view["rx"]) == 1_000_000 and round(view["tx"]) == 200_000 and view["net"]["eth0"]["rxp"] == 100
    point = fleet.Fleet.point(view)
    assert point["rx"] == 1_000_000 and 0 <= point["mem"] <= 100


def test_admin_actions_are_logged_with_page_and_result(authorized):
    client, headers = authorized
    r = client.put("/api/admin/system/epg-load/cpu", json={"pct": 55}, headers=headers | {"X-Panel-Page": "epg/settings"})
    assert r.status_code == 200 and r.json()["cpu_pct"] == 55
    items = client.get("/api/admin/actions").json()["items"]
    row = next(i for i in items if i["path"] == "/system/epg-load/cpu")
    assert row["label"] == "Настройки EPG: потолок процессора" and row["page"] == "epg/settings" and row["status"] == 200 and row["admin"] == "operator"
    bad = client.put("/api/admin/system/epg-load/cpu", json={"pct": 1}, headers=headers)
    assert bad.status_code == 422
    failed = client.get("/api/admin/actions?failed=true").json()["items"]
    assert failed and failed[0]["status"] == 422


def test_pulse_returns_load_and_admin_messages(authorized):
    client, headers = authorized
    a = client.post("/api/admin/pulse", json={"client": "aaaaaa111111", "page": "epg/kit", "title": "EPG KIT", "hidden": False}, headers=headers).json()
    assert "load" in a and a["inbox"] == []
    client.post("/api/admin/pulse", json={"client": "bbbbbb222222", "page": "overview", "title": "Обзор", "hidden": False}, headers=headers)
    sent = client.post("/api/admin/admin-message", json={"client": "aaaaaa111111", "to": "bbbbbb", "text": "Не нажимай «Обновить»"}, headers=headers)
    assert sent.status_code == 200
    got = client.post("/api/admin/pulse", json={"client": "bbbbbb222222", "page": "overview", "title": "Обзор", "hidden": False}, headers=headers).json()
    assert got["inbox"][0]["text"].startswith("Не нажимай")
    client.post("/api/admin/admin-message/seen", json={"client": "bbbbbb222222", "id": got["inbox"][0]["id"]}, headers=headers)
    mine = client.post("/api/admin/pulse", json={"client": "aaaaaa111111", "page": "epg/kit", "title": "EPG KIT", "hidden": False}, headers=headers).json()
    assert mine["sent"][0]["seen_at"] > 0
    assert client.post("/api/admin/admin-message", json={"client": "aaaaaa111111", "to": "zzzzzz", "text": "x"}, headers=headers).status_code == 404
