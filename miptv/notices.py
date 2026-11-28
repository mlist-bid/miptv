"""Сообщения абонентам приложения («push»): показываются в приложении при следующем опросе."""
import json
from time import time

from pydantic import BaseModel, Field, model_validator

KINDS = ("info", "maintenance", "important", "payment")


class NoticeInput(BaseModel):
    kind: str = "info"
    title_ru: str = Field(min_length=1, max_length=120)
    body_ru: str = Field(min_length=1, max_length=1500)
    title_uk: str = Field(default="", max_length=120)
    body_uk: str = Field(default="", max_length=1500)
    audience: str = "active"  # active | all | selected
    logins: list[str] = Field(default_factory=list, max_length=500)
    hours: int | None = Field(default=48, ge=1, le=24 * 90)

    @model_validator(mode="after")
    def check(self):
        if self.kind not in KINDS or self.audience not in {"active", "all", "selected"}:
            raise ValueError("Недопустимый тип или получатели")
        if self.audience == "selected" and not self.logins:
            raise ValueError("Выберите хотя бы один логин")
        return self


def recipients(db, row):
    rows = db.all("SELECT id,login,active FROM subscribers")
    if row["audience"] == "active":
        return [r for r in rows if r["active"]]
    if row["audience"] == "selected":
        chosen = set(json.loads(row["logins"]))
        return [r for r in rows if r["login"] in chosen]
    return rows


def create(db, admin, body):
    with db.write() as conn:
        cursor = conn.execute(
            """INSERT INTO notices(at,admin,kind,title_ru,body_ru,title_uk,body_uk,audience,logins,expires)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (time(), admin, body.kind, body.title_ru.strip(), body.body_ru.strip(), body.title_uk.strip(),
             body.body_uk.strip(), body.audience, json.dumps(sorted(set(body.logins)), ensure_ascii=False),
             time() + body.hours * 3600 if body.hours else None))
        return cursor.lastrowid


def history(db):
    result = []
    for row in db.all("SELECT * FROM notices ORDER BY id DESC LIMIT 100"):
        total = len(recipients(db, row))
        seen = db.one("SELECT count(*) AS n FROM notice_reads WHERE notice_id=?", (row["id"],))["n"]
        result.append({"id": row["id"], "at": row["at"], "admin": row["admin"], "kind": row["kind"],
                       "title": row["title_ru"], "body": row["body_ru"], "audience": row["audience"],
                       "logins": json.loads(row["logins"]), "expires": row["expires"], "revoked": bool(row["revoked"]),
                       "recipients": total, "seen": seen})
    return result


def pending(db, subscriber, lang="ru"):
    now = time()
    items = []
    for row in db.all("""SELECT * FROM notices WHERE revoked=0 AND (expires IS NULL OR expires>?) AND id NOT IN
                         (SELECT notice_id FROM notice_reads WHERE subscriber_id=?) ORDER BY id""", (now, subscriber["id"])):
        if subscriber["id"] not in {r["id"] for r in recipients(db, row)}:
            continue
        uk = lang == "uk" and row["title_uk"] and row["body_uk"]
        items.append({"id": row["id"], "kind": row["kind"], "at": row["at"],
                      "title": row["title_uk"] if uk else row["title_ru"], "body": row["body_uk"] if uk else row["body_ru"]})
    return items


def mark_read(db, subscriber_id, notice_id):
    with db.write() as conn:
        if conn.execute("SELECT 1 FROM notices WHERE id=?", (notice_id,)).fetchone():
            conn.execute("INSERT OR IGNORE INTO notice_reads VALUES(?,?,?)", (notice_id, subscriber_id, time()))
