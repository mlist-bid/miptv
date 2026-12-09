"""Полный редактор портала Stalker: категории (жанры) каналов и массовые правки каналов.
Перед любой записью StalkerBackup снимает копию базы; каждое действие пишется в журнал с копией «до» (откат кнопкой)."""
from fastapi import HTTPException


class StalkerEdit:
    def __init__(self, service):
        self.service = service

    # ---------- категории ----------
    def genre(self, genre_id):
        row = self.service.db.one("SELECT * FROM tv_genre WHERE id=%s", (genre_id,))
        if not row:
            raise HTTPException(404, "Категория не найдена")
        return row

    def create_genre(self, admin, title, number=None):
        title = (title or "").strip()
        if not title:
            raise HTTPException(422, "Укажите название категории")
        template = self.service.db.one("SELECT * FROM tv_genre ORDER BY id LIMIT 1") or {}
        row = {k: v for k, v in template.items() if k != "id"}
        row["title"] = title
        if "number" in row or number is not None:
            row["number"] = number if number is not None else (self.service.db.value("SELECT COALESCE(MAX(number),0)+1 FROM tv_genre") or 1)
        if "alias" in row:
            row["alias"] = title.lower()
        new_id, _ = self.service.db.execute(f"INSERT INTO tv_genre ({', '.join('`' + c + '`' for c in row)}) VALUES ({', '.join(['%s'] * len(row))})", list(row.values()))
        self.service.log(admin, "create", "genre", new_id, f"Категория «{title}»", None, {"id": new_id})
        self.service.forget()
        return {"id": new_id}

    def update_genre(self, admin, genre_id, title=None, number=None):
        before = self.genre(genre_id)
        sets, args = [], []
        if title is not None:
            if not title.strip():
                raise HTTPException(422, "Название не может быть пустым")
            sets.append("title=%s")
            args.append(title.strip())
        if number is not None:
            sets.append("number=%s")
            args.append(number)
        if not sets:
            return {"changed": 0}
        self.service.db.execute(f"UPDATE tv_genre SET {', '.join(sets)} WHERE id=%s", [*args, genre_id])
        self.service.log(admin, "update", "genre", genre_id, f"Категория «{before.get('title')}» изменена", {"row": before}, {"title": title, "number": number})
        self.service.forget()
        return {"changed": 1}

    def delete_genre(self, admin, genre_id):
        before = self.genre(genre_id)
        used = self.service.db.value("SELECT COUNT(*) FROM itv WHERE tv_genre_id=%s", (genre_id,))
        if used:
            raise HTTPException(409, f"В категории {used} каналов — сначала перенесите их в другую")
        self.service.db.execute("DELETE FROM tv_genre WHERE id=%s", (genre_id,))
        self.service.log(admin, "delete", "genre", genre_id, f"Категория «{before.get('title')}» удалена", {"row": before}, None)
        self.service.forget()
        return {"ok": True}

    def undo_genre(self, action, target, before):
        if action == "create":
            self.service.db.execute("DELETE FROM tv_genre WHERE id=%s", (int(target),))
        else:
            self.service.restore_rows("tv_genre", [(before or {}).get("row")], replace=True)

    # ---------- массовые правки каналов ----------
    def bulk(self, admin, ids, genre=None, enabled=None):
        ids = sorted({int(i) for i in ids})
        if not ids or len(ids) > 1000:
            raise HTTPException(422, "Отметьте от 1 до 1000 каналов")
        if genre is None and enabled is None:
            raise HTTPException(422, "Выберите, что менять: категорию или включение")
        if genre is not None:
            self.genre(genre)
        marks = ", ".join(["%s"] * len(ids))
        before = self.service.db.all(f"SELECT id, tv_genre_id, status FROM itv WHERE id IN ({marks})", ids)
        sets, args = [], []
        if genre is not None:
            sets.append("tv_genre_id=%s")
            args.append(genre)
        if enabled is not None:
            sets.append("status=%s")
            args.append(1 if enabled else 0)
        self.service.db.execute(f"UPDATE itv SET {', '.join(sets)}, modified=NOW() WHERE id IN ({marks})", [*args, *ids])
        what = ", ".join(x for x in (f"категория → {genre}" if genre is not None else "", ("включены" if enabled else "выключены") if enabled is not None else "") if x)
        self.service.log(admin, "update", "chbulk", f"{len(before)} шт.", f"Каналов {len(before)}: {what}", {"rows": before}, {"genre": genre, "enabled": enabled})
        self.service.forget()
        return {"changed": len(before)}

    def undo_bulk(self, before):
        for row in (before or {}).get("rows", []):
            self.service.db.execute("UPDATE itv SET tv_genre_id=%s, status=%s WHERE id=%s", (row["tv_genre_id"], row["status"], row["id"]))
