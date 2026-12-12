import gzip
import json
from pathlib import Path
from urllib.parse import quote

from miptv import epgx
from miptv.epgx import Epgx, file_name, parse_time, slice_source

XML = """<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="1-2"><display-name>1+2</display-name><display-name>1+2 HD</display-name><icon src="https://img.example/1.png"/></channel>
<channel id="a/b"><display-name>Первый</display-name></channel>
<channel id="empty"><display-name>Пусто</display-name></channel>
<programme start="20261126120000 +0100" stop="20261126130000 +0100" channel="1-2"><title>Новости</title><desc>Кратко</desc></programme>
<programme start="20261126100000 +0000" stop="20261126110000 +0000" channel="1-2"><title>Утро</title></programme>
<programme start="20261126100000 +0000" stop="20261126110000 +0000" channel="1-2"><title>Дубль</title></programme>
<programme start="20261126100000 +0000" stop="20261126110000 +0000" channel="a/b"><title>Фильм</title></programme>
<programme start="20261126100000 +0000" stop="20261126110000 +0000" channel="ghost"><title>Без канала</title></programme>
<programme start="битая" stop="x" channel="a/b"><title>Мусор</title></programme>
</tv>
""".encode()


def make_source(tmp_path, name="src.xml.gz"):
    path = tmp_path / name
    path.write_bytes(gzip.compress(XML))
    return path


def read(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def test_parse_time_and_names():
    assert parse_time("20261126120000 +0100") == parse_time("20261126110000 +0000")
    assert parse_time("20261126120000 -0230") == parse_time("20261126143000 +0000")
    assert "/" not in file_name("a/b") and file_name("1-2") == "1-2"
    assert file_name("x" * 400).startswith("h-") and file_name("..").startswith("h-")


def test_slice_source(tmp_path):
    target = tmp_path / "out"
    meta = slice_source(make_source(tmp_path), target)
    assert meta["channels"] == 4 and meta["programmes"] == 5 and meta["skipped"] == 1 and meta["with_programme"] == 3
    listing = {c["id"]: c for c in read(target / "channels.json.gz")["channels"]}
    assert listing["1-2"]["names"] == ["1+2", "1+2 HD"] and listing["1-2"]["icon"] == "https://img.example/1.png"
    assert listing["empty"]["last"] == 0 and listing["ghost"]["names"] == ["ghost"]
    data = read(target / "epg" / "1-2.json.gz")["epg_data"]
    assert [x["time"] for x in data] == sorted(x["time"] for x in data) and len(data) == 2  # дубль начала убран
    assert data[0] == {"name": "Утро", "time": 1795687200, "time_to": 1795690800, "descr": ""}
    assert (target / "epg" / (quote("a/b", safe="") + ".json.gz")).is_file()
    assert not (target / "_work.db").exists()


def test_build_swaps_and_keeps_old_on_error(tmp_path):
    source = {"id": "t", "name": "Т", "path": make_source(tmp_path)}
    hub = Epgx(_Cfg(), tmp_path / "x", lambda: [source])
    first = hub.build(source)
    assert hub.meta("t")["updated"] == first["updated"] and not (tmp_path / "x" / "t.new").exists()
    source["path"].write_bytes(b"not xml")
    try:
        hub.build(source)
        raise AssertionError("должна быть ошибка")
    except Exception as error:  # noqa: BLE001
        assert not isinstance(error, AssertionError)
    assert (tmp_path / "x" / "t" / "channels.json.gz").is_file() and not (tmp_path / "x" / "t.new").exists()


class _Cfg:
    def get(self, key, default=""):
        return default


def test_http_public_and_admin(authorized, services):
    client, csrf = authorized
    src = Path(services.epg.path("all", True))
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(gzip.compress(XML))
    assert client.get("/epgx/index.json").json() == []
    assert client.get("/epgx/own/channels.json").status_code == 404  # не включён
    state = client.get("/api/admin/epgx/state").json()
    assert any(s["id"] == "own" for s in state["sources"]) and any(s["id"] == "iptvx" for s in state["sources"])
    assert client.put("/api/admin/epgx/source", json={"id": "own", "enabled": True}).status_code == 403  # нужен CSRF
    assert client.put("/api/admin/epgx/source", json={"id": "nope", "enabled": True}, headers=csrf).status_code == 422
    assert client.put("/api/admin/epgx/source", json={"id": "own", "enabled": True}, headers=csrf).status_code == 200
    assert client.post("/api/admin/epgx/run", json={"id": "own"}, headers=csrf).status_code == 200
    for _ in range(100):
        if not services.epgx.running:
            break
        import time
        time.sleep(0.1)
    index = client.get("/epgx/index.json")
    assert index.status_code == 200 and index.headers["access-control-allow-origin"] == "*"
    assert index.json()[0]["id"] == "own" and index.json()[0]["channels"] == 4
    ch = client.get("/epgx/own/channels.json")
    assert ch.headers["content-encoding"] == "gzip" and ch.headers["etag"] and ch.headers["last-modified"]
    assert "max-age" in ch.headers["cache-control"] and ch.json()["channels"][0]["id"] == "1-2"
    again = client.get("/epgx/own/channels.json", headers={"If-None-Match": ch.headers["etag"]})
    assert again.status_code == 304
    plain = client.get("/epgx/own/channels.json", headers={"Accept-Encoding": "identity"})
    assert plain.status_code == 200 and "content-encoding" not in plain.headers and plain.json()["channels"]
    one = client.get("/epgx/own/epg/1-2.json").json()["epg_data"]
    assert [x["name"] for x in one] == ["Утро", "Новости"]
    slash = client.get("/epgx/own/epg/" + quote("a/b", safe="") + ".json")
    assert slash.status_code == 200 and slash.json()["epg_data"][0]["name"] == "Фильм"
    assert client.get("/epgx/own/epg/nope.json").status_code == 404
    assert client.get("/epgx/own/epg/..%2F..%2Fstate.json").status_code == 404
    assert client.head("/epgx/own/channels.json").status_code == 200
    # сайт просмотра
    assert "Наши телеканалы" in client.get("/epgx/view/").text
    page = client.get("/epgx/view/own/")
    assert page.status_code == 200 and "1+2 HD" in page.text and "img.example" in page.text
    assert "img.example" in page.headers["content-security-policy"] or "https:" in page.headers["content-security-policy"]
    assert "Утро" in client.get("/epgx/view/own/1-2").text and "Фильм" in client.get("/epgx/view/own/" + quote("a/b", safe="")).text
    assert "Первый" in client.get("/epgx/view/own/?q=перв").text
    assert client.get("/epgx/view/style.css").status_code == 200
    found = client.get("/epgx/view/search?q=перв")
    assert found.status_code == 200 and "Первый" in found.text and "/epgx/view/own/" in found.text
    assert "Найти везде" in client.get("/epgx/view/search").text
    api_found = client.get("/api/admin/kit/search?q=1%2B2")
    assert api_found.status_code == 200 and any(r["kind"] == "epgx" and r["id"] == "1-2" for r in api_found.json()["rows"])
    # выключение убирает раздачу
    client.put("/api/admin/epgx/source", json={"id": "own", "enabled": False}, headers=csrf)
    assert client.get("/epgx/own/channels.json").status_code == 404 and client.get("/epgx/index.json").json() == []


def test_tick_runs_only_when_source_changed(tmp_path):
    source = {"id": "t", "name": "Т", "path": make_source(tmp_path)}
    import os
    os.utime(source["path"], (1, 1))
    hub = Epgx(_Cfg(), tmp_path / "x", lambda: [source])
    assert hub.tick() is False  # источник не включён
    hub.set_enabled("t", True)
    assert hub.due(source, 1e9)
    hub.build(source)
    assert not hub.due(source, 1e9 + 10)  # файл тот же — нарезка не нужна
