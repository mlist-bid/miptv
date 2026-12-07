import gzip

from miptv.activity import Presence, busy, clean
from miptv.epgabc import Abc, bucket, order
from miptv.kit.dsl import clean_text, fix_mojibake, smart_decode


def test_bucket_and_order():
    assert bucket("2x2.ru") == "2" and bucket("BBC.uk") == "b" and bucket("_x") == "other"
    assert order(["b", "other", "1", "a"]) == ["1", "a", "b", "other"]


def test_split_source(tmp_path):
    src = tmp_path / "s.xml"
    src.write_text('<?xml version="1.0"?><tv><channel id="1a"><display-name>A</display-name></channel><channel id="bb"/>'
                   '<programme start="20260101000000 +0000" stop="20260101010000 +0000" channel="1a"><title>T</title></programme></tv>', encoding="utf-8")
    from miptv.epgabc import split_source
    out = tmp_path / "out"
    info = split_source(src, out)
    assert set(info["groups"]) == {"1", "b"} and info["channels"] == 2 and info["programmes"] == 1
    text = gzip.open(out / "1.xml.gz", "rt", encoding="utf-8").read()
    assert 'id="1a"' in text and "<title>T</title>" in text and "bb" not in text


def test_presence():
    p = Presence()
    rows = p.beat("tab1", "1.2.3.4", "epg/iptvx", "IPTVX", False)
    p.beat("tab2", "5.6.7.8", "kit", "KIT", True)
    rows = p.snapshot("tab1")
    assert len(rows) == 2 and rows[0]["me"] and rows[0]["ip"] == "1.2.3.4"
    assert clean("a\x00b", 10) == "ab"


def test_busy_is_defensive():
    assert busy(object()) == []


def test_mojibake_and_html():
    assert fix_mojibake("Ð¢Ñ€Ð°Ð²ÐµÐ» Ð¢Ð’") == "Травел ТВ"
    assert fix_mojibake("Normální Čeština") == "Normální Čeština"
    assert clean_text("href='https://m.tv.sms.cz/x'>Vijesti") == "Vijesti"
    assert smart_decode("Български".encode(), "iso-8859-1") == "Български"
