"""1.168: авто-сдвиг по зоне источника (летнее/зимнее время), «заменён» у localhost-источников."""
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest

from miptv.kit.store import clean_zone, zone_term
from miptv.kit.xmltv import build_xmltv_bytes
from tests.test_v1166 import make

WINTER = datetime(2026, 12, 9, 12, tzinfo=timezone.utc).timestamp()
SUMMER = datetime(2026, 7, 9, 12, tzinfo=timezone.utc).timestamp()


def test_zone_term_follows_daylight_saving():
    assert zone_term("Europe/Kyiv", "Asia/Yerevan", WINTER) == -2 * 3600     # Киев +2, Ереван +4
    assert zone_term("Europe/Kyiv", "Asia/Yerevan", SUMMER) == -1 * 3600     # Киев +3
    assert zone_term("Europe/Kyiv", "Europe/Berlin", WINTER) == 3600 and zone_term("Europe/Kyiv", "", WINTER) == 0


def test_clean_zone():
    assert clean_zone("") == "" and clean_zone("Asia/Yerevan") == "Asia/Yerevan"
    with pytest.raises(ValueError):
        clean_zone("Nowhere/Land")


def test_xml_uses_auto_zone_per_programme(tmp_path):
    store, pack, *_ = make(tmp_path)
    store.update_pack(pack["id"], shift_zone="Asia/Yerevan", tz="Europe/Kyiv")
    xml, _, _ = build_xmltv_bytes(store, store.get_pack(pack["id"]), now=1_800_000_000)
    starts = [p.get("start") for p in ET.fromstring(xml).iter("programme")]
    assert starts and all(s.endswith("+0200") or s.endswith("+0300") for s in starts)
    assert store.shifts_overview()["packs"][0]["shift_zone"] == "Asia/Yerevan"


def test_epg_sources_flag_replaced_localhost_and_used_pack():
    from tests.test_epgsite import Service, Store
    from miptv.stalker_epg import StalkerEpgSite
    svc = Service()
    svc.epg = lambda: {"coverage": {}, "sources": [
        {"id": 1, "uri": "http://localhost/xmlt/mip_armenia.xml", "id_prefix": "armenia_", "channels": 3, "updated": None, "disabled": False},
        {"id": 2, "uri": "https://panel.mlist.bid/kit/armenia.xml.gz", "id_prefix": "armenia_", "channels": 3, "updated": None, "disabled": False}]}
    site = StalkerEpgSite(svc, Store())
    data = site.sources()
    by = {s["id"]: s for s in data["sources"]}
    assert by[1]["replaced_by"].endswith("/kit/armenia.xml.gz") and by[2]["kit_slug"] == "armenia" and not by[2]["replaced_by"]
