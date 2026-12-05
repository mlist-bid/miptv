"""Legacy playlist formats and operator actions."""
import calendar
import csv
from datetime import datetime, timedelta
from hashlib import sha256
import hmac
import html
from io import StringIO
import json
import re
import secrets
import sqlite3
import string
from time import time
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .mlist_db import SEARCH, TABLES, MariaPool, Repository, ident, placeholders

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
BERLIN = ZoneInfo("Europe/Berlin")
NAMES = {"users": "login", "channels": "name", "portals": "name", "session": "login"}
DEFAULTS = {
    "users": {
        "login": "", "fio": "None", "key": "", "time": "", "device": 1, "email": "None",
        "telegram": "None", "note": "None", "blocked": 0, "geo_block": "0", "group_hide": "0",
        "DelDeviceOne": 1,
    },
    "channels": {
        "name": "Не заполнено", "url": "", "id_group": 0, "hd": 0,
        "adult": 0, "catchup": "default", "catchup_source": "None", "catchup_days": 0, "arc_time": 0,
        "enable_tv_archive": 0, "tvg_id": "None", "tvg_logo": "None", "group_logo": "None",
        "hide": 0, "geo_block": "0", "hide_group": 0, "sort_order": 0,
    },
    "portals": {"name": "None", "name_file": "'None'", "s": 0, "e": 0, "url": "None"},
}
FLAGS = {"blocked", "DelDeviceOne", "hd", "adult", "enable_tv_archive", "hide", "hide_group"}
TEXT_FIELDS = {
    "fio", "note", "catchup", "catchup_source", "tvg_id", "tvg_logo", "group_logo",
}
GROUP_FIELDS = {"id_group"}
REDACT = {"url", "catchup_source", "tvg_logo", "group_logo", "note", "agent", "channel"}
CODE = re.compile(r"[0-9a-zA-Z_@-]+")
MONTHS = {1, 3, 6, 12}


def now():
    return datetime.now(BERLIN).replace(tzinfo=None, microsecond=0)


def encode(value):
    return html.escape(value, quote=True).replace("&#x27;", "&#039;")


def decode(row):
    return {
        key: html.unescape(value) if isinstance(value, str) else
        value.strftime(DATE_FORMAT) if isinstance(value, datetime) else value
        for key, value in row.items()
    }


def expiry(value):
    try:
        return datetime.strptime(value, DATE_FORMAT)
    except (TypeError, ValueError):
        return None


def canonical_datetime(value):
    try:
        result = datetime.fromisoformat(value)
        if len(value) < 16 or result.year < 1000 or result.utcoffset() is not None or result.microsecond:
            raise ValueError
        return result.strftime(DATE_FORMAT)
    except ValueError:
        raise HTTPException(422, "Укажите дату и время окончания") from None


def integer(value, key):
    try:
        if isinstance(value, float):
            raise ValueError
        number = int(value)
        low = 1 if key == "device" else 0
        high = 1 if key in FLAGS else 2_147_483_647
        if low <= number <= high:
            return number
    except (TypeError, ValueError):
        pass
    raise HTTPException(422, f"Недопустимое число в поле {key}")


def fields(table, payload, *, creating=False):
    defaults = DEFAULTS[table]
    if payload.keys() - defaults.keys():
        raise HTTPException(422, "Некорректные поля записи")
    source = defaults | payload if creating else payload
    result = {}
    for key, value in source.items():
        default = defaults[key]
        if isinstance(default, int):
            result[key] = integer(default if value in (None, "") else value, key)
            continue
        if value is not None and not isinstance(value, str):
            raise HTTPException(422, f"Введите текст в поле {key}")
        value = value.strip(" \t\n\r\0\x0b") if value else ""
        if key in {"login", "key"}:
            low, high = (2, 29) if key == "login" else (6, 20)
            if not low <= len(value) <= high or not CODE.fullmatch(value):
                raise HTTPException(422, f"{key}: от {low} до {high} символов A–Z, 0–9, _, @, -")
        if key == "fio" and value and not 2 <= len(value) <= 49:
            raise HTTPException(422, "ФИО должно содержать от 2 до 49 символов")
        if key == "time":
            value = canonical_datetime(value)
        value = value or default
        if key == "catchup" and value not in {"default", "timeshift", "flussonic"}:
            raise HTTPException(422, "Неизвестный тип архива")
        if any(ord(char) > 0xffff or 0xd800 <= ord(char) <= 0xdfff for char in value):
            raise HTTPException(422, f"Кодировка базы не поддерживает некоторые символы в поле {key}")
        encoded = encode(value)
        max_length = 999 if key == "url" and table == "channels" else 255
        too_long = (len(encoded.encode()) > 65535 if key in TEXT_FIELDS or
                    (table == "users" and key == "geo_block") else len(encoded) > max_length)
        if too_long:
            raise HTTPException(422, f"Поле {key} слишком длинное после экранирования")
        result[key] = encoded
    return result


def safe_log(row):
    if row is None:
        return None
    rendered = decode(row)
    key = rendered.get("key")
    for name, value in rendered.items():
        if name == "key" or name in REDACT:
            rendered[name] = (value[:2] + "***" if name == "key" and value else "***") if value else value
        elif key and isinstance(value, str):
            rendered[name] = value.replace(key, key[:2] + "***")
    return rendered


def csv_cell(value):
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


class Playlists:
    def __init__(self, config, db, repo=None):
        self.db = db
        self.config = config
        self.pool = MariaPool(config)
        self.repo = repo if repo is not None else Repository(self.pool.connection, readonly=lambda: (config.get("MLIST_READONLY") if config.db is not None else config.env.get("MLIST_READONLY", "")).strip().lower() in {"1", "true", "yes"})
        self.configured = repo is not None or self.pool.configured
        self.signing_key = secrets.token_bytes(32)

    @property
    def public_url(self):
        """Адрес, с которого абоненты берут плейлист. Меняется в «Настройках» — ссылки всех абонентов меняются сразу."""
        value = self.config.get("MLIST_PUBLIC_URL") if getattr(self.config, "db", None) is not None else self.config.env.get("MLIST_PUBLIC_URL")
        return (value or "https://mlist.bid").rstrip("/")

    def link(self, row):
        try:
            base = urlsplit(self.public_url)
            if base.scheme in {"http", "https"} and base.hostname and not (
                base.username or base.password or base.query or base.fragment or base.path
            ):
                return f"{self.public_url}/pl/{quote(row['key'], safe='')}.m3u"
        except ValueError:
            pass
        raise HTTPException(503, "Некорректная настройка MLIST_PUBLIC_URL")

    def status(self, days):
        start = now()
        return start.strftime(DATE_FORMAT), (start + timedelta(days=days)).strftime(DATE_FORMAT)

    def listing(self, table, request):
        where, args = [], []
        query = request.q.strip()
        if query:
            pattern = "%" + encode(query).replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            where.append("(" + " OR ".join(f"{ident(key)} LIKE ? ESCAPE '!'" for key in SEARCH[table]) + ")")
            args.extend(pattern for _ in SEARCH[table])
        if table == "users" and request.status:
            current, end = self.status(int(request.status) if request.status.isdecimal() else 0)
            if request.status in {"watching", "idle"}:
                where.append("blocked=0 AND `time`>?")
                args.append(current)
                where.append(("id IN" if request.status == "watching" else "id NOT IN") + " (SELECT user_id FROM session WHERE user_id IS NOT NULL)")
            elif request.status == "blocked":
                where.append("blocked=1")
            elif request.status == "expired":
                where.append("`time`<=?")
                args.append(current)
            else:
                where.append("blocked=0 AND `time`>?")
                args.append(current)
                if request.status != "active":
                    where.append("`time`<=?")
                    args.append(end)
        if table == "session" and request.user_id is not None:
            where.append("user_id=?")
            args.append(request.user_id)
        if table == "channels":
            if request.group is not None:
                where.append("id_group IN (SELECT id FROM categories WHERE name=?)")
                args.append(request.group)
            for key in ("hd", "adult", "enable_tv_archive", "hide"):
                value = getattr(request, key)
                if value is not None:
                    where.append(f"{key}=?")
                    args.append(int(value))
            if request.geo is not None:
                where.append("geo_block NOT IN ('', '0')" if request.geo else "geo_block IN ('', '0')")
            if request.epg is not None:  # ID ЭПГ «не прописан» = пусто, NULL или текст None
                where.append("(tvg_id IS NOT NULL AND TRIM(tvg_id) NOT IN ('', 'None'))" if request.epg
                             else "(tvg_id IS NULL OR TRIM(tvg_id) IN ('', 'None'))")
        clause = " AND ".join(where) or "1=1"
        sort = request.sort or ("session_id" if table == "session" else "playlist" if table == "channels" else NAMES[table])
        if sort not in TABLES[table] and not (table == "channels" and sort == "playlist"):
            raise HTTPException(422, "Неизвестное поле сортировки")
        total = self.repo.count(table, clause, args)
        rows = self.repo.select(table, clause, args, sort=sort, desc=request.desc if request.sort else table == "session",
                                limit=request.limit, offset=request.offset)
        items = [decode(row) for row in rows]
        if table == "channels" and sort == "playlist":
            ready = self.repo.has_sort_order()
            for item, row in zip(items, rows):
                before = ("(sort_order<? OR (sort_order=? AND (name<? OR (name=? AND id<?))))" if ready
                          else "(name<? OR (name=? AND id<?))")
                keys = ((row["sort_order"],) * 2 + (row["name"],) * 2 + (row["id"],)) if ready else \
                    ((row["name"],) * 2 + (row["id"],))
                item["position"] = self.repo.run(
                    f"SELECT COUNT(*) AS n FROM channels WHERE id_group=? AND {before}", (row["id_group"], *keys),
                    read=True)[0]["n"] + 1
        if table == "users":
            threshold = now()
            for item in items:
                end = expiry(item["time"])
                item["status"] = "blocked" if item["blocked"] else "active" if end and end > threshold else "expired"
        return {"items": items, "total": total}

    def key(self, digits=False):
        """digits=True — ключ из 12 цифр (плейлисты абонентов приложения miptv)."""
        for _ in range(8):
            candidate = "".join(secrets.choice(string.digits) for _ in range(12)) if digits else \
                "".join(secrets.choice(string.digits + string.ascii_uppercase) for _ in range(7))
            if not self.repo.count("users", "`key`=?", (candidate,)):
                return candidate
        raise HTTPException(409, "Не удалось подобрать свободный ключ")

    def audit(self, admin, table, action, changes):
        try:
            with self.db.write() as db:
                db.executemany(
                    "INSERT INTO mlist_audit(at,admin,table_name,row_id,action,before_json,after_json) VALUES(?,?,?,?,?,?,?)",
                    ((int(time()), admin, table, (after or before)["id"], action,
                      json.dumps(safe_log(before), ensure_ascii=False), json.dumps(safe_log(after), ensure_ascii=False))
                     for before, after in changes),
                )
        except sqlite3.Error:
            detail = ("CSV не выдан: журнал недоступен" if action == "export" else
                      "Запись изменена, но журнал недоступен. Обновите данные")
            raise HTTPException(500, detail) from None

    def create(self, table, payload, admin):
        values = fields(table, payload, creating=True)
        timestamp = int(time())
        if table == "users":
            values["data_reg"] = timestamp
        elif table == "channels":
            values.update(add_date=timestamp, last_mod=timestamp)
            if not any(row["id"] == values["id_group"] for row in self.repo.categories()):
                raise HTTPException(422, "Выберите категорию: канал без категории не попадает в плейлист")
            if not self.repo.has_sort_order():
                values.pop("sort_order", None)
        row_id = self.repo.insert(table, values)
        row = {"id": row_id, **values}
        self.audit(admin, table, "create", [(None, row)])
        return decode(row)

    def apply(self, table, proposals, admin, action):
        changes = []
        for before, after in proposals:
            patch = {name: value for name, value in after.items() if before[name] != value}
            if isinstance(before.get("time"), datetime) and patch.get("time") == before["time"].strftime(DATE_FORMAT):
                patch.pop("time")
            if patch:
                update = after if len(proposals) > 1 else patch
                if table == "channels":
                    update = update | {"last_mod": int(time())}
                changes.append((before, update))
        if changes:
            self.repo.update(table, changes)
            self.audit(admin, table, action, [(before, before | after) for before, after in changes])
        return len(changes)

    def edit(self, table, row_id, payload, revision, admin, *, action="update"):
        before = self.repo.get(table, row_id)
        if not hmac.compare_digest(self.revision(table, before), revision):
            raise HTTPException(409, "Карточка устарела. Откройте её заново")
        values = fields(table, payload)
        if self.apply(table, [(before, values)], admin, action):
            return decode(self.repo.get(table, row_id))
        return decode(before)

    def category_channels(self, group):
        """Каналы категории в порядке плейлиста (свой порядок, затем название)."""
        order = "sort_order, name, id" if self.repo.has_sort_order() else "name, id"
        if self.repo.has_playlist_order():  # как в plist.php: сначала playlist_order (пустые — в конце), затем остальное
            order = "playlist_order IS NULL, playlist_order, " + order
        return [row["id"] for row in self.repo.run(
            f"SELECT id FROM channels WHERE id_group=? ORDER BY {order}", (group,), read=True)]

    def write_order(self, group, order):
        """Записывает порядок всей категории: sort_order (наш) и playlist_order (по нему сортирует plist.php оператора)."""
        cases = " ".join("WHEN ? THEN ?" for _ in order)
        args = [value for number, channel in enumerate(order, 1) for value in (channel, number)]
        columns = ["sort_order"] + (["playlist_order"] if self.repo.has_playlist_order() else [])
        sets = ", ".join(f"{col}=CASE id {cases} END" for col in columns)
        self.repo.run(f"UPDATE channels SET {sets} WHERE id_group=?", (*args * len(columns), group))

    def sync_playlist_order(self, admin, groups=None):
        """Однократно переносит наш порядок (sort_order) в playlist_order для категорий, где playlist_order ещё пуст.
        Категории, где оператор уже расставил playlist_order сам (есть хоть одно значение), не трогаем."""
        if not (self.repo.has_playlist_order() and self.repo.has_sort_order()):
            return {"synced": [], "skipped": []}
        synced, skipped = [], []
        for row in self.repo.run("SELECT id_group, COUNT(*) AS n, SUM(playlist_order IS NOT NULL) AS filled, SUM(sort_order>0) AS ours FROM channels GROUP BY id_group", read=True):
            group = row["id_group"]
            if groups is not None and group not in groups:
                continue
            if int(row["filled"] or 0) > 0 or int(row["ours"] or 0) == 0:
                skipped.append(group)
                continue
            self.write_order(group, self.category_channels(group))
            synced.append(group)
        if synced:
            self.audit(admin, "channels", "sync_order", [])
        return {"synced": synced, "skipped": skipped}

    def place_channel(self, row_id, admin, *, direction=None, position=None):
        """Переставляет канал внутри категории: на шаг вверх/вниз или на номер position (1 — первый)."""
        if not self.repo.has_sort_order():
            raise HTTPException(409, "Сначала запустите run-miptv-plsort.bat: в базе нет столбца порядка каналов")
        current = self.repo.get("channels", row_id)
        order = self.category_channels(current["id_group"])
        index = order.index(row_id)
        if direction:
            target = index + (1 if direction == "down" else -1)
        else:
            target = max(1, min(int(position), len(order))) - 1
        if not 0 <= target < len(order):
            raise HTTPException(409, "Канал уже " + ("последний" if direction == "down" else "первый") + " в своей категории")
        if target == index:
            return {"position": index + 1, "total": len(order)}
        order.insert(target, order.pop(index))
        stamp = int(time())
        self.write_order(current["id_group"], order)
        self.repo.run("UPDATE channels SET last_mod=? WHERE id=?", (stamp, row_id))
        self.audit(admin, "channels", "move", [(current, current | {"sort_order": target + 1})])
        return {"position": target + 1, "total": len(order)}

    def place_channels(self, ids, mode, admin, position=None):
        """Массовое перемещение отмеченных каналов внутри их категорий.

        mode: start — в начало категории, end — в конец, at — блок встаёт на место position,
        а остальные каналы сдвигаются (порядок внутри отмеченных и внутри остальных сохраняется)."""
        if not self.repo.has_sort_order():
            raise HTTPException(409, "Сначала запустите run-miptv-plsort.bat: в базе нет столбца порядка каналов")
        if mode == "at" and not position:
            raise HTTPException(422, "Укажите номер места")
        rows = {}
        for row_id in dict.fromkeys(ids):
            rows[row_id] = self.repo.get("channels", row_id)
        groups = {}
        for row_id, row in rows.items():
            groups.setdefault(row["id_group"], []).append(row_id)
        moved = 0
        for group, picked in groups.items():
            order = self.category_channels(group)
            chosen = [cid for cid in order if cid in picked]
            rest = [cid for cid in order if cid not in picked]
            if mode == "start":
                result = chosen + rest
            elif mode == "end":
                result = rest + chosen
            else:
                index = max(1, min(int(position), len(order))) - 1
                result = rest[:index] + chosen + rest[index:]
            if result == order:
                continue
            self.write_order(group, result)
            stamp = int(time())
            for cid in chosen:
                self.repo.run("UPDATE channels SET last_mod=? WHERE id=?", (stamp, cid))
            moved += len(chosen)
            self.audit(admin, "channels", "move", [(rows[cid], rows[cid] | {"sort_order": result.index(cid) + 1}) for cid in chosen])
        return {"moved": moved, "groups": len(groups)}

    def channel_position(self, row_id):
        current = self.repo.get("channels", row_id)
        order = self.category_channels(current["id_group"])
        return {"position": order.index(row_id) + 1, "total": len(order), "ready": self.repo.has_sort_order()}

    # ---- категории (таблица categories): те же правила, что в PHP-админке оператора ----
    def category_name(self, value):
        name = (value or "").strip()
        if not name or len(name) > 255 or any(ord(c) > 0xffff for c in name):
            raise HTTPException(422, "Введите название длиной до 255 символов")
        return name

    def category_create(self, name, admin):
        name = self.category_name(name)
        rows = self.repo.categories()
        if any(row["name"].casefold() == name.casefold() for row in rows):
            raise HTTPException(409, "Категория с таким названием уже есть")
        used = {row["id"] for row in rows}
        used |= {row["id_group"] for row in self.repo.run("SELECT DISTINCT id_group FROM channels", read=True)}
        for row in self.repo.run("SELECT DISTINCT group_hide FROM users WHERE group_hide NOT IN ('', '0', '*')", read=True):
            used |= {int(part) for part in str(row["group_hide"]).split(",") if part.strip().isdigit()}
        new_id = 1
        while new_id in used:
            new_id += 1
        order = max([row["sort_order"] for row in rows] or [0]) + 1
        self.repo.run("INSERT INTO categories (id, name, sort_order) VALUES (?, ?, ?)", (new_id, name, order))
        self.audit(admin, "categories", "create", [(None, {"id": new_id, "name": name, "sort_order": order})])
        return {"id": new_id, "name": name}

    def category_rename(self, category_id, name, admin):
        name = self.category_name(name)
        rows = self.repo.categories()
        current = next((row for row in rows if row["id"] == category_id), None)
        if not current:
            raise HTTPException(404, "Категория не найдена")
        if any(row["id"] != category_id and row["name"].casefold() == name.casefold() for row in rows):
            raise HTTPException(409, "Категория с таким названием уже есть")
        self.repo.run("UPDATE categories SET name=? WHERE id=?", (name, category_id))
        self.audit(admin, "categories", "update", [(current, current | {"name": name})])
        return {"id": category_id, "name": name}

    def category_delete(self, category_id, admin):
        current = next((row for row in self.repo.categories() if row["id"] == category_id), None)
        if not current:
            raise HTTPException(404, "Категория не найдена")
        count, _ = self.repo.run(
            "DELETE FROM categories WHERE id=? AND NOT EXISTS (SELECT 1 FROM channels WHERE id_group=?)",
            (category_id, category_id))
        if count != 1:
            raise HTTPException(409, "В категории есть каналы. Перенесите их в другую категорию и повторите")
        self.audit(admin, "categories", "delete", [(current, None)])

    def category_reorder(self, order, admin):
        rows = self.repo.categories()
        if sorted(order) != sorted(row["id"] for row in rows):
            raise HTTPException(409, "Список категорий изменился. Обновите страницу")
        before = {row["id"]: row for row in rows}
        changes = []
        for index, category_id in enumerate(order, 1):
            if before[category_id]["sort_order"] != index:
                self.repo.run("UPDATE categories SET sort_order=? WHERE id=?", (index, category_id))
                changes.append((before[category_id], before[category_id] | {"sort_order": index}))
        if changes:
            self.audit(admin, "categories", "reorder", changes)

    def delete(self, table, row_id, confirm, revision, admin):
        before = self.repo.get(table, row_id)
        if confirm != decode(before)[NAMES[table]]:
            raise HTTPException(422, "Введите указанное название или логин точно")
        if not hmac.compare_digest(self.revision(table, before), revision):
            raise HTTPException(409, "Запись изменилась. Обновите данные")
        self.repo.delete(table, before)
        self.audit(admin, table, "disconnect" if table == "session" else "delete", [(before, None)])

    def digest(self, data):
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()
        return hmac.new(self.signing_key, encoded, sha256).hexdigest()

    def revision(self, table, row):
        return self.digest([table, {k: v for k, v in row.items() if k != "request"}])

    def bulk(self, table, spec, admin):
        ids = sorted(set(spec.ids))
        rows = self.repo.select(table, f"id IN ({placeholders(ids)})", ids, limit=len(ids))
        if len(rows) != len(ids):
            raise HTTPException(409, "Одна из записей удалена. Обновите список")
        current = int(time())
        issued = int(spec.token.split(".", 1)[0]) if spec.token else current
        signature = self.digest([issued, admin, spec.model_dump(exclude={"token"}), table,
                                 [self.revision(table, row) for row in rows]])
        token = f"{issued}.{signature}"
        if spec.token and (not 0 <= current - issued <= 300 or not hmac.compare_digest(token, spec.token)):
            raise HTTPException(409, "Данные или срок подтверждения изменились. Снова откройте предпросмотр")
        start = datetime.fromtimestamp(issued, BERLIN).replace(tzinfo=None)
        patches = [(row, self.bulk_values(table, row, spec, start)) for row in rows]
        if not spec.token:
            return {"token": token, "changes": [
                {"id": row["id"], "name": decode(row)[NAMES[table]],
                 "before": {key: decode(row)[key] for key in patch}, "after": decode(patch)}
                for row, patch in patches
            ]}
        if spec.action == "csv":
            out = StringIO()
            writer = csv.DictWriter(out, TABLES["users"])
            writer.writeheader()
            for row in rows:
                writer.writerow({key: csv_cell(value) for key, value in decode(row).items()})
            self.audit(admin, table, "export", [(row, None) for row in rows])
            return {"csv": "\ufeff" + out.getvalue()}
        return {"changed": self.apply(table, patches, admin, spec.action)}

    def bulk_values(self, table, row, spec, start):
        action = spec.action
        if table == "users":
            if action == "extend" and isinstance(spec.value, int) and spec.value in MONTHS:
                base = max(expiry(decode(row)["time"]) or start, start)
                year, zero_month = divmod(base.year * 12 + base.month - 1 + spec.value, 12)
                if year > 9999:
                    raise HTTPException(422, "Дата продления выходит за допустимый диапазон")
                month = zero_month + 1
                end = base.replace(year=year, month=month, day=min(base.day, calendar.monthrange(year, month)[1]))
                return {"time": end.strftime(DATE_FORMAT)}
            if action in {"block", "unblock"}:
                return {"blocked": int(action == "block")}
            if action == "device":
                return {"device": integer(spec.value, "device")}
            if action == "csv":
                return {}
        if table == "channels":
            if action in {"hide", "show"}:
                return {"hide": int(action == "hide")}
            if action == "group" and isinstance(spec.value, dict) and spec.value.keys() == GROUP_FIELDS:
                return fields(table, spec.value)
        raise HTTPException(422, "Недопустимое действие или значение")

    def summary(self):
        current, end = self.status(7)
        count = self.repo.count
        return {
            "users": count("users"), "active": count("users", "blocked=0 AND `time`>?", (current,)),
            "expiring": count("users", "blocked=0 AND `time`>? AND `time`<=?", (current, end)),
            "blocked": count("users", "blocked=1"), "sessions": count("session"),
            "watching": count("users", "blocked=0 AND `time`>? AND id IN (SELECT user_id FROM session)", (current,)),
            "idle": count("users", "blocked=0 AND `time`>? AND id NOT IN (SELECT user_id FROM session WHERE user_id IS NOT NULL)", (current,)),
            "channels": count("channels"), "hidden": count("channels", "hide=1"),
            "top": [{"id": row["id"], "name": html.unescape(row["name"]), "request": row["request"]}
                    for row in self.repo.select("channels", sort="request", desc=True, limit=10)],
        }

    def daily_expirations(self, notify, config, at=None):
        at = now() if at is None else at
        if not self.configured or at.hour != 10 or not all(
            config.get(key) for key in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID")
        ):
            return
        day = at.date().isoformat()
        if self.db.one("SELECT day FROM mlist_notification WHERE day=?", (day,)):
            return
        where = "blocked=0 AND `time`>? AND `time`<=?"
        args = (at.strftime(DATE_FORMAT), (at + timedelta(days=3)).strftime(DATE_FORMAT))
        rows = self.repo.run(f"SELECT login, `time` FROM users WHERE {where} ORDER BY `time`, id", args, read=True)
        with self.db.write() as db:
            issued = db.execute("INSERT OR IGNORE INTO mlist_notification VALUES(?)", (day,)).rowcount
            db.execute("DELETE FROM mlist_notification WHERE day<?", ((at - timedelta(days=30)).date().isoformat(),))
        if not issued or not rows:
            return
        for offset in range(0, len(rows), 60):
            body = "\n".join(f"{row['login'][:29]} · {row['time']}" for row in map(decode, rows[offset:offset + 60]))
            notify("Ключи истекают в ближайшие 3 дня\n" + body)

