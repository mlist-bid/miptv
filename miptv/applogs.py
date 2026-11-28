"""Журналы ошибок из приложения: абонент нажал «Отправить оператору» в «Журнале ошибок»."""
from time import time

from pydantic import BaseModel, Field

DAILY_LIMIT = 10
KEEP = 500  # хранить последние журналы, старые удаляются сами


class LogInput(BaseModel):
    report: str = Field(min_length=1, max_length=400_000)
    version: str = Field(default="", max_length=40)


def create(db, subscriber, body, ip, device):
    """Сохраняет журнал. OverflowError — слишком много за сутки."""
    with db.write() as conn:
        since = time() - 86400
        if conn.execute("SELECT count(*) FROM app_logs WHERE subscriber_id=? AND at>?", (subscriber["id"], since)).fetchone()[0] >= DAILY_LIMIT:
            raise OverflowError("Сегодня уже отправлено много журналов, попробуйте завтра")
        new_id = conn.execute(
            "INSERT INTO app_logs(at,subscriber_id,login,ip,device,version,report) VALUES(?,?,?,?,?,?,?)",
            (time(), subscriber["id"], subscriber["login"], ip[:64], (device or "")[:80], body.version.strip(), body.report)).lastrowid
        conn.execute("DELETE FROM app_logs WHERE id NOT IN (SELECT id FROM app_logs ORDER BY id DESC LIMIT ?)", (KEEP,))
        return new_id


def listing(db, status=None):
    where, args = ("WHERE status=?", (status,)) if status in ("new", "done") else ("", ())
    return db.all(f"SELECT id,at,login,ip,device,version,status,length(report) AS size FROM app_logs {where} ORDER BY id DESC LIMIT 300", args)


def get(db, log_id):
    return db.one("SELECT * FROM app_logs WHERE id=?", (log_id,))


def new_count(db):
    return db.one("SELECT count(*) AS n FROM app_logs WHERE status='new'")["n"]


def set_status(db, log_id, status):
    if status not in ("new", "done"):
        raise LookupError("Неверный статус")
    with db.write() as conn:
        conn.execute("UPDATE app_logs SET status=? WHERE id=?", (status, log_id))


def delete(db, log_id):
    with db.write() as conn:
        conn.execute("DELETE FROM app_logs WHERE id=?", (log_id,))
