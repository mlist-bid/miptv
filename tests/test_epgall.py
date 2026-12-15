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
            return [{"ch_id": 1, "time": datetime(2026, 12, 15, 12, 0), "time_to": datetime(2026, 12, 15, 13, 0), "name": "Фильм & Ко"}]
        return []


def services(tmp_path):
    enabled = []
    return SimpleNamespace(config=SimpleNamespace(root=tmp_path), stalker=SimpleNamespace(db=FakeDb()),
                           epgx=SimpleNamespace(set_enabled=lambda i, v: enabled.append((i, v)))), enabled


def test_build_from_stalker_tables(tmp_path):
    s, enabled = services(tmp_path)
    a = StalkerEpgAll(s)
    assert a.due()
    st = a.build(force=True)
    assert not st["error"], st
    assert st["channels"] == 2 and st["programmes"] == 1 and st["with_programme"] == 1
    text = gzip.open(a.path, "rt", encoding="utf-8").read()
    assert 'id="ShowTime_miptv-premier"' in text and "Канал &lt;2&gt;" in text and "Фильм &amp; Ко" in text
    # 12:00 по часам Stalker (UTC+2) = 10:00 UTC
    assert 'start="20261215100000 +0000"' in text and 'channel="ShowTime_miptv-premier"' in text
    assert text.index("<programme") > text.rindex("<channel")
    assert enabled == [("stalker-all", True)]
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
