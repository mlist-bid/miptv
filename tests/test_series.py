import json
from types import SimpleNamespace

from miptv import series
from miptv.catalog import catalog_query
from miptv.schedule import FUTURE, Schedule


def season(index, name, episodes, year="1994", base="http://video.invalid/Friends", s=1):
    return {"id": str(index), "name": name, "o_name": name, "year": year, "time": "", "series": list(range(1, episodes + 1)),
            "cmd": f"{base}/s{s:02d}/S{s:02d}E01.mkv", "category_id": "8"}


FRIENDS = [season(11, "Друзья / Друзі [S01] [ua] [ru]", 3), season(12, "Друзья / Друзі [S02] [ua] [ru]", 2, "1995", s=2),
           season(20, "Друзья / Друзі [S010] [ua] [ru]", 2, "2003", s=10)]


def test_helpers_parse_portal_names_and_episode_links():
    assert series.base_name("Друзья / Друзі [S01] [ua] [ru]") == "Друзья / Друзі"
    assert series.base_name("Паутина Шарлотты / Павутиння Шарлотти [ua] [ru]") == "Паутина Шарлотты / Павутиння Шарлотти"
    assert series.season_number({"name": "Друзья / Друзі [S010] [ua] [ru]"}) == 10
    assert series.season_number({"name": "Фильм", "cmd": "http://x/s03/S03E01.mkv"}) == 3
    assert series.episode_url("http://x/s07/S07E01.mkv", 12) == "http://x/s07/S07E12.mkv"
    assert series.episode_url("http://x/s01/S01E001.mkv", 7) == "http://x/s01/S01E007.mkv"
    assert series.slugify("Друзья / Друзі") == "druzya-druzi"
    shows = series.group(FRIENDS + [FRIENDS[0] | {"id": "99"}, {"id": "5", "name": "Фильм", "series": [], "cmd": "http://x/1.mkv"}])
    assert len(shows) == 1 and shows[0].short == "Друзья"
    assert [s.season for s in shows[0].seasons] == [1, 2, 10]  # повтор сезона отброшен, S010 → 10
    assert shows[0].public()["episodes"] == 7


def make_channel(services, show):
    series.import_show(services.db, show, show.seasons, {})
    rules = {"genres": [], "genre_names": [], "categories": [show.category], "sequential": True, "shuffle": False}
    import json
    with services.db.write() as db:
        db.execute("INSERT INTO channels(id,name,rules,mode) VALUES(?,?,?,?)",
                   ("druzya", "Друзья", json.dumps(rules), "film_library"))
    return "druzya"


def test_episodes_play_in_order_and_loop(services):
    show = series.group(FRIENDS)[0]
    channel = make_channel(services, show)
    clock = [1_800_000_000.0]
    queue = Schedule(services.db, lambda: clock[0])
    queue.fill(channel)
    titles = [r["title"] for r in services.db.all(
        "SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? ORDER BY s.position", (channel,))]
    assert titles[:8] == ["Друзья · 1 сезон, 1 серия", "Друзья · 1 сезон, 2 серия", "Друзья · 1 сезон, 3 серия",
                          "Друзья · 2 сезон, 1 серия", "Друзья · 2 сезон, 2 серия", "Друзья · 10 сезон, 1 серия",
                          "Друзья · 10 сезон, 2 серия", "Друзья · 1 сезон, 1 серия"]  # после последней — снова первая
    assert queue.view(channel)[-1]["ends"] >= clock[0] + FUTURE
    # дополнение очереди продолжает с места остановки, порядок не сбивается
    head = queue.peek(channel)
    assert queue.claim(channel, head, 1320)
    clock[0] += 1320
    queue.finish(channel, head["id"], "played")
    last = services.db.one("SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? "
                           "AND s.state='queued' ORDER BY s.position DESC LIMIT 1", (channel,))["title"]
    before = len(queue.view(channel))
    queue.fill(channel)
    after = [r["title"] for r in services.db.all(
        "SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? AND s.state='queued' "
        "ORDER BY s.position", (channel,))]
    order = [f"Друзья · {s} сезон, {e} серия" for s, e in ((1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (10, 1), (10, 2))]
    assert len(after) >= before
    for previous, current in zip(after, after[1:]):
        assert current == order[(order.index(previous) + 1) % 7]
    assert last in order


def test_episodes_stay_out_of_the_film_catalog(services, films):
    show = series.group(FRIENDS)[0]
    series.import_show(services.db, show, show.seasons, {})
    assert not [r for r in catalog_query(services.db, "Друзья") if "серия" in r["title"]]
    assert len(catalog_query(services.db)) == 3  # только фильмы из сканирования
    assert services.db.all("SELECT 1 FROM films WHERE series IS NOT NULL")
    # повторный импорт не создаёт дубликатов
    assert series.import_show(services.db, show, show.seasons, {}) == 0


def test_admin_series_search_and_channel(authorized, services, stalker, monkeypatch):
    client, headers = authorized
    stalker.pages = [FRIENDS]
    monkeypatch.setattr(services.media, "probe", lambda url: SimpleNamespace(duration=1320.0))
    found = client.get("/api/admin/series/search", params={"q": "Друз"}).json()
    assert len(found) == 1 and found[0]["title"] == "Друзья" and found[0]["episodes"] == 7 and found[0]["channel"] is None
    assert [s["season"] for s in found[0]["seasons"]] == [1, 2, 10]
    body = {"base": found[0]["base"], "item_ids": ["11", "12"], "name": "miptv Друзья", "start": False}
    made = client.post("/api/admin/series/channel", json=body, headers=headers)
    assert made.status_code == 201, made.text
    made = made.json()
    assert made["created"] and made["episodes"] == 5 and made["id"] == "druzya"
    channel = services.db.one("SELECT name,rules FROM channels WHERE id='druzya'")
    assert channel["name"] == "miptv Друзья" and '"sequential": true' in channel["rules"]
    assert services.db.one("SELECT minutes FROM films WHERE series IS NOT NULL LIMIT 1")["minutes"] == 22.0
    # тот же сериал ещё раз: канал не дублируется, новый сезон добавляется в тот же канал
    client.get("/api/admin/series/search", params={"q": "Друз"})
    again = client.post("/api/admin/series/channel", json=body | {"item_ids": ["20"]}, headers=headers).json()
    assert not again["created"] and again["id"] == "druzya" and again["episodes_added"] == 2
    assert services.db.one("SELECT count(*) AS n FROM channels WHERE rules LIKE '%sequential%'")["n"] == 1
    assert client.get("/api/admin/series/search", params={"q": "Друз"}).json()[0]["channel"]["id"] == "druzya"
    # сохранение формы канала (без поля sequential) не должно ломать порядок серий
    rules = __import__("json").loads(services.db.one("SELECT rules FROM channels WHERE id='druzya'")["rules"])
    form = {k: v for k, v in rules.items() if k not in {"sequential", "genre_names"}} | {
        "id": "druzya", "name": "miptv Друзья", "position": 0, "mode": "film_library", "device": "", "slug": "druzya"}
    assert client.put("/api/admin/channels/druzya", json=form, headers=headers).status_code == 200
    saved = __import__("json").loads(services.db.one("SELECT rules FROM channels WHERE id='druzya'")["rules"])
    assert saved["sequential"] is True and saved["shuffle"] is False
    # устаревший результат и пустой выбор
    assert client.post("/api/admin/series/channel", json=body | {"base": "нет такого"}, headers=headers).status_code == 409
    assert client.post("/api/admin/series/channel", json=body | {"item_ids": ["999"]}, headers=headers).status_code == 422


def test_one_channel_from_several_series_in_order(authorized, services, stalker, monkeypatch):
    client, headers = authorized
    sheldon = [season(31, "Детство Шелдона [S01] [ru]", 2, "2017", "http://video.invalid/Young", 1)]
    stalker.pages = [FRIENDS + sheldon]
    monkeypatch.setattr(services.media, "probe", lambda url: SimpleNamespace(duration=1320.0))
    found = {item["title"]: item for item in client.get("/api/admin/series/search", params={"q": "ер"}).json()}
    friends, young = found["Друзья"], found["Детство Шелдона"]
    first = client.post("/api/admin/series/channel", json={"base": friends["base"], "item_ids": ["11"], "name": "Комедии", "start": False}, headers=headers).json()
    channel = first["id"]
    second = client.post("/api/admin/series/channel", json={"base": young["base"], "item_ids": ["31"], "channel_id": channel, "start": False}, headers=headers)
    assert second.status_code == 201, second.text
    assert not second.json()["created"] and second.json()["id"] == channel
    cats = __import__("json").loads(services.db.one("SELECT rules FROM channels WHERE id=?", (channel,))["rules"])["categories"]
    assert cats == [friends["category"], young["category"]]
    assert services.db.one("SELECT count(*) AS n FROM channels WHERE rules LIKE '%sequential%'")["n"] == 1
    assert client.get("/api/admin/series/channels").json()[0]["shows"] == ["Друзья", "Детство Шелдона"]
    queue = Schedule(services.db)
    queue.fill(channel)
    titles = [r["title"] for r in services.db.all(
        "SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? ORDER BY s.position", (channel,))]
    # сначала весь первый сериал, потом второй, потом снова первый
    assert titles[:6] == ["Друзья · 1 сезон, 1 серия", "Друзья · 1 сезон, 2 серия", "Друзья · 1 сезон, 3 серия",
                          "Детство Шелдона · 1 сезон, 1 серия", "Детство Шелдона · 1 сезон, 2 серия", "Друзья · 1 сезон, 1 серия"]
    bad = client.post("/api/admin/series/channel", json={"base": young["base"], "item_ids": ["31"], "channel_id": "нет"}, headers=headers)
    assert bad.status_code == 409


def test_every_admin_script_is_served(admin_client):
    """Страница не открывается целиком, если хоть один импортируемый модуль админки не отдаётся (так было в v1.21)."""
    import re
    from pathlib import Path
    client, _ = admin_client
    static = Path(__file__).parent.parent / "miptv/admin/static"
    for script in static.glob("*.js"):
        assert client.get(f"/admin/static/{script.name}").status_code == 200, script.name
        for name in re.findall(r"from '\./([\w.-]+\.js)'|import '\./([\w.-]+\.js)'", script.read_text(encoding="utf-8")):
            for module in name:
                if module:
                    assert client.get(f"/admin/static/{module}").status_code == 200, module


def test_migration_repairs_series_channel_rules(tmp_path):
    import json
    from miptv.db import Database
    path = tmp_path / "m.db"
    Database(path)
    db = Database(path)
    with db.write() as conn:
        conn.execute("INSERT INTO channels(id,name,rules,mode) VALUES('s','S',?,'film_library')",
                     (json.dumps({"categories": ["Сериал: Друзья"], "shuffle": True}, ensure_ascii=False),))
        conn.execute("PRAGMA user_version=10")
    from miptv.db import MIGRATIONS
    with db.write() as conn:
        for statement in MIGRATIONS[10].split(";"):
            if statement.strip():
                conn.execute(statement)
    rules = json.loads(db.one("SELECT rules FROM channels WHERE id='s'")["rules"])
    assert rules["sequential"] is True and rules["shuffle"] is False


def test_franchise_channel(authorized, services, stalker):
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [[movie(1, "Форсаж 2", minutes=100) | {"year": "2003"}, movie(2, "Форсаж", minutes=106) | {"year": "2001"},
                      movie(3, "Лето"), movie(4, "Форсаж 3", minutes=104) | {"year": "2006"}]]
    assert services.scanner.scan("full")
    found = client.get("/api/admin/franchise/search", params={"q": "форсаж"}).json()
    assert [f["year"] for f in found["films"]] == [2001, 2003, 2006] and found["channels"] == []
    ids = [f["id"] for f in found["films"]][::-1]  # порядок в запросе не важен: сортируем по году
    made = client.post("/api/admin/franchise/channel", json={"film_ids": ids, "name": "miptv Кинофраншизы", "start": False}, headers=headers)
    assert made.status_code == 201, made.text
    channel_id = made.json()["id"]
    assert made.json()["created"] and made.json()["added"] == 3 and made.json()["total"] == 3
    # очередь идёт по годам и по кругу
    services.schedule.fill(channel_id)
    titles = [r["title"] for r in services.db.all(
        "SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? ORDER BY s.position LIMIT 4", (channel_id,))]
    assert titles == ["Форсаж", "Форсаж 2", "Форсаж 3", "Форсаж"]
    # другая франшиза в тот же канал; форма канала не ломает правила
    again = client.post("/api/admin/franchise/channel", json={"film_ids": [found["films"][0]["id"]], "name": "miptv кинофраншизы", "start": False}, headers=headers)
    assert again.json()["id"] == channel_id and not again.json()["created"] and again.json()["added"] == 0
    assert client.get("/api/admin/franchise/search", params={"q": "форсаж"}).json()["channels"][0]["id"] == channel_id
    assert client.post("/api/admin/franchise/channel", json={"film_ids": [99999]}, headers=headers).status_code == 422


def test_franchise_groups_keep_franchise_order(authorized, services, stalker):
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [[movie(1, "Форсаж 2") | {"year": "2003"}, movie(2, "Форсаж") | {"year": "2001"},
                      movie(3, "Бэтмен") | {"year": "1989"}, movie(4, "Бэтмен возвращается") | {"year": "1992"}]]
    assert services.scanner.scan("full")
    ids = {r["title"]: r["id"] for r in services.db.all("SELECT id,title FROM films")}
    made = client.post("/api/admin/franchise/channel", headers=headers, json={"start": False, "name": "Франшизы", "groups": [
        [ids["Форсаж 2"], ids["Форсаж"]], [ids["Бэтмен возвращается"], ids["Бэтмен"]]]})
    assert made.status_code == 201 and made.json()["total"] == 4
    services.schedule.fill(made.json()["id"])
    titles = [r["title"] for r in services.db.all(
        "SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? ORDER BY s.position LIMIT 5", (made.json()["id"],))]
    # франшизы не перемешиваются по годам: сначала «Форсаж» по годам, потом «Бэтмен»
    assert titles == ["Форсаж", "Форсаж 2", "Бэтмен", "Бэтмен возвращается", "Форсаж"]
    assert client.get("/api/admin/franchise/channels").json()[0]["id"] == made.json()["id"]


def test_franchise_accepts_many_groups(authorized, services, stalker):
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [[movie(i, f"Фильм {i}") for i in range(1, 4)]]
    assert services.scanner.scan("full")
    ids = [r["id"] for r in services.db.all("SELECT id FROM films")]
    # час работы в панели: сотни франшиз в одной «корзине» — раньше валилось «Некорректные поля запроса: groups»
    done = client.post("/api/admin/franchise/channel", headers=headers, json={"start": False, "groups": [[ids[0]]] * 150 + [[ids[1], ids[2]]]})
    assert done.status_code == 201 and done.json()["total"] == 3


def test_manual_season_order_across_series(authorized, services, stalker, monkeypatch):
    client, headers = authorized
    sheldon = [season(31, "Детство Шелдона [S01] [ru]", 1, "2017", "http://video.invalid/Young", 1)]
    stalker.pages = [FRIENDS + sheldon]
    monkeypatch.setattr(services.media, "probe", lambda url: SimpleNamespace(duration=1320.0))
    found = {item["title"]: item for item in client.get("/api/admin/series/search", params={"q": "ер"}).json()}
    friends, young = found["Друзья"], found["Детство Шелдона"]
    channel = client.post("/api/admin/series/channel", json={"base": friends["base"], "item_ids": ["11", "12"], "name": "К", "start": False}, headers=headers).json()["id"]
    client.post("/api/admin/series/channel", json={"base": young["base"], "item_ids": ["31"], "channel_id": channel, "start": False}, headers=headers)
    order = [[friends["category"], 1], [young["category"], 1], [friends["category"], 2]]
    assert client.post(f"/api/admin/series/channel/{channel}/order", json={"order": order}, headers=headers).status_code == 200
    Schedule(services.db).fill(channel)
    titles = [r["title"] for r in services.db.all(
        "SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? ORDER BY s.position", (channel,))]
    assert titles[:7] == ["Друзья · 1 сезон, 1 серия", "Друзья · 1 сезон, 2 серия", "Друзья · 1 сезон, 3 серия",
                          "Детство Шелдона · 1 сезон, 1 серия", "Друзья · 2 сезон, 1 серия", "Друзья · 2 сезон, 2 серия",
                          "Друзья · 1 сезон, 1 серия"]
    # дописать сезон в конец, прежний порядок сохраняется
    r = client.post(f"/api/admin/series/channel/{channel}/order", json={"order": [[friends["category"], 10]], "append": True}, headers=headers)
    assert r.json()["seasons"] == 4
    assert client.post("/api/admin/series/channel/нет/order", json={"order": order}, headers=headers).status_code == 409


def test_stale_search_cache_is_rebuilt_automatically(authorized, services, stalker, monkeypatch):
    client, headers = authorized
    stalker.pages = [FRIENDS]
    monkeypatch.setattr(services.media, "probe", lambda url: SimpleNamespace(duration=1320.0))
    base = series.group(FRIENDS)[0].base
    # поиска в этой «сессии» не было (память пуста, как после перезапуска панели): сериал находится заново сам
    done = client.post("/api/admin/series/channel", json={"base": base, "item_ids": ["11"], "start": False}, headers=headers)
    assert done.status_code == 201, done.text
    gone = client.post("/api/admin/series/channel", json={"base": "Нет такого сериала", "item_ids": ["1"], "start": False}, headers=headers)
    assert gone.status_code == 409


def test_franchise_manual_order_and_replace(authorized, services, stalker):
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [[movie(1, "Железный человек") | {"year": "2008"}, movie(2, "Железный человек 2") | {"year": "2010"},
                      movie(3, "Мстители") | {"year": "2012"}, movie(4, "Железный человек 3") | {"year": "2013"}]]
    assert services.scanner.scan("full")
    ids = {r["title"]: r["id"] for r in services.db.all("SELECT id,title FROM films")}
    made = client.post("/api/admin/franchise/channel", headers=headers, json={"start": False, "name": "Marvel", "ordered": True,
                       "film_ids": [ids["Железный человек"], ids["Железный человек 2"]]}).json()
    channel = made["id"]
    listed = client.get(f"/api/admin/franchise/channel/{channel}/films").json()
    assert [f["title"] for f in listed] == ["Железный человек", "Железный человек 2"]
    # через время: новые фильмы встают МЕЖДУ уже имеющимися, как расставил пользователь (не по годам и не в конец)
    order = [ids["Железный человек"], ids["Мстители"], ids["Железный человек 2"], ids["Железный человек 3"]][::1]
    order = [order[0], order[2], order[1], order[3]]  # ЖЧ, ЖЧ2, Мстители, ЖЧ3 — «хронология» задана вручную
    again = client.post("/api/admin/franchise/channel", headers=headers, json={"start": False, "name": "Marvel", "ordered": True, "replace": True, "film_ids": [order[0], order[2], order[1], order[3]]})
    assert again.status_code == 201 and again.json()["total"] == 4
    titles = [f["title"] for f in client.get(f"/api/admin/franchise/channel/{channel}/films").json()]
    assert titles == ["Железный человек", "Мстители", "Железный человек 2", "Железный человек 3"]
    services.schedule.fill(channel)
    first = [r["title"] for r in services.db.all(
        "SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? ORDER BY s.position LIMIT 5", (channel,))]
    assert first == titles + ["Железный человек"]
    # убранный из списка уходит из канала
    client.post("/api/admin/franchise/channel", headers=headers, json={"start": False, "name": "Marvel", "ordered": True, "replace": True, "film_ids": [ids["Мстители"]]})
    assert [f["title"] for f in client.get(f"/api/admin/franchise/channel/{channel}/films").json()] == ["Мстители"]
    assert client.get("/api/admin/franchise/channel/нет/films").status_code == 404


def test_rule_channel_can_become_manual_list(authorized, services, stalker):
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [[movie(1, "Первый") | {"year": "2001"}, movie(2, "Второй") | {"year": "2005"}]]
    assert services.scanner.scan("full")
    assert client.post("/api/admin/channels", json={"id": "rules1", "name": "По правилам", "categories": ["Мировое кино"]}, headers=headers).status_code == 201
    rule_channel = next(c for c in client.get("/api/admin/channels").json() if c["id"] == "rules1")
    done = client.post(f"/api/admin/channels/{rule_channel['id']}/manual", json={"keep": True}, headers=headers)
    assert done.status_code == 200, done.text
    after = next(c for c in client.get("/api/admin/channels").json() if c["id"] == rule_channel["id"])
    assert after["rules"]["franchise"] and after["rules"]["manual_only"] and after["rules"]["sequential"]
    films = client.get(f"/api/admin/franchise/channel/{rule_channel['id']}/films").json()
    assert len(films) == done.json()["kept"]
    assert client.post(f"/api/admin/channels/{rule_channel['id']}/manual", json={}, headers=headers).status_code == 409


def test_people_search_and_drafts(tmp_path):
    from miptv.catalog import card, people, catalog_query
    from miptv.db import Database
    assert people("Чарли Шин, Чарли Шин; Лесли Нильсен") == "Чарли Шин, Лесли Нильсен"
    row = card({"id": 1, "cmd": "x", "name": "Горячие головы", "actors": "Чарли Шин, Кэри Элвес", "director": "Джим Абрахамс"}, "Мировое кино")
    assert row[10][3] == "Чарли Шин, Кэри Элвес" and row[10][4] == "Джим Абрахамс"
    db = Database(tmp_path / "a.db")
    with db.write() as c:
        c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title,actors,director,people_folded) VALUES('1','Горячие головы','',1991,'x',0,'Мировое кино',0,'горячие головы','Чарли Шин','Джим Абрахамс',?)",
                  ("чарли шин, джим абрахамс",))
    assert [r["title"] for r in catalog_query(db, person="Чарли Шин")] == ["Горячие головы"]
    assert catalog_query(db, person="Брюс") == []


def test_rating_source_filter(tmp_path):
    from miptv.catalog import catalog_query
    from miptv.db import Database
    db = Database(tmp_path / "b.db")
    with db.write() as c:
        for i, (a, k) in enumerate(((8.0, 5.0), (5.0, 8.0))):
            c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title,rating_imdb,rating_kp) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (str(i), f"f{i}", "", 2000, "x", 0, "Мировое кино", 0, f"f{i}", a, k))
    assert [r["title"] for r in catalog_query(db, min_rating=7, rating_src="imdb")] == ["f0"]
    assert [r["title"] for r in catalog_query(db, min_rating=7, rating_src="kp")] == ["f1"]


def test_catalog_paging_and_count(tmp_path):
    from miptv.catalog import catalog_query
    from miptv.db import Database
    db = Database(tmp_path / "c.db")
    with db.write() as c:
        for i in range(7):
            c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title,suitable) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (str(i), f"f{i}", "", 2000 - i, "x", 0, "Мировое кино", 0, f"f{i}", 0 if i == 6 else None))
    assert catalog_query(db, usable=True, count=True) == 6
    first = catalog_query(db, usable=True, by_year=True, limit=4)
    second = catalog_query(db, usable=True, by_year=True, limit=4, offset=4)
    assert [r["year"] for r in first + second] == [1995, 1996, 1997, 1998, 1999, 2000]


def test_year_range_and_rating_range(tmp_path):
    from miptv.catalog import catalog_query
    from miptv.db import Database
    db = Database(tmp_path / "d.db")
    with db.write() as c:
        for i, (y, r) in enumerate(((1990, 5.0), (1995, 7.0), (2000, 9.0), (2005, 8.0))):
            c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title,rating_imdb) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (str(i), f"f{i}", "", y, "x", 0, "Мировое кино", 0, f"f{i}", r))
    assert sorted(r["year"] for r in catalog_query(db, year_min=1991, year_max=2000)) == [1995, 2000]
    assert [r["year"] for r in catalog_query(db, min_rating=7, max_rating=8.5, rating_src="imdb", by_year=True)] == [1995, 2005]
    assert catalog_query(db, year_min=1995, year_max=2005, min_rating=7, max_rating=9, count=True) == 3




XMLTV = """<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="comedy"><display-name>Кинокомедия</display-name></channel>
<channel id="news"><display-name>Новости</display-name></channel>
<programme start="20261125180000 +0100" stop="20261125194000 +0100" channel="comedy"><title>Горячие головы</title></programme>
<programme start="20261125200000 +0100" stop="20261125220000 +0100" channel="comedy"><title>Титаник (1997)</title></programme>
<programme start="20261125220000 +0100" stop="20261125234000 +0100" channel="comedy"><title>Неизвестное кино</title></programme>
<programme start="20261126180000 +0100" stop="20261126194000 +0100" channel="comedy"><title>Горячие головы</title></programme>
<programme start="20261125180000 +0100" stop="20261125190000 +0100" channel="comedy"><title>Друзья, 3 сезон, 5 серия</title></programme>
<programme start="20261125180000 +0100" stop="20261125190000 +0100" channel="news"><title>Новости</title></programme>
</tv>""".encode("utf-8")


def test_epg_import_parse_and_match(tmp_path, monkeypatch):
    import gzip, io
    from miptv import epgimport
    from miptv.db import Database
    channels, films, total = epgimport.parse_guide(io.BytesIO(XMLTV))
    assert channels == {"comedy": "Кинокомедия", "news": "Новости"} and total == 6
    assert [f[1] for f in films] == ["Горячие головы", "Титаник (1997)", "Неизвестное кино", "Горячие головы"]  # серия и новости отброшены
    names, guides = epgimport.parse_playlist('#EXTM3U url-tvg="http://a/e.xml.gz,http://b/e.xml"\n#EXTINF:-1 tvg-id="comedy" tvg-name="x",Кинокомедия\nhttp://s/1\n')
    assert names == {"comedy": "Кинокомедия"} and guides == ["http://a/e.xml.gz", "http://b/e.xml"]
    assert epgimport.norm("Х/ф «Горячие головы» [ua] [ru]") == "горячие головы" and epgimport.year_of("Титаник (1997)") == 1997
    db = Database(tmp_path / "e.db")
    with db.write() as c:
        for i, (t, o, y) in enumerate((("Горячие головы", "Hot Shots!", 1991), ("Титаник / Титанік [ua] [ru]", "Titanic", 1997), ("Титаник", "Titanic", 1953))):
            c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title) VALUES(?,?,?,?,?,?,?,?,?)",
                      (str(i), t, o, y, "x", 0, "Мировое кино", 0, t.casefold()))
    importer = epgimport.Importer(db)
    monkeypatch.setattr(epgimport, "open_url", lambda url: io.BytesIO(gzip.compress(XMLTV)) if False else io.BytesIO(XMLTV))
    source = importer.load("http://example.invalid/e.xml")
    assert db.one("SELECT count(*) n FROM epg_channels WHERE source=?", (source,))["n"] == 1  # новости без фильмов не попали
    result = epgimport.match(db, source, "comedy")
    by = {r["title"]: r for r in result}
    assert by["Горячие головы"]["status"] == "found" and by["Горячие головы"]["count"] == 2
    assert by["Титаник (1997)"]["status"] == "found" and by["Титаник (1997)"]["candidates"][0]["year"] == 1997  # год из EPG выбрал нужный
    assert by["Неизвестное кино"]["status"] == "none"
    with db.write() as c:       # повторы с годом и без — один фильм; порядок слов — «похожее»
        c.execute("INSERT INTO epg_films(source,channel_id,title,start,stop) VALUES(?,?,?,?,?)", (source, "comedy", "Горячие головы (1991)", 9e9, 9e9 + 6000))
        c.execute("INSERT INTO epg_films(source,channel_id,title,start,stop) VALUES(?,?,?,?,?)", (source, "comedy", "Головы горячие", 9e9 + 1, 9e9 + 6001))
    again = {r["title"]: r for r in epgimport.match(db, source, "comedy")}
    assert again["Горячие головы (1991)"]["count"] == 3 and again["Горячие головы (1991)"]["titles"] == 2 and again["Горячие головы (1991)"]["status"] == "found"
    assert again["Головы горячие"]["status"] == "similar"
    typed = epgimport.match_titles(db, ["Титаник (1997)", "", "Совсем нет такого"])
    assert [r["status"] for r in typed] == ["found", "none"] and typed[0]["candidates"][0]["year"] == 1997
    with db.write() as c:
        c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title) VALUES('9','Титаник 2','Titanic II',2010,'x',0,'Мировое кино',0,'титаник 2')")
    more = epgimport.match_titles(db, ["Титаник"])[0]
    assert [f["title"] for f in more["related"]] == ["Титаник 2"] and len(more["candidates"]) >= 1
    assert epgimport.Importer(db).load("http://example.invalid/e.xml") == source  # повторная загрузка заменяет, не дублирует
    for bad in ("file:///etc/passwd", "http://127.0.0.1/x", "ftp://x/y"):
        try:
            epgimport.check_host(bad)
            raise AssertionError(bad)
        except epgimport.ImportError_:
            pass


def test_epg_open_url_reads_gzip_and_plain(monkeypatch):
    import gzip, io
    from miptv import epgimport

    class Opener:
        def __init__(self, data):
            self.data = data

        def open(self, request, timeout=0):
            return io.BytesIO(self.data)

    monkeypatch.setattr(epgimport, "check_host", lambda url: None)
    for payload in (XMLTV, gzip.compress(XMLTV)):
        monkeypatch.setattr(epgimport, "build_opener", lambda handler, data=payload: Opener(data))
        stream = epgimport.open_url("http://example.invalid/x")
        channels, films, _ = epgimport.parse_guide(stream)
        assert channels["comedy"] == "Кинокомедия" and len(films) == 4


def test_epg_auto_update_order_and_multi_links(authorized, services, stalker, monkeypatch):
    import io, json
    from miptv import epgimport
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [[movie(1, "Горячие головы") | {"year": "1991"}, movie(2, "Титаник") | {"year": "1997"},
                      movie(3, "Универсальный солдат 2: Возвращение") | {"year": "1999"}, movie(4, "Лето")]]
    assert services.scanner.scan("full")
    ids = {r["title"]: r["id"] for r in services.db.all("SELECT id,title FROM films")}
    made = client.post("/api/admin/franchise/channel", headers=headers, json={"film_ids": [ids["Лето"]], "name": "ShowTime Stars", "start": False})
    channel_id = made.json()["id"]
    monkeypatch.setattr(epgimport, "open_url", lambda url: io.BytesIO(XMLTV + b"" if False else XMLTV_AUTO))
    source = services.importer.load("http://example.invalid/a.xml")
    # похожее название: «Универсальный солдат 2» ↔ «…: Возвращение» — предлагается, но сам не отмечается
    by = {r["title"]: r for r in epgimport.match(services.db, source, "stars")}
    assert by["Универсальный солдат 2"]["status"] == "similar" and by["Титаник (1997)"]["status"] == "found"
    # два источника на один канал не затирают друг друга
    for epg_channel in ("stars", "stars2"):
        assert client.post("/api/admin/epg-import/link", headers=headers, json={"channel": channel_id, "source": source, "epg_channel": epg_channel, "auto": True}).status_code == 200
    info = client.get(f"/api/admin/channels/{channel_id}/epg-sources").json()
    assert len(info["links"]) == 2 and info["auto"]["enabled"] is True and info["franchise"]
    # автообновление: дописывает только однозначно найденные новые; «похожие» не трогает; повтор ничего не добавляет
    services.importer.fetch = lambda url: source
    assert services.autoupdate.run_channel(channel_id).startswith("Автообновление из EPG: добавлено 2")  # Горячие головы + Титаник
    films = [r["film_id"] for r in services.db.all("SELECT film_id FROM channel_films WHERE channel=? ORDER BY position", (channel_id,))]
    assert films == [ids["Лето"], ids["Горячие головы"], ids["Титаник"]]
    assert "добавлено 0" in services.autoupdate.run_channel(channel_id)
    # расписание: вс/пн в 03:00 по времени сервера
    assert client.put(f"/api/admin/channels/{channel_id}/epg-auto", headers=headers, json={"enabled": True, "days": "1", "hour": 3}).status_code == 200
    from datetime import datetime
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("Europe/Berlin")
    monday_early = datetime(2026, 11, 23, 2, 0, tzinfo=zone).timestamp()
    monday_night = datetime(2026, 11, 23, 3, 5, tzinfo=zone).timestamp()
    tuesday = datetime(2026, 11, 24, 4, 0, tzinfo=zone).timestamp()
    assert services.autoupdate.due(monday_early) == [] and services.autoupdate.due(tuesday) == []
    assert services.autoupdate.due(monday_night) == [channel_id]
    assert services.autoupdate.execute(channel_id)
    done_at = services.db.one("SELECT last_run FROM epg_auto WHERE channel=?", (channel_id,))["last_run"]
    assert done_at and services.db.one("SELECT count(*) n FROM channel_log WHERE channel=? AND message NOT LIKE 'Очередь будущих%'", (channel_id,))["n"] == 1
    # порядок: вперемешку и обратно; EPG пересобирается; не-франшизный канал не трогаем
    assert client.put(f"/api/admin/channels/{channel_id}/order", headers=headers, json={"shuffle": True}).json() == {"shuffle": True}
    rules = json.loads(services.db.one("SELECT rules FROM channels WHERE id=?", (channel_id,))["rules"])
    assert rules["sequential"] is False and rules["shuffle"] is True and rules["manual_only"] and rules["franchise"]
    assert client.post(f"/api/admin/channels/{channel_id}/reshuffle", headers=headers).status_code == 200
    assert client.put(f"/api/admin/channels/{channel_id}/order", headers=headers, json={"shuffle": False}).json() == {"shuffle": False}
    # счётчики по источнику и форма настроек канала со своим списком (порядок = «Перемешивать», список остаётся своим)
    link = client.get(f"/api/admin/channels/{channel_id}/epg-sources").json()["links"][0]
    assert link["added"] >= 1 and link["checked"] and link["fetched"] and link["films"] is not None
    form = {"id": channel_id, "name": "ShowTime Stars", "position": 180, "shuffle": True, "manual_only": True, "categories": [], "genres": [], "slug": channel_id}
    assert client.put(f"/api/admin/channels/{channel_id}", json=form, headers=headers).status_code == 200
    rules = json.loads(services.db.one("SELECT rules FROM channels WHERE id=?", (channel_id,))["rules"])
    assert rules["franchise"] and rules["manual_only"] and rules["sequential"] is False and rules["shuffle"] is True and rules["categories"] == []
    assert client.put(f"/api/admin/channels/{channel_id}", json=form | {"shuffle": False}, headers=headers).status_code == 200
    assert json.loads(services.db.one("SELECT rules FROM channels WHERE id=?", (channel_id,))["rules"])["sequential"] is True
    # отвязка последнего источника выключает автообновление
    for epg_channel in ("stars", "stars2"):
        client.delete(f"/api/admin/epg-import/link?channel_id={channel_id}&source={source}&epg_channel={epg_channel}", headers=headers)
    assert not services.db.all("SELECT 1 FROM epg_auto WHERE channel=?", (channel_id,))
    shuffled = client.post("/api/admin/franchise/channel", headers=headers, json={"film_ids": [ids["Лето"]], "name": "Вперемешку", "start": False, "shuffle": True}).json()["id"]
    assert json.loads(services.db.one("SELECT rules FROM channels WHERE id=?", (shuffled,))["rules"])["sequential"] is False


XMLTV_AUTO = """<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="stars"><display-name>BKU Stars</display-name></channel>
<channel id="stars2"><display-name>Киномания</display-name></channel>
<programme start="20261125200000 +0100" stop="20261125220000 +0100" channel="stars"><title>Горячие головы</title></programme>
<programme start="20261125220000 +0100" stop="20261126010000 +0100" channel="stars"><title>Титаник (1997)</title></programme>
<programme start="20261126010000 +0100" stop="20261126030000 +0100" channel="stars"><title>Универсальный солдат 2</title></programme>
<programme start="20261125200000 +0100" stop="20261125220000 +0100" channel="stars2"><title>Титаник (1997)</title></programme>
</tv>""".encode("utf-8")


def test_epg_import_cancel(authorized, services):
    client, headers = authorized
    assert client.post("/api/admin/epg-import/cancel", headers=headers).json() == {"stopped": False}  # нечего останавливать
    import subprocess, sys, time
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    services.importer.proc = proc
    assert client.post("/api/admin/epg-import/cancel", headers=headers).json() == {"stopped": True}
    for _ in range(50):
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    assert proc.poll() is not None and services.importer.cancelled
    services.importer.proc = None


def test_scan_schedule_due_and_start(authorized, services, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    client, headers = authorized
    zone = ZoneInfo("Europe/Berlin")
    monday_4 = datetime(2026, 11, 23, 4, 0, tzinfo=zone).timestamp()
    monday_5 = datetime(2026, 11, 23, 5, 10, tzinfo=zone).timestamp()
    tuesday = datetime(2026, 11, 24, 6, 0, tzinfo=zone).timestamp()
    assert client.get("/api/admin/catalog/scan-schedule").json()["enabled"] is False
    assert services.autoupdate.scan_due(monday_5) is False  # выключено
    saved = client.put("/api/admin/catalog/scan-schedule", headers=headers, json={"enabled": True, "days": "1", "hour": 5, "mode": "new"}).json()
    assert saved["enabled"] and saved["days"] == "1" and saved["hour"] == 5
    assert not services.autoupdate.scan_due(monday_4) and not services.autoupdate.scan_due(tuesday) and services.autoupdate.scan_due(monday_5)
    started = []
    monkeypatch.setattr(services.scanner, "start", lambda mode: started.append(mode) or True)
    assert services.autoupdate.scan_tick(monday_5) is True and started == ["new"]
    assert services.db.one("SELECT last_run FROM scan_auto")["last_run"]
    # сегодня уже запускали; занятый сканер — не запускать
    with services.db.write() as conn:
        conn.execute("UPDATE scan_auto SET last_run=?", (monday_5,))
    assert services.autoupdate.scan_due(monday_5 + 60) is False
    assert client.put("/api/admin/catalog/scan-schedule", headers=headers, json={"enabled": True, "days": "", "hour": 5}).status_code == 422


def test_new_films_distribution_and_insert_after(authorized, services, stalker):
    import json as _json
    from miptv.newfilms import distribute
    from miptv.schedule import Schedule
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [[movie(1, "Первый"), movie(2, "Второй"), movie(3, "Третий"), movie(4, "Четвёртый")]]
    assert services.scanner.scan("full")
    ids = {r["title"]: r["id"] for r in services.db.all("SELECT id,title FROM films")}
    everything = {"categories": [], "genres": [], "shuffle": True}
    with services.db.write() as conn:
        conn.execute("INSERT INTO channels(id,name,rules,mode,position) VALUES('auto','Авто',?,'film_library',10)", (_json.dumps(everything),))
        conn.execute("INSERT INTO channels(id,name,rules,mode,position) VALUES('own','Свой',?,'film_library',20)",
                     (_json.dumps({"franchise": True, "manual_only": True, "sequential": True, "categories": []}),))
    done = distribute(services, 0)
    assert done["films"] == 4 and done["channels"] == {"auto": 4}      # свой список и сериалы автоматически не пополняются
    news = client.get("/api/admin/catalog/recent?days=7").json()
    assert len(news) == 4 and all([c["id"] for c in item["channels"]] == ["auto"] for item in news)
    assert services.db.one("SELECT count(*) n FROM channel_log WHERE channel='auto' AND message LIKE 'Новинки каталога%'")["n"] == 1
    assert services.db.one("SELECT count(*) n FROM channel_log WHERE channel='auto' AND message LIKE 'Очередь будущих фильмов пересобрана: в канал попали новинки%'")["n"] == 1
    assert client.post("/api/admin/catalog/recent/distribute?days=7", headers=headers).json()["films"] == 4
    orphans = client.get("/api/admin/catalog/orphans").json()
    assert orphans["total"] == 0 and orphans["films"] == []           # «авто» берёт всё — вне каналов фильмов нет
    assert client.get("/api/admin/catalog/unsuitable").json() == []
    with services.db.write() as conn:
        conn.execute("UPDATE channels SET rules=? WHERE id='auto'", (_json.dumps({"manual_only": True, "categories": []}),))
    orphans = client.get("/api/admin/catalog/orphans").json()
    assert orphans["total"] == 4 and len(orphans["films"]) == 4
    one = client.get("/api/admin/catalog/orphans?q=" + orphans["films"][0]["title"][:3]).json()
    assert one["total"] >= 1
    with services.db.write() as conn:
        conn.execute("UPDATE channels SET rules=? WHERE id='auto'", (_json.dumps(everything),))
    # вставка своего фильма после выбранной серии (канал по порядку)
    for position, title in enumerate(["Первый", "Второй", "Третий"], 1):
        client.post("/api/admin/channels/own/pool", headers=headers, json={"film_ids": [ids[title]]})
    client.post("/api/admin/channels/own/pool", headers=headers, json={"film_ids": [ids["Четвёртый"]], "after": ids["Первый"]})
    rules = {"franchise": True, "manual_only": True, "sequential": True}
    with services.db.read() as conn:
        order = [r["id"] for r in Schedule.pool(conn, "own", rules)]
    assert order == [ids["Первый"], ids["Четвёртый"], ids["Второй"], ids["Третий"]]
    # «в начало списка», «вперемешку» и «перемешать весь список» для канала со своим списком
    answer = client.post("/api/admin/channels/own/pool", headers=headers, json={"film_ids": [ids["Третий"]], "place": "start"}).json()
    assert answer == {"added": 0, "moved": 1}          # фильм уже был в канале: переставлен, а не добавлен второй раз
    with services.db.read() as conn:
        assert [r["id"] for r in Schedule.pool(conn, "own", rules)] == [ids["Третий"], ids["Первый"], ids["Четвёртый"], ids["Второй"]]
    client.post("/api/admin/channels/own/pool", headers=headers, json={"film_ids": [ids["Первый"]], "place": "end"})
    with services.db.read() as conn:
        assert [r["id"] for r in Schedule.pool(conn, "own", rules)][-2:] == [ids["Первый"], ids["Четвёртый"]]   # Четвёртый привязан после Первого
    client.post("/api/admin/channels/own/pool", headers=headers, json={"film_ids": [ids["Второй"]], "place": "shuffle"})
    order_info = client.get(f"/api/admin/channels/own/order?ids={ids['Первый']}").json()
    assert order_info["total"] == 4 and order_info["shuffle"] is False and any(i["id"] == ids["Первый"] for i in order_info["items"])
    done = client.post("/api/admin/channels/own/shuffle-list", headers=headers).json()
    assert done == {"manual": True}
    with services.db.read() as conn:
        assert sorted(r["id"] for r in Schedule.pool(conn, "own", rules)) == sorted(ids[t] for t in ("Первый", "Второй", "Третий", "Четвёртый"))


def test_films_between_seasons_of_new_series_channel(authorized, services, stalker, monkeypatch):
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [FRIENDS + [movie(901, "Фильм до"), movie(902, "Фильм между"), movie(903, "Фильм после")]]
    assert services.scanner.scan("full")
    ids = {r["title"]: r["id"] for r in services.db.all("SELECT id,title FROM films")}
    monkeypatch.setattr(services.media, "probe", lambda url: SimpleNamespace(duration=1320.0))
    found = client.get("/api/admin/series/search", params={"q": "ру"}).json()
    friends = next(item for item in found if item["title"] == "Друзья")
    channel = client.post("/api/admin/series/channel", json={"base": friends["base"], "item_ids": ["11", "12"], "name": "К", "start": False}, headers=headers).json()["id"]
    cat = friends["category"]
    assert client.post(f"/api/admin/series/channel/{channel}/order", json={"order": [[cat, 1], [cat, 2]]}, headers=headers).status_code == 200
    items = [{"film": ids["Фильм до"]}, {"season": [cat, 1]}, {"film": ids["Фильм между"]}, {"season": [cat, 2]}, {"film": ids["Фильм после"]}]
    assert client.post(f"/api/admin/series/channel/{channel}/films", json={"items": items}, headers=headers).json()["films"] == 3
    rules = json.loads(services.db.one("SELECT rules FROM channels WHERE id=?", (channel,))["rules"])
    with services.db.read() as conn:
        order = [conn.execute("SELECT title FROM films WHERE id=?", (r["id"],)).fetchone()["title"] for r in Schedule.pool(conn, channel, rules)]
    assert order[0] == "Фильм до"
    assert order[4] == "Фильм между" and len(order) == 8
    assert order[-1] == "Фильм после"
    assert client.post("/api/admin/series/channel/нет/films", json={"items": items}, headers=headers).status_code == 409


def test_remove_films_and_seasons_from_channel_live(authorized, services, stalker, monkeypatch):
    from tests.conftest import movie
    client, headers = authorized
    stalker.pages = [FRIENDS + [movie(901, "Лишний"), movie(902, "Нужный")]]
    assert services.scanner.scan("full")
    ids = {r["title"]: r["id"] for r in services.db.all("SELECT id,title FROM films")}
    monkeypatch.setattr(services.media, "probe", lambda url: SimpleNamespace(duration=1320.0))
    found = client.get("/api/admin/series/search", params={"q": "ру"}).json()
    friends = next(item for item in found if item["title"] == "Друзья")
    channel = client.post("/api/admin/series/channel", json={"base": friends["base"], "item_ids": ["11", "12"], "name": "К", "start": False}, headers=headers).json()["id"]
    cat = friends["category"]
    client.post(f"/api/admin/series/channel/{channel}/order", json={"order": [[cat, 1], [cat, 2]]}, headers=headers)
    client.post(f"/api/admin/channels/{channel}/pool", headers=headers, json={"film_ids": [ids["Лишний"], ids["Нужный"]]})
    Schedule(services.db).fill(channel)
    info = client.get(f"/api/admin/channels/{channel}/seasons").json()
    assert [(s["season"], s["episodes"]) for s in info["seasons"]] == [(1, 3), (2, 2)] and info["films"] == 2
    # убрать один фильм и один сезон
    assert client.post(f"/api/admin/channels/{channel}/remove", headers=headers, json={"film_ids": [ids["Лишний"]]}).json()["removed"] == 1
    assert client.post(f"/api/admin/channels/{channel}/remove", headers=headers, json={"series": friends["base"], "season": 2}).json()["removed"] == 2
    assert client.post(f"/api/admin/channels/{channel}/remove", headers=headers, json={"film_ids": [ids["Лишний"]]}).status_code == 422
    rules = json.loads(services.db.one("SELECT rules FROM channels WHERE id=?", (channel,))["rules"])
    with services.db.read() as conn:
        left = [conn.execute("SELECT title FROM films WHERE id=?", (r["id"],)).fetchone()["title"] for r in Schedule.pool(conn, channel, rules)]
    assert "Лишний" not in left and not any("2 сезон" in t for t in left) and "Нужный" in left
    assert [pair[1] for pair in rules["season_order"]] == [1]
    queued = [r["title"] for r in services.db.all("SELECT f.title FROM schedule s JOIN films f ON f.id=s.film_id WHERE s.channel=? AND s.state='queued'", (channel,))]
    assert "Лишний" not in queued and not any("2 сезон" in t for t in queued)
    assert len(client.get(f"/api/admin/channels/{channel}/excluded").json()) == 3
    # вернуть
    assert client.post(f"/api/admin/channels/{channel}/restore", headers=headers, json={"film_ids": [ids["Лишний"]]}).status_code == 200
    with services.db.read() as conn:
        assert ids["Лишний"] in [r["id"] for r in Schedule.pool(conn, channel, rules)]
    # канал «по правилам»: убранный фильм не возвращается, хотя подходит
    with services.db.write() as conn:
        conn.execute("INSERT INTO channels(id,name,rules,mode,position) VALUES('mult','Мульт',?,'film_library',30)", (json.dumps({"categories": [], "genres": []}),))
    before = len(client.get("/api/admin/channels/mult/pool?limit=500").json()["items"])
    assert client.post("/api/admin/channels/mult/remove", headers=headers, json={"film_ids": [ids["Нужный"]]}).json()["removed"] == 1
    assert len(client.get("/api/admin/channels/mult/pool?limit=500").json()["items"]) == before - 1
