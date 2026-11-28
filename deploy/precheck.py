"""Проверка новой версии ДО установки (запускается из miptv-update.sh, пока старая панель работает).

Новый код распакован в отдельную папку; база копируется во временную папку и мигрирует там.
Каналы НЕ запускаются (lifespan не выполняется). Портал Stalker — только чтение.
Код возврата 0 — можно ставить, иначе обновление прерывается и старая панель продолжает работать.
"""
import shutil
import sys
import tempfile
from pathlib import Path

new_code, live_root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(new_code))
problems = []


def check(name, ok, detail=""):
    print(("  ✔ " if ok else "  ✘ ") + name + (f" — {detail}" if detail else ""))
    if not ok:
        problems.append(name)


from fastapi.testclient import TestClient  # noqa: E402
import miptv  # noqa: E402
from miptv.server import create_app, Services  # noqa: E402
from miptv.admin import STATIC  # noqa: E402

print("версия нового кода:", miptv.__version__, "из", miptv.__file__)
check("код взят из новой папки", Path(miptv.__file__).resolve().is_relative_to(new_code))
tmp = Path(tempfile.mkdtemp(prefix="miptv-precheck-"))
try:
    (tmp / "data").mkdir()
    shutil.copy2(live_root / ".env", tmp / ".env")
    for name in ("miptv.db", "stalker-stats.json"):
        if (live_root / "data" / name).exists():
            shutil.copy2(live_root / "data" / name, tmp / "data" / name)
    services = Services(tmp)
    check("миграции базы на копии", True, "версия схемы " + str(services.db.one("PRAGMA user_version")["user_version"]))
    app = create_app(tmp, services=services)
    client = TestClient(app)          # без «with»: lifespan не запускается, каналы не стартуют
    health = client.get("/api/health").json()
    check("/api/health", health.get("version") == miptv.__version__, str(health))
    with services.db.write() as db:      # временный админ только в КОПИИ базы
        db.execute("INSERT OR REPLACE INTO admins VALUES('precheck','x')")
    token, _, csrf = services.sessions.issue("admin", "precheck", 600, "x")
    client.cookies.set("miptv_admin", token)
    page = client.get("/admin/")
    check("/admin/ открывается", page.status_code == 200 and "app.js" in page.text)
    import re
    for asset in sorted(set(re.findall(r"/admin/static/([\w.]+)", page.text)) | {p.name for p in STATIC.glob("*.js")}):
        response = client.get("/admin/static/" + asset)
        check("файл " + asset, response.status_code == 200, f"код {response.status_code}")
    for name in sorted(p.name for p in STATIC.glob("*.js")):
        source = (STATIC / name).read_text(encoding="utf-8")
        for names, module in re.findall(r"import \{([^}]*)\} from '\./([\w.]+)'", source, re.S):
            target = (STATIC / module).read_text(encoding="utf-8") if (STATIC / module).exists() else ""
            exported = set(re.findall(r"export (?:async )?(?:function|const|let|class) (\w+)", target))
            missing = [n.strip() for n in names.split(",") if n.strip() and n.strip() not in exported]
            check(f"импорты {name} ← {module}", not missing, ", ".join(missing))
    for path in ("/api/admin/channels", "/api/admin/catalog/info", "/api/admin/system", "/api/admin/stalker/status", "/api/admin/servers"):
        response = client.get(path)
        check(path, response.status_code == 200, f"код {response.status_code}")
    status = client.get("/api/admin/stalker/status").json()
    if status.get("db"):
        for path in ("/api/admin/stalker/overview", "/api/admin/stalker/tariffs", "/api/admin/stalker/packages",
                     "/api/admin/stalker/genres", "/api/admin/stalker/channels?limit=5", "/api/admin/stalker/users?scope=kino&limit=3",
                     "/api/admin/stalker/users?q=Djan", "/api/admin/stalker/users/new", "/api/admin/stalker/vclub",
                     "/api/admin/stalker/server", "/api/admin/stalker/ops", "/api/admin/stalker/popular?days=7",
                     "/api/admin/stalker/kino-stats?days=7", "/api/admin/stalker/epg", "/api/admin/stalker/news",
                     "/api/admin/stalker/users?scope=all&limit=3", "/api/admin/stalker/packages/6/detail",
                     "/api/admin/stalker/channels/9523"):
            response = client.get(path)
            check("Сталкер (только чтение) " + path, response.status_code == 200, f"код {response.status_code} {response.text[:160]}")
        overview = client.get("/api/admin/stalker/overview").json()
        print("  онлайн сейчас:", overview.get("totals", {}).get("online"), "· всего:", overview.get("totals", {}).get("total"))
    else:
        print("  портал Stalker в настройках не подключён — его проверки пропущены")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("ИТОГ ПРОВЕРКИ:", "ВСЁ В ПОРЯДКЕ" if not problems else "ОШИБКИ: " + "; ".join(problems))
sys.exit(1 if problems else 0)
