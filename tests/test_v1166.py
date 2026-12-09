"""1.166: сдвиг времени набора/источника и мгновенная «Стоп»."""
import threading
import time
import xml.etree.ElementTree as ET

import pytest

from miptv.kit import KitStore
from miptv.kit.collect import BuildCancelled, BuildControl, PoliteFetcher
from miptv.kit.store import clean_shift
from miptv.kit.xmltv import build_xmltv_bytes

T0 = 1_800_000_000


def make(tmp_path):
    store = KitStore(tmp_path / "k.db")
    pack = store.create_pack("Армения", tz="UTC")
    s1 = store.create_source(pack["id"], name="a", kind="xmltv", config={})
    s2 = store.create_source(pack["id"], name="b", kind="xmltv", config={})
    c1 = store.upsert_channel(pack["id"], s1["id"], "One", source_number="1")
    c2 = store.upsert_channel(pack["id"], s2["id"], "Two", source_number="2")
    for c in (c1, c2):
        store.replace_channel_programmes(c["id"], [{"start_utc": T0, "stop_utc": T0 + 3600, "title": "T"}], now=T0)
    return store, pack, s1, s2, c1, c2


def starts(store, pack):
    xml, _, _ = build_xmltv_bytes(store, store.get_pack(pack["id"]), now=T0)
    return {p.get("channel"): p.get("start") for p in ET.fromstring(xml).iter("programme")}


def test_clean_shift():
    assert clean_shift("-2") == -2 and clean_shift("1,5") == 1.5 and clean_shift("+3") == 3
    for bad in ("abc", "30", "-25"):
        with pytest.raises(ValueError):
            clean_shift(bad)


def test_shift_applies_to_xml_pack_plus_source(tmp_path):
    store, pack, s1, s2, c1, c2 = make(tmp_path)
    base = starts(store, pack)
    assert base["one"] == base["two"] == "20270115080000 +0000"
    store.update_pack(pack["id"], time_shift=-2)
    store.update_source(s2["id"], time_shift=1)
    got = starts(store, pack)
    assert got["one"] == "20270115060000 +0000"      # набор: -2 ч
    assert got["two"] == "20270115070000 +0000"      # набор -2 ч + источник +1 ч
    assert store.channel_shift(c2["id"]) == -3600


def test_zero_shift_changes_nothing(tmp_path):
    store, pack, *_ = make(tmp_path)
    assert store.shift_seconds(pack["id"]) == {}


def test_stop_interrupts_slow_request_at_once():
    ctl = BuildControl("x")
    release = threading.Event()

    def slow(url, **kw):
        release.wait(10)
        return "late"
    fetcher = PoliteFetcher(inner=slow, min_interval=0, control=ctl)
    threading.Timer(0.3, ctl.stop).start()
    t0 = time.monotonic()
    with pytest.raises(BuildCancelled):
        fetcher.fetch("http://x/")
    release.set()
    assert time.monotonic() - t0 < 2


def test_shift_http_api_rebuilds_public_file(authorized, services):
    from datetime import datetime, timezone
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Армения", tz="UTC", slug="armenia")
    src = store.create_source(pack["id"], name="a", kind="xmltv", config={})
    ch = store.upsert_channel(pack["id"], src["id"], "One", source_number="1")
    now = datetime.now(timezone.utc).timestamp()
    store.replace_channel_programmes(ch["id"], [{"start_utc": now, "stop_utc": now + 3600, "title": "T"}], now=now)
    services.kit.rebuild_xml_only(pack["id"])
    first = client.get("/kit/armenia.xml").text
    r = client.patch(f"/api/admin/kit/packs/{pack['id']}", json={"time_shift": -2}, headers=csrf)
    assert r.status_code == 200 and r.json()["time_shift"] == -2
    assert client.get("/kit/armenia.xml").text != first          # файл пересобран сразу
    assert client.patch(f"/api/admin/kit/sources/{src['id']}", json={"time_shift": 0.5}, headers=csrf).json()["time_shift"] == 0.5
    assert client.patch(f"/api/admin/kit/packs/{pack['id']}", json={"time_shift": 99}, headers=csrf).status_code == 422
    guide = client.get(f"/api/admin/kit/channels/{ch['id']}/guide").json()
    assert guide["tz_shift_h"] == -1.5
