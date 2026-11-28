from fastapi import APIRouter, HTTPException, Request, Response

from . import applogs, feedback, notices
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
            return {"id": feedback.create(db, row, body, peer(request), auth.get("device") or "")}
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

    @router.post("/logout", status_code=204)
    def logout(request: Request):
        sessions.revoke(session(request))
        return Response(status_code=204)

    return router
