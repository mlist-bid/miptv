from fastapi import APIRouter, HTTPException, Request, Response

from . import applogs, favorites, feedback, notices
from .auth import Login, login_key, peer, verify_password


def app_router(services):
    router = APIRouter(prefix="/api/app")
    db, sessions, subscribers = services.db, services.sessions, services.subscribers

    def session(request):
        kind, _, token = request.headers.get("Authorization", "").partition(" ")
        return sessions.get("app", token if kind.casefold() == "bearer" else None)

    @router.post("/login")
    def login(body: Login, request: Request):
        name = login_key(body.login)
        sessions.app_limit.check(peer(request), name)
        row = db.one("SELECT * FROM subscribers WHERE login=?", (name,))
        hashed = row["password_hash"] if row else sessions.dummy_hash
        if not verify_password(hashed, body.password) or not row:
            raise HTTPException(401, "Неверный логин или пароль")
        subscribers.authorize(row)
        seconds = 3600 * int(services.config.get("SESSION_HOURS"))
        token, expires, _ = sessions.issue("app", row["id"], seconds, hashed, body.device)
        return {"token": token, "token_type": "Bearer", "expires_at": expires}

    @router.get("/config")
    def config(request: Request):
        auth = session(request)
        row = db.one("SELECT * FROM subscribers WHERE id=?", (auth["owner"],))
        linked = subscribers.authorize(row)
        try:
            return subscribers.config_for(row, linked)
        except LookupError:
            raise HTTPException(401, "Войдите заново") from None

    @router.get("/notices")
    def app_notices(request: Request, lang: str = "ru"):
        auth = session(request)
        row = db.one("SELECT * FROM subscribers WHERE id=?", (auth["owner"],))
        if not row:
            raise HTTPException(401, "Войдите заново")
        return notices.pending(db, row, lang)

    @router.post("/notices/{notice_id}/read", status_code=204)
    def read_notice(notice_id: int, request: Request):
        notices.mark_read(db, session(request)["owner"], notice_id)
        return Response(status_code=204)

    @router.post("/feedback", status_code=201)
    def send_feedback(body: feedback.FeedbackInput, request: Request):
        """Сообщение оператору из приложения (проблема с каналом/фильмом, пожелание)."""
        auth = session(request)
        row = db.one("SELECT * FROM subscribers WHERE id=?", (auth["owner"],))
        if not row:
            raise HTTPException(401, "Войдите заново")
        try:
            log_id = None
            if body.log.strip() and body.kind in feedback.PROBLEMS:
                # журнал приходит вместе с сообщением о проблеме; если журналов за сутки слишком много — сообщение всё равно сохраняем
                try:
                    log_id = applogs.create(db, row, applogs.LogInput(report=body.log, version=body.version), peer(request), auth.get("device") or "")
                except OverflowError:
                    log_id = None
            return {"id": feedback.create(db, row, body, peer(request), auth.get("device") or "", log_id)}
        except LookupError as exc:
            raise HTTPException(422, str(exc)) from None
        except OverflowError as exc:
            raise HTTPException(429, str(exc)) from None

    @router.post("/logs", status_code=201)
    def send_log(body: applogs.LogInput, request: Request):
        """Журнал ошибок из приложения («Отправить оператору»)."""
        auth = session(request)
        row = db.one("SELECT * FROM subscribers WHERE id=?", (auth["owner"],))
        if not row:
            raise HTTPException(401, "Войдите заново")
        try:
            return {"id": applogs.create(db, row, body, peer(request), auth.get("device") or "")}
        except OverflowError as exc:
            raise HTTPException(429, str(exc)) from None

    @router.get("/favorites")
    def get_favorites(request: Request):
        """Избранное этого логина (все списки)."""
        return favorites.listing(db, session(request)["owner"])

    @router.put("/favorites/{rec_id}")
    def put_favorite(rec_id: str, body: favorites.FavoriteInput, request: Request):
        """Сохраняет список. 409 — на другом устройстве список уже менялся: в ответе текущая запись."""
        owner = session(request)["owner"]
        if not (1 <= len(rec_id) <= 64) or not rec_id.replace("_", "").isalnum():
            raise HTTPException(422, "Неверный ключ списка")
        try:
            return {"rev": favorites.put(db, owner, rec_id, body)}
        except LookupError:
            current = next((r for r in favorites.listing(db, owner) if r["id"] == rec_id), None)
            return Response(content=__import__("json").dumps({"detail": "Список изменён на другом устройстве", "current": current}, ensure_ascii=False),
                            status_code=409, media_type="application/json")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/logout", status_code=204)
    def logout(request: Request):
        sessions.revoke(session(request))
        return Response(status_code=204)

    return router
