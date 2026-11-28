from collections import OrderedDict
from hashlib import sha256
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock
from time import monotonic, time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

HASHER = PasswordHasher()
CPU = BoundedSemaphore(4)


class Login(BaseModel):
    login: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)
    device: str | None = Field(default=None, max_length=128)


def hash_password(password):
    with CPU:
        return HASHER.hash(password)


def verify_password(hashed, password):
    try:
        with CPU:
            return HASHER.verify(hashed, password)
    except (InvalidHashError, VerificationError):
        return False


def digest(token):
    return sha256(token.encode()).hexdigest()


def peer(request: Request):
    return request.client.host if request.client else ""


def login_key(name):
    return name.strip().casefold()


class Limiter:
    def __init__(self, window=300, max_keys=12000):
        self.window, self.max_keys = window, max_keys
        self.buckets = OrderedDict()
        self.lock = Lock()

    def check(self, ip, login):
        keys = (((0, ip), 20), ((1, login), 5))
        now = monotonic()
        with self.lock:
            while self.buckets and next(iter(self.buckets.values()))[0] <= now:
                self.buckets.popitem(last=False)
            for key, limit in keys:
                if key in self.buckets and self.buckets[key][1] >= limit:
                    raise HTTPException(429, "Слишком много попыток входа. Повторите позже",
                                        headers={"Retry-After": str(self.window)})
            if len(self.buckets) + sum(key not in self.buckets for key, _ in keys) > self.max_keys:
                raise HTTPException(429, "Слишком много попыток входа. Повторите позже")
            for key, _ in keys:
                expires, count = self.buckets.get(key, (now + self.window, 0))
                self.buckets[key] = (expires, count + 1)


class Sessions:
    def __init__(self, database):
        self.db = database
        self.dummy_hash = hash_password(token_urlsafe())
        self.admin_limit, self.app_limit = Limiter(), Limiter()

    def issue(self, kind, owner, seconds, expected_hash, device=None):
        token = token_urlsafe(32)
        csrf = token_urlsafe(32) if kind == "admin" else None
        expires = time() + seconds
        with self.db.write() as db:
            # Close the race with concurrent password changes and token revocation.
            table, key = ("admins", "login") if kind == "admin" else ("subscribers", "id")
            row = db.execute(f"SELECT password_hash FROM {table} WHERE {key}=?", (owner,)).fetchone()
            if not row or row["password_hash"] != expected_hash:
                raise HTTPException(401, "Учётные данные изменились. Войдите заново")
            db.execute("DELETE FROM sessions WHERE expires<=?", (time(),))
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?)",
                       (digest(token), kind, owner, expires, csrf, device))
        return token, expires, csrf

    def get(self, kind, token):
        if not token or len(token) > 128:
            raise HTTPException(401, "Войдите в систему")
        row = self.db.one("SELECT * FROM sessions WHERE kind=? AND digest=? AND expires>?",
                          (kind, digest(token), time()))
        if not row:
            raise HTTPException(401, "Сессия недействительна или истекла")
        return row

    def revoke(self, session):
        with self.db.write() as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (session["digest"],))
