from time import monotonic

import pytest

from miptv.catalog import card, catalog_query
from miptv.portal import PortalError
from conftest import movie


def test_reference_handshake_profile_pagination_and_link(services, stalker):
    with services.pool.lease() as portal:
        assert portal.categories()[1]["title"] == "Мировое кино"
        assert portal.ordered_list("31", 2)["data"][0]["name"] == "Звезда"
        direct = "https://video.invalid/8.mp4"
        assert portal.link("ffmpeg " + direct + "?old=1") == direct + "?token=mock-media"
        assert portal.link("auto /videos/8.mp4") == "https://portal.invalid/videos/8.mp4?token=mock-media"
    assert [p for p, q, _ in stalker.calls if q["action"] == "handshake"] == [
        "/portal.php", "/stalker_portal/server/load.php",
    ]
    profiles = [q for _, q, _ in stalker.calls if q["action"] == "get_profile"]
    assert "stb_type" not in profiles[0]
    assert profiles[1]["stb_type"] == "MAG200"
    assert "password" not in profiles[1] and profiles[0]["sn"]
    assert dict(stalker.calls[-1][2])["Referer"] == "https://portal.invalid/c/"


def test_pool_leases_are_bounded_and_reusable(services):
    with services.pool.lease() as first, services.pool.lease() as second:
        assert first.device.mac != second.device.mac
        with pytest.raises(PortalError), services.pool.lease(timeout=0):
            pass
    with services.pool.lease(timeout=0) as first_again:
        assert first_again is first


def test_incremental_rescan_marks_missing_and_full_refreshes(services, stalker, films):
    stalker.pages = [[movie(1, "Лето — новая карточка"), movie(4, "Зимой")]]
    assert services.scanner.scan("new")
    records = {r["portal_id"]: r for r in services.db.all("SELECT * FROM films")}
    assert records["1"]["title"] == "Лето" and records["1"]["id"] == films["1"]
    assert records["2"]["missing"] and not records["4"]["missing"]
    assert services.scanner.status()["found"] == 1
    assert services.scanner.scan("full")
    assert catalog_query(services.db, "ЛЕТО")[0]["title"] == "Лето — новая карточка"
    assert len(catalog_query(services.db, include_missing=True)) == 4
    genres = services.db.all("SELECT name FROM genres")
    assert {v["name"] for v in genres} >= {"Комедия", "Драма"}


def test_cancelled_scan_does_not_mark_anything_missing(services, stalker, films):
    stalker.pages = [[movie(5, "Появился")]]
    stalker.before_list = services.scanner.stop
    assert not services.scanner.scan("full")
    assert services.db.one("SELECT count(*) AS count FROM films WHERE missing=0")["count"] == 3


def test_scanner_paces_requests_including_portal_login(services, stalker):
    calls = []
    def transport(request, timeout):
        calls.append(monotonic())
        return stalker(request, timeout)
    from miptv.portal import Portal
    services.pool.factory = lambda url, device: Portal(url, device, transport=transport)
    services.scanner.pause = 0.02
    assert services.scanner.scan("new")
    assert len(calls) >= 7
    assert all(b - a >= 0.018 for a, b in zip(calls, calls[1:])), calls


def test_catalog_parses_optional_genres_year_and_duration():
    row = card({"id": 1, "cmd": "ffmpeg http://video.invalid/raw", "name": "Название",
                "original_name": "Original", "year": "bad", "time": "93 мин",
                "genres": [{"title": "Триллер"}]}, "Мировое кино")
    assert row[0:5] == ("1", "Название", "Original", None, 93.0)
    assert row[-1] == ["Триллер"]
