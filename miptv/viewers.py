"""Зрители плейлиста ТВ-каналов: у каждого свой токен, который можно выключить, не трогая остальных."""
from datetime import date
import re
import secrets
from threading import Lock
from time import time
from uuid import uuid4

from . import logos
from .naming import epg_name, public

ACTIVE_SECONDS = 60  # смотрит «сейчас», если плейлист потока запрашивали за последнюю минуту
HOST = re.compile(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?")


class Viewers:
    def __init__(self, database):
        self.db = database
        self.written = {}
        self.ips, self.lock = {}, Lock()

    def create(self, name, expires=None, note="", max_connections=1):
        record = {"id": uuid4().hex, "token": secrets.token_urlsafe(18)}
        with self.db.write() as conn:
            conn.execute("INSERT INTO viewers(id,name,token,created,expires,note,max_connections) VALUES(?,?,?,?,?,?,?)",
                         (record["id"], name.strip(), record["token"], time(), expires or None, note, max_connections))
        return record

    def allow(self, row, ip):
        """Подключением считается адрес, с которого поток запрашивали за последнюю минуту. Лишний адрес — отказ."""
        now = time()
        with self.lock:
            seen = self.ips.setdefault(row["id"], {})
            for address in [a for a, at in seen.items() if now - at > ACTIVE_SECONDS]:
                del seen[address]
            if ip in seen or len(seen) < max(1, row["max_connections"]):
                seen[ip] = now
                return True
            return False

    def connections(self, viewer_id):
        now = time()
        with self.lock:
            return sum(now - at <= ACTIVE_SECONDS for at in self.ips.get(viewer_id, {}).values())

    def update(self, viewer_id, **values):
        allowed = {key: values[key] for key in ("name", "active", "expires", "note", "max_connections") if key in values}
        if not allowed:
            return
        with self.db.write() as conn:
            conn.execute("UPDATE viewers SET " + ",".join(f"{key}=?" for key in allowed) + " WHERE id=?",
                         (*allowed.values(), viewer_id))

    def rotate(self, viewer_id):
        token = secrets.token_urlsafe(18)
        with self.db.write() as conn:
            if not conn.execute("UPDATE viewers SET token=? WHERE id=?", (token, viewer_id)).rowcount:
                raise LookupError("Зритель не найден")
        return token

    def delete(self, viewer_id):
        with self.db.write() as conn:
            conn.execute("DELETE FROM viewers WHERE id=?", (viewer_id,))

    def find(self, token):
        """Действующий зритель по токену или None (выключен, истёк срок, неизвестный токен)."""
        row = self.db.one("SELECT * FROM viewers WHERE token=?", (token,)) if token and token.isascii() else None
        if not row or not row["active"]:
            return None
        if row["expires"] and date.fromisoformat(row["expires"]) < date.today():
            return None
        return row

    def touch(self, row, ip, channel=None):
        """Запоминает, что зритель смотрит сейчас; в базу пишет не чаще раза в 10 секунд."""
        now = time()
        if now - self.written.get(row["id"], 0) < 10:
            return
        self.written[row["id"]] = now
        with self.db.write() as conn:
            conn.execute("UPDATE viewers SET last_seen=?,last_ip=?,last_channel=COALESCE(?,last_channel) WHERE id=?",
                         (now, ip, channel, row["id"]))

    def list(self):
        now = time()
        rows = self.db.all("SELECT * FROM viewers ORDER BY name,created")
        today = date.today().isoformat()
        for row in rows:
            row["connections"] = self.connections(row["id"])
            row["watching"] = bool(row["last_seen"] and now - row["last_seen"] <= ACTIVE_SECONDS)
            row["expired"] = bool(row["expires"] and row["expires"] < today)
            row["playlist"] = f"/playlist/{row['token']}.m3u"
        return rows

    def stats(self):
        rows = self.list()
        usable = [r for r in rows if r["active"] and not r["expired"]]
        return {"total": len(rows), "usable": len(usable), "watching": sum(r["watching"] for r in rows),
                "idle": sum(not r["watching"] for r in usable)}


def base_url(config, request):
    configured = config.get("PUBLIC_URL").rstrip("/")
    if configured:
        return configured
    proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip()
    proto = proto if proto in {"http", "https"} else request.url.scheme
    host = request.headers.get("Host", "")
    return f"{proto}://{host if HOST.fullmatch(host) else request.url.netloc}"


def playlist(db, base, token, root=None):
    """M3U запущенных каналов: адрес общего EPG внутри, ссылки на потоки с токеном зрителя."""
    lines = [f'#EXTM3U url-tvg="{base}/epg.xml.gz" x-tvg-url="{base}/epg.xml.gz"']
    for number, row in enumerate(db.all("SELECT * FROM channels WHERE desired=1 ORDER BY position,id"), 1):
        name = row["name"].replace(",", " ").replace("\n", " ").replace('"', "'")
        logo = logos.url(base, root, row) if root is not None else ""
        logo = f' tvg-logo="{logo}"' if logo else ""
        lines.append(f'#EXTINF:-1 tvg-id="{epg_name(row)}" tvg-name="{name}"{logo} tvg-chno="{number}" group-title="Кино",{name}')
        lines.append(f"{base}/live/{token}/{public(row)}/index.m3u8")
    return "\n".join(lines) + "\n"
