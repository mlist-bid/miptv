"""Абонент приложения MIP Player ↔ его логины в Stalker и ключ в базе плейлистов.

Оператор создаёт абонента приложения (логин+пароль, срок), затем кнопками:
- «Создать логин Stalker» — 1…5 логинов портала (по числу приставок): логин mipplayer…, пароль = логин,
  MAC 4D:49:50, серийный номер и ID устройства сразу; тариф по выбору (по умолчанию Plan_1); срок = срок абонента;
- «Создать плейлист» — ключ в базе плейлистов с лимитом подключений, заметка «MIP Player».
Срок и включение абонента приложения при сохранении переносятся на его логины Stalker и плейлист.
"""
from datetime import date, datetime, timedelta
import json
import re
import secrets
from time import time

from fastapi import HTTPException

from .subscribers import derive_identity
from . import mlist

ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
UNLIMITED = "2099-12-31 23:59:59"   # дата не указана = бессрочно (в базе плейлистов срок обязателен)


class Linking:
    def __init__(self, db, config, subscribers, stalker, playlists):
        self.db, self.config, self.subscribers, self.stalker, self.playlists = db, config, subscribers, stalker, playlists

    def subscriber(self, subscriber_id):
        row = self.db.one("SELECT * FROM subscribers WHERE id=?", (subscriber_id,))
        if not row:
            raise HTTPException(404, "Абонент приложения не найден")
        return row

    def end_date(self, row):
        return row["expires"] or None

    def logins(self, subscriber_id):
        return self.db.all("SELECT * FROM subscriber_stalker WHERE subscriber_id=? ORDER BY created", (subscriber_id,))

    def info(self, subscriber_id):
        row = self.subscriber(subscriber_id)
        links = self.logins(subscriber_id)
        if links and self.stalker.configured:
            try:
                ids = [l["stalker_id"] for l in links]
                marks = ",".join(["%s"] * len(ids))
                live = {r["id"]: r for r in self.stalker.db.all(
                    f"SELECT id, login, mac, status, tariff_plan_id, expire_billing_date, "
                    f"(keep_alive > NOW() - INTERVAL 240 SECOND) online FROM users WHERE id IN ({marks})", ids)}
                plans = {p["id"]: p["name"] for p in self.stalker.db.all("SELECT id, name FROM tariff_plan")}
                for link in links:
                    found = live.get(link["stalker_id"])
                    link["exists"] = bool(found)
                    if found:
                        link.update(tariff=plans.get(found["tariff_plan_id"], "—"), blocked=found["status"] == 1,
                                    expires=found["expire_billing_date"], online=bool(found["online"]))
            except HTTPException as error:
                for link in links:
                    link["error"] = error.detail
        playlist = None
        if row["mlist_user_id"] and self.playlists.configured:
            try:
                found = mlist.decode(self.playlists.repo.get("users", row["mlist_user_id"]))
                playlist = {"id": found["id"], "login": found["login"], "key": found["key"], "time": found["time"],
                            "device": found["device"], "blocked": found["blocked"], "note": found["note"]}
            except HTTPException:
                playlist = {"id": row["mlist_user_id"], "missing": True}
        return {"stalker": links, "playlist": playlist, "stalker_ready": self.stalker.configured,
                "playlist_ready": self.playlists.configured}

    def default_tariff(self):
        """Тариф по умолчанию для абонентов приложения — выбирается в «Абонентах приложения» (настройка APP_DEFAULT_TARIFF),
        портал Stalker при этом не меняется. Не выбран — тариф по умолчанию самого портала (Plan_1)."""
        value = self.config.get("APP_DEFAULT_TARIFF")
        return int(value) if value and value.isdigit() else self.stalker.default_plan()

    def draft(self):
        """Заготовка нового абонента: логин = пароль (8 цифр), логин Stalker mipplayer… (= пароль), свободный MAC 4D:49:50
        с серийным номером и ID, адреса портала и плейлиста, тариф и число подключений по умолчанию."""
        login = self.subscribers.free_app_login()
        out = {"login": login, "password": login, "portal_url": self.config.get("PORTAL_URL"),
               "playlist_base": self.playlists.public_url + "/pl/", "connections": int(self.config.get("APP_PLAYLIST_CONNECTIONS") or 3),
               "stalker_ready": self.stalker.configured, "playlist_ready": self.playlists.configured, "tariff": None}
        if self.playlists.configured:
            out.update({"playlist_login": self.free_playlist_login(), "playlist_key": self.playlists.key()})
        if self.stalker.configured:
            from .stalker import MIP_PREFIX
            mac = self.stalker.free_mac(MIP_PREFIX)
            out.update({"portal_login": self.free_login(), "tariff": self.default_tariff(), **derive_identity(mac)})
        return out

    def create_stalker(self, admin, subscriber_id, tariff=None, count=1, login=None, mac=None, devices=None):
        """devices — устройства, заранее показанные в форме: [{login, mac, tariff}]; иначе count логинов подбираются сами."""
        devices = [d for d in (devices or []) if d]
        if devices:
            count = len(devices)
        elif login or mac:
            devices = [{"login": login, "mac": mac}]
        row = self.subscriber(subscriber_id)
        if not self.stalker.configured:
            raise HTTPException(503, "Портал Stalker не подключён")
        existing = len(self.logins(subscriber_id))
        if existing + count > 5:
            raise HTTPException(409, f"У абонента уже {existing} логинов Stalker; всего можно до 5")
        tariff = tariff or self.default_tariff()
        created = []
        for index in range(count):
            wanted = devices[index] if index < len(devices) else {}
            login_now = wanted.get("login") or self.free_login()
            result = self.stalker.create_user(admin, {
                "login": login_now, "password": login_now, "mac": wanted.get("mac"), "name": row["login"][:64],
                "tariff": wanted.get("tariff") or tariff,
                "end_date": self.end_date(row), "blocked": not row["active"],
                "comment": f"абонент приложения «{row['login']}» · приставка {existing + index + 1}"}, kind="mip")
            ids = result["identity"]
            with self.db.write() as db:
                db.execute("INSERT INTO subscriber_stalker(subscriber_id, stalker_id, login, mac, created) VALUES(?,?,?,?,?)",
                           (subscriber_id, result["id"], login_now, ids["mac"], time()))
            created.append({"login": login_now, "password": login_now, "mac": ids["mac"], "serial": ids["serial_number"],
                            "device_id": ids["device_id"], "device_id2": ids["device_id2"]})
        # первый логин Stalker становится устройством приложения (MAC/серийный/ID — те же, что записаны в портале)
        current = self.subscribers.identity(row)
        if not current.get("mac") or existing == 0:
            first = created[0]
            identity = {"portal_login": first["login"], **{k: first[k] for k in ("mac", "serial", "device_id", "device_id2")}}
            self.set_identity(row, identity, "both" if row["access"] in {"playlist", "both"} else "portal")
        return {"created": created}

    def free_login(self):
        for _ in range(20):
            login = "mipplayer" + "".join(secrets.choice(ALPHABET) for _ in range(13))
            if not self.stalker.db.value("SELECT COUNT(*) FROM users WHERE login=%s", (login,)):
                return login
        raise HTTPException(500, "Не удалось подобрать логин Stalker")

    def set_identity(self, row, identity, access):
        from uuid import uuid4
        key = "SUBSCRIBER_" + uuid4().hex.upper()
        with self.config.lock:
            self.config.write_env({key: json.dumps(identity, ensure_ascii=False)})
            with self.db.write() as db:
                db.execute("UPDATE subscribers SET identity_ref=?, access=? WHERE id=?", (key, access, row["id"]))
            if row.get("identity_ref"):
                try:
                    self.config.write_env({row["identity_ref"]: ""})
                except OSError:
                    pass

    def remove_stalker(self, admin, subscriber_id, stalker_id):
        link = self.db.one("SELECT * FROM subscriber_stalker WHERE subscriber_id=? AND stalker_id=?", (subscriber_id, stalker_id))
        if not link:
            raise HTTPException(404, "Логин Stalker не привязан к этому абоненту")
        try:
            self.stalker.delete_user(admin, stalker_id)
        except HTTPException as error:
            if error.status_code != 404:
                raise
        with self.db.write() as db:
            db.execute("DELETE FROM subscriber_stalker WHERE subscriber_id=? AND stalker_id=?", (subscriber_id, stalker_id))
        row = self.subscriber(subscriber_id)
        if self.subscribers.identity(row).get("mac") == link["mac"]:
            rest = self.logins(subscriber_id)
            if rest:
                ids = derive_identity(rest[0]["mac"])
                self.set_identity(row, {"portal_login": rest[0]["login"], **ids}, row["access"])
        return {"ok": True}

    def free_playlist_login(self):
        """Логин абонента плейлиста: miptv + 8 цифр (так в базе плейлистов видно, что он из панели)."""
        for _ in range(20):
            login = "miptv" + "".join(secrets.choice("0123456789") for _ in range(8))
            if not self.playlists.repo.count("users", "login=?", (login,)):
                return login
        raise HTTPException(409, "Не удалось подобрать логин плейлиста")

    def create_playlist(self, admin, subscriber_id, connections=None, login=None, key=None):
        row = self.subscriber(subscriber_id)
        if not self.playlists.configured:
            raise HTTPException(503, "База плейлистов не подключена")
        if row["mlist_user_id"]:
            raise HTTPException(409, "У абонента уже есть плейлист")
        if login and self.playlists.repo.count("users", "login=?", (login,)):
            raise HTTPException(409, f"Логин плейлиста «{login}» уже занят — нажмите «Перегенерировать»")
        if key and self.playlists.repo.count("users", "`key`=?", (key,)):
            raise HTTPException(409, "Такой ключ плейлиста уже есть — нажмите «Перегенерировать»")
        login = login or self.free_playlist_login()
        end = self.end_date(row)
        until = (end + " 23:59:59") if end else UNLIMITED
        connections = connections or int(self.config.get("APP_PLAYLIST_CONNECTIONS") or 3)
        note = f"MIP Player · абонент приложения «{row['login']}» · создано в панели MIP {datetime.now():%d.%m.%Y}"
        created = self.playlists.create("users", {"login": login, "key": key or self.playlists.key(), "time": until,
                                                  "device": connections, "note": note[:250],
                                                  "blocked": 0 if row["active"] else 1}, admin)
        access = "both" if row["access"] in {"portal", "both"} and self.subscribers.identity(row).get("mac") else "playlist"
        with self.db.write() as db:
            db.execute("UPDATE subscribers SET mlist_user_id=?, access=? WHERE id=?", (created["id"], access, subscriber_id))
        return {"playlist": {"id": created["id"], "login": created["login"], "key": created["key"], "time": created["time"],
                             "device": created["device"]}}

    def sync(self, admin, subscriber_id):
        """После сохранения абонента приложения: срок и включение → его логины Stalker и плейлист."""
        row = self.subscriber(subscriber_id)
        notes = []
        for link in self.logins(subscriber_id):
            try:
                # дата не указана = бессрочно: срок в портале снимается
                data = {"blocked": not row["active"], "end_date": row["expires"] or None}
                self.stalker.update_user(admin, link["stalker_id"], data)
                notes.append(f"Stalker {link['login']}: обновлён")
            except HTTPException as error:
                notes.append(f"Stalker {link['login']}: {error.detail}")
        if row["mlist_user_id"] and self.playlists.configured:
            try:
                before = self.playlists.repo.get("users", row["mlist_user_id"])
                if not row["expires"] and not str(mlist.decode(before).get("note") or "").startswith("MIP Player"):
                    # чужой (выбранный из базы) плейлист без даты у абонента — его срок не трогаем
                    return notes
                until = row["expires"] + " 23:59:59" if row["expires"] else UNLIMITED
                values = mlist.fields("users", {"time": until, "blocked": 0 if row["active"] else 1})
                self.playlists.apply("users", [(before, values)], admin, "update")
                notes.append("плейлист: срок обновлён" if row["expires"] else "плейлист: бессрочно")
            except HTTPException as error:
                notes.append("плейлист: " + str(error.detail))
        return notes
