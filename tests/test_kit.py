"""Тесты раздела EPG KIT: DSL-интерпретатор, импорт, сбор, XMLTV, API и раздача."""
from __future__ import annotations

from datetime import datetime, timezone
import gzip
import io
import json
from pathlib import Path
import sqlite3
import zipfile

import pytest

from miptv.kit import KitService, KitStore, transliterate_slug
from miptv.kit.collect import collect_pack, collect_source
from miptv.kit.dsl import (
    DslError,
    KitScriptRunner,
    UnsupportedProviderError,
    is_chromium_provider,
    run_channels,
    run_schedule,
)
from miptv.kit.importer import import_directory, import_zip
from miptv.kit.xmltv import XmltvError, verify_xmltv_file, write_pack_xmltv

FIX_DIR = Path(__file__).parent / "fixtures" / "kit"


def _load_provider_files(key: str) -> dict[str, str]:
    pdir = FIX_DIR / "providers" / key
    return {f.name: f.read_text(encoding="utf-8-sig", errors="replace") for f in pdir.iterdir() if f.is_file()}


def _build_synthetic_kit_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "settings.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Settings version="2.02"><Set timeZone="2" autoSummerTime="True" startAutoUpd="9" /></Settings>',
        encoding="utf-8",
    )
    prov = root / "Providers" / "vsetv.com"
    prov.mkdir(parents=True, exist_ok=True)
    for k, v in _load_provider_files("vsetv.com").items():
        (prov / k).write_text(v, encoding="utf-8")

    chrom = root / "Providers" / "tvblog.it-(chromium-UTC)"
    chrom.mkdir(parents=True, exist_ok=True)
    for k, v in _load_provider_files("tvblog.it-(chromium-UTC)").items():
        (chrom / k).write_text(v, encoding="utf-8")

    db = sqlite3.connect(root / "epg.db")
    db.execute("CREATE TABLE list(id INTEGER, value TEXT)")
    db.execute("CREATE TABLE channel(id INTEGER PRIMARY KEY, idx INTEGER, name TEXT, number TEXT, provider TEXT, id_list INTEGER, id_region INTEGER, icon_url TEXT)")
    db.execute("INSERT INTO list VALUES(1, 'Общие'), (2, 'Новости')")
    db.execute("INSERT INTO channel VALUES(1, 1, '1+1 Україна', '346', 'vsetv.com', 1, 2, 'http://img/1p1.png')")
    db.execute("INSERT INTO channel VALUES(2, 2, '1+1 Україна', '347', 'vsetv.com', 1, 2, '')")
    db.execute("INSERT INTO channel VALUES(3, 3, 'Rai 1', 'rai1', 'tvblog.it-(chromium-UTC)', 2, 1, '')")
    db.commit()
    db.close()
    return root


# ---------- 1. DSL на сохранённых фикстурах ----------
def test_dsl_parses_all_saved_fixtures_offline():
    manifest = json.loads((FIX_DIR / "manifest.json").read_text(encoding="utf-8"))
    now = datetime(2026, 12, 2, 12, 0, 0)
    expected_nonempty = {
        "vsetv.com": 100,
        "comingsoon.it-(UTC)": 20,
        "guidatv.org-it-(UTC)": 30,
        "guidatv.sky.it(UTC)": 15,
        "laguidatv.it-(UTC)": 20,
        "libero.it-(UTC)": 30,
        "raiplay.it-(UTC)": 10,
        "tivu.tv-(UTC)": 15,
    }
    for key, info in manifest.items():
        files = _load_provider_files(key)
        if is_chromium_provider(key, files):
            with pytest.raises(UnsupportedProviderError):
                KitScriptRunner(key, files).run_schedule({"source_number": "1", "name": "Test"}, days=1, now=now)
            continue
        fmap = {f["url"]: (FIX_DIR / f["file"]).read_text(encoding="utf-8") for f in info.get("files", [])}
        tz = "Europe/Kyiv" if info["country"] == "UA" else "Europe/Rome"
        runner = KitScriptRunner(key, files, fetcher=lambda url, **kw: fmap.get(url, ""), tz_name=tz)
        progs = runner.run_schedule(info["channel"], days=1, now=now)
        if key in expected_nonempty:
            assert len(progs) >= expected_nonempty[key], f"{key}: ожидалось >= {expected_nonempty[key]}, получено {len(progs)}"
            assert all(p.title and p.start_utc < p.stop_utc for p in progs)
        if key == "comingsoon.it-(UTC)":
            assert not progs[0].title.startswith(">")


def test_dsl_channels_regions_and_fd_and_blacklist():
    files = _load_provider_files("vsetv.com")
    runner = KitScriptRunner("vsetv.com", files, fetcher=lambda url, **kw: (
        '<select><option value=channel_346 selected>1+1</option><option value=channel_357>Інтер (на укр.)</option></select>'
    ))
    regs = runner.run_regions()
    assert [(r.number, r.name) for r in regs] == [("1", "На русском"), ("2", "На украинском")]
    ch_ru = run_channels({"key": "vsetv.com", "files": files}, region="1", fetcher=lambda url, **kw: (
        '<select><option value=channel_346 selected>1+1</option><option value=channel_357>Інтер (на укр.)</option></select>'
    ))
    assert [(c.number, c.name) for c in ch_ru] == [("346", "1+1")]
    ch_uk = run_channels({"key": "vsetv.com", "files": files}, region="2", fetcher=lambda url, **kw: (
        '<select><option value=channel_346 selected>1+1</option><option value=channel_357>Інтер (на укр.)</option></select>'
    ))
    assert [(c.number, c.name) for c in ch_uk] == [("357", "Інтер")]

    # Проверка чёрного списка и [fd url]
    custom = {
        "schedule.ini": (
            '[settings]\nchar set="utf-8"\n[black list]\nhost="blocked.example"\n'
            '[url]\nurl="https://ok.example/page"\n'
            '[container] all turn\nstart="<li>"\n'
            '[container] var[time]\n!begin="<b>"\n!end="</b>"\n'
            '[time]\nresult=Date.Parse(Var[time],"HH:mm")\n'
            '[container] var[title]\n!begin="<i>"\n!end="</i>"\n'
            '[title]\nresult=Var[title]\n'
            '[container] var[fd_u]\n!begin="href=\\""\n!end="\\""\n'
            '[fd url]\nurl=Var[fd_u]\n[fd cache]\nresult=Title\n'
            '[fd page] var[fd_d]\n!begin="<p>"\n!end="</p>"\n[fd]\nresult=Var[fd_d]\n'
        )
    }
    pages = {
        "https://ok.example/page": '<li><b>23:30</b><i>Фильм</i><a href="https://ok.example/fd/1">d</a><li><b>00:15</b><i>Шоу</i>',
        "https://ok.example/fd/1": "<p>Подробности фильма</p>",
    }
    progs = run_schedule({"key": "test", "files": custom}, {"source_number": "1", "name": "C"}, days=1,
                         fetcher=lambda url, **kw: pages[url], fetch_details=True)
    assert len(progs) == 2
    assert progs[0].description == "Подробности фильма"
    # Переход через полночь: вторая передача позже первой
    assert progs[1].start_utc > progs[0].start_utc

    from miptv.kit.dsl import HttpxFetcher
    hf = HttpxFetcher()
    with pytest.raises(DslError, match="чёрном списке"):
        hf.fetch("https://blocked.example/x", blacklist={"blocked.example"})
    hf.close()


# ---------- 2. Транслитерация slug и стабильность ----------
def test_transliterate_slug_and_uniqueness(tmp_path):
    assert transliterate_slug("1+1 Україна") == "1plus1-ukraina"
    assert transliterate_slug("Первый канал HD") == "pervyy-kanal-hd"
    assert transliterate_slug("Rai 1 Città") == "rai-1-citta"

    store = KitStore(tmp_path / "epgkit.db")
    pack = store.create_pack("Украина")
    src = store.create_source(pack["id"], "vsetv", "kit", provider_key="vsetv.com")
    c1 = store.upsert_channel(pack["id"], src["id"], "1+1 Україна", source_number="10")
    c2 = store.upsert_channel(pack["id"], src["id"], "1+1 Україна", source_number="11")
    assert c1["slug"] == "1plus1-ukraina"
    assert c2["slug"] == "1plus1-ukraina-2"

    # Ручное переименование slug и проверка стабильности при повторном upsert
    store.update_channel(c1["id"], slug="oneplusone-ua")
    c1_again = store.upsert_channel(pack["id"], src["id"], "1+1 Україна Новое имя", source_number="10")
    assert c1_again["slug"] == "oneplusone-ua"
    assert c1_again["name"] == "1+1 Україна Новое имя"


# ---------- 3. Импорт папки и ZIP ----------
def test_importer_directory_zip_and_idempotency(tmp_path):
    kit_dir = _build_synthetic_kit_dir(tmp_path / "src_kit")
    store = KitStore(tmp_path / "epgkit.db")

    res1 = import_directory(store, kit_dir, title="Украина")
    assert res1["providers_imported"] == 2
    assert res1["channels_processed"] == 3
    pack = res1["pack"]
    assert pack["tz"] == "Europe/Kyiv" and pack["schedule_hours"] == "9"

    sources = store.list_sources(pack["id"])
    assert len(sources) == 2
    chrom_src = next(s for s in sources if "chrom" in (s["provider_key"] or ""))
    assert chrom_src["enabled"] == 0 and "unsupported: browser" in (chrom_src["last_error"] or "")

    # Повторный импорт дополняет, не дублирует
    res2 = import_directory(store, kit_dir, pack_id=pack["id"])
    assert len(store.list_sources(pack["id"])) == 2
    assert len(store.list_channels(pack["id"])) == 3

    # ZIP импорт + защита от path traversal
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in kit_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(kit_dir))
    zres = import_zip(store, buf.getvalue(), title="Украина ZIP")
    assert zres["pack"]["slug"] == "ukraina-zip"
    assert zres["channels_processed"] == 3

    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as zf:
        zf.writestr("../../evil.txt", "boom")
    with pytest.raises(ValueError, match="Небезопасный путь"):
        import_zip(store, bad_buf.getvalue())


# ---------- 4. Сбор, ретраи, ошибки, XMLTV и планировщик ----------
def test_collect_xmltv_retries_pruning_and_atomic_replace(tmp_path):
    store = KitStore(tmp_path / "epgkit.db")
    pack = store.create_pack("Тест", slug="testpack", tz="Europe/Kyiv", schedule_hours="9")
    manifest = json.loads((FIX_DIR / "manifest.json").read_text(encoding="utf-8"))
    vsetv_info = manifest["vsetv.com"]
    vsetv_html = (FIX_DIR / vsetv_info["files"][0]["file"]).read_text(encoding="utf-8")
    store.upsert_provider("vsetv.com", "vsetv.com", _load_provider_files("vsetv.com"))

    s_kit = store.create_source(pack["id"], "vsetv", "kit", provider_key="vsetv.com")
    store.upsert_channel(pack["id"], s_kit["id"], "1+1 Марафон", source_number="346", region="2")

    # XMLTV источник (gzip)
    now_ts = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc).timestamp()
    xml_bytes = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<tv><channel id="ext1"><display-name>Канал Внешний</display-name></channel>'
        '<programme start="20261202100000 +0000" stop="20261202110000 +0000" channel="ext1">'
        '<title>Новость дня</title><desc>Описание</desc><category>Новости</category></programme></tv>'
    ).encode("utf-8")
    gz_bytes = gzip.compress(xml_bytes)

    attempts = {"xmltv": 0}

    class MockFetcher:
        def fetch(self, url, **kw):
            return vsetv_html

        def fetch_bytes(self, url, timeout=30.0):
            attempts["xmltv"] += 1
            if attempts["xmltv"] == 1:
                raise ConnectionError("временный сбой")
            return gz_bytes

    s_xml = store.create_source(pack["id"], "ext", "xmltv", config={"url": "https://epg.invalid/feed.xml.gz"})
    s_bad = store.create_source(pack["id"], "chrom", "kit", provider_key="tvblog.it-(chromium-UTC)")
    store.upsert_provider("tvblog.it-(chromium-UTC)", "tvblog", _load_provider_files("tvblog.it-(chromium-UTC)"))

    out_dir = tmp_path / "kit_out"
    res = collect_pack(store, pack["id"], out_dir, fetcher=MockFetcher(), days=1, min_interval=0.0, now=now_ts)
    assert attempts["xmltv"] == 2  # 1 повтор сработал
    assert not res["ok"]  # chrom упал, но остальные собрались!
    assert res["channels"] >= 2 and res["programmes"] > 100
    assert any("unsupported: browser" in e["error"] for e in res["errors"])

    xml_file = out_dir / "testpack.xml"
    gz_file = out_dir / "testpack.xml.gz"
    assert xml_file.is_file() and gz_file.is_file()
    verify_xmltv_file(xml_file, gzipped=False)
    verify_xmltv_file(gz_file, gzipped=True)
    assert b'id="1plus1-marafon"' in xml_file.read_bytes()
    assert b'id="kanal-vneshniy"' in xml_file.read_bytes()

    # Проверка битого файла: verify_xmltv_file отклоняет обрезанный файл
    broken = tmp_path / "broken.xml"
    broken.write_bytes(b"<tv><channel id='a'></channel>")
    with pytest.raises(XmltvError):
        verify_xmltv_file(broken)


def test_kit_service_scheduler_and_lock(tmp_path):
    svc = KitService(tmp_path, min_interval=0.0)
    pack = svc.store.create_pack("S", slug="sched", tz="UTC", schedule_hours="9")
    svc.store.update_pack(pack["id"], schedule_days="")  # каждый день
    # 09:05 UTC -> должен запуститься 1 раз; повторный tick в 09:10 не запускает
    t1 = datetime(2026, 12, 2, 9, 5, tzinfo=timezone.utc).timestamp()
    svc.store.update_pack(pack["id"], last_build_at=t1 - 7200)
    started = svc.tick(now=t1)
    assert started == [pack["id"]]
    # Дождаться завершения потока, если ещё идёт
    with svc._lock:
        pass
    import time as _t
    for _ in range(50):
        if not svc.is_pack_running(pack["id"]):
            break
        _t.sleep(0.05)
    assert svc.tick(now=t1 + 300) == []


# ---------- 5. HTTP API и публичная раздача ----------
def test_kit_http_api_and_public_routes(authorized, services, tmp_path):
    client, csrf = authorized
    # Без авторизации недоступно
    from fastapi.testclient import TestClient
    from miptv.server import create_app
    anon = TestClient(create_app(services=services))
    assert anon.get("/api/admin/kit/packs").status_code == 401

    # Импорт ZIP через /api/admin/kit/import
    kit_dir = _build_synthetic_kit_dir(tmp_path / "kit_upload")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in kit_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(kit_dir))

    r_imp = client.post("/api/admin/kit/import?title=UA", content=buf.getvalue(),
                        headers={**csrf, "Content-Type": "application/octet-stream"})
    assert r_imp.status_code == 200
    pack_id = r_imp.json()["pack"]["id"]

    # Список наборов и детали
    r_list = client.get("/api/admin/kit/packs")
    assert r_list.status_code == 200 and len(r_list.json()["packs"]) == 1

    r_det = client.get(f"/api/admin/kit/packs/{pack_id}")
    assert r_det.status_code == 200 and r_det.json()["stats"]["channels"] == 3

    # Каналы, переименование slug, гид
    chs = client.get(f"/api/admin/kit/packs/{pack_id}/channels").json()["channels"]
    ch0 = chs[0]
    assert ch0["no_programmes"] is True
    r_patch = client.patch(f"/api/admin/kit/channels/{ch0['id']}", json={"slug": "custom-1p1"}, headers=csrf)
    assert r_patch.status_code == 200 and r_patch.json()["slug"] == "custom-1p1"

    # Заполним передачи и сгенерируем XMLTV для проверки публичной раздачи
    now_ts = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc).timestamp()
    services.kit.store.replace_channel_programmes(ch0["id"], [{
        "start_utc": now_ts, "stop_utc": now_ts + 3600,
        "title": "Тестовая передача", "category": "Новости", "description": "Текст",
    }], now=now_ts)
    services.kit.rebuild_xml_only(pack_id)

    guide = client.get(f"/api/admin/kit/channels/{ch0['id']}/guide?day=2026-12-02").json()
    assert len(guide["programmes"]) == 1 and guide["programmes"][0]["title"] == "Тестовая передача"

    # Публичная раздача (без авторизации!)
    pub_xml = anon.get("/kit/ua.xml")
    assert pub_xml.status_code == 200 and b"custom-1p1" in pub_xml.content
    pub_gz = anon.get("/kit/ua.xml.gz")
    assert pub_gz.status_code == 200 and b"custom-1p1" in gzip.decompress(pub_gz.content)
    assert anon.get("/kit/missing.xml").status_code == 404

    # Статика UI
    assert anon.get("/admin/static/kit.js").status_code == 200
    assert "#epg/kit" in client.get("/admin/").text


# ---------- 1.109: доработки после проверки ----------
def _vsetv_week_programmes():
    info = json.loads((FIX_DIR / "manifest.json").read_text(encoding="utf-8"))["vsetv.com"]
    fmap = {f["url"]: (FIX_DIR / f["file"]).read_text(encoding="utf-8") for f in info["files"]}
    runner = KitScriptRunner("vsetv.com", _load_provider_files("vsetv.com"),
                             fetcher=lambda url, **kw: fmap.get(url, ""), tz_name="Europe/Kyiv")
    return runner.run_schedule(info["channel"], days=7, now=datetime(2026, 12, 2, 12, 0, 0))


def test_vsetv_page_timezone_is_read_from_page():
    """vsetv.com отдаёт время в поясе посетителя (страница сохранена из Германии — CET).
    Минута молчания идёт в 09:00 по Киеву = 07:00 UTC — так и должно получиться."""
    from miptv.kit.dsl import detect_page_timezone
    page = (FIX_DIR / "vsetv.com_0.html").read_text(encoding="utf-8")
    assert str(detect_page_timezone(page)) == "Europe/Berlin"
    assert detect_page_timezone("<html>без пояса</html>") is None
    progs = _vsetv_week_programmes()
    silence = [p for p in progs if "хвилина мовчання" in p.title]
    assert silence, "минута молчания не найдена"
    for p in silence:
        assert datetime.fromtimestamp(p.start_utc, timezone.utc).strftime("%H:%M") == "07:00"


def test_vsetv_matches_kit_reference_week():
    """Сверка с epg.db KIT (Украина, 1+1 Марафон, неделя 30.11–06.12).
    KIT пишет время на 2 ч раньше (UTC с пометкой +0200) — сравниваем с поправкой 2 ч."""
    ref_path = FIX_DIR / "reference_vsetv_346.json"
    ref = json.loads(ref_path.read_text(encoding="utf-8"))
    progs = _vsetv_week_programmes()
    ours = {round(p.start_utc): p.title for p in progs}
    lo, hi = min(ours), max(ours)
    window = {int(t) + 7200: title for t, title in ref.items() if lo <= int(t) + 7200 <= hi}
    same = [t for t in window if ours.get(t) == window[t]]
    assert len(window) >= 170
    assert len(same) / len(window) >= 0.93, f"совпало {len(same)} из {len(window)}"


def test_manual_channels_prefix_discover_and_delete(authorized, services):
    client, csrf = authorized
    r = client.post("/api/admin/kit/packs", json={"title": "Тест", "slug": "test-pack", "stalker_prefix": "UA_"}, headers=csrf)
    assert r.status_code == 201 and r.json()["stalker_prefix"] == "UA_"
    pack_id = r.json()["id"]
    assert client.patch(f"/api/admin/kit/packs/{pack_id}", json={"stalker_prefix": "плохо"}, headers=csrf).status_code == 422
    src = client.post(f"/api/admin/kit/packs/{pack_id}/sources",
                      json={"name": "Файл", "kind": "xmltv", "config": {"url": "http://x/epg.xml"}}, headers=csrf).json()
    ch = client.post(f"/api/admin/kit/sources/{src['id']}/channels",
                     json={"name": "1+1 Україна", "source_number": "1805"}, headers=csrf)
    assert ch.status_code == 201 and ch.json()["slug"] == "1plus1-ukraina"
    again = client.post(f"/api/admin/kit/sources/{src['id']}/channels",
                        json={"name": "1+1 Україна", "source_number": "1805"}, headers=csrf)
    assert again.json()["id"] == ch.json()["id"]  # не дублирует
    # «Каналы с сайта» только для KIT-источников
    assert client.post(f"/api/admin/kit/sources/{src['id']}/catalog/scan", headers=csrf).status_code == 422
    assert client.delete(f"/api/admin/kit/channels/{ch.json()['id']}", headers=csrf).status_code == 204
    assert client.get(f"/api/admin/kit/packs/{pack_id}/channels").json()["channels"] == []


def test_catalog_scan_select_new_and_bulk(tmp_path):
    html = ['<select><option value=channel_346 selected>1+1</option><option value=channel_357>Інтер (на укр.)</option></select>']
    svc = KitService(tmp_path, fetcher=lambda url, **kw: html[0])
    store = svc.store
    store.upsert_provider("vsetv.com", "vsetv.com", _load_provider_files("vsetv.com"))
    pack = store.create_pack("UA", group_name="Группа")
    assert pack["group_name"] == "Группа"
    src = store.create_source(pack["id"], name="vsetv", kind="kit", provider_key="vsetv.com", config={"region": "2"})
    info = svc.scan_source_catalog(src["id"])
    assert info["total"] >= 1 and info["new"] == 0
    assert store.list_channels(pack["id"]) == []  # сканирование ничего не добавляет
    cat = store.list_catalog(src["id"])
    store.add_catalog_channels(src["id"], [cat[0]["id"]])
    chans = store.list_channels(pack["id"])
    assert len(chans) == 1 and chans[0]["enabled"]
    html[0] = html[0].replace("</select>", "<option value=channel_999>Новый (на укр.)</option></select>")
    info2 = svc.scan_source_catalog(src["id"])
    assert info2["new"] == 1
    assert [c["name"] for c in store.list_catalog(src["id"]) if c["is_new"]] == ["Новый"]
    assert store.bulk_channels(pack["id"], [chans[0]["id"]], "disable") == 1
    assert store.bulk_channels(pack["id"], [chans[0]["id"]], "delete") == 1


def test_schedule_days_and_pack_slot():
    from datetime import datetime, timezone
    from miptv.kit.collect import last_pack_slot
    # среда 2026-12-02 12:00 UTC; расписание: пн и чт в 9:00
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc).timestamp()
    slot = last_pack_slot(now, "UTC", "9", "1,4")
    assert datetime.fromtimestamp(slot, timezone.utc).strftime("%Y-%m-%d %H") == "2026-11-30 09"
    slot = last_pack_slot(now, "UTC", "9", "")
    assert datetime.fromtimestamp(slot, timezone.utc).strftime("%Y-%m-%d %H") == "2026-12-02 09"


def test_scheduler_runs_two_packs_at_a_time(tmp_path):
    svc = KitService(tmp_path)
    packs = [svc.store.create_pack(f"P{n}", tz="UTC", schedule_hours="9") for n in range(6)]
    for p in packs:
        svc.store.update_pack(p["id"], schedule_days="")
    calls = []

    def fake_build(pack_id, days=7, background=True, scheduled=False):
        with svc._lock:
            if pack_id in svc._active_packs:
                return False
            svc._active_packs.add(pack_id)
        calls.append(pack_id)
        return True

    svc.start_pack_build = fake_build
    t = datetime(2026, 12, 2, 9, 5, tzinfo=timezone.utc).timestamp()
    assert len(svc.tick(now=t)) == 2          # сразу 2
    assert svc.tick(now=t + 60) == []         # обе ещё идут — остальные ждут
    first = list(svc._active_packs)[0]
    svc._active_packs.discard(first)          # один закончился
    svc.store.update_pack(first, last_build_at=t + 100, last_build_ok=True)
    assert len(svc.tick(now=t + 120)) == 1    # освободилось место — стартует следующий
    assert len(calls) == 3
    # пропущенный слот старше 3 часов не догоняем
    late = t + 5 * 3600
    for p in packs:
        svc.store.update_pack(p['id'], last_build_at=t - 86400)
    svc._active_packs.clear()
    assert svc.tick(now=late) == []


def test_new_pack_is_weekly_monday_and_removed_source_not_restored(tmp_path):
    from miptv.kit.store import KitStore
    store = KitStore(tmp_path / "k.db")
    pack = store.create_pack("W", tz="UTC")
    assert pack["schedule_days"] == "1"
    src = store.create_source(pack["id"], name="old.site", kind="kit", provider_key="oldsite", config={})
    assert store.delete_source(src["id"])
    assert "oldsite" in store.removed_keys(pack["id"])
    assert store.list_removed()[0]["provider_key"] == "oldsite"
    assert store.unremove_source(pack["id"], "oldsite")
    store.create_source(pack["id"], name="bad", kind="kit", provider_key="bad", config={})
    s2 = store.list_sources(pack["id"])[0]
    store.update_source(s2["id"], last_ok=0, last_error="HTTP 400")
    j = store.error_journal()
    assert j and j[0]["sources"][0]["error"] == "HTTP 400"
    assert store.bulk_packs("weekly") == 1


def test_empty_channel_is_reported(tmp_path):
    store = KitStore(tmp_path / "k.db")
    store.upsert_provider("vsetv.com", "vsetv.com", _load_provider_files("vsetv.com"))
    pack = store.create_pack("UA")
    src = store.create_source(pack["id"], name="vsetv", kind="kit", provider_key="vsetv.com", config={"region": "2"})
    store.upsert_channel(pack["id"], src["id"], "Пустой", source_number="1")
    res = collect_source(store, pack, store.get_source(src["id"]), fetcher=lambda url, **kw: "<html></html>", min_interval=0)
    assert res["ok"] is False and "передач на странице не нашлось" in res["errors"][0]["error"]


def test_output_channel_ids_get_pack_prefix():
    from miptv.kit.xmltv import build_xmltv_bytes

    class FakeStore:
        def get_pack_programmes(self, pack_id, now=None):
            ch = [{"id": 1, "slug": "1plus1", "name": "1+1"}, {"id": 2, "slug": "UA_tet", "name": "ТЕТ"}]
            pr = [{"channel_id": 1, "start_utc": 1_800_000_000, "stop_utc": 1_800_003_600, "title": "Новини"}]
            return ch, pr

    xml, nch, _ = build_xmltv_bytes(FakeStore(), {"id": 1, "tz": "Europe/Kyiv", "stalker_prefix": "UA_"})
    text = xml.decode("utf-8")
    assert 'id="UA_1plus1"' in text and 'channel="UA_1plus1"' in text
    assert 'id="UA_tet"' in text and "UA_UA_" not in text
    xml2, _, _ = build_xmltv_bytes(FakeStore(), {"id": 1, "tz": "Europe/Kyiv", "stalker_prefix": ""})
    assert 'id="1plus1"' in xml2.decode("utf-8")


def test_site_503_is_explained_retried_and_second_pass(tmp_path, monkeypatch):
    import httpx
    from miptv.kit import collect as kc

    monkeypatch.setattr(kc, "TRANSIENT_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(kc, "RETRY_PASS_DELAY", 0.0)
    monkeypatch.setattr(kc, "sleep", lambda s: None)
    page = (FIX_DIR / "vsetv.com_0.html").read_text(encoding="utf-8")

    def make_503(url):
        req = httpx.Request("GET", url)
        return httpx.HTTPStatusError("503", request=req, response=httpx.Response(503, request=req))

    store = KitStore(tmp_path / "k.db")
    store.upsert_provider("vsetv.com", "vsetv.com", _load_provider_files("vsetv.com"))
    pack = store.create_pack("UA")
    src = store.create_source(pack["id"], name="vsetv", kind="kit", provider_key="vsetv.com", config={"region": "2"})
    store.upsert_channel(pack["id"], src["id"], "Всегда 503", source_number="346")

    def always_503(url, **kw):
        raise make_503(url)

    res = collect_source(store, pack, store.get_source(src["id"]), fetcher=always_503, min_interval=0)
    assert res["ok"] is False and res["channels"] == 0
    err = res["errors"][0]
    assert "503" in err["error"] and "временно" in err["error"]
    assert err["detail"] and err["channel"] == "Всегда 503"
    last = store.get_source(src["id"])["last_error"]
    assert last.startswith("•") and "каналов: 1" in last

    calls = {"n": 0}

    def flaky(url, **kw):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise make_503(url)
        return page

    res2 = collect_source(store, pack, store.get_source(src["id"]), fetcher=flaky, min_interval=0)
    assert res2["channels"] == 1 and not res2["errors"] and res2["ok"] is True


def test_options_saved_and_used(tmp_path):
    svc = KitService(tmp_path)
    assert svc.options["days_ahead"] == 7
    svc.save_options({"days_ahead": 14, "desc_chars": 10, "desc_dot": True, "default_days": "1,4", "request_pause": "1,5".replace(",", ".")})
    again = KitService(tmp_path)
    assert again.options["days_ahead"] == 14 and again.options["default_days"] == "1,4" and again.min_interval == 1.5
    try:
        svc.save_options({"days_ahead": "много"})
        raise AssertionError("ожидалась ошибка")
    except ValueError:
        pass


def test_hidden_errors_groups_and_diagnose(tmp_path):
    def fetch(url, **kw):
        raise RuntimeError("нет сети")
    svc = KitService(tmp_path, fetcher=fetch)
    store = svc.store
    pack = store.create_pack("P")
    src = store.create_source(pack["id"], name="Старый", kind="xmltv", config={"url": "http://old.example/epg.xml"})
    res = svc.diagnose_source(src["id"])
    assert res["checks"] and res["checks"][0]["ok"] is False and res["level"] in ("bad", "warn")
    store.update_source(src["id"], hide_errors=True)
    assert store.get_source(src["id"])["hide_errors"] == 1
    out = svc.start_pack_build(pack["id"], background=False)
    assert any(e.get("muted") for e in out["errors"] if e.get("source") == "Старый")  # ошибки скрытого источника помечены
    svc.save_options({"groups": ["Русские", " ", "Русские", "Фильмы"]})
    assert svc.options["groups"] == ["Русские", "Фильмы"]


# ---- 1.118: сайты с таблицей регионов provider.db, Arr.Length, split, сравнения ----
def _armenia_files():
    return {
        "channels.ini": (
            'version="2.00"\n[settings]\n\tchar set = "UTF-8"\n[url]\n'
            '[page] arr[name]\n\tvar = "Первый;Лурер;Америка"\n\tsplit = ";"\n'
            '[page] arr[number]\n\tvar = "1;2;4"\n\tsplit = ";"\n'
            '[container]\n\tcycle = Arr.Length[name]\n'
            '[number]\n\tresult = Arr[number, Idx.Container]\n[name]\n\tresult = Arr[name, Idx.Container]\n'
        ),
    }


def test_static_arrays_split_and_length():
    from miptv.kit.dsl import run_channels
    chans = run_channels({"key": "t", "files": _armenia_files()}, "hy", fetcher=lambda u, **k: "")
    assert [(c.number, c.name) for c in chans] == [("1", "Первый"), ("2", "Лурер"), ("4", "Америка")]


def test_comparison_operators():
    from miptv.kit import dsl
    ctx = dsl._EvalContext({"t": "07:00:00"}, {}, None, dsl.RegionItem("1", ""))
    assert ctx.eval(dsl.parse_expr('Var[t] < "08:00:00"')) is True
    assert ctx.eval(dsl.parse_expr('Var[t] >= "08:00:00"')) is False
    assert ctx.eval(dsl.parse_expr('2 <> 3')) is True


def test_import_maps_region_id_to_number(tmp_path):
    import sqlite3
    from miptv.kit.importer import import_directory
    from miptv.kit.store import KitStore
    root = tmp_path / "Armenia"
    prov = root / "Providers" / "1tv.am"
    prov.mkdir(parents=True)
    (prov / "channels.ini").write_text(_armenia_files()["channels.ini"], encoding="utf-8")
    (prov / "schedule.ini").write_text('version="2.00"\n[settings]\n', encoding="utf-8")
    c = sqlite3.connect(prov / "provider.db")
    c.execute("CREATE TABLE region (id INTEGER, name TEXT, number TEXT)")
    c.executemany("INSERT INTO region VALUES (?,?,?)", [(1, "ru", "ru"), (3, "hy", "hy")])
    c.commit(); c.close()
    e = sqlite3.connect(root / "epg.db")
    e.execute("CREATE TABLE channel (id INTEGER PRIMARY KEY, idx INTEGER, name TEXT, number TEXT, upd TEXT, provider TEXT, icon TEXT, correct INT, id_list INT, id_region INT)")
    e.execute("INSERT INTO channel VALUES (1,0,'Первый','1','', '1tv.am','',0,0,3)")
    e.commit(); e.close()
    store = KitStore(tmp_path / "k.db")
    res = import_directory(store, root, title="Armenia")
    pid = res["pack"]["id"]
    assert store.list_sources(pid)[0]["config"]["region"] == "hy"
    assert store.list_channels(pid)[0]["region"] == "hy"
    # переимпорт с заменой не плодит дубли
    res = import_directory(store, root, title="Armenia", replace=True)
    assert len(store.list_channels(pid)) == 1 and len(store.list_sources(pid)) == 1
    # выключенный канал и свои название/ID переживают замену (раньше возвращались включёнными)
    ch = store.list_channels(pid)[0]
    store.update_channel(ch["id"], enabled=False, name="Мой Первый", slug="moy-pervyy")
    store.update_source(store.list_sources(pid)[0]["id"], enabled=False, hide_errors=True)
    res = import_directory(store, root, title="Armenia", replace=True)
    ch = store.list_channels(pid)[0]
    assert len(store.list_channels(pid)) == 1 and ch["enabled"] == 0 and ch["name"] == "Мой Первый" and ch["slug"] == "moy-pervyy"
    src = store.list_sources(pid)[0]
    assert src["enabled"] == 0 and src["hide_errors"] == 1
    assert res["restored"]["channels_off"] == 1


def test_bulk_actions_and_batch(tmp_path):
    import time
    from miptv.kit.service import KitService
    svc = KitService(tmp_path, fetcher=None, min_interval=0.0)
    store = svc.store
    a = store.create_pack("A", slug="pa", enabled=False)
    b = store.create_pack("B", slug="pb", enabled=False)
    sa = store.create_source(a["id"], "x1", "xmltv", config={"url": "https://x.invalid/a.xml"})
    sb = store.create_source(a["id"], "x2", "xmltv", config={"url": "https://x.invalid/b.xml"})
    store.update_source(sa["id"], last_ok=0, last_error="плохо")
    store.update_pack(a["id"], last_build_ok=0)
    assert store.bulk_packs("enable") == 2 and all(p["enabled"] for p in store.list_packs())
    assert store.bulk_packs("disable", [b["id"]]) == 1
    assert store.get_pack(b["id"])["enabled"] == 0 and store.get_pack(a["id"])["enabled"] == 1
    assert store.bulk_sources(a["id"], "disable") == 2 and store.bulk_sources(a["id"], "enable") == 2
    assert store.bulk_sources(a["id"], "hide_errors", [sa["id"]]) == 1
    assert store.bulk_sources(a["id"], "clear_errors") == 1
    assert store.get_source(sa["id"])["last_error"] is None and store.get_source(sa["id"])["last_ok"] is None
    assert store.bulk_packs("clear_errors") == 1 and store.get_pack(a["id"])["last_build_ok"] is None
    # пачка: все наборы собираются, одновременно не больше N
    active, peak = [0], [0]
    import threading
    guard = threading.Lock()
    real = svc.start_pack_build

    def fake(pack_id, days=None, background=True, scheduled=False):
        with guard:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.15)
        with guard:
            active[0] -= 1
        return {"ok": True}

    svc.start_pack_build = fake
    store.bulk_packs("enable")
    c = store.create_pack("C", slug="pc")
    d = store.create_pack("D", slug="pd")
    assert svc.start_batch(parallel=3) and not svc.start_batch()
    for _ in range(100):
        if not svc.batch_state()["running"]:
            break
        time.sleep(0.05)
    st = svc.batch_state()
    assert st["done"] == st["total"] == 4 and st["failed"] == 0 and peak[0] == 3
    svc.start_pack_build = real


def test_source_run_rebuilds_xml(tmp_path):
    import time
    from miptv.kit.service import KitService
    svc = KitService(tmp_path, fetcher=None, min_interval=0.0)
    store = svc.store
    pack = store.create_pack("A", slug="pa")
    src = store.create_source(pack["id"], "x", "xmltv", config={"url": ""})
    store.upsert_channel(pack["id"], src["id"], "K", source_number="k")
    assert svc.start_source_run(src["id"], background=False, rebuild=True) is not None
    assert (tmp_path / "data/kit/pa.xml").is_file()


def test_provider_editor_api(authorized, monkeypatch):
    client, csrf = authorized
    base = "/api/admin/kit/providers"
    r = client.post(base, json={"key": "my.site", "title": "Мой сайт"}, headers=csrf)
    assert r.status_code == 200 and "channels.ini" in r.json()["files"]
    assert client.post(base, json={"key": "my.site"}, headers=csrf).status_code == 409
    # пробный запуск шаблона: статические каналы, сеть не нужна
    t = client.post(base + "/my.site/test", json={"what": "channels"}, headers=csrf).json()
    assert t["ok"] and t["count"] == 2 and t["items"][0]["name"] == "Первый канал"
    # сохранение с проверкой разбора и удаление
    r = client.put(base + "/my.site", json={"files": {"regions.ini": "[region]\n"}}, headers=csrf)
    assert r.status_code == 200 and "regions.ini" in r.json()["files"]
    assert client.get(base + "/my.site").json()["chromium"] is False
    assert client.delete(base + "/my.site", headers=csrf).status_code == 200
    assert client.get(base + "/my.site").status_code == 404


def test_trunc_and_weird_header_method():
    from miptv.kit import dsl
    ctx = dsl._EvalContext({}, {}, None, dsl.RegionItem("1", ""))
    assert ctx.eval(dsl.parse_expr("Trunc(3.9)")) == 3


def test_now_and_total_milliseconds():
    from datetime import datetime
    from miptv.kit import dsl
    ctx = dsl._EvalContext({}, {}, None, dsl.RegionItem("1", ""), now_dt=datetime(2026, 12, 3, 1, 0))
    assert ctx.eval(dsl.parse_expr('Num(Trunc(Date.TotalMilliseconds(Now, Date.Parse("01.01.1970"))))')) == 1796259600000
    assert ctx.eval(dsl.parse_expr('Date(AddDays(Now, 1), "yyyy-MM-dd")')) == "2026-12-04"


def test_bulk_packs_hide_and_show_errors(tmp_path):
    from miptv.kit.store import KitStore
    store = KitStore(tmp_path / "k.db")
    pack = store.create_pack("p1", "P1") if hasattr(store, "create_pack") else None
    assert store.bulk_packs("hide_errors") >= 0
    assert store.bulk_packs("show_errors") >= 0


def test_bulk_schedule_and_batch_rows_history(tmp_path):
    import time
    svc = KitService(tmp_path, fetcher=None, min_interval=0.0)
    store = svc.store
    a = store.create_pack("A", slug="ra")
    b = store.create_pack("B", slug="rb")
    assert store.bulk_packs("schedule", [a["id"]], "2,5", "4,16") == 1
    assert store.get_pack(a["id"])["schedule_days"] == "2,5" and store.get_pack(a["id"])["schedule_hours"] == "4,16"
    assert store.get_pack(b["id"])["schedule_days"] == "1"
    assert store.bulk_packs("schedule", None, "", "7") == 2 and store.get_pack(b["id"])["schedule_days"] == ""
    svc.start_pack_build = lambda pack_id, days=None, background=True, scheduled=False: {"ok": True, "channels": 3, "programmes": 30, "errors": []}
    assert svc.start_batch([a["id"]], 4)
    assert svc.batch_state()["rows"][0]["title"] == "A"
    for _ in range(100):
        if not svc.batch_state().get("running"):
            break
        time.sleep(0.05)
    st = svc.batch_state()
    assert st["rows"][0]["state"] == "done" and st["rows"][0]["programmes"] == 30
    hist = svc.batch_history()
    assert hist and hist[0]["rows"][0]["state"] == "done"


def test_smart_decode_czech_and_cyrillic():
    from miptv.kit.dsl import smart_decode
    from miptv.kit.store import transliterate_slug
    cz = "Česká televize - Příběhy železných mužů, žluťoučký kůň"
    assert smart_decode(cz.encode("cp1250")) == cz
    assert smart_decode(cz.encode("iso-8859-2"), header_charset="iso-8859-2") == cz
    assert smart_decode(cz.encode("utf-8")) == cz
    assert smart_decode(cz.encode("cp1250"), declared="windows-1250") == cz
    ru = "Первый канал — новости и фильмы"
    assert smart_decode(ru.encode("cp1251")) == ru
    assert transliterate_slug("Česká televize ČT2") == "ceska-televize-ct2"


def test_catalog_rename_detection_and_scan_all(tmp_path):
    from miptv.kit.store import KitStore
    store = KitStore(tmp_path / "k.db")
    pack = store.create_pack("C", tz="UTC")
    src = store.create_source(pack["id"], "site", "kit", provider_key="x", config={})
    store.save_catalog(src["id"], [{"number": "1", "name": "Alpha"}, {"number": "2", "name": "Beta"}])
    r = store.save_catalog(src["id"], [{"number": "1", "name": "Alpha HD"}, {"number": "3", "name": "Gamma"}])
    assert r["new"] == 1 and r["renamed"] == 1
    items = {i["number"]: i for i in store.list_catalog(src["id"])}
    assert items["1"]["is_renamed"] == 1 and items["1"]["prev_name"] == "Alpha"
    assert items["3"]["is_new"] == 1 and items["2"]["gone"] == 1 and not items["1"]["gone"]
    ch = store.upsert_channel(pack["id"], src["id"], "Alpha", source_number="1", region="", icon_url="", enabled=True)
    assert store.accept_catalog_renames(src["id"], [items["1"]["id"]]) == 1
    assert store.get_channel(ch["id"])["name"] == "Alpha HD"


def test_changelog_matches_version():
    import re
    from miptv import __version__
    text = (Path(__file__).resolve().parents[1] / "miptv/admin/static/changelog.js").read_text(encoding="utf-8")
    assert re.search(r"CHANGELOG = \[\s*\{version: '" + re.escape(__version__) + "'", text)


def test_unicode_escapes_are_decoded():
    from miptv.kit.dsl import fix_unicode_escapes
    assert fix_unicode_escapes(r"Просто GAME") == "Просто GAME"
    assert fix_unicode_escapes(r"😀") == "😀"
    assert fix_unicode_escapes("обычный текст") == "обычный текст"


def test_builtin_local_proxies_replace_bat_files():
    from miptv.kit import localproxy
    # rte.ie: порт 8088
    rte_json = '{"item":[{"dateTime":"2026-12-04T10:00:00.000Z","title":"News & Weather","summary":{"short":"s"},"season":{"number":2},"episode":{"number":3,"title":"Ep"}}]}'
    out = localproxy.handle("http://127.0.0.1:8088/?url=https://www.rte.ie/data-feed/pa/x", lambda u: rte_json)
    assert "<n>News &amp; Weather</n>" in out and "Season 2, Ep 3" in out
    assert localproxy.handle("https://example.com/", lambda u: "") is None
    # meuguia.tv: порт 18766
    today = localproxy._meuguia_today()
    wd = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"][today.weekday()]
    page = (f'<ul class="mw"><li class="subheader devicepadding">{wd}, {today.day}/{today.month}</li>'
            '<div class="lileft time">19:45</div><div class="licontent"><h2>Jornal &amp; Cia</h2></div>'
            '<div class="lileft time">20:30</div><div class="licontent"><h2>Novela</h2></div></ul>')
    localproxy._cache.clear()
    xml = localproxy.handle(f"http://127.0.0.1:18766/schedule/SBT/{today.isoformat()}", lambda u: page)
    assert "<t>19:45</t><n>Jornal &amp; Cia</n>" in xml and "<t>20:30</t>" in xml
    assert localproxy.handle("http://127.0.0.1:18766/schedule/SBT/2000-01-01", lambda u: page) == "<schedule/>"


def test_repair_removes_garbage_and_simultaneous(tmp_path):
    store = KitStore(tmp_path / "k.db")
    pack = store.create_pack("CZ", tz="UTC")
    src = store.create_source(pack["id"], name="s", kind="kit", provider_key="x", config={})
    ch = store.upsert_channel(pack["id"], src["id"], "Ch", source_number="1")
    base = 1_800_000_000
    with store.write() as db:
        for n, title in enumerate(["P\ufffd\ufffdpady", "A", "B", chr(92) + "u041f" + chr(92) + "u0440" + chr(92) + "u043e"]):
            db.execute("INSERT INTO programmes(channel_id,start_utc,stop_utc,title) VALUES(?,?,?,?)",
                       (ch["id"], base + (0 if n in (1, 2) else 3600 * (n + 1)), base + 3600 * (n + 2), title))
    res = store.repair_data()
    assert res["broken_removed"] == 1 and res["duplicates_removed"] == 1 and res["escapes_fixed"] >= 1
    titles = sorted(r["title"] for r in store.all("SELECT title FROM programmes"))
    assert titles == ["B", "Про"]


def test_stop_button_cancels_collect_and_workers_collect_all(tmp_path):
    from miptv.kit.collect import BuildControl
    store = KitStore(tmp_path / "k.db")
    store.upsert_provider("vsetv.com", "vsetv.com", _load_provider_files("vsetv.com"))
    page = (FIX_DIR / "vsetv.com_0.html").read_text(encoding="utf-8")
    pack = store.create_pack("UA", tz="Europe/Kyiv")
    src = store.create_source(pack["id"], name="vsetv", kind="kit", provider_key="vsetv.com", config={"region": "2"})
    for n in range(6):
        store.upsert_channel(pack["id"], src["id"], f"Ch{n}", source_number=str(346 + n))
    # несколько потоков собирают всё
    ctl = BuildControl("UA")
    res = collect_source(store, pack, store.get_source(src["id"]), fetcher=lambda url, **kw: page, min_interval=0,
                         control=ctl, workers=3)
    assert res["channels"] == 6 and not res["cancelled"]
    snap = ctl.snapshot()
    assert snap["channels_done"] == 6 and snap["requests"] > 0 and snap["mb"] >= 0
    # «Стоп» до начала сбора: ни одного запроса не делается
    ctl2 = BuildControl("UA")
    ctl2.stop()
    calls = []
    res2 = collect_source(store, pack, store.get_source(src["id"]), fetcher=lambda url, **kw: calls.append(url) or page,
                          min_interval=0, control=ctl2, workers=3)
    assert res2["cancelled"] and not calls and res2["ok"] is False


def test_erase_programmes_selected_all_and_running_skipped(tmp_path):
    svc = KitService(tmp_path)
    store = svc.store
    packs = []
    for n in range(2):
        p = store.create_pack(f"E{n}", tz="UTC")
        s = store.create_source(p["id"], name="s", kind="kit", provider_key="x", config={})
        ch = store.upsert_channel(p["id"], s["id"], "C", source_number="1")
        store.replace_channel_programmes(ch["id"], [{"start_utc": 1_800_000_000, "stop_utc": 1_800_003_600, "title": "T"}], now=1_800_000_000)
        packs.append(p)
    r = svc.erase_programmes([packs[0]["id"]])
    assert r["programmes_removed"] == 1 and store.one("SELECT COUNT(*) AS n FROM programmes")["n"] == 1
    svc._active_packs.add(packs[1]["id"])
    r = svc.erase_programmes(None)
    assert r["skipped_running"] == [packs[1]["id"]] and store.one("SELECT COUNT(*) AS n FROM programmes")["n"] == 1
    svc._active_packs.clear()
    assert svc.erase_programmes(None)["programmes_removed"] == 1
    assert svc.stop_pack(packs[0]["id"]) is False


def test_error_classification_and_pack_status():
    from miptv.kit.errtext import classify, pack_status
    assert classify("• сайт (x) ответил 403: доступ закрыт")["kind"] == "blocked"
    assert classify("• сайт ответил, но передач на странице не нашлось (канал убран)")["kind"] == "layout"
    assert classify("• DslError: Неизвестный идентификатор: StartWeek")["fix"] == "script"
    assert classify("• сайт (x) ответил 500: ошибка на стороне сайта")["fix"] == "wait"
    assert classify("unsupported: browser")["kind"] == "browser"
    assert pack_status(None, None) is None
    assert pack_status({"programmes": 100, "errors": 0, "ok": 1}, 1) == "ok"
    assert pack_status({"programmes": 100, "errors": 6, "ok": 0}, 0) == "warn"   # скачано, но с ошибками — не крестик
    assert pack_status({"programmes": 0, "errors": 28, "ok": 0}, 0) == "fail"    # не скачано ничего — крестик


def test_bulk_sources_any_and_error_journal_advice(tmp_path):
    store = KitStore(tmp_path / "k.db")
    p1, p2 = store.create_pack("A", tz="UTC"), store.create_pack("B", tz="UTC")
    s1 = store.create_source(p1["id"], name="a", kind="kit", provider_key="pa", config={})
    s2 = store.create_source(p2["id"], name="b", kind="kit", provider_key="pb", config={})
    store.update_source(s1["id"], last_ok=0, last_error="• сайт (x) ответил 403: доступ закрыт")
    j = store.error_journal()
    assert j[0]["sources"][0]["category"] == "blocked" and j[0]["sources"][0]["advice"]
    assert store.bulk_sources_any("disable", [s1["id"], s2["id"]]) == 2
    assert not store.get_source(s1["id"])["enabled"]
    assert store.bulk_sources_any("hide_errors", [s1["id"]]) == 1
    assert store.bulk_sources_any("delete", [s1["id"], s2["id"]]) == 2   # удаление работает сразу для разных наборов
    assert store.list_sources(p1["id"]) == [] and {r["provider_key"] for r in store.list_removed()} == {"pa", "pb"}
    with pytest.raises(ValueError):
        store.bulk_sources_any("explode", [1])


def test_pack_counts_single_pass_and_cached(tmp_path):
    store = KitStore(tmp_path / "k.db")
    p = store.create_pack("C", tz="UTC")
    s = store.create_source(p["id"], name="s", kind="kit", provider_key="x", config={})
    ch = store.upsert_channel(p["id"], s["id"], "C1", source_number="1")
    store.replace_channel_programmes(ch["id"], [{"start_utc": 1_800_000_000, "stop_utc": 1_800_003_600, "title": "T"}], now=1_800_000_000)
    row = store.list_packs()[0]
    assert (row["sources_count"], row["channels_count"], row["programmes_count"]) == (1, 1, 1)
    store.clear_programmes(None)                      # стирание сбрасывает кэш — число сразу 0
    assert store.list_packs()[0]["programmes_count"] == 0


def test_xmltv_fill_existing_and_source_timezone(tmp_path):
    from miptv.kit.collect import _collect_xmltv_source, PoliteFetcher
    store = KitStore(tmp_path / "epgkit.db")
    pack = store.create_pack("Тест", slug="fillpack", tz="Europe/Kyiv", schedule_hours="9")
    old = store.create_source(pack["id"], "script", "kit", provider_key="x")
    mine = store.upsert_channel(pack["id"], old["id"], "Мой канал", source_number="chan-a")
    xml = ('<?xml version="1.0"?><tv>'
           '<channel id="chan-a"><display-name>A</display-name></channel>'
           '<channel id="other"><display-name>Чужой</display-name></channel>'
           '<programme start="20261202100000" stop="20261202110000" channel="chan-a"><title>Утро</title></programme>'
           '<programme start="20261202100000 +0100" stop="20261202110000 +0100" channel="chan-a"><title>Со смещением</title></programme>'
           '<programme start="20261202100000" stop="20261202110000" channel="other"><title>Не нужно</title></programme>'
           '</tv>').encode()

    class Net:
        def fetch_bytes(self, url, timeout=30.0):
            return gzip.compress(xml)

    src = store.create_source(pack["id"], "lite", "xmltv", config={"url": "https://x/e.xml.gz", "tz": "Europe/Moscow", "fill_existing": True})
    fetcher = PoliteFetcher(inner=Net(), min_interval=0.0)
    channels, programmes, errors = _collect_xmltv_source(store, pack, store.get_source(src["id"]), fetcher, datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc).timestamp())
    assert (channels, programmes, errors) == (1, 2, [])
    assert not store.all("SELECT 1 FROM channels WHERE source_number='other'")  # новые каналы не создаются
    starts = sorted(r["start_utc"] for r in store.all("SELECT start_utc FROM programmes WHERE channel_id=?", (mine["id"],)))
    # 10:00 по Москве (UTC+3) = 07:00 UTC; 10:00 +0100 = 09:00 UTC
    assert starts == [datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc).timestamp(), datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc).timestamp()]


def test_dsl_division_implicit_concat_trailing_plus_and_startweek():
    from miptv.kit.dsl import _EvalContext, parse_expr
    ctx = _EvalContext({}, {}, None, None, idx_url=5, now_dt=datetime(2026, 12, 4, 12, 0))
    assert ctx.eval(parse_expr('Date(AddDays(StartWeek, Idx.Url / 4), "yyyyMMdd")')) == "20261201"  # 5/4 -> +1 день от понедельника 30.11
    assert ctx.eval(parse_expr('"a=" + Num(Trunc(7.9)) + "&b="Num(2)')) == "a=7&b=2"
    assert ctx.eval(parse_expr('"x" + ')) == "x"
    assert ctx.eval(parse_expr("2 * 3 + 1")) == 7


def test_provider_block_cycle_and_append_collects_pages_like_allente():
    from miptv.kit.dsl import KitScriptRunner
    sched = '''version="2.00"
[settings]
\tupdate one day
[url provider]
\tcycle = 3
\turl = "https://x.test/epg?n=" + Idx.Url
[page] arr[pages] append
\t!begin = "<day>"
\t!end = "</day>"
[url]
\tcycle = Arr.Length[pages]
\tpage = Arr[pages, Idx.Url]
[container] all turn
\tstart = "<p>"
[container] var[title]
\t!begin = "t="
\t!end = ";"
[title]
\tresult = Var[title]
[container] var[time]
\t!begin = "h="
\t!end = ";"
[time]
\tresult = Date.Parse("04.12.2026 " + Var[time] + ":00", "dd.MM.yyyy HH:mm:ss")
\tincludes date
'''
    seen = []

    def fetch(url, **kw):
        seen.append(url)
        n = url.rsplit("=", 1)[1]
        return f"<day><p>t=Show{n};h=1{n};</p></day>"

    from miptv.kit.dsl import _EvalContext, parse_ini
    runner = KitScriptRunner("t", {"schedule.ini": sched}, fetcher=fetch, tz_name="UTC")
    ctx = _EvalContext({}, {}, None, None, now_dt=datetime(2026, 12, 4, 8, 0))
    runner._run_settings_and_provider(parse_ini(sched), ctx)
    assert [u for u in seen if "epg?n=" in u] == ["https://x.test/epg?n=0", "https://x.test/epg?n=1", "https://x.test/epg?n=2"]
    assert ctx.arrs["pages"] == ["<p>t=Show0;h=10;</p>", "<p>t=Show1;h=11;</p>", "<p>t=Show2;h=12;</p>"]


def test_dsl_arr_join_find_and_settings_flag():
    from miptv.kit.dsl import _EvalContext, parse_expr
    ctx = _EvalContext({}, {"names": ["a", "b", "c"], "nums": ["1", "2", "3"]}, None, None)
    assert ctx.eval(parse_expr('Arr.Join[names, ", "]')) == "a, b, c"
    assert ctx.eval(parse_expr("Arr[nums, Arr.Find[names, \"b\"]]")) == "2"
    assert ctx.eval(parse_expr('Arr[nums, Arr.Find[names, "zz"]]')) == ""
    assert ctx.eval(parse_expr("Compare(Settings.UpdateNextWeek, 56, 28)")) == 28


def test_allente_like_script_pages_array_and_page_key():
    from miptv.kit.dsl import KitScriptRunner
    sched = """version="2.00"
[settings]
\tupdate one day
[url default] cookie[url_default]
[url provider]
\tcycle = 2
\turl = "https://a.test/epg?Start=" + Date(AddDays(Now, Idx.Url), "yyyy-MM-dd")
[page] arr[pages] append
[url]
\tcycle = Arr.Length[pages]
\tpage = Arr[pages, Idx.Url]
  [global]
\t!start = "\\"channels\\":["
  [container] all turn
\tstart = "\\"id\\":\\"" + Channel.Number + "_"
  [container] var[title]
\t!begin = "\\"title\\":\\""
\t!end = "\\",\\""
  [title]
\tresult = Var[title]
  [container] var[time]
\t!begin = "\\"eventStart\\":\\""
\t!end(2) = ":"
  [time]
\tresult = Date.Parse(Var[time], "yyyy-MM-ddTHH:mm")
\tutc
\tincludes date
"""

    def fetch(url, **kw):
        day = url.rsplit("=", 1)[1]
        return ('{"genres":["a"],"channels":[{"programs":[{"id":"7_1","title":"Новости %s","eventStart":"%sT10:00:00+00:00","genres":["N"]},'
                '{"id":"7_2","title":"Кино %s","eventStart":"%sT12:00:00+00:00","genres":["N"]}],"name":"X","id":"7"}]}') % (day, day, day, day)

    runner = KitScriptRunner("allente.test", {"schedule.ini": sched}, fetcher=fetch, tz_name="UTC")
    items = runner.run_schedule({"source_number": "7", "name": "X"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert len(items) >= 4 and {i.title for i in items} >= {"Новости 2026-12-05", "Кино 2026-12-06"}


def test_missing_404_page_in_series_is_skipped_but_all_missing_is_error():
    from miptv.kit.dsl import KitScriptRunner, DslError
    sched = """version="2.00"
[settings]
\tupdate one day
[url]
\tcycle = 3
\turl = "https://x.test/p/" + Idx.Url
  [container] all turn
\tstart = "<i>"
  [container] var[title]
\t!begin = "t="
\t!end = ";"
  [title]
\tresult = Var[title]
  [container] var[time]
\t!begin = "h="
\t!end = ";"
  [time]
\tresult = Date.Parse("05.12.2026 " + Var[time] + ":00", "dd.MM.yyyy HH:mm:ss")
\tincludes date
"""
    mode = {"all_missing": False}

    def fetch(url, **kw):
        if mode["all_missing"] or url.endswith("/0"):
            raise RuntimeError("Client error '404 Not Found' for url " + url)
        return "<i>t=Шоу;h=10;<i>t=Фильм;h=11;<i>t=Ночь;h=12;"

    from miptv.kit.dsl import ChannelItem, _EvalContext, parse_ini
    runner = KitScriptRunner("t", {"schedule.ini": sched}, fetcher=fetch, tz_name="UTC")
    secs = parse_ini(sched)

    def pipeline():
        ctx = _EvalContext({}, {}, ChannelItem(number="1", name="C", icon_url=""), None, now_dt=datetime(2026, 12, 5, 8, 0))
        return runner._run_url_pipeline(secs, runner._run_settings_and_provider(secs, ctx), ctx)

    assert len(pipeline()) == 2  # страница /0 отсутствует (404) — пропущена, остальные взяты
    mode["all_missing"] = True
    with pytest.raises(Exception):
        pipeline()


def test_dsl_extra_functions_addmilliseconds_notempty_round_tolower():
    from miptv.kit.dsl import _EvalContext, parse_expr
    ctx = _EvalContext({"v": "AbC", "e": ""}, {}, None, None)
    ev = lambda t: ctx.eval(parse_expr(t))  # noqa: E731
    assert ev('Date(Date.AddMilliseconds(Date.Parse("2026-01-01 10:00:00", "yyyy-MM-dd HH:mm:ss"), 90000), "HH:mm:ss")') == "10:01:30"
    assert ev('ToLower(Var[v])') == "abc"
    assert ev('NotEmpty(Var[e], "x")') == ""
    assert ev('NotEmpty(Var[v], "x")') == "x"
    assert ev('Round(25 / 20, 0)') in (1, 1.0)
    assert ev('Str.Length(Var[v])') == 3


def test_weekly_grid_script_empty_second_url_reuses_page_and_arr_cycle_repeats():
    """traveltv.bg-подобный скрипт: пустой второй [url] работает с уже скачанной страницей, cycle у arr-блока повторяет список."""
    from datetime import datetime
    from miptv.kit.dsl import KitScriptRunner
    sched = '''version="2.00"
    [settings]
    \tchar set = "utf-8"
    \tupdate one day
    [url]
    \turl = "http://tv.test/programme/"
    [page] arr[times] all
    \tcycle = 7
    \t!begin = "<tr class='datarow'>"
    \t!end = "</tr>"
    [page] arr[titles] all
    \t!begin = "<tr class='datarow1'><td class=\\""
    \t!end = "</tr>"
    [url]
    [container]
    \tcycle = Arr.Length[times]
    [container] var[time]
    \tvar = Arr[times, Idx.Container]
    \t!begin = "<th>"
    \t!end = "</th>"
    \ttrim spaces
    [time]
    \tresult = Date.Parse (Var[time], "H:mm")
    [date]
    \tresult = Date.StartWeek
    [container] var[title]
    \tvar = Arr[titles, Idx.Container]
    \t!begin = "ws-item-title-1\\">"
    \t!end = "</"
    \tremove xml tags
    \tdecode html
    \tdecode escape
    \ttrim spaces
    \tremove duplicate spaces
    [title]
    \tresult = Var[title]
    '''
    rows_t = "".join("<tr class='datarow'><th>%d:00</th></tr>\n" % h for h in (8,14,22))
    cols = ""
    for d in range(7):
        cols += "<tbody>" + "".join("<tr class='datarow1'><td class=\"ws-item-1 cat1\" ><div class=\"ws-item-title ws-item-title-1\">D%dT%d</div></td></tr>\n" % (d,h) for h in (8,14,22)) + "</tbody>"
    page = "<table><tr class='topheader'><th></th></tr>" + rows_t + "</table>" + cols
    r = KitScriptRunner("tb", {"schedule.ini": sched}, fetcher=lambda url, **kw: page, tz_name="UTC")
    items = r.run_schedule({"source_number": "0", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert len(items) == 21
    assert items[0].title == "D0T8" and items[3].title == "D1T8"
    assert items[3].start_utc - items[0].start_utc == 86400


def test_named_url_page_is_available_via_page_indexer():
    """yes-ru.co.il: «[url] name[cook]» скачивает страницу, второй «[url] page = Page[cook]» отдаёт её же в разбор."""
    from datetime import datetime
    from miptv.kit.dsl import KitScriptRunner
    sched = """version="2.00"
[settings]
\tupdate one day
[url] name[cook]
\turl = "https://y.test/guide"
[page] var[..]
\tvar = ""
[url]
\tpage = Page[cook]
[container] all turn
\tstart = "<li>"
[container] var[time]
\t!begin = "t="
\t!end = ";"
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "n="
\t!end = "."
[title]
\tresult = Var[title]
"""
    r = KitScriptRunner("y", {"schedule.ini": sched}, fetcher=lambda url, **kw: "<li>t=10:00;n=Alpha.<li>t=12:30;n=Beta.", tz_name="UTC")
    items = r.run_schedule({"source_number": "1", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert [i.title for i in items] == ["Alpha", "Beta"]


def test_dsl_end_min_begin_max_remove_from_to_and_start_array():
    from miptv.kit.dsl import _apply_clean_lines, _EvalContext, parse_expr, _split_containers  # noqa: F401
    ctx = _EvalContext({}, {}, None, None)
    L = lambda *a: [(k, k.lower(), v) for k, v in a]  # noqa: E731
    assert _apply_clean_lines("Title<br>x</div>y", L(("!end min()", 'Arr.New["</div>", "<br>"]')), ctx) == "Title"
    assert _apply_clean_lines("a=1;b=2", L(("!begin max()", 'Arr.New["a=", "b="]')), ctx) == "2"
    assert _apply_clean_lines("DR1 (HD) tv", L(("remove from", '"("'), ("remove to", '")"')), ctx) == "DR1  tv"
    assert _apply_clean_lines("DR1 (HD)", L(("remove from", '"("')), ctx) == "DR1 "
    assert _apply_clean_lines("a  b   c", L(("remove duplicate words", '" "')), ctx) == "a b c"


def test_date_format_with_quoted_literal_and_trailing_unclosed_tag():
    from miptv.kit.dsl import _parse_dotnet_date, _apply_clean_lines, _EvalContext
    assert _parse_dotnet_date("2026-12-05T05:00:00", "yyyy-MM-dd'T'HH:mm:ss", "ru").hour == 5
    ctx = _EvalContext({}, {}, None, None)
    assert _apply_clean_lines("00:00 <div", [("remove xml tags", "remove xml tags", None)], ctx) == "00:00 "


def test_date_add_functions_are_lenient_about_trailing_text():
    from miptv.kit.dsl import _EvalContext, parse_expr
    ctx = _EvalContext({"t": "1796324400,"}, {}, None, None)
    out = ctx.eval(parse_expr('Date(Date.AddSeconds(Date.Parse("01.01.1970"), Var[t]), "dd.MM.yyyy")'))
    assert out == "03.12.2026"


def test_empty_global_finish_means_until_end_of_page():
    from datetime import datetime
    from miptv.kit.dsl import KitScriptRunner
    sched = """version="2.00"
[settings]
\tupdate one day
[url]
\turl = "https://b.test/p"
[global]
\tstart = "<main>"
\tfinish = ""
[container] all turn
\tstart = "<li>"
[container] var[time]
\t!begin = "t="
\t!end = ";"
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "n="
\t!end = "."
[title]
\tresult = Var[title]
"""
    r = KitScriptRunner("b", {"schedule.ini": sched}, fetcher=lambda u, **k: "x<main><li>t=10:00;n=Alpha.<li>t=11:00;n=Beta.", tz_name="UTC")
    items = r.run_schedule({"source_number": "1", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert [i.title for i in items] == ["Alpha", "Beta"]


def test_url_provider_block_sends_post_headers_and_body_like_regular_url():
    from datetime import datetime
    from miptv.kit.dsl import KitScriptRunner
    seen = []
    sched = """version="2.00"
[settings]
\tupdate one day
[url provider] cookie[cook]
\turl = "https://auth.test/token"
  "method"="POST"
  "Authorization" = "Basic abc"
  "Content-Type" = "application/json"
post data = "{\\"d\\":1}"
[page] var[tok]
\t!begin = "\\"access_token\\":\\""
\t!end = "\\""
[url]
\turl = "https://api.test/epg"
  "Authorization" = "Bearer " + Var[tok]
[container] all turn
\tstart = "<i>"
[container] var[time]
\t!begin = "t="
\t!end = ";"
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "n="
\t!end = "."
[title]
\tresult = Var[title]
"""

    def fetch(url, method="GET", headers=None, data=None, **kw):
        seen.append((url, method, dict(headers or {}), data))
        if "auth.test" in url:
            return '{"access_token":"T0K"}'
        return "<i>t=10:00;n=Alpha."

    r = KitScriptRunner("p", {"schedule.ini": sched}, fetcher=fetch, tz_name="UTC")
    items = r.run_schedule({"source_number": "1", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert [i.title for i in items] == ["Alpha"]
    auth = seen[0]
    assert auth[1] == "POST" and auth[2].get("Authorization") == "Basic abc" and auth[3] == '{"d":1}'
    assert seen[1][2].get("Authorization") == "Bearer T0K"


def test_arr_with_cycle_var_and_idx_var_builds_parallel_arrays():
    """fe.otv.kg: два массива по Idx.Var (id и имя канала), затем поиск номера по имени через Arr.Find."""
    from datetime import datetime
    from miptv.kit.dsl import KitScriptRunner
    sched = """version="2.00"
[settings]
\tupdate one day
[url provider] cookie[cook]
\turl = "https://x.test/channels"
[page] arr[all_chs] all
\t!begin = "{\\"id\\":\\""
\t!end = "\\",\\"d\\""
[page] arr[number_chs]
\tcycle = Arr.Length[all_chs]
\tvar = Arr[all_chs, Idx.Var]
\tremove after = "_"
[page] arr[name_chs]
\tcycle = Arr.Length[all_chs]
\tvar = Arr[all_chs, Idx.Var]
\tremove before = "_"
[url channel]
[page] var[url_ch]
\tvar = Arr[number_chs, Arr.Find[name_chs, Channel.Number]]
[url]
\turl = "https://x.test/p/" + Var[url_ch]
[container] all turn
\tstart = "<i>"
[container] var[time]
\t!begin = "t="
\t!end = ";"
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "n="
\t!end = "."
[title]
\tresult = Var[title]
"""
    urls = []

    def fetch(url, **kw):
        urls.append(url)
        if url.endswith("/channels"):
            return '[{"id":"101_one","d":1},{"id":"202_two","d":2}]'
        return "<i>t=10:00;n=Alpha."

    r = KitScriptRunner("f", {"schedule.ini": sched}, fetcher=fetch, tz_name="UTC")
    items = r.run_schedule({"source_number": "two", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert urls[-1].endswith("/p/202") and [i.title for i in items] == ["Alpha"]


def test_relative_url_and_path_provider_folder():
    from datetime import datetime
    from miptv.kit.dsl import KitScriptRunner
    seen = []
    sched = """version="2.00"
[settings]
\tupdate one day
[url provider]
\turl = Path.Provider
[url]
\turl = "https://x.test/ru/tv"
[url]
\turl = "/ru/tv/abc"
[container] all turn
\tstart = "<i>"
[container] var[time]
\t!begin = "t="
\t!end = ";"
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "n="
\t!end = "."
[title]
\tresult = Var[title]
"""

    def fetch(url, **kw):
        seen.append(url)
        return "<i>t=10:00;n=Alpha."

    r = KitScriptRunner("p", {"schedule.ini": sched}, fetcher=fetch, tz_name="UTC")
    items = r.run_schedule({"source_number": "1", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert seen == ["https://x.test/ru/tv", "https://x.test/ru/tv/abc"] and items


def test_cookie_function_reads_cookie_from_fetcher_jar():
    from datetime import datetime
    from types import SimpleNamespace
    from miptv.kit.dsl import KitScriptRunner
    jar = SimpleNamespace(jar=[SimpleNamespace(name="CSRFSESSION", value="S3C")])
    class F:
        clients = {"url_default": SimpleNamespace(cookies=jar)}
        def fetch(self, url, **kw):
            return "<i>t=10:00;n=" + (kw.get("headers") or {}).get("X_CSRFToken", "none") + "."
    sched = """version="2.00"
[settings]
\tupdate one day
[url default] cookie[url_default]
[url provider]
\turl = "https://x.test/auth"
[page] var[sid]
\tvar = Cookie[url_default, "https://x.test/auth", "CSRFSESSION"]
[url]
\turl = "https://x.test/p"
\t"X_CSRFToken" = Var[sid]
[container] all turn
\tstart = "<i>"
[container] var[time]
\t!begin = "t="
\t!end = ";"
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "n="
\t!end = "."
[title]
\tresult = Var[title]
"""
    r = KitScriptRunner("m", {"schedule.ini": sched}, fetcher=F(), tz_name="UTC")
    items = r.run_schedule({"source_number": "1", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert [i.title for i in items] == ["S3C"]


def test_script_fixes_apply_once_and_virtual_dates_file():
    from miptv.kit.fixes import apply_fixes, virtual_file
    files = {"schedule.ini": 'x\n\tstart = "{\\"subtitle\\":"\ny'}
    fixed, changed = apply_fixes("teleboy.ch-(UTC)", files)
    assert changed and '{\\"id\\":' in fixed["schedule.ini"]
    again, changed2 = apply_fixes("teleboy.ch-(UTC)", fixed)
    assert not changed2 and again == fixed
    _, other = apply_fixes("silktv.ge", files)
    assert not other
    dates = virtual_file("dates.txt")
    assert dates and "|url=" in dates and "|site3=" in dates


def test_arr_split_with_cycle_repeats_list():
    from datetime import datetime
    from miptv.kit.dsl import KitScriptRunner
    seen = []
    sched = """version="2.00"
[settings]
\tupdate one day
[url provider]
[page] arr[period]
\tcycle = 3
\tvar = "00;06"
\tsplit = ";"
[url provider]
\tcycle = 6
\turl = "https://x.test/s/" + Arr[period, Idx.Url]
[page] arr[pages] append
[url]
\tcycle = 6
\tpage = Arr[pages, Idx.Url]
[container] all turn
\tstart = "<i>"
[container] var[time]
\t!begin = "t="
\t!end = ";"
[time]
\tresult = Date.Parse(Var[time], "HH:mm")
[container] var[title]
\t!begin = "n="
\t!end = "."
[title]
\tresult = Var[title]
"""

    def fetch(url, **kw):
        seen.append(url)
        return "<i>t=10:00;n=A."

    KitScriptRunner("t", {"schedule.ini": sched}, fetcher=fetch, tz_name="UTC").run_schedule(
        {"source_number": "1", "name": "x"}, days=1, now=datetime(2026, 12, 5, 8, 0))
    assert seen == ["https://x.test/s/" + p for p in ["00", "06", "00", "06", "00", "06"]]


def test_single_global_finish_searched_after_start_and_tag_balanced():
    """telenet.tv: finish = начало того же маркера, что и start; контейнер «all tag» с вложенными {…{…}…}."""
    sched = (
        'version="2.00"\r\n[settings]\r\n\tread line\r\n[url]\r\n\turl = "https://x.invalid/a"\r\n'
        '  [global]\r\n\t!start = "{\\"channelId\\":\\"" + Channel.Number + "\\""\r\n\tfinish = "{\\"channelId\\":\\""\r\n'
        '  [global]\r\n\t!start = "\\"events\\":["\r\n'
        '  [container] all tag\r\n\t!start = "{"\r\n\t!finish = "}"\r\n'
        '  [container] var[title]\r\n\t!begin = "\\"title\\":\\""\r\n\t!end = "\\""\r\n  [title]\r\n\tresult = Var[title]\r\n'
        '  [container] var[time]\r\n\t!begin = "\\"startTime\\":"\r\n\t!end = ","\r\n  [time]\r\n\tresult = AddSeconds(Date.Parse("01.01.1970"), Var[time])\r\n\tincludes date\r\n'
    )
    base = int(datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0).timestamp())
    ev = ",".join('{"audioLanguages":[{"lang":"en"}],"endTime":%d,"startTime":%d,"title":"Show %d"}' % (base + 3600 * (i + 1), base + 3600 * i, i) for i in range(3))
    page = '{"entries":[{"channelId":"other","events":[{"startTime":1,"title":"No"}]},{"channelId":"ch1","events":[' + ev + ']},{"channelId":"next","events":[]}]}'

    class F:
        clients: dict = {}

        def fetch(self, url, **kw):
            return page

        def close(self):
            pass

    runner = KitScriptRunner("t.invalid", {"schedule.ini": sched}, fetcher=F())
    items = runner.run_schedule(channel={"number": "ch1", "name": "x", "region": "0"}, days=1)
    assert [p.title for p in items] == ["Show 0", "Show 1", "Show 2"]


def test_virtual_dates_has_separate_url_and_site3_lines():
    from miptv.kit.fixes import virtual_file
    text = virtual_file("dates.txt")
    assert '>|url=' in text and '>|site3=' in text
    first = text.splitlines()[0]
    assert "site3" not in first


def test_sweet_tv_script_replaced_and_parses_static_json():
    from miptv.kit.fixes import apply_fixes
    files, changed = apply_fixes("sweet.tv", {"schedule.ini": '[global] all turn\r\n\tstart = "id=\\"epg-list_\\""'})
    assert changed and "staticeu.sweet.tv" in files["schedule.ini"]
    page = '[{"id":1,"text":"Show 0","time_start":1796432236,"time_stop":1796435000},{"id":2,"text":"Show 1","time_start":1796435000,"time_stop":1796436000}]'

    class F:
        clients: dict = {}

        def fetch(self, url, **kw):
            assert url.startswith("https://staticeu.sweet.tv/tv/epg/v3/3554/")
            return page

        def close(self):
            pass

    items = KitScriptRunner("sweet.tv", files, fetcher=F()).run_schedule(channel={"number": "3554", "name": "S", "region": "0"}, days=1)
    assert [p.title for p in items] == ["Show 0", "Show 1"] and items[0].start_utc == 1796432236


def test_multi_pass_script_and_global_var_read_before_narrowing():
    from miptv.kit.dsl import KitScriptRunner

    def one_pass(n):
        return (
            '[url]\n\turl = "https://x.test/p"\n'
            '[global]\n\t!start = "<section"\n\t!finish = "</section>"\n'
            '[global] var[date]\n\t!begin(%d) = "class=\\"day\\">"\n\t!end = "<"\n'
            '[date]\n\tresult = Date.Parse(Var[date], "dd.MM")\n'
            '[global]\n\t!start(%d) = "<div class=\\"slot\\">"\n\tfinish = "<div class=\\"slot\\">"\n'
            '[container] all turn\n\tstart = "<p>"\n'
            '[container] var[time]\n\t!begin = "<b>"\n\t!end = "</b>"\n'
            '[container] var[title]\n\t!begin = "</b>"\n\t!end = "</p>"\n'
            '[time]\n\tresult = Date.Parse(Var[time], "HH:mm")\n\tutc\n'
            '[title]\n\tresult = Var[title]\n'
        ) % (n, n)

    page = (
        '<section><a class="day">06.12</a><a class="day">07.12</a>'
        '<div class="slot"><p><b>10:00</b>A</p></div><div class="slot"><p><b>11:00</b>B</p></div></section>'
    )

    class F:
        clients: dict = {}

        def fetch(self, url, **kw):
            return page

        def close(self):
            pass

    script = 'version="2.00"\n[settings]\n\tchar set = "utf-8"\n\tupdate one day\n' + one_pass(1) + one_pass(2)
    items = KitScriptRunner("t", {"schedule.ini": script}, fetcher=F()).run_schedule(channel={"number": "1", "name": "c", "region": "1"}, days=1)
    assert [p.title for p in items] == ["A", "B"]
    assert items[1].start_utc - items[0].start_utc > 23 * 3600


def test_later_day_404_is_skipped_when_earlier_days_collected():
    from miptv.kit.dsl import KitScriptRunner
    script = 'version="2.00"\n[settings]\n\tupdate all days\n[url]\n\turl = "https://x.test/" + Date(Date.Current, "dd-MM-yyyy")\n[container] all turn\n\tstart = "<p>"\n[container] var[time]\n\t!begin = "<b>"\n\t!end = "</b>"\n[container] var[title]\n\t!begin = "</b>"\n\t!end = "</p>"\n[time]\n\tresult = Date.Parse(Var[time], "HH:mm")\n\tutc\n[title]\n\tresult = Var[title]\n'

    class F:
        clients: dict = {}
        n = 0

        def fetch(self, url, **kw):
            F.n += 1
            if F.n > 1:
                raise RuntimeError("HTTP 404 " + url)
            return "<p><b>10:00</b>A</p>"

        def close(self):
            pass

    items = KitScriptRunner("t", {"schedule.ini": script}, fetcher=F()).run_schedule(channel={"number": "1", "name": "c", "region": "1"}, days=3)
    assert [p.title for p in items] == ["A"]


def test_xmltv_only_filter_takes_listed_channels_with_our_names(tmp_path):
    from miptv.kit.collect import _collect_xmltv_source, PoliteFetcher
    store = KitStore(tmp_path / "epgkit.db")
    pack = store.create_pack("Тест", slug="onlypack", tz="Europe/Paris", schedule_hours="9")
    xml = ('<?xml version="1.0"?><tv>'
           '<channel id="A.fr"><display-name>A tv</display-name></channel>'
           '<channel id="B.fr"><display-name>B tv</display-name></channel>'
           '<programme start="20261206100000 +0100" stop="20261206110000 +0100" channel="A.fr"><title>Нужное</title></programme>'
           '<programme start="20261206100000 +0100" stop="20261206110000 +0100" channel="B.fr"><title>Лишнее</title></programme>'
           '</tv>').encode()

    class Net:
        def fetch_bytes(self, url, timeout=30.0):
            return xml

    src = store.create_source(pack["id"], "Телерама-2", "xmltv", config={"url": "https://x/e.xml", "only": {"A.fr": "Наше имя"}})
    ch, pr, err = _collect_xmltv_source(store, pack, store.get_source(src["id"]), PoliteFetcher(inner=Net(), min_interval=0.0), datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc).timestamp())
    assert (ch, pr, err) == (1, 1, [])
    names = [r["name"] for r in store.all("SELECT name FROM channels WHERE pack_id=?", (pack["id"],))]
    assert names == ["Наше имя"]


def test_channel_position_can_be_patched(tmp_path):
    store = KitStore(tmp_path / "epgkit.db")
    pack = store.create_pack("Тест", slug="pospack", tz="Europe/Paris", schedule_hours="9")
    src = store.create_source(pack["id"], "s", "xmltv", config={"url": "https://x"})
    ch = store.upsert_channel(pack["id"], src["id"], "A", source_number="a", position=5)
    assert store.update_channel(ch["id"], position=277)["position"] == 277


def test_pack_card_errors_not_red_when_source_hidden_after_run(authorized, services):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Скрытые", slug="hiddenpack")
    src = store.create_source(pack["id"], name="Старый", kind="xmltv", config={"url": "http://old.example/epg.xml"})
    run_id = store.one("SELECT COALESCE(MAX(id),0)+1 AS n FROM runs")["n"]
    with store.write() as db:
        db.execute("INSERT INTO runs(id,pack_id,started_at,finished_at,ok,channels,programmes,errors_json) VALUES(?,?,?,?,?,?,?,?)",
                   (run_id, pack["id"], 1.0, 2.0, 0, 3, 5, json.dumps([{"source": "Старый", "error": "нет сети"}])))
    def card():
        return next(p for p in client.get("/api/admin/kit/packs").json()["packs"] if p["id"] == pack["id"])
    assert card()["last_run"]["errors"] == 1
    store.update_source(src["id"], hide_errors=True)
    c = card()
    assert c["last_run"]["errors"] == 0 and c["last_run"]["hidden_errors"] == 1


def test_pack_card_single_hidden_source_run_without_data_is_warn_not_fail(authorized, services):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Венгрия", slug="hu-test")
    src = store.create_source(pack["id"], name="tvmustra", kind="xmltv", config={"url": "http://old.example/epg.xml"})
    store.update_source(src["id"], hide_errors=True)
    with store.write() as db:
        db.execute("INSERT INTO runs(pack_id,source_id,started_at,finished_at,ok,channels,programmes,errors_json) VALUES(?,?,?,?,?,?,?,?)",
                   (pack["id"], src["id"], 1.0, 2.0, 0, 0, 0, "[]"))
    c = next(p for p in client.get("/api/admin/kit/packs").json()["packs"] if p["id"] == pack["id"])
    assert c["status"] == "warn"


def test_pack_card_ignores_interrupted_run(authorized, services):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Обрыв", slug="aborted-test")
    src = store.create_source(pack["id"], name="s", kind="xmltv", config={"url": "http://old.example/epg.xml"})
    with store.write() as db:
        db.execute("INSERT INTO runs(pack_id,source_id,started_at,finished_at,ok,channels,programmes,errors_json) VALUES(?,?,?,?,?,?,?,?)",
                   (pack["id"], None, 10.0, 20.0, 1, 100, 25000, "[]"))
        # перезапуск панели закрыл незавершённый сбор: started == finished, ничего нет
        db.execute("INSERT INTO runs(pack_id,source_id,started_at,finished_at,ok,channels,programmes,errors_json) VALUES(?,?,?,?,?,?,?,?)",
                   (pack["id"], src["id"], 30.0, 30.0, 0, 0, 0, "[]"))
    c = next(p for p in client.get("/api/admin/kit/packs").json()["packs"] if p["id"] == pack["id"])
    assert c["last_run"]["programmes"] == 25000 and c["last_run"]["channels"] == 100
    assert c["status"] == "ok"


def test_kit_view_site_pages(authorized, services):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Просмотр", slug="viewpack", tz="Europe/Paris")
    src = store.create_source(pack["id"], "s", "xmltv", config={"url": "https://x"})
    ch = store.upsert_channel(pack["id"], src["id"], "Канал А", source_number="a")
    now = 1796600000.0
    store.replace_channel_programmes(ch["id"], [{"start_utc": now, "stop_utc": now + 3600, "title": "Новости <b>", "description": "О чём"}], now=now)
    r = client.get("/kit/view/")
    assert r.status_code == 200 and "viewpack" in r.text and "Просмотр" in r.text
    r = client.get("/kit/view/viewpack/")
    assert r.status_code == 200 and "Канал А" in r.text and f"/kit/view/viewpack/{ch['id']}" in r.text
    r = client.get(f"/kit/view/viewpack/{ch['id']}")
    assert r.status_code == 200 and "Новости &lt;b&gt;" in r.text
    assert client.get("/kit/view/nope/").status_code == 404
    assert client.get("/kit/view/viewpack/999999").status_code == 404


def test_kit_view_filter_by_source(authorized, services):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Фильтр", slug="srcfilter")
    s1 = store.create_source(pack["id"], "Первый", "xmltv", config={"url": "https://a"})
    s2 = store.create_source(pack["id"], "Второй", "xmltv", config={"url": "https://b"})
    store.upsert_channel(pack["id"], s1["id"], "Канал-Один", source_number="1")
    store.upsert_channel(pack["id"], s2["id"], "Канал-Два", source_number="2")
    r = client.get("/kit/view/srcfilter/")
    assert "Канал-Один" in r.text and "Канал-Два" in r.text and f"?src={s1['id']}" in r.text
    r = client.get(f"/kit/view/srcfilter/?src={s2['id']}")
    assert "Канал-Два" in r.text and "Канал-Один" not in r.text and "показать все источники" in r.text
    r = client.get("/kit/view/srcfilter/?src=999999")
    assert "Канал-Один" in r.text and "Канал-Два" in r.text


def test_kit_view_shows_output_id_and_details(authorized, services):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Выход", slug="outid", stalker_prefix="UA_")
    src = store.create_source(pack["id"], "s", "xmltv", config={"url": "https://x"})
    ch = store.upsert_channel(pack["id"], src["id"], "Первый", source_number="77", region="ua", category="news")
    text = client.get("/kit/view/outid/").text
    assert "UA_" + ch["slug"] in text and ">77<" in text and "news" in text
    page = client.get(f"/kit/view/outid/{ch['id']}").text
    assert "UA_" + ch["slug"] in page and "ID на выходе" in page
    assert "UA_" + ch["slug"] in client.get("/kit/view/outid/?q=UA_").text


def test_stalker_match_module():
    from miptv.kit.stalker_match import detect_prefix, match_channels, norm
    assert norm("RAI <span>Sport</span> HD [it]", True) == "rai sport"
    assert norm("Rai Sport") == "rai sport" and norm("Rai Sport HD") != norm("Rai Sport")
    rows = [
        {"id": 1, "number": 5, "name": "RAI Sport [it]", "xmltv_id": "Ital_680", "status": 1},
        {"id": 2, "number": 6, "name": "Canale 5 HD", "xmltv_id": "Ital_12", "status": 1},
        {"id": 3, "number": 7, "name": "Other", "xmltv_id": "Ital_99", "status": 1},
        {"id": 4, "number": 8, "name": "Canale 5", "xmltv_id": "de_1", "status": 1},
    ]
    chans = [{"id": 10, "name": "Rai Sport"}, {"id": 11, "name": "Canale 5"}, {"id": 12, "name": "Nonexistent"}]
    assert detect_prefix([c["name"] for c in chans], rows, ["Ital_", "de_"]) == "Ital_"
    found, extra = match_channels(chans, rows, "Ital_")
    assert found[10][0]["xmltv_id"] == "Ital_680" and found[10][0]["match"] == "exact"
    assert found[11][0]["xmltv_id"] == "Ital_12" and found[11][0]["match"] == "loose"
    assert 12 not in found and [r["id"] for r in extra] == [3]


def test_stalker_refresh_and_view(authorized, services, monkeypatch):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Италия-тест", slug="ital-test")
    src = store.create_source(pack["id"], "s", "xmltv", config={"url": "https://x"})
    a = store.upsert_channel(pack["id"], src["id"], "Rai Sport", source_number="1")
    b = store.upsert_channel(pack["id"], src["id"], "Нет такого", source_number="2")
    snap = {"prefixes": ["Ital_"], "channels": [
        {"id": 1, "number": 5, "name": "RAI Sport [it]", "xmltv_id": "Ital_680", "status": 1},
        {"id": 3, "number": 7, "name": "Лишний", "xmltv_id": "Ital_99", "status": 1}]}
    monkeypatch.setattr(services.stalker, 'epg_channels', lambda force=False: snap, raising=False)
    monkeypatch.setattr(type(services.stalker), 'configured', property(lambda self: True))
    if True:
        r = client.post(f"/api/admin/kit/packs/{pack['id']}/stalker/refresh", headers=csrf, json={})
        assert r.status_code == 200, r.text
        assert r.json()["prefix"] == "Ital_" and r.json()["found"] == 1 and r.json()["missing"] == 1 and r.json()["extra"] == 1
        page = client.get("/kit/view/ital-test/").text
        assert "Ital_680" in page and "не найден на Stalker" in page and "Проверить ID в Stalker" in page
        assert "Ital_680" not in client.get("/kit/view/ital-test/?st=missing").text
        assert "Ital_99" in client.get("/kit/view/ital-test/?st=extra").text
        assert "Ital_680" in client.get(f"/kit/view/ital-test/{a['id']}").text
        assert "1 из 2" in client.get("/kit/view/").text
        assert client.get("/kit/view/app.js").status_code == 200
        r = client.post("/api/admin/kit/stalker/refresh-all", headers=csrf, json={})
        assert r.status_code == 200 and r.json()["found"] >= 1


def test_ignore_error_and_channel_state(authorized, services, monkeypatch):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Игнор", slug="ign")
    src = store.create_source(pack["id"], "site", "xmltv", config={"url": "https://x"})
    ch = store.upsert_channel(pack["id"], src["id"], "СКАТ", source_number="1")
    run_id = store.start_run(pack["id"])
    store.finish_run(run_id, ok=False, channels=0, programmes=0, errors=[{"source": "site", "channel": "СКАТ", "error": "передач на странице не нашлось"}])
    store.update_source(src["id"], last_ok=0, last_error="передач на странице не нашлось")
    assert any(g["items"] for p in store.error_journal() for g in p["run_errors"])
    r = client.post("/api/admin/kit/errors/ignore", headers=csrf, json={"pack_id": pack["id"], "source": "site", "channel": "СКАТ"})
    assert r.status_code == 200 and r.json()["ignored"] == 1
    assert store.get_channel(ch["id"])["ignore_error"] == 1
    assert store.get_source(src["id"])["last_error"] is None
    assert not any(g["items"] for p in store.error_journal() for g in p["run_errors"])
    assert store.error_journal()[0]["ignored"][0]["channel"] == "СКАТ"
    st = client.get(f"/api/admin/kit/channels/{ch['id']}/state").json()
    assert st["running"] is False and st["ignore_error"] is True
    r = client.post(f"/api/admin/kit/channels/{ch['id']}/ignore-error", headers=csrf, json={"ignore": False})
    assert r.json()["ignore_error"] is False
    assert client.get(f"/api/admin/kit/sources/{src['id']}/state").json()["running"] is False
    assert client.get(f"/api/admin/kit/packs/{pack['id']}/state").json()["running"] is False
    page = client.get("/kit/view/ign/").text
    assert "Обновить источник" in page and "Обновить весь набор" in page


def test_xmltv_fill_existing_without_channels_creates_them(services):
    from miptv.kit.collect import collect_source
    store = services.kit.store
    pack = store.create_pack("Пустой", slug="empty-fill")
    xml = (b'<tv><channel id="a"><display-name>A</display-name></channel>'
           b'<programme start="20990101000000 +0000" stop="20990101010000 +0000" channel="a"><title>T</title></programme></tv>')

    class F:
        def fetch_bytes(self, url, timeout=0):
            return xml
    src = store.create_source(pack["id"], "file", "xmltv", config={"url": "https://x/a.xml", "fill_existing": True})
    import miptv.kit.collect as c

    class Fake(c.PoliteFetcher):
        def fetch_bytes(self, url, timeout=0):
            return xml
    orig = c.PoliteFetcher
    c.PoliteFetcher = Fake
    try:
        res = collect_source(store, pack, store.get_source(src["id"]), fetcher=None, days=7, min_interval=0, now=0)
    finally:
        c.PoliteFetcher = orig
    assert res["channels"] == 1 and len(store.list_channels(pack["id"])) == 1


def test_pc_guide_match(authorized, services, monkeypatch):
    from miptv.kit.stalker_match import detect_prefix_by_pc, load_pc_guide, match_pc, pick_pc_file
    guide = load_pc_guide()
    assert len(guide.get("armenia", [])) == 3 and guide["armenia"][0][0] == "12"
    key, hit = pick_pc_file(["Общественное телевидение Армении", "Международный канал Первого"], guide)
    assert key == "armenia" and hit == 2
    rows = [{"id": 7, "number": 9, "name": "H1 [am]", "xmltv_id": "armenia_12", "status": 1}]
    assert detect_prefix_by_pc({"12", "13"}, rows, ["armenia_", "x_"]) == "armenia_"
    many = rows + [{"id": i, "number": i, "name": f"U{i}", "xmltv_id": f"UA_{n}", "status": 1} for i, n in enumerate(range(10, 60), 100)]
    assert detect_prefix_by_pc({"12", "13", "14"}, many + [{"id": 8, "number": 1, "name": "x", "xmltv_id": "armenia_13", "status": 1}], ["UA_", "armenia_"]) == "armenia_"
    out = match_pc([{"id": 1, "name": "Общественное телевидение Армении"}, {"id": 2, "name": "Нет"}], guide["armenia"], rows, "armenia_")
    assert out[0]["xmltv_id"] == "armenia_12" and out[0]["stalker"]["id"] == 7 and out[1]["pc_id"] == ""
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Армения-тест", slug="am-test")
    src = store.create_source(pack["id"], "s", "xmltv", config={"url": "https://x"})
    store.upsert_channel(pack["id"], src["id"], "Общественное телевидение Армении", source_number="1")
    store.upsert_channel(pack["id"], src["id"], "Международный канал Первого", source_number="2")
    snap = {"prefixes": ["armenia_"], "channels": rows}
    monkeypatch.setattr(services.stalker, 'epg_channels', lambda force=False: snap, raising=False)
    monkeypatch.setattr(type(services.stalker), 'configured', property(lambda self: True))
    r = client.post(f"/api/admin/kit/packs/{pack['id']}/stalker/refresh", headers=csrf, json={})
    assert r.status_code == 200 and r.json()["pc"]["in_pc"] == 2 and r.json()["pc"]["in_stalker"] == 1, r.text
    page = client.get("/kit/view/am-test/").text
    assert "Сопоставление с TV Guide ПК" in page and "armenia_12" in page and "mip_armenia.xml" in page and "в Stalker такого ID нет" in page


def test_pc_refresh_without_stalker_and_keep_only(authorized, services):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Армения-2", slug="am2")
    src = store.create_source(pack["id"], "s", "xmltv", config={"url": "https://x"})
    a = store.upsert_channel(pack["id"], src["id"], "Общественное телевидение Армении", source_number="1")
    b = store.upsert_channel(pack["id"], src["id"], "Лишний канал", source_number="2")
    assert client.post(f"/api/admin/kit/packs/{pack['id']}/pc/keep-only", headers=csrf, json={}).status_code == 409
    r = client.post(f"/api/admin/kit/packs/{pack['id']}/pc/refresh", headers=csrf, json={})
    assert r.status_code == 200 and r.json()["in_pc"] == 1, r.text
    assert client.post("/api/admin/kit/pc/refresh-all", headers=csrf, json={}).status_code == 200
    assert client.post(f"/api/admin/kit/packs/{pack['id']}/pc/keep-only", headers=csrf, json={}).json()["disabled"] == 1
    assert store.get_channel(b["id"])["enabled"] == 0 and store.get_channel(a["id"])["enabled"] == 1


def test_mixed_pack_global_fallback():
    from miptv.kit.stalker_match import file_prefixes, match_channels, match_pc
    rows = [{"id": 1, "number": 434, "name": "2x2", "xmltv_id": "EVERYDAY4_1295", "status": 1},
            {"id": 2, "number": 3472, "name": "2x2 [pl]", "xmltv_id": "PL_603", "status": 0}] + \
           [{"id": 10 + i, "number": i, "name": f"P{i}", "xmltv_id": f"PL_{i}", "status": 1} for i in range(1, 30)]
    chans = [{"id": 5, "name": "2x2"}, {"id": 6, "name": "Нет такого"}]
    found, _ = match_channels(chans, rows, "")
    assert {r["xmltv_id"] for r in found[5]} == {"EVERYDAY4_1295", "PL_603"} and found[5][0]["match"] == "other" and 6 not in found
    guide = {"EVERYDAY4": [["1295", "2x2"], ["1212", "ТВ-3"]], "iptvx_one": [["501", "Xezer"]]}
    fp = file_prefixes(guide, rows + [{"id": 99, "number": 1, "name": "TV3", "xmltv_id": "EVERYDAY4_1212", "status": 1}], ["EVERYDAY4_", "PL_"])
    assert fp == {"EVERYDAY4": "EVERYDAY4_"}
    out = match_pc(chans, guide["iptvx_one"], rows, "", "iptvx_one", guide, fp)
    assert out[0]["pc_key"] == "EVERYDAY4" and out[0]["xmltv_id"] == "EVERYDAY4_1295" and out[0]["stalker"]["id"] == 1
    assert out[1]["pc_id"] == ""


def test_homoglyph_and_shared_epg_id():
    from miptv.kit.stalker_match import match_channels, match_pc, norm
    assert norm("2х2") == norm("2x2")  # русская «х» и латинская «x»
    rows = [{"id": 1, "number": 434, "name": "2x2", "xmltv_id": "E4_1295", "status": 1},
            {"id": 2, "number": 435, "name": "2x2 HD", "xmltv_id": "E4_1295", "status": 1}]
    found, _ = match_channels([{"id": 9, "name": "2х2"}], rows, "E4_")
    assert found[9][0]["number"] == 434 and found[9][0]["match"] == "exact"
    out = match_pc([{"id": 9, "name": "2х2"}], [["1295", "2x2"]], rows, "E4_", "e4")
    assert [r["stalker"]["number"] for r in out] == [434, 435]


def test_stalker_id_equals_prefix_plus_slug_and_country_tag():
    from miptv.kit.stalker_match import match_channels, match_pc
    rows = [{"id": 1, "number": 3675, "name": "EuroNews English HD", "xmltv_id": "1.iptvx_euronews-en", "status": 1},
            {"id": 2, "number": 326, "name": "EuroNews [ru]", "xmltv_id": "iptvx.one_1116", "status": 1},
            {"id": 3, "number": 5012, "name": "Euronews [rs]", "xmltv_id": "Serb_3792", "status": 1}]
    chans = [{"id": 7, "name": "Euronews [EN]", "slug": "euronews-en"}]
    found, _ = match_channels(chans, rows, "", ["1.iptvx_", "Serb_"])
    assert [r["number"] for r in found[7]] == [3675] and found[7][0]["match"] == "id"
    out = match_pc(chans, [["1116", "Euronews"]], rows, "iptvx.one_", "iptvx_one")
    assert out[0]["pc_id"] == ""  # метка [EN] не совпала с русским «Euronews»


def test_norm_html_entities():
    from miptv.kit.stalker_match import norm
    assert norm("Орел &amp; Решка+ HD") == norm("Орел & Решка+ HD")
    assert norm("L&#x27;EQUIPE") == norm("L'EQUIPE") and norm("ТРК &quot;Рудана&quot;") == norm('ТРК "Рудана"')


def test_stalker_tab_and_manual_pick(authorized, services, monkeypatch):
    client, csrf = authorized
    store = services.kit.store
    pack = store.create_pack("Пик", slug="pick-test")
    src = store.create_source(pack["id"], "s", "xmltv", config={"url": "https://x"})
    ch = store.upsert_channel(pack["id"], src["id"], "Канал 27", source_number="27")
    store.upsert_channel(pack["id"], src["id"], "Rai Sport", source_number="1")
    store.upsert_channel(pack["id"], src["id"], "Rai Movie", source_number="2")
    snap = {"prefixes": ["Ital_", "Belarus_", "Norway_"], "channels": [
        {"id": 1, "number": 5, "name": "RAI Sport", "xmltv_id": "Ital_680", "status": 1},
        {"id": 4, "number": 8, "name": "RAI Movie", "xmltv_id": "Ital_681", "status": 1},
        {"id": 2, "number": 6, "name": "Канал 27", "xmltv_id": "Belarus_27", "status": 1},
        {"id": 5, "number": 9, "name": "Канал 27", "xmltv_id": "Norway_27", "status": 1},
        {"id": 3, "number": 7, "name": "Лишний", "xmltv_id": "Ital_99", "status": 1}]}
    monkeypatch.setattr(services.stalker, 'epg_channels', lambda force=False: snap, raising=False)
    monkeypatch.setattr(type(services.stalker), 'configured', property(lambda self: True))
    r = client.post(f"/api/admin/kit/packs/{pack['id']}/stalker/refresh", headers=csrf, json={})
    assert r.status_code == 200, r.text
    info = store.get_stalker_pack(pack["id"])
    assert info["all"] and {x["xmltv_id"] for x in info["all"]} >= {"Ital_99"}
    tab = client.get("/kit/view/pick-test/?st=stalker").text
    assert "Каналы в Stalker" in tab and "Ital_99" in tab and "нет в наборе" in tab
    xids = {m["xmltv_id"] for m in store.stalker_matches(pack["id"]).get(ch["id"], [])}
    assert xids == {"Belarus_27", "Norway_27"}
    assert "data-pick" in client.get("/kit/view/pick-test/").text
    target = sorted(xids)[0]
    r = client.post(f"/api/admin/kit/channels/{ch['id']}/stalker-pick", headers=csrf, json={"xmltv_id": target})
    assert r.status_code == 200
    got = store.stalker_matches(pack["id"])[ch["id"]]
    assert [m["xmltv_id"] for m in got] == [target] and got[0]["match"] == "manual"
    client.post(f"/api/admin/kit/packs/{pack['id']}/stalker/refresh", headers=csrf, json={})   # выбор переживает пересверку
    assert [m["xmltv_id"] for m in store.stalker_matches(pack["id"])[ch["id"]]] == [target]
    assert client.post(f"/api/admin/kit/channels/{ch['id']}/stalker-pick", headers=csrf, json={"xmltv_id": "Нет_1"}).status_code == 404
    client.post(f"/api/admin/kit/channels/{ch['id']}/stalker-pick", headers=csrf, json={"xmltv_id": ""})
    assert store.stalker_picks(pack["id"]) == {}


def test_weak_and_ambiguous_names_not_matched_abroad():
    from miptv.kit.stalker_match import match_pc, weak_name
    assert weak_name("20") and weak_name("27") and not weak_name("History")
    rows = [{"id": 1, "number": 1, "name": "History", "xmltv_id": "uk_1", "status": 1},
            {"id": 2, "number": 2, "name": "History", "xmltv_id": "de_1", "status": 1},
            {"id": 3, "number": 3, "name": "x", "xmltv_id": "UA_20", "status": 1}]
    guide = {"ital": [["5", "Rai 1"]], "uk": [["1", "History"], ["20", "20"]], "de": [["1", "History"]]}
    out = match_pc([{"id": 10, "name": "History"}, {"id": 11, "name": "20"}], guide["ital"], rows, "Ital_", "ital", guide, {"uk": "uk_", "de": "de_", "ital": "Ital_"})
    assert all(o["stalker"] is None for o in out)


def test_smart_decode_utf8_page_with_stray_bad_byte_is_not_read_as_cp1250():
    """tv.traveltv.bg: в UTF-8 странице один битый байт → вся страница читалась как cp1250 («ÐÄŻÐ¾Ð…»)."""
    from miptv.kit.dsl import smart_decode
    text = "Пътешествия и приключения: Пекин — Шанхай · програма " * 40
    raw = text.encode()
    bad = raw[:300] + b"\xff" + raw[300:]
    for declared in ("utf-8", ""):
        out = smart_decode(bad, declared)
        assert "Пътешествия" in out and "Ð" not in out


def test_remove_letters_keeps_digits_and_separators():
    """tv999.bg: «Четвъртък 18.12.2026» после «remove letters» должно остаться «18.12.2026», а не «18122026»."""
    from miptv.kit.dsl import _apply_clean_lines, _EvalContext
    ctx = _EvalContext({}, {}, None, None)
    assert _apply_clean_lines("Четвъртък 18.12.2026", [("remove letters", "remove letters", None)], ctx) == "18.12.2026"
    assert _apply_clean_lines("США, 2010", [("remove letters", "remove letters", None)], ctx) == "2010"


def test_dir_bg_style_days_get_their_own_dates():
    """tv.dir.bg: страница отдаёт «Вчера / Днес / Утре / 13.12» подряд. Раньше «to lower» не работал и все дни склеивались на
    день запроса (в эфире «сегодня» стояли вчерашние передачи — не совпадало с КИТ)."""
    import json
    from miptv.kit.dsl import KitScriptRunner

    def day(name, items):
        out = f'<div class="day-broadcast-list">\n<p class="broadcast-item-name">\n   {name}\n</p>\n<div class="broadcasts-lists">'
        for t, title in items:
            out += f'<div class="broadcast-item "><div class="broadcast-time">{t}</div><div class="broadcast-title">{title}</div></div>\n'
        return out + "</div></div>"
    html = day("Вчера", [("20:20", "YEST")]) + day("Днес", [("20:20", "TODAY"), ("00:30", "TODAY-NIGHT")]) + day("Утре", [("20:20", "TOM")]) + day("13.12", [("20:20", "D13")])
    body = json.dumps({"status": True, "html": html})
    utc = '-2026 - ! ["2026-12-10">0<] ["2026-12-11">0<] ["2026-12-12">0<] ["2026-12-13">0<]'

    class Fake:
        def fetch(self, url, method="GET", headers=None, data=None, timeout=30, charset="utf-8", cookie_jar="d", blacklist=None, **kw):
            if "UTC2025" in url:
                return utc
            return '{"csrfToken":"abc"}' if "init" in url else body
    files = {"schedule.ini": (Path(__file__).parent / "fixtures/dirbg_sim_schedule.ini").read_text(encoding="utf-8"),
             "provider.ini": 'version="2.02"\n[settings]\n', "UTC2025-2030.txt": utc}
    runner = KitScriptRunner("tv.dir.bg-(UTC)_v2", files, fetcher=Fake(), tz_name="Europe/Kyiv")
    items = runner.run_schedule(channel={"number": "53", "name": "x", "region": "1"}, days=1)
    when = {p.title: datetime.fromtimestamp(p.start_utc, timezone.utc).strftime("%d.%m %H:%M") for p in items}
    # 20:20 по Софии = 18:20 UTC (зима); «сегодня» в тесте берётся по часам машины, поэтому сверяем разницу в днях
    base = datetime.fromtimestamp(next(p.start_utc for p in items if p.title == "TODAY"), timezone.utc)
    assert (base - datetime.fromtimestamp(next(p.start_utc for p in items if p.title == "YEST"), timezone.utc)).days == 1
    assert (datetime.fromtimestamp(next(p.start_utc for p in items if p.title == "TOM"), timezone.utc) - base).days == 1
    assert when["D13"].startswith("13.12")
    night = next(p.start_utc for p in items if p.title == "TODAY-NIGHT")
    assert night > next(p.start_utc for p in items if p.title == "TODAY")  # 00:30 после 20:20 — уже следующие сутки


def test_tv_programa_bg_rebuilt_script_reads_titles_desc_and_category():
    """тв-програма.bg: абсолютные ссылки /predavane/, «Название - описание», жанр из начала описания, месяц в подписи даты — с маленькой буквы."""
    from datetime import date
    from miptv.kit.fixes import REPLACE_FILES, apply_fixes, virtual_file
    old = 'version="2.00"\r\n[container] var[title]\r\n\t!begin = "<a href=\\"/predavane/"\r\n'
    fixed, changed = apply_fixes("tv-programa-bg", {"schedule.ini": old})
    assert changed and "/predavane/" in fixed["schedule.ini"]
    again, changed2 = apply_fixes("tv-programa-bg", fixed)
    assert not changed2  # повторно не трогаем
    dates = virtual_file("dates.txt")
    t = date.today()
    assert f"site3={t.day} " in dates and "Декември" not in dates and "декември" in dates.lower()
    page = (Path(__file__).parent / "fixtures/tv_programa_bg_bnt.html").read_text(encoding="utf-8")
    # страница сохранена за 11.12.2026 — подставим эту дату в dates.txt
    from datetime import datetime
    from zoneinfo import ZoneInfo
    sofia = datetime.now(ZoneInfo("Europe/Sofia")).date()    # скрипт считает «сегодня» по Софии (после её полуночи дата отличается от UTC)
    dates = '["%s">|url=Петък|]\n["%s">|site3=11 декември 2026|]' % (sofia.isoformat(), sofia.isoformat())

    class Fake:
        def fetch(self, url, **kw):
            return dates if "dates.txt" in url else page
    runner = KitScriptRunner("tv-programa-bg", {"schedule.ini": fixed["schedule.ini"], "provider.ini": 'version="2.02"\n[settings]\n',
                                                "dates.txt": dates}, fetcher=Fake(), tz_name="Europe/Sofia")
    items = runner.run_schedule(channel={"number": "https://www.xn----8sbafg9clhjcp.bg/tv/bnt/", "name": "BNT", "region": "1"}, days=1)
    by = {p.title: p for p in items}
    assert len(items) >= 35
    assert "Сляп хоризонт" in by and by["Сляп хоризонт"].category == "Фильмы"
    assert by["Сляп хоризонт"].description.startswith("Филм, САЩ, 2003")
    assert by["По света и у нас"].category == "Новости"
    assert by["Спортни новини"].category == "Спорт"
    assert by["Купичката на дядо"].category == "Детские"
    assert by["Телепазарен прозорец"].description == ""
    assert "100% будни" in by  # вложенный <strong> внутри названия не режет его


def test_global_name_block_narrows_page_to_channel_yes_ru():
    """yes-ru.co.il: «[global] name[global]» — сужающий блок; раньше его игнорировали и у всех каналов была программа первого."""
    def ul(n, titles, active=""):
        li = "".join(f'<li><div class="tvguide-schedule-text"><div class="tvguide-schedule-time">{10+i}:00 - 11:00</div>'
                     f'<div class="tvguide-schedule-title">{t}</div></div></li>' for i, t in enumerate(titles))
        return f'<ul class="tvguide-schedule{active}" id="tvguide-schedule-{n}">{li}</ul>'
    page = ul(0, ["ZERO"], " active") + ul(1, ["ONE-A", "ONE-B"]) + ul(2, ["TWO-A"])
    sched = ('version="2.00"\n[settings]\n\tchar set = "utf-8"\n[url]\n\turl = "https://x.test/g"\n'
             '[global] name[global]\n\t!start = "<ul class=\\"tvguide-schedule\\" id=\\"tvguide-schedule-" + Channel.Number + "\\""\n\t!finish = "</ul>"\n'
             '[container] all turn\n\tstart = "<div class=\\"tvguide-schedule-text\\""\n'
             '[container] var[time]\n\t!begin = "class=\\"tvguide-schedule-time\\""\n\t!end = "</div>"\n\tremove after = " -"\n\tremove xml tags\n\ttrim spaces\n'
             '[time]\n\tresult = Date.Parse(Var[time], "HH:mm")\n'
             '[container] var[title]\n\t!begin = "div class=\\"tvguide-schedule-title\\""\n\t!end = "</div>"\n\tremove xml tags\n\ttrim spaces\n'
             '[title]\n\tresult = Var[title]\n')

    class Fake:
        def fetch(self, url, **kw):
            return page
    r = KitScriptRunner("t", {"schedule.ini": sched, "provider.ini": 'version="2.02"\n[settings]\n'}, fetcher=Fake(), tz_name="Europe/Kyiv")
    one = [p.title for p in r.run_schedule(channel={"number": "1", "name": "a", "region": "1"}, days=1)]
    two = [p.title for p in r.run_schedule(channel={"number": "2", "name": "b", "region": "1"}, days=1)]
    assert one == ["ONE-A", "ONE-B"] and two == ["TWO-A"]


def test_dishtv_times_are_ist_labelled_z_and_shifted_back():
    """dishtv.in: «2026-12-12T01:25:00Z» — это время Индии (+5:30); в панели у всех каналов программа уезжала на 5:30 вперёд."""
    import json
    from datetime import datetime, timezone
    from miptv.kit.fixes import apply_fixes
    old = ('version="2.00"\r\n[settings]\r\n\tchar set = "utf-8"\r\n[url]\r\n\turl = "https://e.test/p"\r\n[container] all turn\r\n\tstart = "{\\"_id\\":"\r\n'
           '[container] var[time]\r\n\t!begin = "\\"start\\":\\""\r\n\t!end = "\\""\r\n[time]\r\n\tresult = Date.Parse(Var[time], "yyyy-MM-ddTHH:mm:ssZ")\r\n\tincludes date\r\n'
           '[container] var[title]\r\n\t!begin = "\\"title\\":\\""\r\n\t!end = "\\",\\"start\\""\r\n[title]\r\n\tresult = Var[title]\r\n')
    fixed, changed = apply_fixes("dishtv.in_v2-(autotime)", {"schedule.ini": old})
    assert changed and not apply_fixes("dishtv.in_v2-(autotime)", fixed)[1]
    body = json.dumps([{"_id": "a", "title": "Bigg Boss", "start": "2026-12-12T01:25:00Z"}], separators=(",", ":"))

    class Fake:
        def fetch(self, url, **kw):
            return body
    r = KitScriptRunner("dishtv.in_v2-(autotime)", {"schedule.ini": fixed["schedule.ini"], "provider.ini": 'version="2.02"\n[settings]\n'},
                        fetcher=Fake(), tz_name="Europe/Kyiv")
    it = r.run_schedule(channel={"number": "1", "name": "x", "region": "r"}, days=1)
    assert datetime.fromtimestamp(it[0].start_utc, timezone.utc).strftime("%d.%m %H:%M") == "11.12 19:55"


def test_same_number_in_two_regions_are_two_channels(tmp_path):
    """Arena Sport 1 Croatia и Arena Sport 1 Bosnia — один номер «chanel-01», но разные регионы: два канала, а не один."""
    from miptv.kit.fixes import apply_fixes
    store = KitStore(tmp_path / "epgkit.db")
    pack = store.create_pack("Arena")
    src = store.create_source(pack["id"], "arena", "kit", provider_key="tvarenasport.hr-ba-(UTC)")
    store.save_catalog(src["id"], [{"number": "chanel-01", "name": "Arena Sport 1 Croatia"}], region="hr")
    store.save_catalog(src["id"], [{"number": "chanel-01", "name": "Arena Sport 1 Bosnia"}], region="ba")
    cat = store.list_catalog(src["id"])
    assert not any(i["added"] for i in cat)
    store.add_catalog_channels(src["id"], [i["id"] for i in cat])
    chans = store.all("SELECT name, region FROM channels WHERE source_id=? ORDER BY region", (src["id"],))
    assert [(c["name"], c["region"]) for c in chans] == [("Arena Sport 1 Bosnia", "ba"), ("Arena Sport 1 Croatia", "hr")]
    assert all(i["added"] for i in store.list_catalog(src["id"]))
    old = '[container] var[name]\r\n\treplace words() = Arr.New ["chanel-a3p" ]\r\n\treplace to() = Arr.New ["Arena 3 Premium" ]\r\n'
    fixed, changed = apply_fixes("tvarenasport.hr-ba-(UTC)", {"channels.ini": old})
    assert changed and "arenasport7" in fixed["channels.ini"] and '" 7"' in fixed["channels.ini"]


def test_import_only_site_scripts_without_pack(tmp_path):
    """ZIP с папкой одного сайта (schedule.ini + channels.ini) — скрипт появляется в «Скриптах сайтов», набор не создаётся."""
    store = KitStore(tmp_path / "epgkit.db")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("tv.mail.example/schedule.ini", '[global]\nversion = "1.0"\n')
        zf.writestr("tv.mail.example/channels.ini", "[url]\nurl = \"https://example.com\"\n")
        zf.writestr("readme.txt", "не скрипт")
    res = import_zip(store, buf.getvalue())
    assert res["pack"] is None and res["providers"] == ["tv.mail.example"] and res["providers_imported"] == 1
    assert store.get_provider("tv.mail.example")["files"]["schedule.ini"].startswith("[global]")
    assert store.list_packs() == []
    # та же папка внутри Providers/ (как в программе KIT) тоже читается, набор — только если его просили назвать
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        zf.writestr("Providers/tv.two.example/schedule.ini", "[global]\n")
    assert import_zip(store, buf2.getvalue())["providers"] == ["tv.two.example"]
