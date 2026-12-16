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
    assert id_tails("VseTV_4_ntv") == ["4_ntv", "ntv"] and id_tails("plain") == []


def test_base_is_iptvx_and_stalker_names_are_added():
    iptvx = [ch("ntv", "НТВ", "НТВ HD", icon="https://i/ntv.png", last=60), ch("lonely", "Одинокий", last=5)]
    stalker = [ch("VseTV_4_ntv", "НТВ <span>HD</span>", last=50), ch("only_stalker", "Единственный", last=9),
               ch("ShowTime_showtime-top-comedy", "Кинозал | ShowTime. TOP Comedy", last=70)]
    panel = [{"slug": "showtime-top-comedy", "name": "ShowTime TOP COMEDY"}]
    rows, doubts = unify(iptvx, stalker, panel)
    by = {r["id"]: r for r in rows}
    ntv = by["ntv"]  # ID берётся из IPTVX
    assert ntv["iptvx"] == "ntv" and ntv["stalker"] == ["VseTV_4_ntv"] and ntv["prog"] == "VseTV_4_ntv" and ntv["icon"] == "https://i/ntv.png"
    assert "VseTV_4_ntv" not in by and not doubts
    assert by["lonely"]["stalker"] == [] and by["lonely"]["prog"] is None
    assert by["only_stalker"]["iptvx"] is None and by["only_stalker"]["why"] == "нет в IPTVX"
    top = by["ShowTime_showtime-top-comedy"]
    assert top["panel"] == "ShowTime TOP COMEDY" and "ShowTime TOP COMEDY" in top["names"] and top["iptvx"] is None


def test_ambiguous_goes_to_doubts_not_merged():
    iptvx = [ch("nashe", "Наше", "Наше SD"), ch("nashe-music", "#НАШЕ music", "#НАШЕ"), ch("nashe-krutoe", "Наше крутое")]
    stalker = [ch("VseTV_Kino_nashe-hd", "Наше"), ch("x_krutoe", "Наше крутое HD")]
    rows, doubts = unify(iptvx, stalker)
    by = {r["id"]: r for r in rows}
    assert "VseTV_Kino_nashe-hd" in by and by["VseTV_Kino_nashe-hd"]["iptvx"] is None  # не склеено
    assert doubts and doubts[0]["stalker"] == "VseTV_Kino_nashe-hd" and {c["id"] for c in doubts[0]["cands"]} == {"nashe", "nashe-music"}
    assert by["nashe-krutoe"]["stalker"] == ["x_krutoe"]
    assert "Наше крутое" not in by["nashe"]["names"] and "Наше крутое" not in by["nashe-music"]["names"]
    # решение человека применяется
    rows2, doubts2 = unify(iptvx, stalker, ov={"links": {"VseTV_Kino_nashe-hd": "nashe"}})
    assert {r["id"]: r for r in rows2}["nashe"]["stalker"] == ["VseTV_Kino_nashe-hd"] and not doubts2


def test_overrides_edit_id_and_names():
    iptvx = [ch("a", "Альфа", "Альфа HD", "Лишнее")]
    rows, _ = unify(iptvx, [], ov={"ids": {"a": "alfa-new"}, "add": {"a": ["Альфа плюс"]}, "drop": {"a": ["Лишнее"]}})
    r = rows[0]
    assert r["id"] == "alfa-new" and r["key"] == "a" and r["edited"] and "Альфа плюс" in r["names"] and "Лишнее" not in r["names"]


def test_http_list_xml_and_edit(authorized, services):
    client, csrf = authorized
    base = services.epgx.directory

    def put(source, channels):
        folder = base / source
        (folder / "epg").mkdir(parents=True, exist_ok=True)
        (folder / "channels.json.gz").write_bytes(gzip.compress(json.dumps({"updated": 1, "channels": channels}).encode()))
        (folder / "meta.json").write_text(json.dumps({"updated": 100, "channels": len(channels), "programmes": 1, "seconds": 1}))
        services.epgx.state["sources"].setdefault(source, {})["enabled"] = True

    put("stalker-all", [ch("VseTV_4_ntv", "НТВ", last=1790003600)])
    put("iptvx", [ch("ntv", "НТВ", "НТВ HD", icon="https://i/ntv.png"), ch("one", "Один")])
    stalker_file = services.stalker.epgall.path
    stalker_file.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(stalker_file, "wt", encoding="utf-8") as f:
        f.write('<?xml version="1.0"?>\n<tv>\n<channel id="VseTV_4_ntv"><display-name>НТВ</display-name></channel>\n'
                '<programme start="20261126100000 +0000" stop="20261126110000 +0000" channel="VseTV_4_ntv"><title>Новости Stalker</title></programme>\n</tv>\n')
    iptvx_file = services.extepg.path("iptvx", "epg_lite.xml.gz")
    iptvx_file.parent.mkdir(parents=True, exist_ok=True)
    iptvx_file.write_bytes(gzip.compress('<tv><programme start="20261126100000 +0000" stop="20261126110000 +0000" channel="ntv"><title>Новости IPTVX</title></programme>'
                                         '<programme start="20261126100000 +0000" stop="20261126110000 +0000" channel="one"><title>Фильм IPTVX</title></programme></tv>'.encode()))
    assert client.get("/epgx/all/channels.json").status_code == 404
    assert client.post("/api/admin/epgx/player/rebuild").status_code == 403
    services.playerlist.build(force=True)
    data = client.get("/epgx/all/channels.json").json()
    ids = {r["id"]: r for r in data["channels"]}
    assert set(ids) == {"ntv", "one"} and ids["ntv"]["stalker"] == ["VseTV_4_ntv"] and data["stats"]["iptvx"] == 2
    xml = gzip.decompress(client.get("/epgx/file/player.xml.gz").content).decode()
    assert "Новости Stalker" in xml and "Новости IPTVX" not in xml and "Фильм IPTVX" in xml and '<channel id="ntv">' in xml
    page = client.get("/epgx/view/all/")
    assert page.status_code == 200 and "НТВ HD" in page.text and "i/ntv.png" in page.text
    # вошли в панель — на странице есть правка; без входа — только просмотр
    assert "data-key='ntv'" in page.text and "/epgx/view/edit.js" in page.text and "Вы вошли в панель" in page.text
    assert "csrf" in client.get("/epgx/view/edit.js").text and "data-key=" in client.get("/epgx/view/all/ntv").text.replace("class=editbox ", "")
    saved_cookies = dict(client.cookies)
    client.cookies.clear()
    anon = client.get("/epgx/view/all/")
    assert "data-key" not in anon.text and "edit.js" not in anon.text and "Вы вошли" not in anon.text
    assert "editbox" not in client.get("/epgx/view/all/ntv").text
    for name, value in saved_cookies.items():
        client.cookies.set(name, value)
    assert "Один" in client.get("/epgx/view/all/?q=один").text
    assert client.get("/epgx/view/all/ntv").status_code == 200 and client.get("/epgx/view/all/nope").status_code == 404
    # правки: новый ID и название
    assert client.post("/api/admin/epgx/player/edit", json={"key": "one", "new_id": "odin", "add": ["Первый"]}, headers=csrf).status_code == 200
    for _ in range(100):
        if not services.playerlist.running:
            break
        import time
        time.sleep(0.1)
    ids = {r["id"]: r for r in client.get("/epgx/all/channels.json").json()["channels"]}
    assert "odin" in ids and "Первый" in ids["odin"]["names"]
    found = client.get("/api/admin/epgx/player/channels?q=перв").json()
    assert found["total"] == 1 and found["rows"][0]["key"] == "one"
    assert client.get("/api/admin/epgx/player/doubts").json() == {"doubts": []}
    # расписание нарезки
    bad = client.put("/api/admin/epgx/schedule", json={"id": "iptvx", "mode": "times", "times": ["99:00"]}, headers=csrf)
    assert bad.status_code == 422
    good = client.put("/api/admin/epgx/schedule", json={"id": "iptvx", "mode": "times", "times": ["9:00", "18:30"]}, headers=csrf)
    assert good.status_code == 200 and next(s for s in good.json()["sources"] if s["id"] == "iptvx")["sched"] == {"mode": "times", "times": ["09:00", "18:30"]}
    assert client.get("/epgx/view/").status_code == 200 and client.get("/epgx/index.json").status_code == 200


def test_schedule_due_modes(services):
    epgx = services.epgx
    src = next(s for s in epgx.sources() if s["id"] == "iptvx")
    epgx.set_schedule("iptvx", "manual", [])
    assert epgx.due(src, 10**10) is False
    epgx.set_schedule("iptvx", "auto", [])
    assert epgx.schedule("iptvx") == {"mode": "auto", "times": []}
    slot = epgx.last_slot(["00:00", "12:00"], 1790000000)
    assert slot is not None and slot <= 1790000000 and 1790000000 - slot < 86400
