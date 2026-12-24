from miptv.syncmap import SyncMap, epg_state, stream


class Portal:
    configured = True

    def all(self, sql, args=()):
        if "ch_links" in sql:
            return [{"ch_id": 1, "url": "ffrt2 http://195.234.6.155:11331/Vkus_HD_aaa", "status": 1, "priority": 0},
                    {"ch_id": 2, "url": "ffrt2 http://195.234.6.153:8555/Kino_bbb/video.m3u8", "status": 1, "priority": 0},
                    {"ch_id": 3, "url": "http://10.1.2.3:80/77/index.m3u8?token=SECRET", "status": 1, "priority": 0},
                    {"ch_id": 4, "url": "http://195.234.6.153:8555/Off_ccc/video.m3u8", "status": 1, "priority": 0},
                    {"ch_id": 5, "url": "http://195.234.6.155:8000/Sport_new/video.m3u8", "status": 1, "priority": 0},
                    {"ch_id": 6, "url": "http://195.234.6.155:8000/Hid_ddd/video.m3u8", "status": 1, "priority": 0}]
        if "epg_setting" in sql:
            return [{"id_prefix": "iptvx.one_"}]
        row = lambda i, name, on, epg, genre: {"id": i, "number": i * 10, "name": name, "status": on, "xmltv_id": epg, "cmd": "", "genre": genre}
        return [row(1, "Вкус <span style=color:lime>HD</span>", 1, "iptvx.one_vkus", "Cognitive"), row(2, "Кино &amp; Ко", 1, "", "Cognitive"),
                row(3, "Region TV", 1, "x", "USA"), row(4, "Выключенный", 0, "", "Cognitive"), row(5, "Спорт", 1, "a", "Sports"), row(6, "Скрытый", 1, "b", "Sports")]


class Repo:
    def run(self, sql, args=(), *, read=False):
        assert read
        row = lambda i, name, url, hide, epg, group: {"id": i, "name": name, "url": url, "hide": hide, "tvg_id": epg, "group_name": group}
        return [row(1, "Вкус HD", "http://195.234.6.153:8555/Vkus_HD_aaa/video.m3u8", 0, "vkus", "Познавательные"),
                row(2, "Кино &amp; Ко", "http://195.234.6.153:8555/Kino_bbb/video.m3u8", 0, "None", "Фильмы"),
                row(3, "Off", "http://195.234.6.153:8555/Off_ccc/video.m3u8", 0, "None", "Познавательные"),
                row(4, "СПОРТ", "http://195.234.6.155:8000/Sport_old/video.m3u8", 0, "z", "Спортивные"),
                row(5, "Скрытый", "http://195.234.6.155:11001/Hid_ddd", 1, "b", "Спортивные"),
                row(6, "Лишний", "http://1.2.3.4/a.m3u8", 0, "None", "Прочее"),
                row(7, "Вкус копия", "http://195.234.6.155:11331/Vkus_HD_aaa", 0, "None", "Познавательные")]


def prepare(services):
    services.stalker.db, services.playlists.repo, services.playlists.configured = Portal(), Repo(), True
    services.syncmap = SyncMap(services)
    return services.syncmap


def test_compare_portal_and_playlist(services):
    data = prepare(services).load()
    rows = {r["name"] or r["pname"]: r for r in data["rows"]}
    assert {k: r["state"] for k, r in rows.items()} == {"Вкус HD": "both", "Кино & Ко": "both", "Region TV": "missing", "Выключенный": "sdis",
                                                       "Спорт": "both", "Скрытый": "hidden", "Лишний": "extra"}
    assert rows["Вкус HD"]["epg_state"] == "prefix" and rows["Вкус HD"]["pid"] == 1 and rows["Вкус HD"]["kind"] == "astra"
    assert rows["Спорт"]["how"] == "name" and rows["Спорт"]["epg_state"] == "diff"
    assert rows["Region TV"]["kind"] == "ext" and "SECRET" not in rows["Region TV"]["url"]
    assert rows["Кино & Ко"]["group_diff"] and rows["Кино & Ко"]["target"] == "Познавательные" and not rows["Вкус HD"]["group_diff"]
    assert data["totals"] == {"stalker": 6, "stalker_on": 5, "playlist": 7, "playlist_on": 6, "doubles": 1, "typo": 0, "by_name": 1}


def test_stream_and_epg_helpers():
    from miptv.syncmap import typo
    a, b = (stream(f"http://195.234.6.155:83/sweet/streams.php?id={i}&token=T{i}")for i in (1, 2))
    assert a[0] != b[0] and "T1" not in a[0] + a[3]
    assert typo(["own:BHT_BG_Qd98xpCfeL8Rn7CA7n"], "own:BHT_BG_Qd98xpCfel8Rn7CA7n") and not typo(["own:Sport_new"], "own:Kino_bbb")
    assert stream("https://panel.example/live/USERKEY/kino/index.m3u8", {"panel.example"}) == ("kino:kino", "kino", "panel.example:443", "https://panel.example:443/…/kino")
    assert stream("")[1] == "none" and stream("http://[bad/")[1] == "none"
    assert epg_state("p_a", "a", {"p_"}) == "prefix" and epg_state("p_a", "a", set()) == "diff" and epg_state("", "", set()) == "none"


def test_sync_api_filters_marks_and_export(services, admin_client):
    prepare(services)
    client, password = admin_client
    assert client.post("/api/admin/sync/search", json={}).status_code in (401, 403)
    session = client.post("/api/admin/login", json={"login": "operator", "password": password}).json()
    client.headers["X-CSRF-Token"] = session.get("csrf") or client.get("/api/admin/session").json()["csrf"]
    found = client.post("/api/admin/sync/search", json={"state": "missing"}).json()
    assert found["total"] == 1 and found["facets"]["state"]["both"] == 3 and found["facets"]["kind"] == {"ext": 1}
    assert client.post("/api/admin/sync/marks", json={"mark": "yes", "filter": {"state": "missing"}, "expect": 5}).status_code == 409
    assert client.post("/api/admin/sync/marks", json={"mark": "yes", "filter": {"state": "missing"}, "expect": 1}).json() == {"changed": 1}
    assert client.post("/api/admin/sync/search", json={"mark": "yes"}).json()["rows"][0]["name"] == "Region TV"
    assert client.post("/api/admin/sync/marks", json={"mark": "", "ids": [3, 999]}).json() == {"changed": 1}
    assert client.post("/api/admin/sync/search", json={"mark": "yes"}).json()["total"] == 0
    assert "Region TV" in client.get("/api/admin/sync/export", params={"filter": '{"state":"missing"}'}).text
    assert next(g for g in client.get("/api/admin/sync/groups").json() if g["group"] == "USA")["missing"] == 1
