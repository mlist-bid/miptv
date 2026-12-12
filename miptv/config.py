import json
import os
import re
import tempfile
from pathlib import Path
from threading import RLock

from dotenv import dotenv_values

SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}", re.ASCII)
SEGMENT = re.compile(r"seg_[0-9]+\.ts", re.ASCII)
PRIVATE_SETTINGS = {
    "PORTAL_URL", "PLAYLIST_URL", "SERVICE_DEVICES", "TELEGRAM_TOKEN",
    "TELEGRAM_CHAT_ID", "EPG_PROXY_URL", "EPG_PROXY_UA_URLS", "EPG_PROXY_MD_URL", "LIVE_SECRET", "PREVIEW_TOKEN", "IPTVX_KEY",
}
SETTINGS = PRIVATE_SETTINGS | {
    "EPG_URL", "CATEGORIES", "MAC_LIMIT", "LIVE_IPS", "LIVE_CORS",
    "PAYMENT_MESSAGE", "UPDATE_VERSION", "UPDATE_URL", "SESSION_HOURS", "APP_REPO", "SCAN_DEVICE", "EPG_TIMEZONE", "PUBLIC_URL", "MLIST_READONLY",
    "MLIST_PUBLIC_URL", "APP_DEFAULT_TARIFF", "APP_PLAYLIST_CONNECTIONS", "IPTVX_HOST", "IPTVX_FALLBACK",
    "NET_DOWN_MBIT", "NET_UP_MBIT", "NET_TEST_AT", "EPG_BW_PCT", "EPG_PROXY_HOSTS", "EPG_PROXY_UA_HOSTS", "EPG_PROXY_MD_HOSTS", "EXTEPG_VIA",
}
DEFAULTS = {
    "CATEGORIES": '["Мировое кино"]', "MAC_LIMIT": "1", "SESSION_HOURS": "24",
    "APP_REPO": "mlist-bid/miptv", "EPG_TIMEZONE": "Europe/Berlin",
    "PAYMENT_MESSAGE": "Срок подписки заканчивается. Обратитесь к оператору.",
    # адреса, которые получает приложение miptv (меняются тут — у всех абонентов меняются при следующем входе/запуске)
    "PORTAL_URL": "http://miptv.in.ua/stalker_portal/c/", "MLIST_PUBLIC_URL": "https://mlist.bid",
    "APP_PLAYLIST_CONNECTIONS": "3", "EXTEPG_VIA": "operator", "IPTVX_HOST": "epgx.net", "IPTVX_FALLBACK": "iptvx.one",
}


class Config:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.lock = RLock()
        self.path = self.root / ".env"
        self.env = {k: v or "" for k, v in dotenv_values(self.path, interpolate=False).items()}
        for name in ("data", "logs", "hls", "work/empty-gconv"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.media_env()

    def media_env(self):
        empty = self.root / "work/empty-gconv"
        if empty.is_symlink() or any(empty.iterdir()):
            raise ValueError("Каталог work/empty-gconv должен быть пустым")
        return {**os.environ, "GCONV_PATH": str(empty)}

    def get(self, key, default=""):
        with self.lock:
            if key in PRIVATE_SETTINGS or self.db is None:
                return self.env.get(key) or DEFAULTS.get(key, default)
            with self.db.read() as db:
                row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return (row[0] if row else self.env.get(key)) or DEFAULTS.get(key, default)

    db = None

    def json(self, key, default):
        value = self.get(key)
        return json.loads(value) if value else default

    def write_env(self, changes):
        with self.lock:
            updated = self.env | changes
            fd, name = tempfile.mkstemp(prefix=".env-", dir=self.root)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as target:
                    for key, value in sorted(updated.items()):
                        escaped = str(value).replace("\\", "\\\\").replace("'", "\\'")
                        target.write(f"{key}='{escaped}'\n")
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(name, self.path)
                self.env = updated
            finally:
                Path(name).unlink(missing_ok=True)

    def update(self, values):
        with self.lock:
            private = {k: v for k, v in values.items() if k in PRIVATE_SETTINGS}
            if private:
                self.write_env(private)
            with self.db.write() as db:
                db.executemany(
                    "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    ((k, v) for k, v in values.items() if k not in PRIVATE_SETTINGS),
                )
