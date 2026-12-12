"""Журнал действий: кто из админов что нажал в панели и когда (последние дни).

Пишется автоматически на каждый запрос, который что-то меняет (POST/PUT/PATCH/DELETE) — отдельно в каждом разделе
дописывать ничего не нужно. Тела запросов не сохраняются (там могут быть пароли и ключи): только метка действия, номера
и названия набора/источника/канала, раздел панели, откуда нажали, и результат."""
from __future__ import annotations

import re
from time import time

KEEP_DAYS = 14
SKIP = re.compile(r"^/(pulse|logout|login|admin-message/seen|admin-message/shown|messages/seen|system/speed/test|system/fleet/[^/]+/speed)$")

# (метод или «*», шаблон пути без /api/admin, метка). Первое совпадение выигрывает.
LABELS = [
    ("POST", r"/kit/packs/(\d+)/build", "EPG KIT: собрать набор"),
    ("POST", r"/kit/packs/(\d+)/stop", "EPG KIT: остановить сбор набора"),
    ("POST", r"/kit/batch/build", "EPG KIT: собрать несколько наборов"),
    ("POST", r"/kit/batch/cancel", "EPG KIT: остановить пачку сборов"),
    ("POST", r"/kit/sources/(\d+)/run", "EPG KIT: обновить источник вручную"),
    ("POST", r"/kit/sources/(\d+)/stop", "EPG KIT: остановить источник"),
    ("POST", r"/kit/sources/(\d+)/catalog/scan", "EPG KIT: сканировать каналы сайта"),
    ("POST", r"/kit/sources/(\d+)/catalog/add", "EPG KIT: добавить каналы сайта в набор"),
    ("POST", r"/kit/sources/(\d+)/catalog/accept-rename", "EPG KIT: принять новое имя канала"),
    ("POST", r"/kit/sources/(\d+)/diagnose", "EPG KIT: проверить источник"),
    ("POST", r"/kit/sources/bulk", "EPG KIT: массовое действие с источниками"),
    ("POST", r"/kit/packs/(\d+)/stalker/refresh", "EPG KIT: сверить набор со Stalker"),
    ("POST", r"/kit/packs/(\d+)/pc/(refresh|keep-only)", "EPG KIT: сопоставление с TV Guide ПК"),
    ("POST", r"/kit/packs/(\d+)/channels/bulk", "EPG KIT: массовое действие с каналами набора"),
    ("POST", r"/kit/packs/(\d+)/sources(/bulk)?", "EPG KIT: добавить источник в набор"),
    ("POST", r"/kit/packs/bulk", "EPG KIT: массовое действие с наборами"),
    ("POST", r"/kit/packs/erase", "EPG KIT: стереть передачи наборов"),
    ("POST", r"/kit/packs", "EPG KIT: создать набор"),
    ("PATCH", r"/kit/packs/(\d+)", "EPG KIT: изменить набор (имя, расписание, сдвиг и т. п.)"),
    ("DELETE", r"/kit/packs/(\d+)", "EPG KIT: удалить набор"),
    ("PATCH", r"/kit/sources/(\d+)", "EPG KIT: изменить источник"),
    ("DELETE", r"/kit/sources/(\d+)", "EPG KIT: удалить источник"),
    ("PATCH", r"/kit/channels/(\d+)", "EPG KIT: изменить канал набора (имя, ID, включён)"),
    ("POST", r"/kit/novelties/(add|dismiss)", "EPG KIT: новинки каналов"),
    ("POST", r"/kit/import", "EPG KIT: импорт конфигурации"),
    ("PUT", r"/kit/options", "EPG KIT: общие параметры"),
    ("PUT", r"/kit/schedule", "EPG KIT: расписание автосбора"),
    ("POST", r"/kit/pc/refresh-all", "EPG KIT: сопоставить все с TV Guide ПК"),
    ("POST", r"/kit/stalker/refresh-all", "EPG KIT: проверить ID в Stalker у всех"),
    ("POST", r"/kit/providers(/.*)?", "EPG KIT: скрипты сайтов"),
    ("PUT", r"/kit/providers/.*", "EPG KIT: изменить скрипт сайта"),
    ("POST", r"/extepg/refresh", "EPG: обновить файлы IPTVX / EPG.one вручную"),
    ("PUT", r"/extepg/via", "EPG: сервер для скачивания"),
    ("PUT", r"/extepg/settings", "EPG: параметры IPTVX / EPG.one"),
    ("POST", r"/epgx/run", "EPG для плеера: пересобрать"),
    ("PUT", r"/epgx/.*", "EPG для плеера: изменить настройку"),
    ("POST", r"/epgsite/.*", "EPG для Сталкер портала: действие с источником"),
    ("PUT", r"/epgsite/.*", "EPG для Сталкер портала: изменение"),
    ("POST", r"/epg/rebuild", "EPG: пересобрать файл телепрограммы"),
    ("PUT", r"/system/epg-load/cpu", "Настройки EPG: потолок процессора"),
    ("PUT", r"/system/speed/percent", "Настройки EPG: доля канала"),
    ("PUT", r"/system/proxy", "Настройки EPG: прокси"),
    ("POST", r"/system/proxy/test", "Настройки EPG: проверка прокси"),
    ("POST", r"/channels/(\d+|[^/]+)/control/(\w+)", "Канал: управление эфиром"),
    ("POST", r"/channels/control-all/(\w+)", "Каналы: управление всеми"),
    ("POST", r"/channels/([^/]+)/rename", "Канал: переименован"),
    ("POST", r"/channels/([^/]+)/schedule", "Канал: расписание"),
    ("POST", r"/channels/([^/]+)/pool", "Канал: добавлен фильм в список"),
    ("DELETE", r"/channels/([^/]+)/pool/(\d+)", "Канал: фильм убран из списка"),
    ("POST", r"/channels/([^/]+)/(run|stop|reshuffle|shuffle-list|pin|restore|remove|manual)", "Канал: действие"),
    ("POST", r"/channels/([^/]+)/logo", "Канал: загружен логотип"),
    ("POST", r"/channels", "Каналы: создан канал"),
    ("PUT", r"/channels/([^/]+)", "Канал: изменён"),
    ("PATCH", r"/channels/([^/]+)", "Канал: изменён"),
    ("DELETE", r"/channels/([^/]+)", "Канал: удалён"),
    ("POST", r"/catalog/(scan-all|scan/.*)", "Каталог фильмов: сканирование"),
    ("PUT", r"/catalog/scan-schedule", "Каталог фильмов: расписание сканирования"),
    ("POST", r"/series/.*", "Сериалы: изменение канала из сериалов"),
    ("POST", r"/franchise/.*", "Кинофраншизы: изменение"),
    ("POST", r"/broken/(\d+)/(mark|clear)", "Битые фильмы: пометка"),
    ("POST", r"/errors/ignore", "Сбои: «известная проблема»"),
    ("POST", r"/stalker/.*", "Сталкер: действие"),
    ("PUT", r"/settings", "Настройки панели изменены"),
    ("POST", r"/settings/.*", "Настройки панели: действие"),
    ("POST", r"/password", "Смена пароля админа"),
    ("POST", r"/backups(/.*)?", "Резервные копии"),
    ("POST", r"/subscribers.*", "Абоненты: действие"),
    ("PUT", r"/subscribers/.*", "Абоненты: изменение"),
    ("POST", r"/users.*", "Абоненты плейлистов: действие"),
    ("PUT", r"/users/.*", "Абоненты плейлистов: изменение"),
    ("DELETE", r"/users/.*", "Абоненты плейлистов: удаление"),
    ("POST", r"/notices.*", "Уведомления абонентам"),
    ("POST", r"/admin-message", "Сообщение другому админу"),
]
_COMPILED = [(m, re.compile("^" + p + "$"), label) for m, p, label in LABELS]
VERB = {"POST": "Действие", "PUT": "Изменение", "PATCH": "Изменение", "DELETE": "Удаление"}


def init(db) -> None:
    pass  # таблица создаётся миграцией


def describe(method: str, path: str, kit=None, db=None) -> tuple[str, str]:
    """(метка действия, подробность: названия набора/источника/канала)."""
    label = ""
    for m, rx, text in _COMPILED:
        if m in ("*", method) and rx.match(path):
            label = text
            break
    if not label:
        label = f"{VERB.get(method, method)}: {path}"
    detail = ""
    try:
        pack = re.search(r"/kit/packs/(\d+)", path)
        src = re.search(r"/kit/sources/(\d+)", path)
        chan = re.search(r"^/channels/([^/]+)", path)
        if pack and kit:
            row = kit.store.get_pack(int(pack.group(1)))
            detail = f"набор «{row['title']}»" if row else f"набор №{pack.group(1)}"
        elif src and kit:
            row = kit.store.get_source(int(src.group(1)))
            detail = f"источник «{row.get('name') or row.get('title') or src.group(1)}»" if row else f"источник №{src.group(1)}"
        elif chan and chan.group(1) not in ("bulk", "control-all", "matching", "move-many", "servers", "sync-order") and not chan.group(1).startswith("preset"):
            detail = f"канал {chan.group(1)}"
        control = re.search(r"/control/(\w+)$", path)
        if control:
            detail += (" · " if detail else "") + {"start": "запуск", "stop": "остановка", "restart": "перезапуск"}.get(control.group(1), control.group(1))
    except Exception:  # noqa: BLE001 — подпись не должна ломать запрос
        pass
    return label, detail


def record(db, admin: str, ip: str, method: str, path: str, status: int, page: str, label: str, detail: str) -> None:
    now = int(time())
    with db.write() as conn:
        conn.execute("INSERT INTO admin_log(at,admin,ip,method,path,status,page,label,detail) VALUES(?,?,?,?,?,?,?,?,?)",
                     (now, admin[:60], ip[:60], method, path[:200], status, page[:80], label[:160], detail[:200]))
        if now % 20 == 0:
            conn.execute("DELETE FROM admin_log WHERE at<?", (now - KEEP_DAYS * 86400,))


def listing(db, limit: int = 70, admin: str = "", q: str = "", failed: bool = False) -> list[dict]:
    where, args = [], []
    if admin:
        where.append("admin=?")
        args.append(admin)
    if failed:
        where.append("status>=400")
    if q:
        where.append("(label LIKE ? OR detail LIKE ? OR page LIKE ?)")
        args += [f"%{q}%"] * 3
    sql = "SELECT * FROM admin_log" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
    return db.all(sql, (*args, max(1, min(limit, 200))))
