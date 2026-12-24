import json
from pathlib import Path
import subprocess
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

from miptv.engine import Channel
from miptv.media import Media, select_streams


PROBE = {"streams": [
    {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
    {"codec_type": "audio", "codec_name": "aac", "tags": {"language": "eng"}},
    {"codec_type": "audio", "codec_name": "eac3", "tags": {"title": "Русский перевод"}},
    {"codec_type": "audio", "codec_name": "aac", "tags": {"language": "rus"}},
], "format": {"duration": "30"}}


def test_probe_and_commands_keep_video_and_prefer_first_russian(services, tmp_path):
    info = select_streams(PROBE)
    assert info.suitable and info.audio_index == 1 and info.audio_mode == "copy"
    calls = []
    def capture(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(stdout=json.dumps(PROBE))
    media = Media(services.config, run=capture, spawn=capture)
    assert media.probe("https://video.invalid/demo") == info
    media.hls(tmp_path)
    media.hls(tmp_path, append=True, title="Фильм\nтест", service="Канал 1")
    media.film("https://video.invalid/demo", info, 10, subprocess.DEVNULL)
    assert [item[0][1] for item in calls] == ["-v", "-hide_banner", "-hide_banner", "-hide_banner"]
    for _, options in calls:
        empty = Path(options["env"]["GCONV_PATH"])
        assert empty.is_dir() and not list(empty.iterdir())
    hls = calls[1][0]
    assert "delete_segments+omit_endlist+independent_segments+program_date_time+temp_file" in hls
    append = calls[2][0]
    assert "service_name=Канал 1" in append and "service_provider=Фильм тест" in append and "+append_list+discont_start" in " ".join(append) and "-hls_start_number_source" not in append
    film = calls[3][0]
    assert "-re" in film and "0:a:1" in film and "11.400" in film
    assert film[film.index("-c:v") + 1] == "copy" and film[film.index("-c:a") + 1] == "aac"
    # одинаковая раскладка для любого фильма: видео + русская + украинская (нет — копия русской), все AAC
    assert [film[i + 1] for i, x in enumerate(film) if x == "-map"] == ["0:v:0", "0:a:1", "0:a:1"] and "-disposition:a:0" in film and "-shortest" not in film
    assert "-map" in hls and hls[hls.index("-map") + 1] == "0"
    different = dict(PROBE, streams=[PROBE["streams"][0], {"codec_type": "audio", "codec_name": "dts"}])
    media.film("https://video.invalid/demo", select_streams(different), 0, subprocess.DEVNULL)
    single = calls[-1][0]
    assert "128k" in single and [single[i + 1] for i, x in enumerate(single) if x == "-map"] == ["0:v:0", "0:a:0", "0:a:0"]


class FakeProcess:
    def __init__(self, endless=False, code=0, stdin=None):
        self.deadline = float("inf") if endless else monotonic() + 0.4
        self.code = code
        self.stdin = stdin

    def poll(self):
        return self.code if monotonic() >= self.deadline else None

    def terminate(self):
        self.deadline = 0
        self.code = -15

    def wait(self, timeout=None):
        return self.poll()


def test_plays_two_films_with_one_mux_skips_bad_and_stops(services, channel, films, monkeypatch):
    monkeypatch.setattr("miptv.engine.PREFETCH_SECONDS", 35)
    with services.db.write() as db:
        db.execute("UPDATE films SET cmd=? WHERE id=?", ("ffmpeg https://video.invalid/unavailable", films["1"]))
    for film_id in films.values():
        services.schedule.edit(channel, "add", film_id=film_id)
    calls, preparatory, played = [], [], []
    second = Event()
    first_mux_input = FakeProcess(endless=True)

    class MediaFake:
        def probe(self, url):
            preparatory.append((url, first_mux_input.poll()))
            if "/3.mp4?" in url:
                first_mux_input.deadline = monotonic()
            return select_streams(PROBE)

        def hls(self, output, append=False, name="", title="", service=""):
            (output / "index.m3u8").write_text("#EXTM3U", encoding="ascii")
            mux = FakeProcess(endless=True)
            mux.stdin = SimpleNamespace(close=lambda: setattr(mux, "deadline", 0))
            calls.append((mux, append))
            return mux

        def film(self, url, info, offset, output, seek=0, name=""):
            played.append((url, offset, monotonic(), output))
            if len(played) == 1:
                return first_mux_input
            second.set()
            return FakeProcess()
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, MediaFake(),
                     lambda message: None, retry_delays=())
    runner.thread.start()
    try:
        assert second.wait(5), services.db.all("SELECT message FROM channel_log")
        assert [c[1] for c in calls[:2]] == [False, True] and [p[3] for p in played[:2]] == [c[0].stdin for c in calls[:2]]
        assert "/2.mp4?" in played[0][0] and "/3.mp4?" in played[1][0]
        assert preparatory[1][1] is None
        assert played[1][1] == 30.15
        assert any("Пропуск" in r["message"] for r in services.db.all("SELECT message FROM channel_log"))
    finally:
        runner.stop.set()
        runner.thread.join(5)
    assert not runner.thread.is_alive() and all(c[0].poll() is not None for c in calls)
    assert not (services.config.root / "hls" / channel / "index.m3u8").exists()


def test_retry_limit_and_notification(services, channel):
    outputs = []
    class MediaFake:
        def hls(self, output, append=False, name="", title="", service=""):
            outputs.append(output)
            return FakeProcess(endless=True)
    notices = []
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool,
                     MediaFake(), notices.append, retry_delays=(0.01, 0.01))
    runner.thread.start()
    runner.thread.join(3)
    assert not runner.thread.is_alive()
    assert runner.status()["state"] == "error"
    assert len(notices) == 1


def test_supervisor_restores_channel_and_preserves_desired_flag(services, channel, monkeypatch):
    calls = []
    monkeypatch.setattr(services.engine, "start", calls.append)
    with services.db.write() as db:
        db.execute("UPDATE channels SET desired=1 WHERE id=?", (channel,))
    services.engine.restore()
    assert calls == [channel]
    assert services.engine.control(channel, "stop")
    assert services.db.one("SELECT desired FROM channels WHERE id=?", (channel,))["desired"] == 0


def test_stalled_stream_skips_film(services, channel, films, monkeypatch):
    monkeypatch.setattr("miptv.engine.STALL_SECONDS", 0.5)
    for film_id in films.values():
        services.schedule.edit(channel, "add", film_id=film_id)
    started = []

    class MediaFake:
        def probe(self, url):
            return select_streams(PROBE)

        def hls(self, output, append=False, name="", title="", service=""):
            (output / "index.m3u8").write_text("#EXTM3U", encoding="ascii")
            mux = FakeProcess(endless=True)
            mux.stdin = SimpleNamespace(close=lambda: setattr(mux, "deadline", 0))
            return mux

        def film(self, url, info, offset, output, seek=0, name=""):
            started.append(url)
            return FakeProcess(endless=True)  # ffmpeg жив, но плейлист больше не обновляется
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, MediaFake(),
                     lambda message: None, retry_delays=())
    runner.thread.start()
    try:
        for _ in range(100):
            if any(("завис" in r["message"] or "не стартовал" in r["message"]) for r in services.db.all("SELECT message FROM channel_log")):
                break
            sleep(0.1)
        assert any(("завис" in r["message"] or "не стартовал" in r["message"]) for r in services.db.all("SELECT message FROM channel_log"))
    finally:
        runner.stop.set()
        runner.thread.join(8)


def test_portal_down_does_not_skip_films_and_keeps_retrying(services, channel, films, monkeypatch):
    from miptv.portal import PortalDown
    monkeypatch.setattr("miptv.engine.PORTAL_RETRY_SECONDS", 0.05)
    for film_id in films.values():
        services.schedule.edit(channel, "add", film_id=film_id)
    attempts = []

    def prepare(self, film, timeout=60):
        attempts.append(film["id"])
        raise PortalDown("Портал недоступен или не принимает вход (create_link): timed out")
    monkeypatch.setattr(Channel, "prepare", prepare)
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, SimpleNamespace(hls=lambda *a, **k: FakeProcess(endless=True)),
                     lambda message: None, retry_delays=(0.01,))
    runner.thread.start()
    try:
        for _ in range(100):
            if len(attempts) >= 4:
                break
            sleep(0.05)
        assert len(attempts) >= 4 and len(set(attempts)) == 1  # один и тот же фильм, ни один не пропущен
        assert runner.thread.is_alive()
        assert not any("Пропуск" in r["message"] for r in services.db.all("SELECT message FROM channel_log"))
    finally:
        runner.stop.set()
        runner.thread.join(5)


def test_repeated_link_errors_wait_instead_of_skipping_films(services, channel, films, monkeypatch):
    from miptv.engine import LinkFailed
    monkeypatch.setattr("miptv.engine.PORTAL_RETRY_SECONDS", 0.05)
    for film_id in films.values():
        services.schedule.edit(channel, "add", film_id=film_id)
    attempts = []

    def prepare(self, film, timeout=60):
        attempts.append(film["id"])
        raise LinkFailed("Не удалось открыть или проверить фильм: Запрос Stalker завершился ошибкой (create_link): ответ не в формате JSON")
    monkeypatch.setattr(Channel, "prepare", prepare)
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, SimpleNamespace(hls=lambda *a, **k: FakeProcess(endless=True)),
                     lambda message: None, retry_delays=(0.01,))
    runner.thread.start()
    try:
        for _ in range(100):
            if len(attempts) >= 8:
                break
            sleep(0.05)
        assert len(attempts) >= 8 and runner.thread.is_alive()
        skipped = [r for r in services.db.all("SELECT message FROM channel_log") if "Пропуск" in r["message"]]
        assert len(skipped) <= 2  # до порога пропускаются, дальше канал только ждёт и повторяет
        assert any("не выдаёт ссылки" in r["message"] for r in services.db.all("SELECT message FROM channel_log"))
    finally:
        runner.stop.set()
        runner.thread.join(5)



def test_film_removed_from_channel_is_interrupted_and_air_moves_on(services, channel, films, monkeypatch):
    ids = list(films.values())
    for film_id in ids:
        services.schedule.edit(channel, "add", film_id=film_id)
    started = []

    class MediaFake:
        def probe(self, url):
            return select_streams(PROBE)

        def hls(self, output, append=False, name="", title="", service=""):
            (output / "index.m3u8").write_text("#EXTM3U", encoding="ascii")
            mux = FakeProcess(endless=True)
            mux.stdin = SimpleNamespace(close=lambda: setattr(mux, "deadline", 0))
            return mux

        def film(self, url, info, offset, output, seek=0, name=""):
            started.append(url)
            return FakeProcess(endless=True)   # «бесконечный» фильм: сам не кончится
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, MediaFake(),
                     lambda message: None, retry_delays=())
    runner.thread.start()
    try:
        for _ in range(100):
            if runner.now_id:
                break
            sleep(0.05)
        first = runner.now_id
        assert first
        runner.skip_ids.add(first)   # то же делает Supervisor.skip_films
        for _ in range(100):
            if len(started) >= 2:
                break
            sleep(0.1)
        assert len(started) >= 2 and runner.now_id != first
        assert any("убран из канала" in r["message"] for r in services.db.all("SELECT message FROM channel_log"))
        assert services.db.one("SELECT state FROM schedule WHERE film_id=? AND channel=? ORDER BY id LIMIT 1", (first, channel))["state"] == "skipped"
    finally:
        runner.stop.set()
        runner.thread.join(8)


def test_restart_does_not_resume_film_removed_from_channel(services, channel, films):
    ids = list(films.values())
    for film_id in ids:
        services.schedule.edit(channel, "add", film_id=film_id)
    head = services.schedule.peek(channel)
    assert services.schedule.claim(channel, head, 600)
    services.schedule.suspend(channel, head["id"])           # канал перезапустили: фильм встал в голову очереди «продолжить»
    assert services.schedule.peek(channel)["film_id"] == head["film_id"]
    with services.db.write() as conn:
        conn.execute("INSERT INTO channel_exclude(channel,film_id,at) VALUES(?,?,0)", (channel, head["film_id"]))
    services.schedule.fill(channel)
    after = services.schedule.peek(channel)
    assert after is None or after["film_id"] != head["film_id"]


def test_remote_failure_falls_back_locally_and_hop_resumes_same_film(services, channel, films, monkeypatch):
    """Канал на сервере эфира: ssh/старт там не удался — фильм не пропускается, идёт здесь; перенос — тот же фильм с места."""
    ids = list(films.values())
    for film_id in ids:
        services.schedule.edit(channel, "add", film_id=film_id)
    with services.db.write() as db:
        db.execute("UPDATE channels SET rules=json_set(rules,'$.server','stalker') WHERE id=?", (channel,))
    monkeypatch.setattr("miptv.media.worker_ready", lambda config, server: True)
    started = []

    class MediaFake:
        def probe(self, url):
            return select_streams(PROBE)

        def hls(self, output, append=False, name="", title="", service=""):
            (output / "index.m3u8").write_text("#EXTM3U", encoding="ascii")
            mux = FakeProcess(endless=True)
            mux.stdin = SimpleNamespace(close=lambda: setattr(mux, "deadline", 0))
            return mux

        def film(self, url, info, offset, output, seek=0, name="", remote=None):
            started.append((url, remote))
            return FakeProcess(code=255) if remote else FakeProcess(endless=True)
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, MediaFake(),
                     lambda message: None, retry_delays=())
    runner.thread.start()
    try:
        for _ in range(100):
            if len(started) >= 2:
                break
            sleep(0.05)
        assert started[0][1] == "stalker" and started[1][1] is None
        assert started[0][0].split("?")[0] == started[1][0].split("?")[0]           # тот же фильм, не пропущен
        logs = [r["message"] for r in services.db.all("SELECT message FROM channel_log")]
        assert any("не смог начать фильм" in m for m in logs) and not any("Пропуск" in m for m in logs)
        film_before = runner.now_id
        runner.hopping = True
        runner.film_process.terminate()
        for _ in range(100):
            if len(started) >= 3:
                break
            sleep(0.05)
        assert len(started) >= 3 and film_before   # в тесте фильм короткий (<45 с) — расписание засчитывает его сыгранным
        assert any("Эфир переносится" in r["message"] for r in services.db.all("SELECT message FROM channel_log"))
    finally:
        runner.stop.set()
        runner.thread.join(8)


def test_mux_dying_right_after_start_four_times_skips_film(services, channel, films):
    """29.11 COMICS: мультиплексор падал через секунды после старта одного и того же фильма — канал встал по лимиту перезапусков.
    Первый раз фильм продолжается с того же места, четвёртый раз подряд — пропускается."""
    for film_id in films.values():
        services.schedule.edit(channel, "add", film_id=film_id)
    first = services.schedule.peek(channel)["film_id"]
    state = {"calls": 0}

    class MediaFake:
        def probe(self, url):
            return select_streams(dict(PROBE, format={"duration": "6000"}))

        def hls(self, output, append=False, name="", title="", service=""):
            (output / "index.m3u8").write_text("#EXTM3U", encoding="ascii")
            state["calls"] += 1
            mux = FakeProcess(endless=state["calls"] > 4)   # первые четыре мультиплексора падают сразу, потом всё нормально
            mux.code = 1
            if state["calls"] <= 4:
                mux.deadline = 0
            else:
                mux.stdin = SimpleNamespace(close=lambda: setattr(mux, "deadline", 0))
            return mux

        def film(self, url, info, offset, output, seek=0, name=""):
            return FakeProcess(endless=True)
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, MediaFake(),
                     lambda message: None, retry_delays=(0.1, 0.1, 0.1))
    runner.thread.start()
    try:
        for _ in range(400):
            if any("не принимается в эфир" in r["message"] for r in services.db.all("SELECT message FROM channel_log")):
                break
            sleep(0.1)
        assert any("не принимается в эфир" in r["message"] for r in services.db.all("SELECT message FROM channel_log"))
        for _ in range(50):
            states = [r["state"] for r in services.db.all("SELECT state FROM schedule WHERE channel=? AND film_id=?", (channel, first))]
            if "skipped" in states:
                break
            sleep(0.1)
        assert "skipped" in states, states
    finally:
        runner.stop.set()
        runner.thread.join(8)


def test_remote_film_uses_only_flags_allowed_by_stalker_worker(services):
    """1.169.6–1.170: новые флаги (-reconnect*, -bsf:v) worker.py на «Сталкере» отклонял (код 2) — 22 канала ушли на «Оператора»."""
    import re
    from miptv.media import WORKER_FLAGS
    info = select_streams(PROBE)
    got = {}
    media = Media(services.config, run=lambda *a, **k: SimpleNamespace(stdout=json.dumps(PROBE)), spawn=lambda *a, **k: SimpleNamespace())
    media.remote = lambda server, args, **streams: got.setdefault("args", args)
    media.film("https://video.invalid/demo", info, 10, subprocess.DEVNULL, 120, name="x", remote="stalker")
    flags = [a for a in got["args"] if a.startswith("-") and not a.lstrip("-").replace(".", "").isdigit() and not re.match(r"^-metadata:s:a:\d$", a)]
    assert set(flags) <= WORKER_FLAGS, set(flags) - WORKER_FLAGS
    assert "-bsf:v" not in got["args"] and "-reconnect" not in got["args"]
    local = []
    media2 = Media(services.config, run=lambda *a, **k: SimpleNamespace(stdout=json.dumps(PROBE)), spawn=lambda args, **k: local.append(args))
    media2.film("https://video.invalid/demo", info, 10, subprocess.DEVNULL)
    assert "-bsf:v" in local[0] and "-reconnect" in local[0]


def test_remote_film_sends_new_flags_only_when_worker_reports_flex(services, monkeypatch):
    from miptv import media as media_module
    from miptv.media import WORKER_FLAGS, WORKER_FLEX
    info = select_streams(PROBE)
    got = []
    m = Media(services.config, run=lambda *a, **k: SimpleNamespace(stdout=json.dumps(PROBE)), spawn=lambda *a, **k: SimpleNamespace())
    m.remote = lambda server, args, **streams: got.append(args)
    monkeypatch.setattr(media_module, "worker_caps", lambda config, server: {"flex"})
    m.film("https://video.invalid/demo", info, 10, subprocess.DEVNULL, 0, name="x", remote="stalker")
    assert "-bsf:v" in got[0] and "-reconnect" in got[0]
    flags = {a for a in got[0] if a.startswith("-") and not a.lstrip("-").replace(".", "").isdigit() and not a.startswith("-metadata:s:a:")}
    assert flags <= WORKER_FLAGS | WORKER_FLEX


def test_locked_database_does_not_kill_channel(services, channel, monkeypatch):
    """22.12 01:08: «database is locked» внутри обработчика ошибки убивала поток канала — он стоял до ручного запуска."""
    import sqlite3
    monkeypatch.setattr("miptv.engine.BUSY_RETRY_SECONDS", 0.01)
    attempts = []

    def play(self, on_air):
        attempts.append(1)
        raise sqlite3.OperationalError("database is locked")

    def log(self, message):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(Channel, "play", play)
    monkeypatch.setattr(Channel, "log", log)
    runner = Channel(channel, services.db, services.config, services.schedule, services.pool, SimpleNamespace(),
                     lambda message: None, retry_delays=())
    runner.thread.start()
    try:
        for _ in range(100):
            if len(attempts) >= 4:
                break
            sleep(0.02)
        assert len(attempts) >= 4 and runner.thread.is_alive()
    finally:
        runner.stop.set()
        runner.thread.join(3)


def test_watchdog_revives_dead_channel_but_not_stopped_one(services, channel, monkeypatch):
    def play(self, on_air):
        raise RuntimeError("boom")
    monkeypatch.setattr(Channel, "play", play)
    services.engine.control(channel, "start")
    first = services.engine.channels[channel]
    first.retry_delays = ()
    first.thread.join(5)
    assert not first.thread.is_alive()
    assert services.engine.revive(after=3600) == []        # пауза ещё не прошла
    assert services.engine.revive(after=0) == [channel]
    second = services.engine.channels[channel]
    assert second is not first and second.failed            # повторного «остановился» не будет
    services.engine.control(channel, "stop")
    second.thread.join(5)
    assert services.engine.revive(after=0) == []


def test_disk_frozen_reads_io_pressure(tmp_path):
    from miptv.engine import disk_frozen
    path = tmp_path / "io"
    path.write_text("some avg10=90.00 avg60=1.00 avg300=1.00 total=1\nfull avg10=71.50 avg60=1.00 avg300=1.00 total=1\n")
    assert disk_frozen(path)
    path.write_text("some avg10=90.00 avg60=1.00 avg300=1.00 total=1\nfull avg10=3.10 avg60=1.00 avg300=1.00 total=1\n")
    assert not disk_frozen(path)
    assert not disk_frozen(tmp_path / "none")


def test_busy_database_does_not_break_channel_log(services, channel, monkeypatch):
    import sqlite3
    item = services.engine.channels.get(channel) or __import__("miptv.engine", fromlist=["Channel"]).Channel(
        channel, services.db, services.config, services.schedule, None, None, lambda text: None)

    def locked(message):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(item, "save_log", locked)
    item.log("строка")


def test_database_does_not_wait_for_disk_on_every_write(services):
    with services.db.read() as db:
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 1
