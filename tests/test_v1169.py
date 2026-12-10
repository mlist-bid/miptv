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
