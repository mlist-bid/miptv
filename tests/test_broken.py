from miptv import broken, health
from miptv.db import Database


def make_db(tmp_path):
    db = Database(tmp_path / "t.db")
    with db.write() as c:
        c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title) VALUES('1','Битый','',2000,'x',0,'Мировое кино',0,'битый')")
        c.execute("INSERT INTO films(portal_id,title,original_title,year,cmd,hd,category,added,folded_title) VALUES('2','Целый','',2000,'x',0,'Мировое кино',0,'целый')")
    return db


def film(db, fid):
    row = db.one("SELECT id,title FROM films WHERE id=?", (fid,))
    return {"film_id": row["id"], "title": row["title"]}


def test_three_failures_at_same_place_make_film_bad(tmp_path):
    db = make_db(tmp_path)
    f = film(db, 1)
    broken.record(db, "ch", f, "stall", 46, now=1000)
    broken.record(db, "ch", f, "stall", 47, now=1100)
    assert not db.all("SELECT * FROM bad_films")
    broken.record(db, "ch", f, "stall", 48, now=1200)
    row = db.one("SELECT * FROM bad_films")
    assert row["film_id"] == 1 and row["status"] == "bad" and "46" in row["reason"] and row["incidents"] == 3
    assert broken.bad_ids(db) == {1}


def test_skip_and_mux_reject_are_immediate_but_mux_burst_is_not_blame(tmp_path):
    db = make_db(tmp_path)
    for i in range(10):
        broken.record(db, f"ch{i}", film(db, 2), "mux", now=500 + i)   # общий обрыв мультиплексора — не вина фильма
    assert not db.all("SELECT * FROM bad_films")
    broken.record(db, "ch", film(db, 1), "ffmpeg_skip", 30, 183, "tail", now=1000)
    assert db.one("SELECT reason FROM bad_films WHERE film_id=1")["reason"].startswith("пропущен после повторных попыток")
    broken.record(db, "ch", film(db, 2), "mux_reject", now=1100)
    assert broken.bad_ids(db) == {1, 2}


def test_clear_returns_film_and_only_new_failures_count(tmp_path):
    db = make_db(tmp_path)
    f = film(db, 1)
    broken.record(db, "ch", f, "stall_skip", 50, now=1000)
    broken.clear(db, 1, now=2000)
    assert broken.bad_ids(db) == set()
    broken.record(db, "ch", f, "stall", 50, now=2100)   # одного нового сбоя мало
    assert broken.bad_ids(db) == set()
    broken.record(db, "ch", f, "stall_skip", 50, now=2200)
    assert broken.bad_ids(db) == {1}
    broken.mark(db, 2, now=3000)
    assert broken.bad_ids(db) == {1, 2}
    assert [x["film_id"] for x in broken.listing(db)["films"]][:2]


def test_bad_film_leaves_plans(tmp_path):
    from miptv.schedule import Schedule
    db = make_db(tmp_path)
    broken.mark(db, 1)
    with db.read() as conn:
        found = Schedule.rules_candidates(conn, {"categories": []})
    assert [r["id"] for r in found] == [2]


def test_health_report_links_incidents_with_load_and_link_loss(tmp_path):
    db = make_db(tmp_path)
    base = 1_800_000_000 // 3600 * 3600
    with db.write() as c:
        for i in range(120):
            c.execute("INSERT INTO health_samples(at,load1,cpu_idle,iowait,steal,mem_free,link_ms,playing,stale,procs,lag) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (base + i * 30, 6.0, 30.0, 0.0, 0.0, 1000, None if i == 40 else 20.0, 40, 5 if i == 40 else 0, 79, 0))
    for i in range(4):
        broken.record(db, f"c{i}", film(db, 1), "mux", now=base + 1200 + i)
    result = health.report(db, days=3650, now=base + 4000)
    hour = result["hours"][0]
    assert hour["incidents"] == 4 and hour["mux"] == 4 and hour["link_lost"] == 1 and hour["stale_max"] == 5
    assert "связь" in result["verdict"].lower()


def test_cpu_shares_and_sample_runs(tmp_path):
    assert health.cpu_shares([100, 0, 0, 100, 0, 0, 0, 0], [150, 0, 0, 200, 50, 0, 0, 0])[0] == 50.0
    db = make_db(tmp_path)

    class Cfg:
        root = tmp_path

    h = health.Health(db, Cfg())
    health.link_ms = lambda host, port, timeout=3.0: 12.5
    h.sample(now=1000)
    h.sample(now=1030)
    row = db.one("SELECT * FROM health_samples ORDER BY at DESC LIMIT 1")
    assert row["link_ms"] == 12.5 and row["playing"] == 0


def test_sampler_lag_is_recorded_and_named_in_verdict(tmp_path):
    db = make_db(tmp_path)
    base = 1_800_000_000 // 3600 * 3600
    with db.write() as c:
        for i in range(120):
            c.execute("INSERT INTO health_samples(at,load1,cpu_idle,iowait,steal,mem_free,link_ms,playing,stale,procs,lag) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (base + i * 30, 2.0, 60.0, 0.0, 0.0, 1000, 20.0, 40, 0, 79, 75.0 if i == 40 else 0.0))
    for i in range(4):
        broken.record(db, f"c{i}", film(db, 1), "mux", now=base + 1200 + i)
    result = health.report(db, days=3650, now=base + 4000)
    assert result["hours"][0]["lag_max"] == 75.0 and "замирали" in result["verdict"]


def test_timeline_incidents_collect_and_duplicate_column_migration(tmp_path):
    import sqlite3
    db = make_db(tmp_path)
    base = 1_800_000_000 // 600 * 600
    with db.write() as c:
        for i in range(40):
            c.execute("INSERT INTO health_samples(at,load1,cpu_idle,iowait,steal,mem_free,link_ms,playing,stale,procs,lag) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (base + i * 30, 3.0 + i / 10, 50.0, 0.0, 0.0, 1000, None if i == 5 else 20.0, 40, 0, 79, 30.0 if i == 7 else 0.0))
        c.execute("INSERT INTO stalker_samples(at,online,cpu,load1,mem_used,rx,tx) VALUES(?,?,?,?,?,?,?)", (base + 60, 500, 12.0, 1.0, 10.0, 1, 1))
    broken.record(db, "ch", film(db, 1), "ffmpeg", 10, 183, "tail", now=base + 100)
    broken.record(db, "ch2", film(db, 1), "mux", now=base + 110)
    tl = health.timeline(db, days=1, now=base + 1200)
    first = tl["points"][0]
    assert first["inc"] == 2 and first["mux"] == 1 and first["lost"] == 1 and first["lag"] == 30.0 and first["scpu"] == 12.0
    res = health.incidents(db, days=1, kind="ffmpeg", now=base + 1200)
    assert [r["code"] for r in res["rows"]] == [183] and {c["kind"] for c in res["counts"]} == {"ffmpeg", "mux"}
    info = health.collect_info(db, None)
    assert {i["table"] for i in info["items"]} >= {"health_samples", "incidents", "bad_films", "stalker_samples", "channel_log"}
    assert any(i["rows"] == 40 for i in info["items"] if i["table"] == "health_samples")
    # повторное открытие базы, где колонка lag уже есть: миграция не падает
    path = tmp_path / "dup.db"
    Database(path)
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version=%d" % (raw.execute("PRAGMA user_version").fetchone()[0] - 1))
    raw.commit()
    raw.close()
    Database(path)


def test_restart_caused_cuts_are_labeled_and_do_not_blame_film(tmp_path):
    from miptv import broken, health
    db = Database(tmp_path / "t.db")
    now = 1_000_000.0
    broken.record(db, "—", {}, "restart", detail="версия", now=now)
    film = {"film_id": 7, "title": "Фильм"}
    for i in range(6):
        broken.record(db, "c%d" % i, film, "cut", minute=40, code=0, now=now + 20 + i)
    assert not db.all("SELECT * FROM bad_films")      # перезапуск панели — не вина фильма
    rows = health.incidents(db, days=1, now=now + 100)["rows"]
    assert [r for r in rows if r["kind"] == "cut"] and all(r.get("cause") == "restart" for r in rows if r["kind"] == "cut")
    points = health.timeline(db, days=1, now=now + 100)["points"]
    assert sum(p["inc"] for p in points) == 0 and sum(p.get("rst", 0) for p in points) == 6
    broken.record(db, "c9", film, "cut", minute=40, code=0, now=now + 3600)
    assert health.incidents(db, days=1, now=now + 3700)["rows"][0].get("cause") is None


def test_health_sample_records_new_measures(tmp_path):
    from miptv import health
    db = Database(tmp_path / "t.db")
    class C: root = tmp_path
    h = health.Health(db, C())
    h.sample(now=1_000_000); h.sample(now=1_000_030)
    row = db.one("SELECT disk_free,rss,fds,ssh FROM health_samples ORDER BY at DESC")
    assert row["disk_free"] is not None and row["rss"] is not None and row["fds"] is not None and row["ssh"] is not None


def test_failure_at_the_very_end_is_not_blame_and_recheck_frees_film(tmp_path):
    import json
    db = make_db(tmp_path)
    with db.write() as c:
        c.execute("UPDATE films SET media=? WHERE id=1", (json.dumps({"duration": 45 * 60}),))
    f = film(db, 1)
    broken.record(db, "ch", f, "stall_skip", 44, now=1000)      # серия закончилась и переключилась
    assert not db.all("SELECT * FROM bad_films")
    # старая запись в красном списке (до исправления) снимается пересмотром
    with db.write() as c:
        c.execute("INSERT INTO bad_films(film_id,title,first_at,last_at,incidents,kind,reason,minute) VALUES(1,'Битый',1,1,1,'stall_skip','x',44)")
    assert broken.recheck(db, now=2000) == 1 and broken.bad_ids(db) == set()
    row = broken.listing(db)["films"][0]
    assert row["status"] == "cleared" and row["duration_min"] == 45 and row["advice"]


def test_many_needs_several_separate_showings_and_kinds_have_advice(tmp_path):
    db = make_db(tmp_path)
    f = film(db, 1)
    for i, m in enumerate((10, 30, 50, 70, 90)):                # пять обрывов в один вечер: фильм играл с запинками
        broken.record(db, "ch", f, "cut", m, now=1000 + i * 300)
    assert not db.all("SELECT * FROM bad_films")
    broken.record(db, "ch", f, "cut", 20, now=1000 + 86400)     # и ещё в другой день — теперь нестабилен
    assert db.one("SELECT kind FROM bad_films")["kind"] == "many"
    assert "Перекодируйте" in broken.listing(db)["films"][0]["advice"]
