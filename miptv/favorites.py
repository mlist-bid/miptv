"""Избранное абонента приложения: хранится на панели на логин и приезжает на любое его устройство.

Запись = один список для одного источника («плейлист» или «портал»): `id` — стабильный ключ от приложения,
`rev` растёт при каждом принятом изменении, `data` — сам список (панель его не разбирает). Конфликт —
если у устройства устаревший `base_rev`, панель отвечает 409 и отдаёт текущую запись: устройство сливает и повторяет.
"""
import json
from time import time

from pydantic import BaseModel, Field

MAX_RECORDS = 20
MAX_DATA = 300_000


class FavoriteInput(BaseModel):
    base_rev: int = Field(default=0, ge=0, alias="baseRev")
    data: dict

    model_config = {"populate_by_name": True}


def listing(db, subscriber_id):
    rows = db.all("SELECT rec_id,rev,data FROM app_favorites WHERE subscriber_id=? ORDER BY rec_id", (subscriber_id,))
    return [{"id": r["rec_id"], "rev": r["rev"], "data": json.loads(r["data"])} for r in rows]


def put(db, subscriber_id, rec_id, body):
    """Принимает изменение. ValueError — запись слишком большая или записей слишком много; LookupError — конфликт (вернёт текущую)."""
    text = json.dumps(body.data, ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_DATA:
        raise ValueError("Список избранного слишком большой")
    with db.write() as conn:
        row = conn.execute("SELECT rev FROM app_favorites WHERE subscriber_id=? AND rec_id=?", (subscriber_id, rec_id)).fetchone()
        current = row[0] if row else 0
        if current != body.base_rev:
            raise LookupError(current)
        if not row and conn.execute("SELECT count(*) FROM app_favorites WHERE subscriber_id=?", (subscriber_id,)).fetchone()[0] >= MAX_RECORDS:
            raise ValueError("Слишком много списков")
        rev = current + 1
        conn.execute(
            "INSERT INTO app_favorites(subscriber_id,rec_id,rev,data,updated) VALUES(?,?,?,?,?) "
            "ON CONFLICT(subscriber_id,rec_id) DO UPDATE SET rev=excluded.rev,data=excluded.data,updated=excluded.updated",
            (subscriber_id, rec_id, rev, text, time()))
        return rev
