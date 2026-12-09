"""1.167: резервные копии перед записью, категории, массовые правки, вкл/выкл и расписание источников ЭПГ."""
import pytest
from fastapi import HTTPException

from miptv.stalker_backup import StalkerBackup
from miptv.stalker_edit import StalkerEdit
from tests.test_epgsite import DB as BaseDB, Service as BaseService, Store, StalkerEpgSite


class Cfg:
    def __init__(self, root):
        self.root = root


class DB(BaseDB):
    configured = True

    def __init__(self):
        super().__init__()
        self.genres = {1: {"id": 1, "title": "Новости", "number": 1}, 2: {"id": 2, "title": "Кино", "number": 2}}
        self.settings = {7: {"id": 7, "status": 0, "etag": "abc"}}
        self.writes = []

    def all(self, sql, args=()):
        if sql.startswith("SELECT * FROM `itv`"):
            return [{"id": i, "xmltv_id": c["xmltv_id"], "name": c["name"], "tv_genre_id": 1, "status": 1} for i, c in self.itv.items()]
        if sql.startswith("SELECT * FROM `"):
            if "tv_genre" in sql:
                return [dict(g) for g in self.genres.values()]
            if "epg_setting" in sql:
                return [dict(v) for v in self.settings.values()]
            return []
        if sql.startswith("SELECT status, COUNT"):
            return [{"status": 0, "n": 50}]
        if sql.startswith("SELECT id, tv_genre_id, status FROM itv"):
            return [{"id": i, "tv_genre_id": 1, "status": 1} for i in args]
        return super().all(sql, args)

    def one(self, sql, args=()):
        if sql.startswith("SELECT * FROM tv_genre WHERE"):
            return dict(self.genres[args[0]]) if args[0] in self.genres else None
        if sql.startswith("SELECT * FROM tv_genre ORDER"):
            return dict(self.genres[1])
        if sql.startswith("SELECT id, status FROM epg_setting") or sql.startswith("SELECT id, etag FROM epg_setting"):
            return dict(self.settings[args[0]])
        return super().one(sql, args)

    def value(self, sql, args=()):
        if "COUNT(*) FROM itv WHERE tv_genre_id" in sql:
            return 3 if args[0] == 1 else 0
        if "MAX(number)" in sql:
            return 3
        return 0

    def execute(self, sql, args=()):
        self.writes.append(sql)
        if sql.startswith("INSERT INTO tv_genre"):
            self.genres[9] = {"id": 9, "title": args[0], "number": args[1]}
            return 9, 1
        if sql.startswith("UPDATE tv_genre"):
            self.genres[args[-1]].update(title=args[0])
            return None, 1
        if sql.startswith("DELETE FROM tv_genre"):
            self.genres.pop(args[0], None)
            return None, 1
        if sql.startswith("UPDATE epg_setting SET status"):
            self.settings[args[1]]["status"] = args[0]
            return None, 1
        if sql.startswith("UPDATE epg_setting SET etag"):
            self.settings[args[-1]]["etag"] = None if len(args) == 1 else args[0]
            return None, 1
        if sql.startswith("UPDATE itv SET tv_genre_id"):
            return None, 1
        return super().execute(sql, args)


class Service(BaseService):
    def __init__(self, root):
        super().__init__()
        self.db = DB()
        self.config = Cfg(root)
        self.restored = []

    def restore_rows(self, table, rows, replace=False):
        self.restored.append((table, rows))


@pytest.fixture
def svc(tmp_path):
    return Service(tmp_path)


def test_backup_before_first_write_and_failure_blocks_write(svc):
    backup = StalkerBackup(svc)
    backup.enable()
    svc.db.execute("UPDATE itv SET name=%s", ("x",)) if False else None
    site = StalkerEpgSite(svc, Store())
    site.set_write("a", True)
    site.apply("a", 7, [{"itv_id": 1, "new_id": "armenia_new"}])
    assert len(backup.list()) == 1                       # копия снята до первой записи
    site.apply("a", 7, [{"itv_id": 2, "new_id": "armenia_new2"}])
    assert len(backup.list()) == 1                       # вторая запись в пределах 10 минут — та же копия
    data = backup.load(backup.list()[0]["name"])
    assert data["tables"]["itv"][0]["xmltv_id"] == "armenia_a1"   # в копии — как было ДО
    backup.last = 0
    svc.db.all = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("нет связи"))
    with pytest.raises(HTTPException) as e:
        backup.ensure("тест")
    assert e.value.status_code == 503


def test_restore_only_changed_rows(svc):
    backup = StalkerBackup(svc)
    name = backup.snapshot("тест")
    svc.db.itv[1]["xmltv_id"] = "changed"
    svc.db.settings[7]["status"] = 1
    svc.db.genres[1]["title"] = "Другое"
    done = backup.restore("a", name)
    assert done == {"itv": 1, "ch_links": 0, "tv_genre": 1, "epg_setting": 1}
    assert len(backup.list()) == 2                       # перед восстановлением снята ещё одна копия


def test_genres_crud_and_undo(svc):
    edit = StalkerEdit(svc)
    assert edit.create_genre("a", "Музыка")["id"] == 9
    edit.update_genre("a", 2, title="Фильмы")
    assert svc.db.genres[2]["title"] == "Фильмы"
    with pytest.raises(HTTPException) as e:
        edit.delete_genre("a", 1)                        # в категории есть каналы
    assert e.value.status_code == 409
    edit.delete_genre("a", 2)
    assert 2 not in svc.db.genres
    before = svc.journal[-1][5]
    edit.undo_genre("delete", 2, before)
    assert svc.restored[-1][0] == "tv_genre"
    edit.undo_genre("create", 9, None)
    assert 9 not in svc.db.genres


def test_bulk_validation_and_journal(svc):
    edit = StalkerEdit(svc)
    with pytest.raises(HTTPException):
        edit.bulk("a", [], genre=1)
    with pytest.raises(HTTPException):
        edit.bulk("a", [1], genre=None, enabled=None)
    assert edit.bulk("a", [1, 2, 2], genre=2, enabled=False)["changed"] == 2
    assert svc.journal[-1][3] == "chbulk" or svc.journal[-1][2] == "chbulk"


def test_source_toggle_refresh_schedule_and_tick(svc):
    site = StalkerEpgSite(svc, Store())
    site.set_write("a", True)
    assert site.set_enabled("a", 7, False) == {"enabled": False} and svc.db.settings[7]["status"] == 1
    site.undo_toggle(svc.journal[-1][5])
    assert svc.db.settings[7]["status"] == 0
    assert site.refresh_now("a", 7)["requested"] and svc.db.settings[7]["etag"] is None
    site.undo_refresh(svc.journal[-1][5])
    assert svc.db.settings[7]["etag"] == "abc"
    plan = site.save_schedule("a", 7, True, [1, 2, 3, 4, 5, 6, 7], [6, 18])
    assert plan["auto"] and plan["hours"] == [6, 18]
    with pytest.raises(HTTPException):
        site.save_schedule("a", 7, True, [1], [])
    svc.epg = lambda: {"sources": [{"id": 7, "uri": "http://localhost/x.xml", "id_prefix": "armenia_", "updated": "2020-01-01 00:00:00", "disabled": False, "channels": 2}], "coverage": {}}
    assert site.tick(1_800_000_000) == 1                 # слот наступил — запросили перечитать
    assert site.tick(1_800_000_060) == 0                 # тот же слот второй раз не срабатывает
    assert site.schedule(7)["last"] == 1_800_000_000


def test_default_write_is_on(svc):
    site = StalkerEpgSite(svc, Store())
    assert site.write_enabled() is True
    site.set_write("a", False)
    assert site.write_enabled() is False
