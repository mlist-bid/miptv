from miptv import jobtrack


def test_calendar_lists_jobs_and_syncs_schedule_with_kit(authorized, services):
    client, headers = authorized
    pack = services.kit.store.create_pack("Тест", slug="tst")
    data = client.get("/api/admin/calendar").json()
    assert f"kit:{pack['id']}" in data["jobs"] and "ext:main" in data["jobs"] and "scan" in data["jobs"]
    assert len(data["days"]) == 7 and data["days"][0]["day"] == 1
    mon = [i for i in data["days"][0]["items"] if i["job"] == "ext:main"]
    assert sorted(i["time"] for i in mon) == ["09:00", "18:00"] and {i["state"] for i in mon} <= {"pending", "missed", "nodata"}

    saved = client.put("/api/admin/calendar/schedule", headers=headers,
                       json={"job": f"kit:{pack['id']}", "days": [2, 5], "times": "10:30", "auto": True})
    assert saved.status_code == 200
    row = services.kit.store.get_pack(pack["id"])
    assert row["schedule_days"] == "2,5" and row["schedule_hours"] == "10:30"

    per_day = client.put("/api/admin/calendar/schedule", headers=headers,
                         json={"job": f"kit:{pack['id']}", "days": [], "times": "1=9:30|3=16"})
    assert per_day.status_code == 200
    snap = client.get("/api/admin/calendar").json()
    assert [d["day"] for d in snap["days"] if any(i["job"] == f"kit:{pack['id']}" for i in d["items"])] == [1, 3]

    client.put("/api/admin/calendar/schedule", headers=headers, json={"job": "scan", "days": [1], "times": "5", "auto": True})
    scan = services.db.one("SELECT enabled,days,hour FROM scan_auto WHERE id=1")
    assert (scan["enabled"], scan["days"], scan["hour"]) == (1, "1", 5)


def test_jobtrack_records_duration_and_failure(services):
    with jobtrack.track("scan", "Тест", "scan", True) as jt:
        jt.note = "готово"
    try:
        with jobtrack.track("scan", "Тест", "scan"):
            raise RuntimeError("x")
    except RuntimeError:
        pass
    rows = services.db.all("SELECT ok,note,scheduled,finished FROM job_runs ORDER BY id")
    assert [r["ok"] for r in rows] == [1, 0] and rows[0]["scheduled"] == 1 and all(r["finished"] for r in rows)
    assert services.calendar.history("scan")[0]["ok"] is False


def test_calendar_server_choice(authorized):
    client, headers = authorized
    assert client.put("/api/admin/calendar/server", headers=headers, json={"job": "ext:main", "server": "emperor"}).status_code == 200
    assert client.get("/api/admin/calendar").json()["jobs"]["ext:main"]["server"] == "emperor"
    assert client.put("/api/admin/calendar/server", headers=headers, json={"job": "ext:main", "server": "astra"}).status_code == 200
    assert client.put("/api/admin/calendar/server", headers=headers, json={"job": "", "server": "nope"}).status_code == 422


def test_slot_matches_the_run_of_that_weekday(authorized, services):
    from datetime import datetime, timedelta
    client, headers = authorized
    pack = services.kit.store.create_pack("Слот", slug="slot")
    now = datetime.now(services.calendar_tz if hasattr(services, "calendar_tz") else __import__("zoneinfo").ZoneInfo("Europe/Berlin"))
    monday = now - timedelta(days=now.isoweekday() - 1)
    slot = monday.replace(hour=3, minute=0, second=0, microsecond=0) - timedelta(days=7)    # прошлая неделя, пн 03:00
    client.put("/api/admin/calendar/schedule", headers=headers, json={"job": f"kit:{pack['id']}", "days": [1], "times": "3", "auto": True})
    with services.db.write() as conn:
        conn.execute("INSERT INTO job_runs(job,title,kind,server,scheduled,started,finished,ok,channels,programmes,cpu_avg) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (f"kit:{pack['id']}", "Слот", "kit", "operator", 1, slot.timestamp() + 60, slot.timestamp() + 180, 1, 12, 345, 33.0))
    data = client.get("/api/admin/calendar?week=-1").json()
    item = next(i for i in data["days"][0]["items"] if i["job"] == f"kit:{pack['id']}")
    assert item["state"] == "ok" and item["run"]["channels"] == 12 and round(item["run"]["duration"]) == 120
    this_week = client.get("/api/admin/calendar?week=0").json()
    other = next(i for i in this_week["days"][0]["items"] if i["job"] == f"kit:{pack['id']}")
    assert other["state"] in ("pending", "missed", "nodata") and "run" not in other


def test_error_summary_gives_reason_and_series_list_endpoint(authorized, services):
    from miptv.jobtrack import error_summary
    text = error_summary([{"url": "https://tv.example.org/x", "error": "HTTP 403"}, {"url": "https://tv.example.org/y", "error": "HTTP 403"}, {"url": "https://a.b/z", "error": "таймаут"}])
    assert "ошибок 3" in text and "tv.example.org: HTTP 403" in text and "a.b: таймаут" in text
    client, _ = authorized
    assert client.get("/api/admin/catalog/series-list").status_code == 200


def test_pack_build_failure_schedules_retry(services, monkeypatch):
    kit = services.kit
    pack = kit.store.create_pack("Сбой", slug="fail")
    started = []

    class FakeTimer:
        def __init__(self, delay, fn):
            started.append(delay)
            self.daemon = False
        def start(self):
            pass
    import threading
    monkeypatch.setattr(threading, "Timer", FakeTimer)
    kit._retry_after_failure(pack["id"], pack, {"ok": False, "channels": 0})
    kit._retry_after_failure(pack["id"], pack, {"ok": False, "channels": 0})
    kit._retry_after_failure(pack["id"], pack, {"ok": False, "channels": 0})
    assert started == [300, 900]
    kit._retry_after_failure(pack["id"], pack, {"ok": True, "channels": 5})
    assert pack["id"] not in kit._retries


def test_stats_stalker_overview_and_centers(authorized, services):
    client, _ = authorized
    pack = services.kit.store.create_pack("Страна", slug="Country_1")
    assert services.calendar.center(f"kit:{pack['id']}") == "/kit/view/country_1/"
    assert services.calendar.center("ext:main") == "/epgx/view/iptvx-full/" and services.calendar.center("ext:epgone") == "/epgx/view/epgone-epg2/"
    with services.db.write() as conn:
        conn.execute("INSERT INTO job_runs(job,title,kind,server,scheduled,started,finished,ok,note,channels,programmes) VALUES('kit:1','Набор','kit','operator',1,?,?,0,?,3,10)",
                     (__import__("time").time() - 3600, __import__("time").time() - 3500, "ошибок 1: site.tv: HTTP 403"))
    st = client.get("/api/admin/calendar/stats?days=7").json()
    assert st["total"] >= 1 and st["failed"] >= 1 and st["recent_failures"][0]["reason"].endswith("HTTP 403") and st["servers"][0]["server"] == "operator"
    ov = client.get("/api/admin/calendar/stalker")
    assert ov.status_code == 200 and "sources" in ov.json()
    assert services.calendar._clock(__import__("datetime").timedelta(hours=6, minutes=30)) == "06:30" and services.calendar._clock("7:05:00") == "07:05"


def test_advice_for_failures():
    from miptv.jobcal import advice
    assert "прокси" in advice("HTTP 403 Forbidden")
    assert "Адрес источника" in advice("HTTP 404")
    assert "журнал" in advice("что-то странное").lower()
