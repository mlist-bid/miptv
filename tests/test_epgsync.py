from datetime import UTC, datetime, timedelta

from miptv.stalker_epgsync import EpgSync


class FakeStalkerDB:
    """Минимальная имитация базы Stalker: источник …/epg.xml, один канал и таблица epg со сдвинутой передачей."""
    configured = True

    def __init__(self, starts, offset=7200):
        self.offset, self.deleted = offset, []
        local = lambda ts: (datetime.fromtimestamp(ts + offset, UTC)).strftime("%Y-%m-%d %H:%M:%S")
        self.rows = [{"id": i + 1, "t": local(s), "name": "Фильм"} for i, s in enumerate(starts)]
        self.rows.append({"id": 99, "t": local(starts[1] + 120), "name": "Фильм (старое время)"})

    def all(self, sql, args=()):
        if "FROM epg_setting" in sql:
            return [{"id": 5, "uri": "https://panel.mlist.bid/epg.xml", "id_prefix": "ShowTime_"}]
        if "FROM itv" in sql:
            return [{"id": 7, "name": "Кинозал", "xmltv_id": "ShowTime_kino"}]
        if "FROM epg WHERE ch_id" in sql:
            return [dict(r) for r in self.rows if r["t"] >= args[1]]
        if "FROM epg WHERE id IN" in sql:
            return [dict(r) for r in self.rows if r["id"] in args]
        return []

    def value(self, sql, args=()):
        return self.offset

    def execute(self, sql, args=()):
        self.deleted += list(args)
        self.rows = [r for r in self.rows if r["id"] not in args]
        return None, len(args)


class Dummy:
    pass


def make(tmp_path, starts):
    s = Dummy()
    s.stalker, s.config = Dummy(), Dummy()
    s.stalker.db, s.stalker.forget = FakeStalkerDB(starts), lambda: None
    s.config.root = tmp_path
    s.config.get = lambda key, default="": "https://panel.mlist.bid" if key == "PUBLIC_URL" else default
    sync = EpgSync(s)
    sync.current = lambda now: {"kino": set(starts)}
    return sync


def test_stale_rows_are_found_and_removed_with_backup_file(tmp_path):
    base = int(datetime(2026, 12, 14, 10, 0, tzinfo=UTC).timestamp())
    starts = [base + k * 6000 for k in range(8)]
    sync = make(tmp_path, starts)
    scan = sync.scan()
    assert scan["ok"] and scan["extra"] == 1 and scan["stale"] == [99] and scan["channels"][0]["channel"] == "Кинозал"
    done = sync.clean("тест")
    assert done["deleted"] == 1 and sync.s.stalker.db.deleted == [99] and list((tmp_path / "data/stalker-epg-clean").glob("*.json.gz"))
    assert sync.scan()["extra"] == 0


def test_no_cleaning_when_times_do_not_match(tmp_path):
    base = int(datetime(2026, 12, 14, 10, 0, tzinfo=UTC).timestamp())
    starts = [base + k * 6000 for k in range(8)]
    sync = make(tmp_path, starts)
    sync.current = lambda now: {"kino": {x + 777 for x in starts}}     # время не сходится — удалять нельзя
    result = sync.clean("тест")
    assert result["deleted"] == 0 and not result["ok"] and sync.s.stalker.db.deleted == []


def test_foreign_epg_xml_is_not_taken_for_panel_file(tmp_path):
    """22.12: Astra, Fresh, light, vantage (…/epg.xml) принимались за файл панели и перечитывались каждые 20 минут."""
    sync = make(tmp_path, [1000, 2000])
    sync.s.stalker.db.all = lambda sql, args=(): [
        {"id": 1, "uri": "http://194.26.203.155:665/epg.xml", "id_prefix": "astra_"},
        {"id": 2, "uri": "http://tv1.freshtv-live.ru/epg.xml", "id_prefix": "Fresh_"},
        {"id": 3, "uri": "https://panel.mlist.bid/epg.xml", "id_prefix": "ShowTime_"}]
    assert [p["id"] for p in sync.local_prefixes()] == [3]


def test_stalker_is_asked_only_when_programme_changed(tmp_path):
    """24.12: файл EPG меняется при каждой сборке, а программа — нет; Stalker перечитывал ShowTime каждые 20 минут."""
    sync = make(tmp_path, [1000, 2000])
    now = 1_000_000
    base = {"kino": [(now + 600, "А"), (now + 8000, "Б")]}
    assert sync.changed(base, now)                      # ещё ни разу не просили
    sync.sent, sync.sent_at = base, now
    assert not sync.changed({"kino": [(now + 660, "А"), (now + 8100, "Б"), (now + 90000, "В")]}, now)   # сдвиг и новый хвост
    assert not sync.changed({"kino": [(now + 8000, "Б")]}, now + 1200)                                  # прошедшее ушло
    assert sync.changed({"kino": [(now + 600, "А"), (now + 8000, "Другой")]}, now)
    assert sync.changed({"kino": [(now + 600, "А"), (now + 9000, "Б")]}, now)
    assert sync.changed({"kino": base["kino"], "new": []}, now)
    assert sync.changed(base, now + 13 * 3600)
