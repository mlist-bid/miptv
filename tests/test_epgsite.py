"""«Сайт ЭПГ портала»: план переноса, защита записи, применение и откат — на подставных базах."""
import threading

import pytest
from fastapi import HTTPException

from miptv.stalker_epg import StalkerEpgSite, hours_ago


class Local:
    def __init__(self):
        self.settings = {}

    def one(self, sql, args=()):
        v = self.settings.get(args[0])
        return {"value": v} if v is not None else None

    def all(self, sql, args=()):
        return [{"key": k, "value": v} for k, v in self.settings.items() if k.startswith("STALKER_EPG_PEND_")]

    def write(self):
        outer = self

        class Ctx:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, args=()):
                if sql.startswith("DELETE"):
                    outer.settings.pop(args[0], None)
                else:
                    outer.settings[args[0]] = args[1]
        return Ctx()


class DB:
    def __init__(self):
        self.itv = {1: {"id": 1, "number": 1, "name": "Armenia 1", "status": 1, "xmltv_id": "armenia_a1", "genre": "x"},
                    2: {"id": 2, "number": 2, "name": "Shant TV", "status": 1, "xmltv_id": "armenia_shant", "genre": "x"},
                    3: {"id": 3, "number": 3, "name": "Первый", "status": 1, "xmltv_id": "other_1", "genre": "x"}}
        self.sources = [{"id": 7, "uri": "http://localhost/xmlt/mip_armenia.xml", "id_prefix": "armenia_"}]
        self.sql = []

    def all(self, sql, args=()):
        sql % tuple(args)      # как pymysql при args=(): одиночный «%» в тексте запроса — ошибка (так упал перенос в 1.167)
        if sql.startswith("SELECT status, COUNT"):
            return [{"status": 0, "n": 1}]
        n, prefix = args
        return [dict(c) for c in self.itv.values() if c["xmltv_id"][:n] == prefix]

    def one(self, sql, args=()):
        sql % tuple(args)
        if "SELECT *" in sql:
            return {"id": 7, "uri": "http://x/y.xml", "id_prefix": "x_", "status": 0, "lang_code": "ru", "etag": "abc", "updated": "2026"}
        if "epg_setting" in sql:
            return next((x for x in self.sources if x["uri"] == args[0] and x["id_prefix"] == args[1]), None)
        c = self.itv.get(args[0])
        return {"id": c["id"], "xmltv_id": c["xmltv_id"]} if c else None

    def execute(self, sql, args=()):
        self.sql.append(sql)
        if sql.startswith("UPDATE itv"):
            self.itv[args[1]]["xmltv_id"] = args[0]
            return None, 1
        if sql.startswith("INSERT INTO epg_setting"):
            self.sources.append({"id": 8, "uri": args[0], "id_prefix": args[1]})
            return 8, 1
        if sql.startswith("DELETE FROM epg_setting"):
            self.sources = [s for s in self.sources if s["id"] != args[0]]
            return None, 1
        raise AssertionError(sql)


class Service:
    def __init__(self):
        self.local, self.db, self.cache, self.cache_lock, self.journal = Local(), DB(), {}, threading.Lock(), []

    def epg(self):
        return {"sources": [{"id": s["id"], "uri": s["uri"], "id_prefix": s["id_prefix"], "updated": "2020-01-01 00:00:00", "disabled": False,
                             "channels": 2} for s in self.db.sources], "coverage": {"with_id": 3, "total": 3}}

    def log(self, *a):
        self.journal.append(a)
        return len(self.journal)

    def forget(self):
        pass


class Store:
    def list_packs(self):
        return [{"id": 1, "title": "Армения", "slug": "armenia", "group_name": "Страны", "stalker_prefix": "kit_armenia_", "channels_count": 2, "enabled": 1}]

    def get_pack(self, pid):
        return self.list_packs()[0] if pid == 1 else None

    def all(self, sql, args=()):
        return [{"id": 10, "slug": "armenia1", "name": "Armenia 1"}, {"id": 11, "slug": "shant", "name": "Shant"}]

    def stalker_matches(self, pid):
        return {11: [{"itv_id": 2, "xmltv_id": "armenia_shant", "number": 2, "name": "Shant TV", "status": 1, "match": "id"}]}


@pytest.fixture
def site():
    return StalkerEpgSite(Service(), Store())


def test_hours_ago_bad_value():
    assert hours_ago("мусор") is None and hours_ago("2020-01-01 00:00:00") > 24


def test_sources_state_and_local(site):
    data = site.sources()
    s = data["sources"][0]
    assert s["local"] and s["state"] == "stale" and data["write"] is True and data["packs"][0]["slug"] == "armenia"


def test_channels_by_prefix(site):
    names = [c["name"] for c in site.channels(7)["channels"]]
    assert names == ["Armenia 1", "Shant TV"]


def test_plan_matches_stored_and_by_name(site):
    plan = site.plan(7, 1)
    rows = {r["itv_id"]: r for r in plan["rows"]}
    assert plan["new_prefix"] == "armenia_" and plan["found"] == 2
    assert rows[1]["new_id"] == "armenia_armenia1" and rows[1]["how"] == "name"
    assert rows[2]["new_id"] == "armenia_shant" and rows[2]["how"] == "id"
    assert site.plan(7, 1, "x_")["rows"][0]["new_id"] == "x_armenia1"
    with pytest.raises(HTTPException) as e:
        site.plan(7, 99)
    assert e.value.status_code == 404


def test_write_can_be_switched_off(site):
    site.set_write("a", False)
    for call in (lambda: site.apply("a", 7, [{"itv_id": 1, "new_id": "kit_armenia_armenia1"}]), lambda: site.add_source("a", "https://x.y/z.xml", "kit_")):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 403
    assert site.service.db.itv[1]["xmltv_id"] == "armenia_a1"


def test_apply_and_undo(site):
    site.set_write("a", True)
    assert site.apply("a", 7, [{"itv_id": 1, "new_id": "kit_armenia_armenia1"}])["changed"] == 1
    assert site.service.db.itv[1]["xmltv_id"] == "kit_armenia_armenia1" and site.service.db.itv[3]["xmltv_id"] == "other_1"
    action = site.service.journal[-1]
    assert action[2] == "epgids" and action[5] == {"rows": [{"id": 1, "xmltv_id": "armenia_a1"}]}
    site.undo_ids(action[5])
    assert site.service.db.itv[1]["xmltv_id"] == "armenia_a1"


def test_apply_rejects_foreign_channel_and_bad_id(site):
    site.set_write("a", True)
    with pytest.raises(HTTPException) as e:
        site.apply("a", 7, [{"itv_id": 3, "new_id": "kit_x"}])
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        site.apply("a", 7, [{"itv_id": 1, "new_id": "a b"}])
    assert e.value.status_code == 422
    assert site.service.db.itv[3]["xmltv_id"] == "other_1"


def test_add_source_and_undo(site):
    site.set_write("a", True)
    assert site.add_source("a", "https://panel.mlist.bid/kit/armenia.xml.gz", "kit_armenia_")["id"] == 8
    assert site.add_source("a", "https://panel.mlist.bid/kit/armenia.xml.gz", "kit_armenia_") == {"id": 8, "existed": True}
    with pytest.raises(HTTPException):
        site.add_source("a", "ftp://x/y", "p_")
    site.undo_source(8)
    assert [s["id"] for s in site.service.db.sources] == [7]


def test_guess_translit_words_fuzzy():
    from miptv.stalker_epg import _latin, guess
    kit = [{"id": 1, "name": "9 Kanal", "slug": "9-kanal"}, {"id": 2, "name": "Discovery Channel HD", "slug": "discovery"},
           {"id": 3, "name": "Мега", "slug": "mega"}]
    translit = {_latin(c["name"]): c for c in kit}
    assert guess("9 Канал", kit, translit)[0]["id"] == 1 and guess("9 Канал", kit, translit)[1] == "translit"
    assert guess("Discovery", kit, translit)[0]["id"] == 2
    assert guess("Совсем другой", kit, translit)[0] is None


def test_draft_roundtrip(site):
    assert site.draft(7) is None
    saved = site.save_draft("a", 7, {"pack": 1, "prefix": "armenia_", "fmt": "xml", "ids": {"1": "armenia_armenia1", "2": "bad id"}})
    assert saved["fmt"] == "xml" and saved["ids"] == {"1": "armenia_armenia1"} and saved["saved_at"]
    assert site.draft(7)["pack"] == 1


def test_kit_build_triggers_stalker_refresh_then_switches_source_off(tmp_path):
    """Набор перестроен → источник включён, etag сброшен; Stalker перечитал (updated сменился) → источник выключен."""
    import os
    svc = Service()
    state = {"status": 1, "etag": "abc", "updated": "2026-12-12 05:00:00"}
    svc.db.sources = [{"id": 7, "uri": "https://panel.example/kit/armenia.xml.gz", "id_prefix": "armenia_"}]
    svc.db.configured = True
    sqls = []

    def all_(sql, args=()):
        return [{"id": 7, "uri": "https://panel.example/kit/armenia.xml.gz", "status": state["status"], "updated": state["updated"]}] if "FROM epg_setting" in sql and "status, COUNT" not in sql else [{"status": 0, "n": 1}]

    def one(sql, args=()):
        if "SHOW TABLES" in sql:
            return None                                    # нет таблицы расписания Stalker → старый путь: включить + сбросить etag
        return {"id": 7, "status": state["status"], "etag": state["etag"], "updated": state["updated"], "uri": "https://panel.example/kit/armenia.xml.gz"}

    def execute(sql, args=()):
        sqls.append((sql, args))
        if sql.startswith("UPDATE epg_setting SET status"):
            state["status"] = args[0]
        if sql.startswith("UPDATE epg_setting SET etag"):
            state["etag"] = None
        return None, 1
    svc.db.all, svc.db.one, svc.db.execute = all_, one, execute
    xml = tmp_path / "armenia.xml"
    xml.write_text("<tv/>")

    class Kit:
        def xml_path(self, slug, gz):
            return xml
    site = StalkerEpgSite(svc, Store())
    site.kit = Kit()
    assert site.kit_tick(1000.0) == 0                      # первый запуск только запоминает файл
    assert site.pending() == {}
    os.utime(xml, (xml.stat().st_atime, xml.stat().st_mtime + 100))
    assert site.kit_tick(1100.0) == 1                      # файл набора стал новее → просим Stalker
    assert state["etag"] is None and state["status"] == 0  # источник был выключен (on_value=0 → «включён» = 0)
    assert 7 in site.pending()
    assert site.kit_tick(1160.0) == 0 and state["status"] == 0   # Stalker ещё не перечитал — ничего не трогаем
    state["updated"] = "2026-12-12 06:00:00"               # Stalker перечитал
    state["status"] = 0
    assert site.kit_tick(1220.0) == 1
    assert state["status"] == 1 and site.pending() == {}   # выключен до следующего обновления


def test_kit_build_uses_stalker_own_schedule_and_restores_it(tmp_path):
    """Есть своё время в Stalker — панель не вмешивается. Нет — ставим ближайшую минуту и после обновления убираем."""
    import os
    svc = Service()
    state = {"updated": "2026-12-12 05:00:00", "sched": {"source_id": 7, "run_time": "06:00", "weekdays": 5, "last_run": "x"}}
    svc.db.configured = True
    sqls = []

    def all_(sql, args=()):
        return [{"id": 7, "uri": "https://panel.example/kit/armenia.xml.gz", "status": 0, "updated": state["updated"]}] if "FROM epg_setting" in sql and "status, COUNT" not in sql else [{"status": 0, "n": 1}]

    def one(sql, args=()):
        if "SHOW TABLES" in sql:
            return {"t": "admin_epg_schedule"}
        if "admin_epg_schedule" in sql:
            return dict(state["sched"]) if state["sched"] else None
        return {"id": 7, "status": 0, "etag": "abc", "updated": state["updated"], "uri": "https://panel.example/kit/armenia.xml.gz"}

    def execute(sql, args=()):
        sqls.append((sql, args))
        if sql.startswith("INSERT INTO admin_epg_schedule"):
            state["sched"] = {"source_id": args[0], "run_time": args[1], "weekdays": args[2]}
        if sql.startswith("DELETE FROM admin_epg_schedule"):
            state["sched"] = None
        if sql.startswith("UPDATE admin_epg_schedule SET run_time=%s, weekdays=%s, last_run"):
            state["sched"].update(run_time=args[0], weekdays=args[1], last_run=None)
        elif sql.startswith("UPDATE admin_epg_schedule SET run_time"):
            state["sched"].update(run_time=args[0], weekdays=args[1])
        return None, 1
    svc.db.all, svc.db.one, svc.db.execute = all_, one, execute
    xml = tmp_path / "armenia.xml"
    xml.write_text("<tv/>")

    class Kit:
        def xml_path(self, slug, gz):
            return xml
    site = StalkerEpgSite(svc, Store())
    site.kit = Kit()
    site.kit_tick(1000.0)
    os.utime(xml, (xml.stat().st_atime, xml.stat().st_mtime + 100))
    site.kit_tick(1100.0)                                           # время задано в Stalker — не трогаем
    assert state["sched"] == {"source_id": 7, "run_time": "06:00", "weekdays": 5, "last_run": "x"} and site.pending() == {}
    assert not any("admin_epg_schedule" in q for q, _ in sqls)
    state["sched"] = None                                           # своего времени нет
    os.utime(xml, (xml.stat().st_atime, xml.stat().st_mtime + 100))
    assert site.kit_tick(1200.0) == 1
    assert state["sched"] and site.pending()[7]["sched"] == {"had": False}
    assert not any("epg_setting SET" in q for q, _ in sqls)         # статус и etag источника не трогаем
    state["updated"] = "2026-12-12 06:30:00"                        # Stalker скачал файл
    assert site.kit_tick(1300.0) == 1
    assert state["sched"] is None and site.pending() == {}
