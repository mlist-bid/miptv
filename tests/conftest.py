import json
import os

os.environ.setdefault("MIPTV_TOKEN_HOSTS", "*")
from contextlib import contextmanager
from threading import Lock
from urllib.parse import parse_qs, urlsplit

import pytest

from miptv.auth import hash_password
from miptv.portal import Portal, PortalPool
from miptv.server import Services


def movie(index, name, genres="Комедия, Семейный", minutes=80):
    return {"id": str(index), "name": name, "o_name": f"Movie {index}", "year": "2020",
            "time": str(minutes), "genres_str": genres, "hd": "1",
            "cmd": f"ffmpeg https://video.invalid/{index}.mp4"}


class MockStalker:
    def __init__(self):
        self.pages = [[movie(1, "Лето"), movie(2, "Остров", "Драма")],
                      [movie(3, "Звезда", "Фантастика")]]
        self.calls = []
        self.lock = Lock()
        self.before_list = None

    def __call__(self, request, timeout):
        url = urlsplit(request.full_url)
        params = {key: values[0] for key, values in parse_qs(url.query, keep_blank_values=True).items()}
        action = params["action"]
        with self.lock:
            self.calls.append((url.path, params, request.header_items()))
        if action == "handshake":
            if url.path == "/portal.php":
                raise OSError("mock endpoint absent")
            return {"js": {"token": "mock-handshake"}}
        assert request.get_header("Authorization") == "Bearer mock-handshake"
        if action == "get_profile":
            return {"js": {"id": 7} if params.get("stb_type") == "MAG200" else {}}
        if action == "get_categories":
            return {"js": [{"id": "*", "title": "Все"}, {"id": "31", "title": "Мировое кино"}]}
        if action == "get_ordered_list":
            if self.before_list:
                self.before_list()
            page = int(params["p"])
            return {"js": {"data": self.pages[page - 1] if page <= len(self.pages) else [],
                           "total_items": sum(len(x) for x in self.pages)}}
        if action == "create_link":
            if "/unavailable" in params["cmd"]:
                return {"js": {}}
            return {"js": {"cmd": "ffrt2 ?token=mock-media"}}
        raise AssertionError(action)


@pytest.fixture
def stalker():
    return MockStalker()


@pytest.fixture
def services(tmp_path, stalker):
    result = Services(tmp_path, pool_factory=lambda config: PortalPool(
        config, factory=lambda url, device: Portal(url, device, transport=stalker)))
    # Generate disposable mock identities and inject them only into the test .env.
    devices = [dict(mac="00:1A:79:" + bytes([0, 0, i]).hex(":").upper(),
                    serial=f"fixture-sn-{i}", device_id=f"fixture-id-{i}", device_id2=f"fixture-second-{i}")
               for i in (1, 2)]
    result.config.update({"PORTAL_URL": "https://portal.invalid/c", "SERVICE_DEVICES": json.dumps(devices)})
    result.scanner.pause = 0
    return result


@pytest.fixture
def films(services):
    assert services.scanner.scan("full")
    return {r["portal_id"]: r["id"] for r in services.db.all("SELECT id,portal_id FROM films")}


@pytest.fixture
def channel(services):
    with services.db.write() as db:
        db.execute("INSERT INTO channels(id,name,rules,mode) VALUES(?,?,?,?)",
                   ("cinema", "Мир & кино", '{"shuffle": false}', "film_library"))
    return "cinema"


@pytest.fixture
def admin_client(services):
    from secrets import token_urlsafe
    from fastapi.testclient import TestClient
    from miptv.server import create_app

    password = token_urlsafe(16)
    with services.db.write() as db:
        db.execute("INSERT INTO admins VALUES (?,?)", ("operator", hash_password(password)))
    # TestClient uses an in-process ASGI transport.
    with TestClient(create_app(services=services)) as client:
        yield client, password


@pytest.fixture
def authorized(admin_client):
    client, password = admin_client
    logged = client.post("/api/admin/login", json={"login": "operator", "password": password})
    assert logged.status_code == 200
    return client, {"X-CSRF-Token": logged.json()["csrf"]}


@pytest.fixture(autouse=True)
def _no_retry_pauses(monkeypatch):
    from miptv import extepg
    monkeypatch.setattr(extepg, "RETRY_PAUSE", 0)
