from datetime import date, datetime
from hashlib import md5, sha256
import json
import re
import secrets
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from typing import Literal

from fastapi import HTTPException

from .auth import hash_password, login_key
from . import mlist

MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
IDENTITY_FIELDS = ("portal_login", "mac", "serial", "device_id", "device_id2")


MAC_PREFIX = "59:41:49"


def derive_identity(mac):
    """Серийный номер и device id по MAC — тот же алгоритм, что в плеере (проверено на реальном устройстве)."""
    mac = mac.upper()
    serial = md5(mac.encode()).hexdigest().upper()[:13]
    return {"mac": mac, "serial": serial, "device_id": sha256(mac.encode()).hexdigest().upper(),
            "device_id2": sha256(serial.encode()).hexdigest().upper()}


def mac_for_login(login, bump=0):
    """Постоянный «сложный» MAC по логину: оператору не нужно вписывать MAC вручную."""
    digest = sha256(f"miptv-mac:{login_key(login)}:{bump}".encode()).digest()
    return MAC_PREFIX + ":" + digest[:3].hex(":").upper()


class SubscriberInput(BaseModel):
    login: str = Field(min_length=1, max_length=128)
    access: Literal["portal", "playlist", "both"]
    expires: date | None = None
    active: bool = True
    notes: str = Field(default="", max_length=4000)
    portal_login: str = Field(default="", max_length=128)
    mac: str = Field(default="", max_length=17)
    serial: str = Field(default="", max_length=128)
    device_id: str = Field(default="", max_length=128)
    device_id2: str = Field(default="", max_length=128)
    reset_password: bool = False
    password: str = Field(default="", max_length=128)
    mlist_user_id: int | None = Field(default=None, gt=0)
    create_playlist: bool = False   # плейлист создаётся сразу после сохранения (кнопкой/галочкой «Сразу создать плейлист»)


def access_error(row, zone):
    if not row or not row["active"]:
        return "Учётная запись отключена. Обратитесь к оператору"
    if row["expires"] and date.fromisoformat(row["expires"]) < datetime.now(zone).date():
        return "Срок доступа истёк. Обратитесь к оператору"
    return None


class Subscribers:
    def __init__(self, database, config, playlists=None):
        self.db, self.config, self.playlists = database, config, playlists
        self.zone = ZoneInfo(config.get("TIMEZONE", "Europe/Berlin"))

    def linked(self, row):
        if not row or row["access"] == "portal" or not row.get("mlist_user_id"):
            return None
        try:
            return mlist.decode(self.playlists.repo.get("users", row["mlist_user_id"]))
        except HTTPException as error:
            if error.status_code == 404:
                raise HTTPException(403, "Доступ к плейлисту отключён. Обратитесь к оператору") from None
            raise

    def authorize(self, row):
        linked = self.linked(row) if row and row["active"] else None
        error = access_error(row if linked is None else row | {"expires": None}, self.zone)
        if linked:
            end = mlist.expiry(linked["time"])
            if linked["blocked"]:
                error = "Доступ к плейлисту заблокирован. Обратитесь к оператору"
            elif not end or end <= mlist.now():
                error = "Срок доступа к плейлисту истёк. Обратитесь к оператору"
        if error:
            raise HTTPException(403, error)
        return linked

    def identity(self, row, include_login=True):
        with self.config.lock:
            key = row.get("identity_ref") if row else None
            identity = json.loads(self.config.env.get(key) or "{}") if key else {}
        fields = IDENTITY_FIELDS if include_login else IDENTITY_FIELDS[1:]
        return {name: identity.get(name) or None for name in fields}

    def taken_macs(self, exclude=None):
        rows = self.db.all("SELECT id,identity_ref FROM subscribers WHERE id IS NOT ?", (exclude,))
        service = self.config.json("SERVICE_DEVICES", [])
        return {self.identity(row)["mac"] for row in rows} | {d["mac"].upper() for d in service}

    def free_app_login(self):
        """Логин приложения = пароль: 8 случайных цифр, не занятых другим абонентом."""
        for _ in range(50):
            login = str(secrets.randbelow(90_000_000) + 10_000_000)
            if not self.db.one("SELECT 1 FROM subscribers WHERE login=?", (login,)):
                return login
        raise ValueError("Не удалось подобрать свободный логин")

    def suggest(self):
        with self.config.lock:
            taken = self.taken_macs()
            for _ in range(128):
                mac = MAC_PREFIX + ":" + secrets.token_bytes(3).hex(":").upper()
                if mac not in taken:
                    return derive_identity(mac)
        raise ValueError("Не удалось подобрать свободный MAC")

    def save(self, payload, subscriber_id=None):
        login = login_key(payload.login)
        if not re.fullmatch(r"[\w.@+-]{1,128}", login):
            raise ValueError("Логин может содержать буквы, цифры и знаки . @ + - _")
        identity = {name: getattr(payload, name).strip() for name in IDENTITY_FIELDS}
        if payload.access != "playlist":
            identity["portal_login"] = identity["portal_login"] or login
            if not identity["mac"]:
                taken = self.taken_macs(subscriber_id)
                old_mac = self.identity(self.db.one("SELECT * FROM subscribers WHERE id=?", (subscriber_id,)))["mac"] \
                    if subscriber_id else None
                for bump in range(64):
                    candidate = mac_for_login(login, bump)
                    if candidate == old_mac or candidate not in taken:
                        identity["mac"] = candidate
                        break
        identity["mac"] = identity["mac"].upper()
        if identity["mac"] and MAC.fullmatch(identity["mac"]):
            derived = derive_identity(identity["mac"])
            for name in ("serial", "device_id", "device_id2"):
                identity[name] = identity[name] or derived[name]
        if payload.access != "playlist" and not all(identity.values()):
            raise ValueError("Заполните логин Stalker, MAC, серийный номер и оба ID")
        if identity["mac"] and not MAC.fullmatch(identity["mac"]):
            raise ValueError("Некорректный MAC")
        if payload.password and not 6 <= len(payload.password) <= 128:
            raise ValueError("Пароль абонента: от 6 символов")
        password = (payload.password or secrets.token_urlsafe(18)) if subscriber_id is None or payload.reset_password or payload.password else None
        password_hash = hash_password(password) if password else None
        with self.config.lock:
            old = self.db.one("SELECT * FROM subscribers WHERE id=?", (subscriber_id,)) if subscriber_id else None
            if subscriber_id and not old:
                raise LookupError("Абонент не найден")
            linked_id = None
            if payload.access != "portal":
                linked_id = payload.mlist_user_id
                if "mlist_user_id" not in payload.model_fields_set and old:
                    linked_id = old["mlist_user_id"]
                if linked_id:
                    self.playlists.repo.get("users", linked_id)
                elif self.playlists and self.playlists.configured and not payload.create_playlist:
                    raise ValueError("Выберите абонента в базе плейлистов")
            if identity["mac"] and identity["mac"] in self.taken_macs(subscriber_id):
                raise ValueError("Этот MAC уже используется")
            if self.db.one("SELECT 1 FROM subscribers WHERE login=? AND id IS NOT ?", (login, subscriber_id)):
                raise ValueError("Этот логин уже используется")
            subscriber_id = subscriber_id or uuid4().hex
            key = "SUBSCRIBER_" + uuid4().hex.upper()
            self.config.write_env({key: json.dumps(identity, ensure_ascii=False)})
            expires = payload.expires.isoformat() if payload.expires else None
            try:
                with self.db.write() as db:
                    values = (login, password_hash or old["password_hash"], payload.access,
                              expires, payload.active, payload.notes, key, linked_id)
                    if old:
                        db.execute(
                            """UPDATE subscribers SET login=?,password_hash=?,access=?,expires=?,active=?,
                               notes=?,identity_ref=?,mlist_user_id=? WHERE id=?""", (*values, subscriber_id),
                        )
                        db.execute("DELETE FROM sessions WHERE kind='app' AND owner=?", (subscriber_id,))
                    else:
                        db.execute(
                            """INSERT INTO subscribers(login,password_hash,access,expires,active,notes,identity_ref,mlist_user_id,id)
                               VALUES(?,?,?,?,?,?,?,?,?)""", (*values, subscriber_id),
                        )
            except BaseException:
                self.config.write_env({key: ""})
                raise
            if old and old["identity_ref"]:
                try:
                    self.config.write_env({old["identity_ref"]: ""})
                except OSError:
                    # A stale value has no surviving database reference.
                    pass
        return {"id": subscriber_id, "login": login, "password": password}

    def list(self):
        with self.config.lock:
            rows = self.db.all("SELECT id,login,access,expires,active,notes,identity_ref,mlist_user_id FROM subscribers ORDER BY login")
            return [{**{k: v for k, v in row.items() if k != "identity_ref"}, **self.identity(row)} for row in rows]

    def config_for(self, row, linked=None):
        with self.config.lock:
            current = self.db.one("SELECT * FROM subscribers WHERE id=?", (row["id"],))
            if not current or current != row:
                raise LookupError("Настройки абонента изменились")
            portal = row["access"] in {"portal", "both"}
            playlist = row["access"] in {"playlist", "both"}
            playlist_url = self.playlists.link(linked) if linked else self.config.get("PLAYLIST_URL") or None
            return {
                "login": row["login"], "access": row["access"],
                "expires": linked["time"][:10] if linked else row["expires"],
                "portal_url": self.config.get("PORTAL_URL") or None if portal else None,
                "playlist_url": playlist_url if playlist else None,
                **self.identity(row if portal else None, include_login=True),
                "epg_url": self.config.get("EPG_URL", "/epg.xml"),
                "payment_message": self.config.get("PAYMENT_MESSAGE"),
                "update_version": self.config.get("UPDATE_VERSION") or None,
                "update_url": self.config.get("UPDATE_URL") or None,
            }
