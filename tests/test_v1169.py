"""1.169: названия месяцев на других языках (digisport.ro: все дни склеивались в один), новинки телеканалов."""
from datetime import datetime, timezone
from pathlib import Path

import pytest

from miptv.kit.dsl import ChannelItem, DslError, KitScriptRunner, _parse_dotnet_date

FIX = Path(__file__).parent / "fixtures" / "kit"


class Page:
    def __init__(self, text):
        self.text = text

    def fetch(self, url, **kw):
        return self.text

    def close(self):
        pass


@pytest.mark.parametrize("lang,text,month", [("ro", "10 Decembrie 2026", 12), ("pl", "3 grudnia 2026", 12), ("de", "5 März 2026", 3),
                                             ("fr", "7 décembre 2026", 12), ("bg", "9 декември 2026", 12), ("tr", "9 Aralık 2026", 12)])
def test_month_names_of_other_languages(lang, text, month):
    assert _parse_dotnet_date(text, "d MMMM yyyy", lang).month == month


def runner(page):
    files = {"schedule.ini": (FIX / "providers" / "digisport.ro-(UTC)" / "schedule.ini").read_text(encoding="utf-8-sig")}
    return KitScriptRunner("digisport.ro-(UTC)", files, fetcher=Page(page), tz_name="Europe/Kyiv")


def test_digisport_days_are_not_glued_together():
    page = (FIX / "digisport.ro_0.html").read_text(encoding="utf-8")
    items = runner(page).run_schedule(ChannelItem(number="digisport-1", name="Digi Sport 1"), days=1, now=datetime(2026, 12, 10, 12, 0))
    days = sorted({datetime.fromtimestamp(p.start_utc, timezone.utc).date().isoformat() for p in items})
    assert days[:3] == ["2026-12-10", "2026-12-11", "2026-12-12"] and len(days) <= 4   # 4-й — передачи после полуночи последнего дня
    first = [p for p in items if datetime.fromtimestamp(p.start_utc, timezone.utc).date().isoformat() == "2026-12-10"]
    starts = [p.start_utc for p in first]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)     # внутри дня нет двух передач в одно время


def test_unknown_month_is_an_error_not_a_glued_day():
    page = (FIX / "digisport.ro_0.html").read_text(encoding="utf-8").replace("Decembrie", "Zzzzember")
    with pytest.raises(DslError):
        runner(page).run_schedule(ChannelItem(number="digisport-1", name="x"), days=1, now=datetime(2026, 12, 10, 12, 0))


def test_novelties_list_add_and_dismiss(tmp_path):
    from miptv.kit import KitStore
    store = KitStore(tmp_path / "n.db")
    pack = store.create_pack("Албания", tz="UTC")
    src = store.create_source(pack["id"], name="tvklan.al", kind="xmltv", config={})
    store.save_catalog(src["id"], [{"number": "1", "name": "Old"}], now=1000)
    store.save_catalog(src["id"], [{"number": "1", "name": "Old"}, {"number": "2", "name": "Kino Drama"}], now=2000)
    items = store.novelties()
    assert [i["name"] for i in items] == ["Kino Drama"] and items[0]["pack"] == "Албания" and items[0]["source"] == "tvklan.al" and not items[0]["in_pack"]
    assert store.add_novelties([{"kind": "site", "id": items[0]["id"]}]) == 1
    after = store.novelties()                 # после добавления остаётся в новинках, пока не уберут вручную
    assert len(after) == 1 and after[0]["kind"] == "channel" and after[0]["in_pack"] and after[0]["enabled"]
    assert store.dismiss_novelties([{"kind": "channel", "id": after[0]["id"]}]) == 1
    assert store.novelties() == []


def test_novelties_renamed_and_id_change(tmp_path):
    from miptv.kit import KitStore
    store = KitStore(tmp_path / "r.db")
    pack = store.create_pack("Албания", tz="UTC")
    src = store.create_source(pack["id"], name="site", kind="xmltv", config={})
    store.save_catalog(src["id"], [{"number": "1", "name": "Alpha"}, {"number": "2", "name": "Beta"}], now=1000)
    ids = [r["id"] for r in store.list_catalog(src["id"])]
    store.add_catalog_channels(src["id"], ids)
    # Alpha переименован, Beta сменил ID 2 -> 22
    res = store.save_catalog(src["id"], [{"number": "1", "name": "Alpha HD"}, {"number": "22", "name": "Beta"}], now=2000)
    assert res["renamed"] == 1 and res["id_changed"] == 1 and res["new"] == 0
    by = {i["type"]: i for i in store.novelties()}
    assert by["renamed"]["prev_name"] == "Alpha" and by["idchange"]["prev_number"] == "2" and "new" not in by
    store.add_novelties([{"kind": "site", "id": by["idchange"]["id"], "type": "idchange"}, {"kind": "site", "id": by["renamed"]["id"], "type": "renamed"}])
    names = {c["source_number"]: c["name"] for c in store.all("SELECT * FROM channels WHERE source_id=?", (src["id"],))}
    assert names == {"1": "Alpha HD", "22": "Beta"}
    assert store.novelties() == []


def test_xmltv_stop_is_prompt(tmp_path):
    import gzip, threading, time as _t
    from miptv.kit import KitStore
    from miptv.kit.collect import BuildControl, BuildCancelled, collect_source
    store = KitStore(tmp_path / "x.db")
    pack = store.create_pack("Big", tz="UTC")
    src = store.create_source(pack["id"], name="big", kind="xmltv", config={"url": "http://x/big.xml.gz"})
    body = "".join(f'<channel id="c{i}"><display-name>C{i}</display-name></channel>' for i in range(300))
    body += "".join(f'<programme start="20990101{i%24:02d}0000 +0000" stop="20990101{i%24:02d}3000 +0000" channel="c{i%300}"><title>T{i}</title></programme>' for i in range(60000))
    raw = gzip.compress(f"<tv>{body}</tv>".encode())
    ctl = BuildControl("Big")
    threading.Timer(0.05, ctl.stop).start()
    t0 = _t.time()
    res = collect_source(store, store.get_pack(pack["id"]), store.get_source(src["id"]), fetcher=lambda *a, **k: raw, control=ctl, now=4070908800 - 86400 * 2)
    assert res.get("cancelled") and _t.time() - t0 < 5


def test_used_slugs_is_light_and_correct():
    from types import SimpleNamespace
    from miptv.stalker_epg import StalkerEpgSite
    calls = []

    class DB:
        def all(self, sql, args=()):
            calls.append(sql)
            return [{"uri": "https://panel.mlist.bid/kit/armenia.xml.gz", "status": 0},
                    {"uri": "-https://panel.mlist.bid/kit/off.xml", "status": 0},
                    {"uri": "http://localhost/x.xml", "status": 0},
                    {"uri": "https://panel.mlist.bid/kit/bad.xml", "status": 1}]

    svc = SimpleNamespace(db=DB(), cached=lambda key, ttl, build: build())
    site = StalkerEpgSite.__new__(StalkerEpgSite)
    site.service = svc
    assert site.used_slugs() == ["armenia"]
    assert len(calls) == 1 and "FROM epg_setting" in calls[0] and "epg " not in calls[0].replace("epg_setting", "")


def test_garbled_old_names_are_not_renames(tmp_path):
    from miptv.kit import KitStore
    from miptv.kit.store import real_rename
    assert not real_rename("\\u0421\\u0443\\u0441\\u043f\\u0456\\u043b\\u044c\\u043d\\u0435 HD", "Суспільне HD")
    assert not real_rename("���� Львів", "Суспільне Львів")
    assert not real_rename("Суспільне Львів HD", "суспільне  львів hd")
    assert real_rename("Алфа", "Бета")
    store = KitStore(tmp_path / "g.db")
    pack = store.create_pack("UA", tz="UTC")
    src = store.create_source(pack["id"], name="s", kind="xmltv", config={})
    store.save_catalog(src["id"], [{"number": "1", "name": "\\u0421\\u0443 HD"}, {"number": "2", "name": "Old"}], now=1000)
    res = store.save_catalog(src["id"], [{"number": "1", "name": "Су HD"}, {"number": "2", "name": "New"}], now=2000)
    assert res["renamed"] == 1
    # старые ложные метки снимаются при запуске
    with store.write() as db:
        db.execute("UPDATE catalog SET is_renamed=1, prev_name=? WHERE number='1'", ("�� HD",))
    store._clean_false_renames()
    assert [i["name"] for i in store.novelties()] == ["New"]


def test_novelties_pages_and_filters(tmp_path):
    from miptv.kit import KitStore
    store = KitStore(tmp_path / "p.db")
    pack = store.create_pack("Albania", tz="UTC")
    src = store.create_source(pack["id"], name="s", kind="xmltv", config={})
    store.save_catalog(src["id"], [{"number": "0", "name": "Zero"}], now=1000)
    store.save_catalog(src["id"], [{"number": "0", "name": "Zero"}] + [{"number": str(i), "name": f"Chan {i}"} for i in range(1, 121)], now=2000)
    pg = store.novelties_page(page=1, size=50)
    assert pg["total"] == 120 and pg["pages"] == 3 and len(pg["items"]) == 50 and pg["counts"]["new"] == 120 and pg["count"] == 120
    assert store.novelties_page(page=3, size=50)["items"].__len__() == 20
    assert store.novelties_page(q="chan 77")["total"] == 1
    assert store.novelties_page(typ="renamed")["total"] == 0


def test_schedule_minutes(tmp_path):
    import datetime as dt
    import pytest
    from miptv.kit import KitStore
    from miptv.kit.collect import last_pack_slot
    from miptv.kit.store import normalize_schedule_times, parse_schedule_times, resolve_zone
    assert parse_schedule_times("7:30, 16") == [(7, 30), (16, 0)]
    assert parse_schedule_times("9.05") == [(9, 5)]
    assert normalize_schedule_times("7:30 , 16:00, 4") == "4,7:30,16"
    for bad in ("25", "7:75", "abc", ""):
        with pytest.raises(ValueError):
            normalize_schedule_times(bad)
    assert normalize_schedule_times("", allow_empty=True) == ""
    tz = resolve_zone("Europe/Kyiv")
    now = dt.datetime(2026, 12, 11, 7, 45, tzinfo=tz).timestamp()           # пятница 07:45
    slot = last_pack_slot(now, "Europe/Kyiv", "7:30", "")
    assert dt.datetime.fromtimestamp(slot, tz).strftime("%H:%M") == "07:30"
    before = dt.datetime(2026, 12, 11, 7, 29, tzinfo=tz).timestamp()
    assert dt.datetime.fromtimestamp(last_pack_slot(before, "Europe/Kyiv", "7:30", ""), tz).strftime("%d %H:%M") == "10 07:30"
    store = KitStore(tmp_path / "s.db")
    pack = store.create_pack("RO", tz="Europe/Kyiv")
    assert store.update_pack(pack["id"], schedule_hours="9:30")["schedule_hours"] == "9:30"
    with pytest.raises(ValueError):
        store.update_pack(pack["id"], schedule_hours="9:99")


def test_film_args_put_parameter_sets_in_every_keyframe():
    from miptv.media import Media, MediaInfo
    import inspect
    src = inspect.getsource(Media.film)
    assert "dump_extra=freq=keyframe" in src and "h264_mp4toannexb" in src


def test_lowprio_pace_limits_cpu_and_settings_api(tmp_path):
    from miptv.kit import lowprio
    lowprio.set_cpu_pct(0)
    assert lowprio.pace() == 0.0  # без потолка не ждёт
    lowprio.set_cpu_pct(40)
    assert lowprio.cpu_pct() == 40
    lowprio.set_cpu_pct(0)
    lowprio.enter()  # не падает и не требует прав
    ran = []
    lowprio.wrap(lambda x: ran.append(x))(5)
    assert ran == [5]


def test_actionlog_describe_and_listing():
    from miptv import actionlog
    assert actionlog.describe("POST", "/kit/packs/5/build")[0] == "EPG KIT: собрать набор"
    assert actionlog.describe("POST", "/channels/showtime-apocalypse/control/restart")[1].startswith("канал showtime-apocalypse")
    assert actionlog.describe("DELETE", "/что-то/новое")[0].startswith("Удаление")
    assert actionlog.SKIP.match("/pulse") and not actionlog.SKIP.match("/kit/packs")


def test_per_weekday_schedule_times():
    from datetime import datetime
    from miptv.kit.collect import last_pack_slot
    from miptv.kit.store import normalize_schedule_times, parse_day_times, resolve_zone
    assert normalize_schedule_times("2+5=10:30|1=9:30") == "2+5=10:30|1=9:30"
    assert parse_day_times("1=9:30|2+5=10:30,16") == {1: [(9, 30)], 2: [(10, 30), (16, 0)], 5: [(10, 30), (16, 0)]}
    assert parse_day_times("9") is None
    for bad in ("1=25", "x=9", "1=9|1=10", "=9"):
        with pytest.raises(ValueError):
            normalize_schedule_times(bad)
    tz = resolve_zone("Europe/Kyiv")
    sched = "1=9:30|2+5=10:30"
    # вторник 2026-12-08 10:00: вторничное время 10:30 ещё не пришло → последний слот понедельник 9:30
    at = datetime(2026, 12, 8, 10, 0, tzinfo=tz).timestamp()
    assert datetime.fromtimestamp(last_pack_slot(at, "Europe/Kyiv", sched), tz).strftime("%a %H:%M") == "Mon 09:30"
    at = datetime(2026, 12, 8, 10, 45, tzinfo=tz).timestamp()
    assert datetime.fromtimestamp(last_pack_slot(at, "Europe/Kyiv", sched), tz).strftime("%a %H:%M") == "Tue 10:30"
    # среда: в этот день обновления нет — слот остаётся вторничным
    at = datetime(2026, 12, 9, 15, 0, tzinfo=tz).timestamp()
    assert datetime.fromtimestamp(last_pack_slot(at, "Europe/Kyiv", sched), tz).strftime("%a %H:%M") == "Tue 10:30"
