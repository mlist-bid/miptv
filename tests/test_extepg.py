import gzip
import io
import json
from datetime import datetime
from urllib.error import HTTPError, URLError

import pytest

from miptv import extepg
from miptv.extepg import ExtEpg, ExtEpgError, last_slot, next_slot, verify

XML = ('<?xml version="1.0"?><tv><channel id="a"><display-name>A</display-name></channel>'
       '<programme start="20261130120000 +0000" stop="20261130130000 +0000" channel="a"><title>T</title></programme></tv>').encode()


class Response:
    def __init__(self, body=b"", headers=None):
        self.body, self.headers = io.BytesIO(body), headers or {}

    def read(self, size=-1):
        return self.body.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Net:
    """Подставной «интернет»: адрес → тело или исключение."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, request, timeout=0):
        url = request.full_url
        self.calls.append((request.get_method(), url))
        for part, answer in self.routes.items():
            if part in url:
                if isinstance(answer, Exception):
                    raise answer
                return Response(*answer) if isinstance(answer, tuple) else Response(answer)
        raise HTTPError(url, 404, "no", {}, None)


@pytest.fixture
def ext(services):
    services.config.update({"IPTVX_KEY": "secretkey1"})
    return ExtEpg(services.config, services.config.root / "data/x")


def test_slots_follow_9_and_18_in_panel_timezone():
    # 30.11.2026 16:43 Берлин (UTC+1) → последний слот 09:00 того же дня, следующий 18:00
    now = datetime.fromisoformat("2026-11-30T16:43:00+01:00").timestamp()
    assert last_slot(now) == datetime.fromisoformat("2026-11-30T09:00:00+01:00").timestamp()
    assert next_slot(now) == datetime.fromisoformat("2026-11-30T18:00:00+01:00").timestamp()
    early = datetime.fromisoformat("2026-11-30T07:00:00+01:00").timestamp()
    assert last_slot(early) == datetime.fromisoformat("2026-11-29T18:00:00+01:00").timestamp()
    late = datetime.fromisoformat("2026-11-30T19:00:00+01:00").timestamp()
    assert next_slot(late) == datetime.fromisoformat("2026-12-01T09:00:00+01:00").timestamp()


def test_verify_accepts_whole_files_and_rejects_cut_ones(tmp_path):
    good = tmp_path / "epg.xml.gz"
    good.write_bytes(gzip.compress(XML))
    assert verify(good, "epg.xml.gz") == {"channels": 1, "programmes": 1}
    cut = tmp_path / "cut.xml.gz"
    cut.write_bytes(gzip.compress(XML)[:-20])
    with pytest.raises(Exception):
        verify(cut, "cut.xml.gz")
    open_tag = tmp_path / "open.xml"
    open_tag.write_bytes(XML[:-5])
    with pytest.raises(ExtEpgError):
        verify(open_tag, "open.xml")
    html = tmp_path / "page.xml"
    html.write_bytes(b"<html>blocked</html>")
    with pytest.raises(ExtEpgError):
        verify(html, "page.xml")
    bad = tmp_path / "status.json"
    bad.write_text("not json")
    with pytest.raises(ValueError):
        verify(bad, "status.json")


def test_download_goes_to_primary_and_serves_same_name(ext):
    ext.opener = Net({"epgx.net/x/secretkey1/epg.xml.gz": (gzip.compress(XML), {"Last-Modified": "Mon, 30 Nov 2026 12:00:00 GMT"})})
    assert ext.refresh_file("iptvx", "epg.xml.gz")
    entry = ext.state["files"]["iptvx/epg.xml.gz"]
    assert entry["host"] == "epgx.net" and entry["programmes"] == 1 and entry["error"] is None and not entry["fallback"]
    assert ext.path("iptvx", "epg.xml.gz").is_file()


def test_fallback_server_is_used_and_dead_host_is_skipped_for_next_files(ext):
    ext.config.update({"IPTVX_HOST": "epgx.net", "IPTVX_FALLBACK": "iptvx.one"})
    net = Net({"epgx.net": URLError("timed out"), "iptvx.one": gzip.compress(XML)})
    ext.opener = net
    dead = set()
    assert ext.refresh_file("iptvx", "epg.xml.gz", dead)
    assert ext.refresh_file("iptvx", "epg3.xml.gz", dead)
    entry = ext.state["files"]["iptvx/epg.xml.gz"]
    assert entry["host"] == "iptvx.one" and entry["fallback"] and "epgx.net" in entry["note"]
    # к мёртвому основному серверу во втором файле уже не ходили
    assert sum("epgx.net" in url for _, url in net.calls) == 1


def test_bad_download_keeps_previous_file_and_never_shows_key(ext):
    ext.opener = Net({"epg.xml.gz": gzip.compress(XML)})
    assert ext.refresh_file("iptvx", "epg.xml.gz")
    before = ext.path("iptvx", "epg.xml.gz").read_bytes()
    ext.opener = Net({"epgx.net": HTTPError("https://epgx.net/x/secretkey1/epg.xml.gz", 403, "no", {}, None),
                      "iptvx.one": gzip.compress(XML)[:-30]})
    assert not ext.refresh_file("iptvx", "epg.xml.gz")
    assert ext.path("iptvx", "epg.xml.gz").read_bytes() == before
    entry = ext.state["files"]["iptvx/epg.xml.gz"]
    assert "403" in entry["error"] and "secretkey1" not in json.dumps(entry) and entry["at"]
    assert not list(ext.path("iptvx", "epg.xml.gz").parent.glob("*.part"))


def test_without_key_nothing_is_requested(ext, services):
    services.config.update({"IPTVX_KEY": ""})
    net = Net({})
    ext.opener = net
    assert not ext.refresh_file("iptvx", "epg.xml.gz")
    assert net.calls == [] and "ключ не задан" in ext.state["files"]["iptvx/epg.xml.gz"]["error"]


def test_scheduled_tick_runs_once_per_slot_and_retries_after_failure(ext, services):
    ext.save_sched("epgone", auto=False)  # этот тест про основное расписание; у EPG.one свой слот
    now = datetime.fromisoformat("2026-11-30T09:05:00+01:00").timestamp()
    ext.opener = Net({**{"epg.one/" + n: gzip.compress(XML) for n in ("epg2.xml.gz", "epg.xml.gz", "pp.xml.gz", "ru2.xml.gz", "ru.xml.gz", "rupp.xml.gz")},
                      "epg.xml.gz": gzip.compress(XML), "epg_lite": gzip.compress(XML), "epg_noarch": gzip.compress(XML),
                      "epg3": gzip.compress(XML), "epg2.xml": XML, "status.json": b'{"ok": true}', "epg.one/": XML})
    extepg.PAUSE = 0
    extepg.RETRY_PAUSE = 0
    assert ext.tick(now)
    ext.run_lock.acquire()  # дождаться фоновой работы
    ext.run_lock.release()
    assert ext.state["slot"]["done"] and ext.state["files"]["free/epg.xml.gz"]["at"]
    assert not ext.tick(now + 60)  # слот уже отработан
    # новый слот (18:00) → снова
    assert ext.tick(datetime.fromisoformat("2026-11-30T18:01:00+01:00").timestamp())
    ext.run_lock.acquire()
    ext.run_lock.release()
    # сбой: повтор не раньше чем через 30 минут
    ext.opener = Net({})
    later = datetime.fromisoformat("2026-12-01T09:01:00+01:00").timestamp()
    assert ext.tick(later)
    ext.run_lock.acquire()
    ext.run_lock.release()
    assert not ext.state["slot"]["done"]
    assert not ext.tick(later + 600)
    assert ext.tick(later + 1900)
    ext.run_lock.acquire()
    ext.run_lock.release()


def test_head_and_site_date(ext):
    ext.opener = Net({"mlist_epg": (b"", {"Last-Modified": "Mon, 30 Nov 2026 10:00:00 GMT", "Content-Length": "1234"})})
    result = ext.check_mlist()
    assert result["ok"] and result["size"] == 1234 and result["modified"] == datetime.fromisoformat("2026-11-30T10:00:00+00:00").timestamp()
    ext.opener = Net({"mlist_epg": URLError("refused")})
    assert not ext.check_mlist()["ok"]
    ext.state["files"]["free/epg.xml.gz"] = {"at": datetime.fromisoformat("2026-11-30T17:00:00+00:00").timestamp()}
    ext.opener = Net({"epg.iptvx.one": "<p>Последнее обновление файла EPG:  30.11.2026 16:29  MSK</p>".encode()})
    site = ext.check_site()
    assert site["ok"] and site["site_at"] == datetime.fromisoformat("2026-11-30T13:29:00+00:00").timestamp() and site["fresh"] is True
    ext.opener = Net({"epg.iptvx.one": "<p>ничего</p>".encode()})
    assert not ext.check_site()["ok"]


def test_api_key_masked_validated_and_files_served_publicly(authorized, services):
    client, headers = authorized
    state = client.get("/api/admin/extepg/state").json()
    assert not state["key_set"] and state["host"] == "epgx.net" and "iptvx" in state["groups"]
    assert client.put("/api/admin/extepg/settings", json={"key": "bad key!"}, headers=headers).status_code == 422
    assert client.put("/api/admin/extepg/settings", json={"host": "evil.example"}, headers=headers).status_code == 422
    assert client.post("/api/admin/extepg/refresh", json={"group": "iptvx"}, headers=headers).status_code == 422  # ключа ещё нет
    saved = client.put("/api/admin/extepg/settings", json={"key": "qdbdesn", "host": "doas.top", "fallback": "none"}, headers=headers).json()
    assert saved["key_set"] and saved["key_hint"] == "qd•••n" and "qdbdesn" not in json.dumps(saved) and saved["host"] == "doas.top"
    assert services.extepg.hosts() == ["doas.top"]
    assert client.put("/api/admin/extepg/settings", json={"key": "x"}, headers={}).status_code in (401, 403)
    # публичная раздача: пока файла нет — 404, потом отдаёт то, что скачала панель
    assert client.get("/iptvx/epg.xml.gz").status_code == 404
    services.extepg.opener = Net({"epg.xml.gz": gzip.compress(XML)})
    assert services.extepg.refresh_file("iptvx", "epg.xml.gz") and services.extepg.refresh_file("free", "epg.xml.gz")
    got = client.get("/iptvx/epg.xml.gz")
    assert got.status_code == 200 and gzip.decompress(got.content) == XML and got.headers["content-type"] == "application/gzip"
    assert client.get("/iptvx/free/epg.xml.gz").status_code == 200
    assert client.get("/iptvx/../../etc/passwd").status_code == 404 and client.get("/iptvx/other.xml").status_code == 404
    listed = {f["name"]: f["url"] for f in client.get("/api/admin/extepg/state").json()["groups"]["free"]["files"]}
    assert listed["epg.xml.gz"].endswith("/iptvx/free/epg.xml.gz")


def test_own_overview_describes_playlist_epg(authorized, services, channel):
    client, headers = authorized
    services.epg.rebuild(services.schedule)
    data = client.get("/api/admin/extepg/own").json()
    assert data["urls"]["gz"].endswith("/epg.xml.gz") and data["info"]["all_at"] and data["rules"]
    assert any(row["id"] == channel for row in data["channels"])
    assert data["stats"]["size"] > 0 and "channels" in data["stats"]


def test_fetch_mlist_copy(tmp_path):
    body = gzip.compress(XML)
    ext = ExtEpg({}, tmp_path, opener=lambda request, timeout=0: Response(body, {"Last-Modified": "Sun, 13 Dec 2026 19:41:29 GMT"}))
    info = ext.fetch_mlist()
    assert info["ok"] and info["channels"] == 1 and info["programmes"] == 1 and ext.mlist_path().is_file()
    assert ext.check_mlist()["copy"]["ok"]
    bad_ext = ExtEpg({}, tmp_path / "x", opener=lambda request, timeout=0: Response(body[:20], {}))
    assert not bad_ext.fetch_mlist()["ok"] and not bad_ext.mlist_path().exists()
