from threading import Event
from urllib.parse import parse_qs

from miptv.db import Database, MIGRATIONS
from miptv.notify import Notifier


def test_wal_schema_and_idempotent_migration(tmp_path):
    path = tmp_path / "test.db"
    db = Database(path)
    assert db.one("PRAGMA journal_mode")["journal_mode"] == "wal"
    assert Database(path).one("PRAGMA user_version")["user_version"] == len(MIGRATIONS)


def test_telegram_uses_mock_and_skips_when_disabled(services):
    seen, sent = [], Event()
    def submit(request, timeout):
        seen.append(parse_qs(request.data.decode()))
        sent.set()
        return {"ok": True}
    notify = Notifier(services.config, transport=submit)
    notify("disabled")
    assert notify.queue.empty()
    from secrets import token_urlsafe
    services.config.update({"TELEGRAM_TOKEN": token_urlsafe(12), "TELEGRAM_CHAT_ID": "mock-chat"})
    notify.thread.start()
    try:
        notify("канал вернулся")
        assert sent.wait(2)
    finally:
        notify.stop.set()
        notify.thread.join(2)
    assert seen == [{"chat_id": ["mock-chat"], "text": ["канал вернулся"]}]


def test_derive_identity_matches_player_algorithm():
    from miptv.subscribers import derive_identity
    got = derive_identity("59:41:49:47:93:69")
    assert got["serial"] == "8623B6950CFD5"
    assert got["device_id"].startswith("9CE6C534")
    assert got["device_id2"].startswith("B4EA1AB2")
