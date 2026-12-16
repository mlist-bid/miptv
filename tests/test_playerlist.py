import gzip
import json
from urllib.parse import quote

from miptv.playerlist import clean, id_tails, key, unify


def ch(i, *names, icon="", last=1000):
    return {"id": i, "names": list(names), "icon": icon, "last": last}


def test_keys_and_tails():
    assert clean("НТВ <span style=color:lime>HD</span>") == "НТВ HD"
    assert key("НТВ <span>HD</span>") == key("НТВ") == "нтв"
    assert key("Кинозал | ShowTime. TOP Comedy") == key("ShowTime TOP COMEDY")
    assert key("1+1 Україна HD") == "1+1україна"
    assert id_tails("VseTV_4_ntv") == ["4_ntv", "ntv"] and id_tails("plain") == []


def test_unify_merges_names_and_keeps_stalker_id():
    stalker = [ch("VseTV_4_ntv", "НТВ <span>HD</span>", last=50), ch("ShowTime_showtime-top-comedy", "Кинозал | ShowTime. TOP Comedy", last=70),
               ch("only_stalker", "Единственный")]
    mlist = [ch("ntv", "НТВ", "НТВ Центр", icon="https://i/ntv.png", last=60), ch("mlist-daily-5971", "Кинозал | ShowTime. TOP Comedy", last=80)]
    iptvx = [ch("ntv", "НТВ HD", icon="https://i/ntv.png", last=65), ch("lonely", "Одинокий", last=5)]
    panel = [{"slug": "showtime-top-comedy", "name": "ShowTime TOP COMEDY"}]
    rows = {r["id"]: r for r in unify(stalker, mlist, iptvx, panel)}
    ntv = rows["VseTV_4_ntv"]
    assert ntv["stalker"] == "VseTV_4_ntv" and ntv["mlist"] == "ntv" and ntv["iptvx"] == "ntv"
    assert "НТВ Центр" in ntv["names"] and ntv["icon"] == "https://i/ntv.png" and ntv["last"] == 65
    top = rows["ShowTime_showtime-top-comedy"]
    assert top["mlist"] == "mlist-daily-5971" and top["panel"] == "ShowTime TOP COMEDY" and "ShowTime TOP COMEDY" in top["names"]
    assert top["last"] == 80
    assert rows["only_stalker"]["mlist"] is None and rows["only_stalker"]["stalker"] == "only_stalker"
    # канал есть только в IPTVX: отдельная строка со своим ID, не в Stalker
    assert rows["lonely"]["stalker"] is None and rows["lonely"]["iptvx"] == "lonely"
    # привязанные внешние каналы не дублируются отдельными строками
    assert "ntv" not in rows and "mlist-daily-5971" not in rows


def test_ambiguous_names_not_merged():
    stalker = [ch("x_discovery", "Discovery")]
    iptvx = [ch(f"d{i}", "Discovery") for i in range(6)]
    row = next(r for r in unify(stalker, [], iptvx) if r["id"] == "x_discovery")
    assert row["iptvx"] is None


def test_http_list_and_rebuild(authorized, services):
    client, csrf = authorized
    base = services.epgx.directory

    def put(source, channels, epg=None):
        folder = base / source
        (folder / "epg").mkdir(parents=True, exist_ok=True)
        (folder / "channels.json.gz").write_bytes(gzip.compress(json.dumps({"updated": 1, "channels": channels}).encode()))
        (folder / "meta.json").write_text(json.dumps({"updated": 100, "channels": len(channels), "programmes": 1, "seconds": 1}))
        for cid, items in (epg or {}).items():
            (folder / "epg" / (quote(cid, safe="") + ".json.gz")).write_bytes(gzip.compress(json.dumps({"epg_data": items}).encode()))
        services.epgx.state["sources"].setdefault(source, {})["enabled"] = True

    prog = [{"time": 1790000000, "time_to": 1790003600, "name": "Новости", "descr": "Кратко"}]
    put("stalker-all", [ch("VseTV_4_ntv", "НТВ", last=1790003600)], {"VseTV_4_ntv": prog})
    put("mlist", [ch("ntv", "НТВ Центр")])
    put("iptvx", [ch("ntv", "НТВ HD", icon="https://i/ntv.png")])
    assert client.get("/epgx/all/channels.json").status_code == 404
    assert client.post("/api/admin/epgx/player/rebuild").status_code == 403
    services.playerlist.build(force=True)
    data = client.get("/epgx/all/channels.json").json()
    assert data["channels"][0]["id"] == "VseTV_4_ntv" and data["stats"]["in_stalker"] == 1 and "НТВ Центр" in data["channels"][0]["names"]
    state = client.get("/api/admin/epgx/player").json()
    assert state["exists"] and state["stats"]["total"] == 1
    page = client.get("/epgx/view/all/")
    assert page.status_code == 200 and "НТВ Центр" in page.text and "VseTV_4_ntv" in page.text and "i/ntv.png" in page.text
    assert "НТВ" in client.get("/epgx/view/all/?q=центр").text and "Ничего" not in client.get("/epgx/view/all/?q=центр").text
    one = client.get("/epgx/view/all/VseTV_4_ntv")
    assert one.status_code == 200 and "Новости" in one.text and "Где есть программа" in one.text
    assert client.get("/epgx/view/all/nope").status_code == 404
    assert client.post("/api/admin/epgx/player/rebuild", headers=csrf).status_code == 200
    # маршруты общих источников не сломаны
    assert client.get("/epgx/view/").status_code == 200 and client.get("/epgx/index.json").status_code == 200
