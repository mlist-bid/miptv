"""Queries against the existing MyISAM schema. This module never runs DDL."""
from contextlib import contextmanager
from queue import Empty, LifoQueue
from threading import BoundedSemaphore

from fastapi import HTTPException

DB_KEYS = ("MLIST_DB_HOST", "MLIST_DB_USER", "MLIST_DB_PASSWORD", "MLIST_DB_NAME")
TABLES = {
    "users": ("id", "data_reg", "login", "fio", "key", "time", "device", "email", "telegram", "note",
              "blocked", "geo_block", "group_hide", "DelDeviceOne"),
    "channels": ("id", "name", "url", "id_group", "hd", "adult", "catchup", "catchup_source",
                 "catchup_days", "arc_time", "enable_tv_archive", "tvg_id", "tvg_logo", "group_logo",
                 "hide", "geo_block", "request", "add_date", "last_mod", "hide_group", "sort_order"),
    "portals": ("id", "name", "name_file", "s", "e", "url"),
    "categories": ("id", "name", "sort_order"),
    "session": ("id", "user_id", "login", "session_id", "ip", "channel", "country", "agent"),
}
SEARCH = {
    "users": ("login", "fio", "key", "email", "telegram", "note"),
    "channels": ("name", "tvg_id"),
    "portals": ("name", "name_file"),
    "session": ("login", "ip", "channel", "country", "agent"),
}


def ident(name):
    return "`" + name + "`"


def identifiers(names):
    return ", ".join(map(ident, names))


def placeholders(values):
    return ", ".join("?" for _ in values)


class MariaPool:
    def __init__(self, config):
        self.settings = [config.env.get(key) for key in DB_KEYS]
        self.configured = all(self.settings)
        self.slots = BoundedSemaphore(3)
        self.idle = LifoQueue(3)
        self.closed = False

    @contextmanager
    def connection(self):
        if not self.configured:
            raise HTTPException(503, "База плейлистов не подключена")
        if not self.slots.acquire(timeout=3):
            raise HTTPException(503, "База плейлистов занята")
        connection = None
        try:
            import pymysql

            try:
                connection = self.idle.get_nowait()
            except Empty:
                pass
            if connection is not None:
                try:
                    connection.ping(reconnect=False)
                except pymysql.MySQLError:
                    connection.close()
                    connection = None
            if connection is None:
                host, user, password, database = self.settings
                connection = pymysql.connect(
                    host=host, user=user, password=password, database=database,
                    charset="utf8mb3", init_command="SET NAMES utf8", autocommit=True,
                    connect_timeout=3, read_timeout=4, write_timeout=4,
                    cursorclass=pymysql.cursors.DictCursor,
                )
            yield connection
        except HTTPException:
            raise
        except Exception:
            if connection is not None:
                connection.close()
                connection = None
            raise HTTPException(503, "Ошибка базы плейлистов. Обновите данные перед повтором") from None
        finally:
            if connection is not None:
                if self.closed:
                    connection.close()
                else:
                    self.idle.put_nowait(connection)
            self.slots.release()

    def close(self):
        self.closed = True
        while True:
            try:
                self.idle.get_nowait().close()
            except Empty:
                return


class Repository:
    def __init__(self, connection, sqlite=False, readonly=lambda: False):
        self.connection = connection
        self.sqlite = sqlite
        self.readonly = readonly
        self._sorted = False

    def has_sort_order(self):
        """Есть ли в channels столбец sort_order (его добавляет скрипт run-miptv-plsort.bat)."""
        if not self._sorted:
            try:
                self.run("SELECT sort_order FROM channels LIMIT 1", read=True)
                self._sorted = True
            except HTTPException:
                raise
            except Exception:
                return False
        return self._sorted

    def has_playlist_order(self):
        """Есть ли в channels столбец playlist_order — по нему плейлист оператора (plist.php) сортирует каналы внутри категории."""
        if getattr(self, "_porder", None) is None:
            try:
                self.run("SELECT playlist_order FROM channels LIMIT 1", read=True)
                self._porder = True
            except HTTPException:
                raise
            except Exception:
                return False
        return self._porder

    def run(self, sql, args=(), *, read=False):
        # MLIST_READONLY=1: база старой админки только читается (первый запуск на сервере оператора).
        if not read and self.readonly():
            raise HTTPException(403, "Режим «только просмотр»: изменения в базе плейлистов выключены")
        if not read and not sql.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ")):
            raise HTTPException(500, "Недопустимый запрос к базе плейлистов")
        with self.connection() as db:
            cursor = db.cursor()
            try:
                cursor.execute(sql if self.sqlite else sql.replace("?", "%s"), tuple(args))
                if read:
                    return [dict(row) for row in cursor.fetchall()]
                return cursor.rowcount, cursor.lastrowid
            finally:
                cursor.close()

    PLAYLIST_ORDER = ("(SELECT sort_order FROM categories WHERE id=channels.id_group), "
                      "(SELECT name FROM categories WHERE id=channels.id_group), id_group, ")

    def select(self, table, where="1=1", args=(), *, sort="id", desc=False, limit=50, offset=0):
        if table == "channels" and sort == "playlist":
            # как в плейлисте у абонентов: категории по порядку, внутри — свой порядок, затем по названию
            order = self.PLAYLIST_ORDER + ("playlist_order IS NULL, playlist_order, " if self.has_playlist_order() else "") \
                + ("sort_order, " if self.has_sort_order() else "") + "name"
        else:
            order = ident(sort) + (" DESC" if desc else " ASC")
        rows = self.run(
            f"SELECT * FROM {ident(table)} WHERE {where} ORDER BY {order}, id LIMIT ? OFFSET ?",
            (*args, limit, offset), read=True,
        )
        if table == "channels" and rows:
            names = {row["id"]: row["name"] for row in self.categories()}
            for row in rows:
                row["group_name"] = names.get(row["id_group"], "Без категории")
        return rows

    def categories(self):
        return self.run("SELECT id, name, sort_order FROM categories ORDER BY sort_order, name, id", read=True)

    def get(self, table, row_id):
        rows = self.select(table, "id=?", (row_id,), limit=1)
        if not rows:
            raise HTTPException(404, "Запись не найдена")
        return rows[0]

    def count(self, table, where="1=1", args=()):
        return self.run(f"SELECT COUNT(*) AS n FROM {ident(table)} WHERE {where}", args, read=True)[0]["n"]

    def groups(self):
        return self.run(
            "SELECT c.id AS id_group, c.name AS group_name, c.sort_order, COUNT(ch.id) AS n "
            "FROM categories c LEFT JOIN channels ch ON ch.id_group=c.id "
            "GROUP BY c.id, c.name, c.sort_order ORDER BY c.sort_order, c.name, c.id", read=True,
        )

    def insert(self, table, values):
        columns = identifiers(values)
        params = placeholders(values)
        if table == "users":
            result = self.run(
                f"INSERT INTO users ({columns}) SELECT {params} "
                "WHERE NOT EXISTS (SELECT 1 FROM users WHERE login=? OR `key`=?)",
                (*values.values(), values["login"], values["key"]),
            )
        else:
            result = self.run(f"INSERT INTO {ident(table)} ({columns}) VALUES ({params})", values.values())
        if result[0] != 1:
            raise HTTPException(409, "Логин или ключ уже используется")
        return result[1]

    def snapshot(self, table, row):
        clauses = []
        args = []
        for name in TABLES[table]:
            if name == "request" or name not in row:
                continue
            column = ident(name)
            value = row[name]
            if value is None:
                clauses.append(f"{column} IS NULL")
            else:
                if isinstance(value, str):
                    column = f"{column} COLLATE BINARY" if self.sqlite else f"BINARY {column}"
                clauses.append(f"{column}=?")
                args.append(value)
        return "(" + " AND ".join(clauses) + ")", args

    def update(self, table, changes):
        """Apply the proposed batch only if every captured row still matches."""
        wanted = list(changes[0][1])
        matches = [self.snapshot(table, before) for before, _ in changes]
        values, assignments = [], []
        for key in wanted:
            distinct = {after[key] for _, after in changes}
            if len(distinct) == 1:
                assignments.append(f"{ident(key)}=?")
                values.append(distinct.pop())
            else:
                cases = []
                for before, after in changes:
                    cases.append("WHEN ? THEN ?")
                    values.extend((before["id"], after[key]))
                assignments.append(f"{ident(key)}=CASE id {' '.join(cases)} ELSE {ident(key)} END")

        where = " OR ".join(condition for condition, _ in matches)
        snapshot_args = [value for _, args in matches for value in args]
        sql = f"UPDATE {ident(table)} SET {', '.join(assignments)} WHERE ({where})"
        values.extend(snapshot_args)
        if len(changes) > 1:
            sql += (f" AND (SELECT COUNT(*) FROM (SELECT id FROM {ident(table)} "
                    f"WHERE {where} LIMIT 51) AS captured)=?")
            values.extend((*snapshot_args, len(changes)))
        if table == "users" and ("login" in wanted or "key" in wanted):
            before, after = changes[0]
            sql += " AND NOT EXISTS (SELECT 1 FROM users AS other WHERE other.id<>? AND (other.login=? OR other.`key`=?))"
            values.extend((before["id"], after.get("login", before["login"]), after.get("key", before["key"])))
        count, _ = self.run(sql, values)
        if count != len(changes):
            raise HTTPException(409, "Записи изменились или логин либо ключ уже используется. Обновите данные")

    def delete(self, table, row):
        where, args = self.snapshot(table, row)
        count, _ = self.run(f"DELETE FROM {ident(table)} WHERE {where}", args)
        if count != 1:
            raise HTTPException(409, "Запись изменилась. Обновите данные")

