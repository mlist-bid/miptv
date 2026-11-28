"""Имена канала: внутренний код (id, не меняется), адрес в ссылках (slug, меняется в любой момент) и короткий id в EPG."""


def resolve(db, name):
    """Адрес из ссылки (slug или старый внутренний id) → внутренний id канала или None."""
    row = db.one("SELECT id FROM channels WHERE slug=? OR id=? ORDER BY slug=? DESC LIMIT 1", (name, name, name))
    return row["id"] if row else None


def public(row):
    return row.get("slug") or row["id"]


def epg_name(row):
    return row.get("epg_id") or public(row)
