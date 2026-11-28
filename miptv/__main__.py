import argparse
from pathlib import Path
from secrets import token_urlsafe

import uvicorn

from .auth import hash_password, login_key
from .config import Config
from .db import Database
from .server import create_app


def main():
    parser = argparse.ArgumentParser(prog="miptv")
    parser.add_argument("action", choices=["serve", "migrate", "create-admin", "move-channels"])
    parser.add_argument("--login", default="admin")
    parser.add_argument("--server", default="stalker", choices=["operator", "stalker"])
    parser.add_argument("--count", type=int, default=10)
    args = parser.parse_args()
    root = Path("/opt/miptv")
    cfg = Config(root)
    if args.action == "serve":
        options = {}
        cert, key = cfg.get("TLS_CERT"), cfg.get("TLS_KEY")
        if cert or key:
            if not all(Path(p).is_absolute() and Path(p).resolve().is_relative_to(root.resolve()) for p in (cert, key)):
                parser.error("TLS_CERT и TLS_KEY должны указывать на файлы внутри /opt/miptv")
            options = dict(ssl_certfile=cert, ssl_keyfile=key)
        for name in ("FFMPEG", "FFPROBE"):
            configured = cfg.get(name)
            if configured and not Path(configured).resolve().is_relative_to(root.resolve()):
                parser.error(f"{name} должен указывать на файл внутри /opt/miptv")
        import fcntl
        with (root / "work/miptv.lock").open("a") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.error("Экземпляр miptv уже запущен")
            uvicorn.run(create_app(root), host=cfg.get("HOST", "127.0.0.1"), port=int(cfg.get("PORT", "8950")),
                        workers=1, access_log=False, proxy_headers=False, **options)
        return
    db = Database(root / "data/miptv.db")
    if args.action == "move-channels":
        # перенос N запущенных каналов на сервер эфира; панель (если работает) переключит их в течение минуты
        import json
        from .media import worker_ready
        if args.server != "operator" and not worker_ready(cfg, args.server):
            parser.error("Сервер эфира не подключён: нет ключа data/worker/" + args.server)
        rows = db.all("SELECT id,name,rules FROM channels WHERE desired=1 ORDER BY position, id")
        picked = [r for r in rows if json.loads(r["rules"]).get("server", "operator") != args.server][:max(0, args.count)]
        with db.write() as conn:
            for row in picked:
                rules = json.loads(row["rules"])
                rules["server"] = args.server
                conn.execute("UPDATE channels SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False, sort_keys=True), row["id"]))
        (root / "data/hop.json").write_text(json.dumps([r["id"] for r in picked]), encoding="utf-8")
        for row in picked:
            print(f"перенесён: {row['id']} — {row['name']}")
        print(f"Всего: {len(picked)}")
        return
    if args.action == "create-admin":
        name = login_key(args.login)
        if not name or len(name) > 128:
            parser.error("Укажите логин длиной от 1 до 128 символов")
        with db.write() as conn:
            if conn.execute("SELECT 1 FROM admins WHERE login=?", (name,)).fetchone():
                print("Администратор уже существует.")
                return
            password = token_urlsafe(24)
            conn.execute("INSERT INTO admins VALUES(?,?)", (name, hash_password(password)))
        print(f"Логин: {name}\nОдноразовый показ пароля: {password}")


if __name__ == "__main__":
    main()
