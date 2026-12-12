import gzip

from miptv.activity import Presence, busy, clean
from miptv.epgabc import Abc, bucket, order
from miptv.kit.dsl import clean_text, fix_mojibake, smart_decode


def test_bucket_and_order():
    assert bucket("2x2.ru") == "2" and bucket("BBC.uk") == "b" and bucket("_x") == "other"
    assert order(["b", "other", "1", "a"]) == ["1", "a", "b", "other"]


def test_split_source(tmp_path):
    src = tmp_path / "s.xml"
    src.write_text('<?xml version="1.0"?><tv><channel id="1a"><display-name>A</display-name></channel><channel id="bb"/>'
                   '<programme start="20260101000000 +0000" stop="20260101010000 +0000" channel="1a"><title>T</title></programme></tv>', encoding="utf-8")
    from miptv.epgabc import split_source
    out = tmp_path / "out"
    info = split_source(src, out)
    assert set(info["groups"]) == {"1", "b"} and info["channels"] == 2 and info["programmes"] == 1
    text = gzip.open(out / "1.xml.gz", "rt", encoding="utf-8").read()
    assert 'id="1a"' in text and "<title>T</title>" in text and "bb" not in text


def test_presence():
    p = Presence()
    rows = p.beat("tab1", "1.2.3.4", "epg/iptvx", "IPTVX", False)
    p.beat("tab2", "5.6.7.8", "kit", "KIT", True)
    rows = p.snapshot("tab1")
    assert len(rows) == 2 and rows[0]["me"] and rows[0]["ip"] == "1.2.3.4"
    assert clean("a\x00b", 10) == "ab"


def test_busy_is_defensive():
    assert busy(object()) == []


def test_mojibake_and_html():
    assert fix_mojibake("Ð¢Ñ€Ð°Ð²ÐµÐ» Ð¢Ð’") == "Травел ТВ"
    assert fix_mojibake("Normální Čeština") == "Normální Čeština"
    assert clean_text("href='https://m.tv.sms.cz/x'>Vijesti") == "Vijesti"
    assert smart_decode("Български".encode(), "iso-8859-1") == "Български"


def test_slot_days_and_hours():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from miptv.extepg import last_slot, next_slot
    tz = ZoneInfo("Europe/Berlin")
    monday = datetime(2026, 12, 7, 12, 0, tzinfo=tz).timestamp()  # понедельник
    sat = last_slot(monday, "Europe/Berlin", (6,), [6])
    assert datetime.fromtimestamp(sat, tz).isoweekday() == 6 and datetime.fromtimestamp(sat, tz).hour == 6
    nxt = next_slot(monday, "Europe/Berlin", (6, 21), [1])
    assert datetime.fromtimestamp(nxt, tz).hour == 21 and datetime.fromtimestamp(nxt, tz).isoweekday() == 1


def test_agent_fetch_refuses_foreign_hosts(monkeypatch):
    import pytest
    from miptv import fleet_agent
    with pytest.raises(SystemExit):
        fleet_agent.fetch("http://evil.example.com/x.xml")
    with pytest.raises(SystemExit):
        fleet_agent.fetch("file:///etc/passwd")


def test_extepg_schedule_and_via(tmp_path):
    from miptv.extepg import ExtEpg

    class Cfg(dict):
        root = tmp_path
        def get(self, key, default=""):
            return dict.get(self, key, default)

    ext = ExtEpg(Cfg(), tmp_path / "x")
    assert ext.sched("epgone") == {"auto": True, "serve": True, "hours": [9, 18], "days": [1, 2, 3, 4, 5, 6, 7]}
    ext.save_sched("epgone", auto=False, hours=[7, 3], days=[2, 4])
    plan = ext.sched("epgone")
    assert plan["auto"] is False and plan["hours"] == [3, 7] and plan["days"] == [2, 4]
    import pytest
    with pytest.raises(ValueError):
        ext.save_sched("epgone", days=[])
    assert ext.via("http://epg.one/x.xml") is None  # fleet не подключён → напрямую


def test_hub_disabled_source_and_schedule(authorized, services):
    client, csrf = authorized
    hub = client.get("/epgx/view/")
    assert hub.status_code == 200 and "EPG-центр" in hub.text and "EPG.one" in hub.text and "не подключён" in hub.text
    page = client.get("/epgx/view/epgone-epg2/")
    assert page.status_code == 200 and "не подключён" in page.text  # не «Источник не найден»
    assert client.get("/epgx/view/nonexistent/").status_code == 404
    state = client.get("/api/admin/extepg/state").json()
    assert state["epgone"]["auto"] is True and state["via"] == "operator"
    ok = client.put("/api/admin/extepg/schedule", json={"group": "epgone", "auto": False, "hours": [5], "days": [1, 3]}, headers=csrf)
    assert ok.status_code == 200 and ok.json()["epgone"]["hours"] == [5] and ok.json()["epgone"]["auto"] is False
    assert client.put("/api/admin/extepg/schedule", json={"group": "epgone", "days": [9]}, headers=csrf).status_code == 422
    client.put("/api/admin/extepg/schedule", json={"group": "epgone", "serve": False}, headers=csrf)
    assert client.get("/epgone/epg2.xml.gz").status_code == 404
    assert client.put("/api/admin/extepg/via", json={"via": "astra"}, headers=csrf).status_code == 422  # ключ ssh не настроен


def test_message_reaches_all_tabs_of_one_person_with_status():
    p = Presence()
    p.beat("me-tab", "127.0.0.1", "kit", "KIT", False, "my-browser")
    for tab in ("guest-a", "guest-b", "guest-c"):
        p.beat(tab, "127.0.0.1", "kit", "KIT", False, "guest-browser")
    p.beat("other-person", "127.0.0.1", "kit", "KIT", False, "third-browser")
    people = p.snapshot("me-tab")
    assert sorted(r["tabs"] for r in people) == [1, 1, 3] and people[0]["me"]   # три вкладки гостя — одна строка
    gid = p.send("me-tab", "guest-a"[:6], "admin", "Привет")
    assert gid
    for tab in ("guest-a", "guest-b", "guest-c"):
        assert len(p.mailbox(tab)[0]) == 1                        # сообщение пришло на каждую вкладку
    assert p.mailbox("other-person")[0] == []
    ids = {tab: p.mailbox(tab)[0][0]["id"] for tab in ("guest-a", "guest-b", "guest-c")}
    p.mark_shown("guest-b", ids["guest-b"])
    st = p.mailbox("me-tab")[1][0]
    assert st["tabs"] == 3 and st["shown"] == 1 and not st["seen_at"]
    p.mark_seen("guest-c", ids["guest-c"])                          # «Прочитал» в одной вкладке закрывает во всех
    assert all(p.mailbox(tab)[0] == [] for tab in ("guest-a", "guest-b", "guest-c"))
    assert p.mailbox("me-tab")[1][0]["seen_at"]
