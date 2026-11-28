"""Сообщения абонентов оператору из приложения: проблема с каналом или фильмом, пожелания (новые каналы, фильмы)."""
from time import time

from pydantic import BaseModel, Field

KINDS = {
    "channel": "Не работает канал",
    "sound": "Плохой звук на канале",
    "slow": "Тормозит / плохо работает",
    "movie": "Не работает фильм",
    "series": "Не работает сериал",
    "wish_channels": "Пожелание: добавить канал",
    "wish_movies": "Пожелание: добавить фильм",
    "wish_series": "Пожелание: добавить сериал",
    "message": "Сообщение",
    "other": "Другое",
}
PROBLEMS = {"channel", "sound", "slow", "movie", "series"}
DAILY_LIMIT = 20


class FeedbackInput(BaseModel):
    kind: str = Field(max_length=30)
    target: str = Field(default="", max_length=200)  # канал, фильм или сериал
    text: str = Field(default="", max_length=1500)
    version: str = Field(default="", max_length=40)
    lang: str = Field(default="", max_length=10)
    log: str = Field(default="", max_length=400_000)  # журнал устройства, приходит сам с сообщением о проблеме


def create(db, subscriber, body, ip, device, log_id=None):
    """Сохраняет сообщение. LookupError — неизвестный тип, OverflowError — слишком много за сутки."""
    if body.kind not in KINDS:
        raise LookupError("Неизвестный тип сообщения")
    if not (body.target.strip() or body.text.strip()):
        raise LookupError("Напишите, что случилось")
    with db.write() as conn:
        since = time() - 86400
        if conn.execute("SELECT count(*) FROM feedback WHERE subscriber_id=? AND at>?", (subscriber["id"], since)).fetchone()[0] >= DAILY_LIMIT:
            raise OverflowError("Сегодня уже отправлено много сообщений, попробуйте завтра")
        return conn.execute(
            """INSERT INTO feedback(at,subscriber_id,login,kind,target,text,ip,device,version,lang,log_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (time(), subscriber["id"], subscriber["login"], body.kind, body.target.strip(), body.text.strip(),
             ip[:64], (device or "")[:80], body.version.strip(), body.lang.strip(), log_id)).lastrowid


def listing(db, subscribers, status=None):
    where, args = ("WHERE status=?", (status,)) if status in ("new", "done") else ("", ())
    rows = db.all(f"SELECT * FROM feedback {where} ORDER BY id DESC LIMIT 300", args)
    people = {r["id"]: r for r in db.all("SELECT * FROM subscribers")}
    for row in rows:
        row["kind_name"] = KINDS.get(row["kind"], row["kind"])
        person = people.get(row["subscriber_id"])
        row["mac"] = subscribers.identity(person)["mac"] if person else ""
        row["subscriber_exists"] = person is not None
    return rows


def new_count(db):
    return db.one("SELECT count(*) AS n FROM feedback WHERE status='new'")["n"]


def set_status(db, feedback_id, status):
    if status not in ("new", "done"):
        raise LookupError("Неверный статус")
    with db.write() as conn:
        conn.execute("UPDATE feedback SET status=? WHERE id=?", (status, feedback_id))


def delete(db, feedback_id):
    with db.write() as conn:
        conn.execute("DELETE FROM feedback WHERE id=?", (feedback_id,))
