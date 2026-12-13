from miptv import jobtrack


def test_calendar_lists_jobs_and_syncs_schedule_with_kit(authorized, services):
    client, headers = authorized
    pack = services.kit.store.create_pack("Тест", slug="tst")
    data = client.get("/api/admin/calendar").json()
    keys = {j["key"] for j in data["jobs"]}
    assert f"kit:{pack['id']}" in keys and "ext:main" in keys and "scan" in keys and "own" in keys
    assert set(data["week"]) == {str(d) for d in range(1, 8)}
    main = next(j for j in data["jobs"] if j["key"] == "ext:main")
    assert sorted({w["time"] for w in main["week"]}) == ["09:00", "18:00"]

    saved = client.put("/api/admin/calendar/schedule", headers=headers,
                       json={"job": f"kit:{pack['id']}", "days": [2, 5], "times": "10:30", "auto": True})
    assert saved.status_code == 200
    row = services.kit.store.get_pack(pack["id"])
    assert row["schedule_days"] == "2,5" and row["schedule_hours"] == "10:30"

    per_day = client.put("/api/admin/calendar/schedule", headers=headers,
                         json={"job": f"kit:{pack['id']}", "days": [], "times": "1=9:30|3=16"})
    assert per_day.status_code == 200
    job = next(j for j in client.get("/api/admin/calendar").json()["jobs"] if j["key"] == f"kit:{pack['id']}")
    assert [(w["day"]) for w in job["week"]] == [1, 3]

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
    jobs = client.get("/api/admin/calendar").json()["jobs"]
    assert next(j for j in jobs if j["key"] == "ext:main")["server"] == "emperor"
    assert client.put("/api/admin/calendar/server", headers=headers, json={"job": "", "server": "nope"}).status_code == 422
