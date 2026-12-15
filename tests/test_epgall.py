import gzip
from pathlib import Path
from types import SimpleNamespace

from miptv.stalker_epgall import StalkerEpgAll


def write(path, text):
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write(text)


def services(tmp_path, rows):
    kit = tmp_path / "kit"
    kit.mkdir()
    write(kit / "a.xml.gz", '<tv><channel id="c1"><display-name>Один</display-name></channel>'
          '<programme start="20261215100000 +0000" stop="20261215110000 +0000" channel="c1"><title>X</title></programme></tv>')
    write(tmp_path / "all.xml.gz", '<tv><channel id="c1"><display-name>Свой</display-name></channel>'
          '<programme start="20261215100000 +0000" stop="20261215110000 +0000" channel="c1"><title>Y</title></programme></tv>')
    enabled = []
    return SimpleNamespace(
        config=SimpleNamespace(root=tmp_path), kit=SimpleNamespace(out_dir=kit),
        epg=SimpleNamespace(path=lambda name, gz: tmp_path / "all.xml.gz"),
        stalker=SimpleNamespace(db=SimpleNamespace(all=lambda q: rows)),
        epgx=SimpleNamespace(set_enabled=lambda i, v: enabled.append((i, v)))), enabled


def test_merge_prefixes_and_dedupes(tmp_path):
    rows = [{"id": 1, "uri": "http://x/kit/a.xml.gz", "id_prefix": "A_", "status": 0},
            {"id": 2, "uri": "https://panel/epg.xml", "id_prefix": "ShowTime_", "status": 0},
            {"id": 3, "uri": "-http://x/kit/a.xml.gz", "id_prefix": "Z_", "status": 0},
            {"id": 4, "uri": "http://other/epg.xml.gz", "id_prefix": "O_", "status": 0}]
    s, enabled = services(tmp_path, rows)
    all_ = StalkerEpgAll(s)
    assert all_.due()
    st = all_.build(force=True)
    assert st["channels"] == 2 and st["programmes"] == 2 and not st["error"]
    text = gzip.open(all_.path, "rt", encoding="utf-8").read()
    assert 'id="A_c1"' in text and 'channel="ShowTime_c1"' in text and "Z_" not in text and "O_" not in text
    assert text.index("<programme") > text.rindex("<channel")
    assert enabled == [("stalker-all", True)]
    assert not all_.due()      # ничего не менялось


def test_no_sources_reports_error(tmp_path):
    s, _ = services(tmp_path, [])
    all_ = StalkerEpgAll(s)
    assert all_.build(force=True)["error"]
