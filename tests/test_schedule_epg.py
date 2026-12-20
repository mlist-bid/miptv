from datetime import UTC, datetime
import gzip
import json
from xml.etree import ElementTree as ET

import pytest

from miptv.epg import xmltv
from miptv.schedule import FUTURE, QueueError, Schedule


def test_add_next_move_remove_and_duration(services, channel, films):
    clock = [1_800_000_000.0]
    queue = Schedule(services.db, lambda: clock[0])
    queue.edit(channel, "add", film_id=films["1"])
    queue.edit(channel, "add_next", film_id=films["2"])
    a, b = queue.view(channel)
    assert (a["film_id"], b["film_id"]) == (films["2"], films["1"])
    assert a["ends"] == b["starts"]
    with pytest.raises(QueueError):
        queue.edit(channel, "reorder", order=[a["id"], a["id"]])
    queue.edit(channel, "reorder", order=[b["id"], a["id"]])
    assert not queue.claim(channel, a, 50)
    candidate = queue.peek(channel)
    assert candidate["id"] == b["id"]
    assert queue.claim(channel, candidate, 112)
    assert queue.view(channel)[0]["starts"] == clock[0] + 112
    clock[0] += 100
    queue.finish(channel, b["id"], "played")
    assert queue.view(channel)[0]["starts"] == clock[0]
    queue.edit(channel, "remove", entry_id=a["id"])
    assert not queue.view(channel)


def test_rules_and_no_repeat(services, channel, films):
    genre = services.db.one("SELECT id FROM genres WHERE name='Драма'")["id"]
    with services.db.write() as conn:
        conn.execute("UPDATE channels SET rules=? WHERE id=?",
                     (json.dumps(dict(genres=[genre], min_year=2019, no_repeat_days=3)), channel))
    assert services.schedule.fill(channel) == 1
    assert services.schedule.fill(channel) == 0
    assert services.schedule.view(channel)[0]["film_id"] == films["2"]


def test_epg_xml_and_gzip_horizon(services, channel, films):
    now = 1_800_000_000
    queue = Schedule(services.db, lambda: now)
    assert queue.fill(channel) > 2
    with services.db.write() as db:
        for when in (now - 25 * 3600, now - 3600, now + FUTURE + 60):
            db.execute(
                """INSERT INTO schedule(channel,film_id,position,seconds,starts,ends,state)
                   VALUES(?,?,?,?,?,?,'played')""", (channel, films["1"], 0, 60, when, when + 60),
            )
    plain = xmltv(services.db, now)
    assert gzip.decompress(xmltv(services.db, now, compressed=True)) == plain
    root = ET.fromstring(plain)
    assert root.find("channel").attrib["id"] == "cinema"
    assert root.findtext("channel/display-name") == "Мир & кино"
    programmes = root.findall("programme")
    first = datetime.strptime(programmes[0].attrib["start"], "%Y%m%d%H%M%S +0000").replace(tzinfo=UTC)
    assert first.timestamp() == now - 3600
    assert len(programmes) == len([row for row in queue.view(channel) if row["starts"] <= now + 14 * 86400]) + 1
    assert programmes[0].findtext("title") == "Лето"
    assert "2020" in programmes[0].findtext("desc")
    assert programmes[0].findtext("category")


def test_restart_resumes_film_and_keeps_epg_timeline(services, channel, films):
    clock = [1_800_000_000.0]
    queue = Schedule(services.db, lambda: clock[0])
    queue.edit(channel, "add", film_id=films["1"])
    queue.edit(channel, "add", film_id=films["2"])
    first = queue.peek(channel)
    assert queue.claim(channel, first, 6000)
    before = [(row["starts"], row["ends"]) for row in queue.view(channel)]
    clock[0] += 1000
    queue.recover()  # сервер перезапустился через 1000 с эфира
    head = queue.peek(channel)
    assert head["id"] == first["id"] and head["resume"] == 1000
    assert queue.claim(channel, head, 6000)
    after = [(row["starts"], row["ends"]) for row in queue.view(channel)]
    assert after == before  # остальное расписание не сдвинулось
    clock[0] += 10
    queue.suspend(channel, first["id"])
    assert queue.peek(channel)["resume"] == 1010


def test_manual_pool_and_manual_only_channel(services, channel, films):
    queue = Schedule(services.db, lambda: 1_800_000_000.0)
    with services.db.write() as db:
        db.execute("INSERT INTO channel_films(channel,film_id,position) VALUES(?,?,1)", (channel, films["2"]))
        rules = json.loads(db.execute("SELECT rules FROM channels WHERE id=?", (channel,)).fetchone()[0])
        rules["manual_only"] = True
        db.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules), channel))
    queue.fill(channel)
    assert {row["film_id"] for row in queue.view(channel)} == {films["2"]}


def test_weekly_epg_slot_is_sunday_21_berlin():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from miptv.epg import last_weekly_slot, next_weekly_slot
    berlin = ZoneInfo("Europe/Berlin")
    before = datetime(2026, 11, 22, 20, 0, tzinfo=berlin).timestamp()
    after = datetime(2026, 11, 22, 21, 5, tzinfo=berlin).timestamp()
    assert last_weekly_slot(before) == datetime(2026, 11, 15, 21, 0, tzinfo=berlin).timestamp()
    assert last_weekly_slot(after) == datetime(2026, 11, 22, 21, 0, tzinfo=berlin).timestamp()
    assert next_weekly_slot(after) == datetime(2026, 11, 29, 21, 0, tzinfo=berlin).timestamp()


def test_fill_never_repeats_until_every_film_was_shown(services, channel, films):
    clock = [1_800_000_000.0]
    queue = Schedule(services.db, lambda: clock[0])
    queue.fill(channel)
    ids = [row["film_id"] for row in queue.view(channel)]
    total = len(services.db.all("SELECT id FROM films WHERE missing=0"))
    first_round = ids[:total]
    assert len(set(first_round)) == len(first_round)  # в первом круге повторов нет


def test_rebuild_skips_unchanged_files(services, channel, films, tmp_path):
    """Повторная пересборка EPG не пишет на диск файлы, содержимое которых не изменилось (нагрузка на диск ночью)."""
    import os
    from miptv.epg import EpgSnapshot
    snap = EpgSnapshot(services.db, tmp_path / "epg")
    now = 1_800_000_000.0
    import miptv.epg as epg_module
    real_time = epg_module.time
    epg_module.time = lambda: now
    try:
        snap.rebuild()
        first = {p.name: p.stat().st_mtime_ns for p in (tmp_path / "epg").glob("*.xml*")}
        assert first and snap.written == len(first) and snap.skipped == 0
        for p in (tmp_path / "epg").glob("*.xml*"):
            os.utime(p, ns=(1, 1))                      # «давно записан»: если перезапишем — время изменится
        snap.rebuild()
        assert snap.written == 0 and snap.skipped == len(first)
        assert all(p.stat().st_mtime_ns == 1 for p in (tmp_path / "epg").glob("*.xml*"))
        (tmp_path / "epg" / "all.xml").write_bytes(b"<tv/>")   # файл испортили — должен быть пересобран
        snap.rebuild()
        assert snap.written == 1 and (tmp_path / "epg" / "all.xml").read_bytes() != b"<tv/>"
    finally:
        epg_module.time = real_time
