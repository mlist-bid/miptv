from datetime import date, timedelta
from secrets import token_urlsafe

from fastapi.testclient import TestClient

from miptv.config import Config
from miptv.server import create_app


def test_admin_cookie_csrf_and_denial(admin_client):
    client, password = admin_client
    assert client.get("/api/admin/channels").status_code == 401
    assert client.get("/admin/player", follow_redirects=False).status_code == 307
    assert "Вход оператора" in client.get("/admin/").text
    assert client.post("/api/admin/login", json={"login": "operator", "password": password},
                       headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    login = client.post("/api/admin/login", json={"login": "operator", "password": password})
    assert login.status_code == 200
    cookie = login.headers["Set-Cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/admin/channels").status_code == 200
    payload = {"id": "film1", "name": "Новый"}
    assert client.post("/api/admin/channels", json=payload).status_code == 403
    headers = {"X-CSRF-Token": login.json()["csrf"]}
    assert client.post("/api/admin/channels", json=payload, headers=headers).status_code == 201
    assert client.get("/admin/player").status_code == 200
    assert client.get("/admin/static/hls.min.js").status_code == 200
    assert client.post("/api/admin/logout", headers=headers).status_code == 204
    assert client.get("/api/admin/session").status_code == 401


def test_app_login_config_expiry_disabled_revocation_and_password_storage(authorized, services):
    admin, csrf = authorized
    app = TestClient(create_app(services=services))
    body = {"login": "demo", "access": "playlist", "active": True}
    saved = admin.post("/api/admin/subscribers", headers=csrf, json=body)
    assert saved.status_code == 201
    user = saved.json()
    credentials = {"login": "DEMO", "password": user["password"], "device": "pytest"}
    assert services.db.one("SELECT password_hash FROM subscribers")["password_hash"].startswith("$argon2id$")
    assert "password" not in admin.get("/api/admin/subscribers").json()[0]
    login = app.post("/api/app/login", json=credentials)
    assert login.status_code == 200
    auth = {"Authorization": "Bearer " + login.json()["token"]}
    assert app.get("/api/app/config", headers=auth).json()["portal_url"] is None
    assert app.post("/api/app/logout", headers=auth).status_code == 204
    assert app.get("/api/app/config", headers=auth).status_code == 401

    url = "/api/admin/subscribers/" + user["id"]
    token = app.post("/api/app/login", json=credentials).json()["token"]
    assert admin.put(url, headers=csrf, json=body | {"active": False}).status_code == 200
    assert app.get("/api/app/config", headers={"Authorization": "Bearer " + token}).status_code == 401
    disabled = app.post("/api/app/login", json=credentials)
    assert disabled.status_code == 403 and "отключена" in disabled.json()["detail"]
    old_date = (date.today() - timedelta(days=2)).isoformat()
    assert admin.put(url, headers=csrf, json=body | {"expires": old_date}).status_code == 200
    expired = app.post("/api/app/login", json=credentials)
    assert expired.status_code == 403 and "истёк" in expired.json()["detail"]


def test_login_rate_limit(services):
    client = TestClient(create_app(services=services))
    wrong = {"login": "nobody", "password": "invalid"}
    assert [client.post("/api/app/login", json=wrong).status_code for _ in range(6)] == [401] * 5 + [429]
    assert client.post("/api/app/login", json=wrong | {"login": "another"}).status_code == 401


def test_live_secret_acl_cache_and_operator_preview(authorized, services, channel):
    client, csrf = authorized
    secret = token_urlsafe()
    values = {"LIVE_SECRET": secret, "LIVE_IPS": "127.0.0.1",
              "LIVE_CORS": "https://operator.invalid"}
    assert client.put("/api/admin/settings", json=values, headers=csrf).status_code == 200
    assert Config(services.config.root).get("LIVE_SECRET") == secret
    output = services.config.root / "hls" / channel
    output.mkdir()
    (output / "index.m3u8").write_text("#EXTM3U\nseg_0001.ts\n", encoding="ascii")
    (output / "seg_0001.ts").write_bytes(b"sample-ts")
    (output / "private.txt").write_text("ignored")
    route = f"/live/{secret}/{channel}/"
    external = TestClient(create_app(services=services), client=("127.0.0.1", 50100))
    blocked = TestClient(create_app(services=services), client=("192.0.2.2", 50100))
    assert blocked.get(route + "index.m3u8").status_code == 404
    good = external.get(route + "index.m3u8", headers={"Origin": "https://operator.invalid"})
    assert good.status_code == 200 and good.headers["cache-control"] == "no-cache"
    assert good.headers["access-control-allow-origin"] == "https://operator.invalid"
    assert external.get(route + "seg_0001.ts", headers={"Range": "bytes=0-2"}).content == b"sam"
    assert external.get(route + "private.txt").status_code == 404
    assert external.get(route + "%2e%2e%2fprivate.txt").status_code == 404
    assert external.get(route).status_code == 404
    assert external.get(f"/admin/stream/{channel}/index.m3u8").status_code == 401
    assert client.get(f"/admin/stream/{channel}/index.m3u8").status_code == 200
    assert client.post("/api/admin/settings/rotate-live-secret", headers=csrf).status_code == 200
    assert external.get(route + "index.m3u8").status_code == 404


def test_provisioned_device_values_persist_only_in_env(authorized, services):
    client, csrf = authorized
    device = client.post("/api/admin/subscribers/suggest-mac", headers=csrf).json()
    serial = token_urlsafe(12)
    payload = {"login": "person", "access": "portal", "portal_login": "stalker-person", **device,
               "serial": serial, "device_id": token_urlsafe(12), "device_id2": token_urlsafe(12)}
    result = client.post("/api/admin/subscribers", headers=csrf, json=payload)
    assert result.status_code == 201
    assert client.post("/api/admin/subscribers", headers=csrf, json=payload | {"login": "copy"}).status_code == 422
    assert serial in services.config.path.read_text(encoding="utf-8")
    assert serial not in repr(services.db.all("SELECT * FROM subscribers"))
    assert client.get("/api/admin/subscribers").json()[0]["serial"] == serial
