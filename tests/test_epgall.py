import gzip
from datetime import datetime
from types import SimpleNamespace

from miptv.stalker_epgall import StalkerEpgAll


class FakeDb:
    given = False

    def value(self, sql, args=()):
        return 7200  # Stalker живёт в UTC+2

    def all(self, sql, args=()):
        if "FROM itv" in sql:
            return [{"id": 1, "number": 1, "name": "ShowTime PREMIER", "xmltv_id": "ShowTime_miptv-premier"},
                    {"id": 2, "number": 2, "name": "Канал <2>", "xmltv_id": "light_x"}]
        if "GROUP BY" in sql:
            return [{"ch_id": 1, "t": datetime(2030, 1, 1)}]
        if "FROM epg" in sql:
            if self.given:
                return []
            self.given = True
            return [{"ch_id": 1, "time": "2026-12-15 12:00:00", "time_to": "2026-12-15 13:00:00", "name": "Фильм & Ко"}]
        return []


def services(tmp_path):
    enabled = []
    return SimpleNamespace(config=SimpleNamespace(root=tmp_path), stalker=SimpleNamespace(db=FakeDb()),
                           epgx=SimpleNamespace(set_enabled=lambda i, v: enabled.append((i, v)),
                                                run=lambda only=None, force=False: enabled.append(("run", only, force)) or True)), enabled


def test_build_from_stalker_tables(tmp_path):
    s, enabled = services(tmp_path)
    a = StalkerEpgAll(s)
    assert a.due()
    st = a.build(force=True)
    assert not st["error"], st
    assert st["channels"] == 2 and st["programmes"] == 1 and st["with_programme"] == 1
    assert ("run", "stalker-all", True) in enabled and not a.state["slice_pending"]
    text = gzip.open(a.path, "rt", encoding="utf-8").read()
    assert 'id="ShowTime_miptv-premier"' in text and "Канал &lt;2&gt;" in text and "Фильм &amp; Ко" in text
    # 12:00 по часам Stalker (UTC+2) = 10:00 UTC
    assert 'start="20261215100000 +0000"' in text and 'channel="ShowTime_miptv-premier"' in text
    assert text.index("<programme") > text.rindex("<channel")
    assert enabled == [("stalker-all", True), ("run", "stalker-all", True)]
    assert not a.due()


def test_no_channels_reports_error(tmp_path):
    s, _ = services(tmp_path)
    s.stalker.db.all = lambda sql, args=(): []
    assert StalkerEpgAll(s).build(force=True)["error"]


def test_mlist_merge(tmp_path):
    from miptv.mlist_merge import merge

    def w(path, text):
        with gzip.open(path, "wt", encoding="utf-8") as f:
            f.write(text)
    w(tmp_path / "a.xml.gz", '<tv><channel id="x"><display-name>X</display-name></channel><programme start="1" stop="2" channel="x"><title>A</title></programme></tv>')
    w(tmp_path / "b.xml.gz", '<tv><channel id="x"><display-name>X2</display-name></channel><channel id="show"><display-name>S</display-name></channel>'
      '<programme start="1" stop="2" channel="x"><title>dup</title></programme><programme start="1" stop="2" channel="show"><title>B</title></programme></tv>')
    out = tmp_path / "m.xml.gz"
    assert merge(tmp_path / "a.xml.gz", tmp_path / "b.xml.gz", out) == (2, 2, 1)
    text = gzip.open(out, "rt", encoding="utf-8").read()
    assert "dup" not in text and "<title>B</title>" in text


def test_mlist_composition(tmp_path):
    from pathlib import Path
    from miptv.mlist_merge import composition

    def w(path, ids):
        with gzip.open(path, "wt", encoding="utf-8") as f:
            f.write("<tv>" + "".join(f'<channel id="{i}"><display-name>{i}</display-name></channel>' for i in ids) + "</tv>")
    (tmp_path / "mlist").mkdir()
    kit = tmp_path / "kit"
    kit.mkdir()
    w(tmp_path / "mlist" / "mlist_epg.xml.gz", ["a", "b", "c"])
    w(kit / "pl.xml.gz", ["a", "b", "z"])
    w(tmp_path / "own.xml.gz", ["q"])
    ext = SimpleNamespace(mlist_path=lambda: tmp_path / "mlist" / "mlist_epg.xml.gz", path=lambda g, n: tmp_path / "none.gz")
    s = SimpleNamespace(extepg=ext, kit=SimpleNamespace(out_dir=kit), epg=SimpleNamespace(path=lambda n, gz: tmp_path / "own.xml.gz"))
    r = composition(s)
    assert r["ok"] and r["total"] == 3 and r["explained"] == 2
    assert r["sources"][0]["name"] == "EPG KIT: pl" and r["sources"][0]["in_mlist"] == 2 and r["sources"][0]["share"] == 67


def test_mlist_url_from_active_json_and_coverage(tmp_path):
    import json
    from miptv.extepg import ExtEpg
    from miptv.mlist_merge import coverage

    class Resp:
        def __init__(self, body):
            self.body = body
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            return self.body

    good = "https://mlist.bid/epg-output/guide-0e41c20138141c4570dfcef4.xml.gz"
    ext = ExtEpg({}, tmp_path, opener=lambda req, timeout=0: Resp(json.dumps({"url": good}).encode()))
    assert ext.mlist_url() == good
    ext.opener = lambda req, timeout=0: Resp(json.dumps({"url": "https://evil.example/x.xml.gz"}).encode())
    assert ext.mlist_url() == good  # чужой адрес не принимаем
    f = tmp_path / "g.xml.gz"
    with gzip.open(f, "wt", encoding="utf-8") as h:
        h.write('<tv><channel id="a"/><channel id="b"/><programme start="20200101000000 +0000" stop="20200101010000 +0000" channel="a"/>'
                '<programme start="20990101000000 +0000" stop="20990101010000 +0000" channel="a"/></tv>')
    c = coverage(f)
    assert c["channels"] == 2 and c["without_programme"] == 1 and c["ended"] == 0 and c["latest_end"] > 4e9
