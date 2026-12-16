"""Шапка панели: что сейчас обновляется на сервере и кто сейчас в панели (по IP и разделу)."""
from threading import Lock
from time import time

ONLINE_SECONDS = 45  # клиент шлёт «пульс» раз в 5–30 с; дольше — считаем, что ушёл


def clean(value, limit):
    return "".join(ch for ch in str(value or "") if ch.isprintable())[:limit]


class Presence:
    def __init__(self):
        self.lock, self.clients = Lock(), {}
        self.messages: list[dict] = []   # сообщения между админами: {id, from_client, to_prefix, who, text, at, seen_at}
        self.next_id = 1

    def send(self, from_client, to_prefix, who, text):
        """Сообщение человеку, который сейчас в панели. Человек = все открытые вкладки с его IP: сообщение уходит на ВСЕ его вкладки сразу
        и показывается на весь экран; «Прочитал» в любой вкладке закрывает его во всех."""
        now = time()
        with self.lock:
            live = {k: v for k, v in self.clients.items() if now - v["seen"] <= ONLINE_SECONDS * 4}
            target = next((k for k in live if k.startswith(to_prefix)), None)
            if not target:
                return None
            person = live[target].get("person") or target
            tabs = [k for k, v in live.items() if k != from_client and (k == target or (v.get("person") or k) == person)]
            gid = self.next_id
            for tab in tabs:
                self.messages.append({"id": self.next_id, "group": gid, "from": from_client, "to": tab, "who": who, "text": clean(text, 500),
                                      "at": int(now), "shown_at": 0, "seen_at": 0})
                self.next_id += 1
            del self.messages[:-300]
            return gid

    def mark_shown(self, client, msg_id):
        """Вкладка показала сообщение на экране (доставлено)."""
        with self.lock:
            for m in self.messages:
                if m["id"] == msg_id and m["to"] == client and not m["shown_at"]:
                    m["shown_at"] = int(time())

    def mark_seen(self, client, msg_id):
        """«Прочитал» нажато в одной вкладке — сообщение закрывается во всех вкладках этого человека."""
        with self.lock:
            now = int(time())
            mine = next((m for m in self.messages if m["id"] == msg_id and m["to"] == client), None)
            if not mine:
                return
            for m in self.messages:
                if m["group"] == mine["group"] and not m["seen_at"]:
                    m["seen_at"] = now
                    m["closed_by"] = client if m is mine else m.get("closed_by", "")
                    m["shown_at"] = m["shown_at"] or now

    def mailbox(self, client):
        """(мне пришло и ещё не прочитано, мои отправленные за последние 10 минут со статусом по каждому сообщению)."""
        now = time()
        with self.lock:
            inbox = [dict(m) for m in self.messages if m["to"] == client and not m["seen_at"]]
            groups: dict[int, dict] = {}
            for m in self.messages:
                if m["from"] != client or now - m["at"] >= 600:
                    continue
                g = groups.setdefault(m["group"], {"id": m["group"], "text": m["text"], "at": m["at"], "tabs": 0, "shown": 0, "seen_at": 0})
                g["tabs"] += 1
                g["shown"] += 1 if m["shown_at"] else 0
                g["seen_at"] = max(g["seen_at"], m["seen_at"])
        return inbox, list(groups.values())[-5:]

    def beat(self, client, ip, page, title, hidden, browser=""):
        now = time()
        with self.lock:
            row = self.clients.setdefault(client, {"since": now})
            row.update(ip=ip, page=page, title=title, hidden=bool(hidden), seen=now, person=browser or client)
            for key in [k for k, v in self.clients.items() if now - v["seen"] > ONLINE_SECONDS * 4]:
                del self.clients[key]
            return self.snapshot(client, now)

    def snapshot(self, me, now=None):
        """Кто в панели. Один человек = один браузер: все его вкладки сливаются в одну строку («вкладок: N»)."""
        now = now or time()
        live = [(k, v) for k, v in self.clients.items() if now - v["seen"] <= ONLINE_SECONDS]
        my_person = self.clients.get(me, {}).get("person") or me
        people: dict[str, dict] = {}
        for k, v in sorted(live, key=lambda kv: (kv[0] != me, kv[1]["hidden"], -kv[1]["seen"])):
            who = v.get("person") or k      # один человек = один браузер (общий код в localStorage): все его вкладки — одна строка
            row = people.get(who)
            if row:
                row["tabs"] += 1
                row["hidden"] = row["hidden"] and v["hidden"]
                row["since"] = min(row["since"], int(v["since"]))
                continue
            people[who] = {"client": k[:6], "me": k == me, "ip": v["ip"], "page": v["page"], "title": v["title"], "hidden": v["hidden"],
                           "since": int(v["since"]), "idle": int(now - v["seen"]), "tabs": 1}
        return sorted(people.values(), key=lambda r: (not r["me"], r["since"]))


def busy(services):
    """Список того, что прямо сейчас обновляется (каждый источник опрашивается отдельно, сбой одного не мешает остальным)."""
    out = []

    pages = {"catalog": "#catalog", "epgx": "#epg/epgx", "extepg": "#epg/iptvx", "epg": "#epg", "kit": "#epg/kit",
             "stalker-all": "#epg/stalker", "epg-player": "#epg/epgx", "epgimport": "#epg/settings", "auto": "#epg/settings", "speed": "#server"}

    def add(kind, title, detail="", percent=None, hint=""):
        out.append({"kind": kind, "title": title, "detail": detail, "percent": percent, "page": pages.get(kind, ""), "hint": hint})

    def attempt(fn):
        try:
            fn()
        except Exception:  # noqa: BLE001 — индикатор не должен ронять панель
            pass

    def catalog():
        st = services.scanner.status()
        if st.get("status") == "running":
            mode = {"new": "только новые", "full": "всё заново", "check": "проверка пригодности"}.get(st.get("mode"), st.get("mode") or "")
            add("catalog", "Каталог фильмов", f"{mode}: просмотрено {st.get('visited', 0)}, страниц {st.get('pages', 0)}")

    def epgx():
        e = services.epgx
        if e.running:
            info = e.progress_info
            add("epgx", "EPG для плеера: " + (info["name"] if info else e.progress or "нарезка"), info["phase"] if info else "", info["percent"] if info else None)

    def extepg():
        if services.extepg.running:
            add("extepg", "EPG: скачивание IPTVX / EPG.one", services.extepg.progress)

    def own():
        e = services.epg
        if e.running:
            spent = int(time() - e.started) if e.started else 0
            total = max(services.epg.total, 1)
            add("epg", "Общий EPG панели", f"файлов {services.epg.done} из {services.epg.total} · идёт {spent} с" if services.epg.total else "идёт пересборка",
                100 * services.epg.done / total if services.epg.total else None,
                "Это EPG наших собственных каналов (расписание на 14 суток: общий файл и файл каждого канала). Пересобирается при смене каналов/расписания и после сбоев; работает в фоне с низким приоритетом. Открыть раздел «EPG».")

    def kit():
        k = services.kit
        batch, scan = dict(k._batch), dict(k._scan)
        if batch.get("running"):
            add("kit", "EPG KIT: сборка наборов", f"{batch.get('done', 0)} из {batch.get('total', 0)}", 100 * batch.get("done", 0) / max(batch.get("total", 1), 1))
        if scan.get("running"):
            add("kit", "EPG KIT: проверка ID у всех", f"{scan.get('done', 0)} из {scan.get('total', 0)}", 100 * scan.get("done", 0) / max(scan.get("total", 1), 1))
        active = k.active_packs()
        if active and not batch.get("running"):
            names = []
            for pid in active[:4]:
                try:
                    names.append((k.store.get_pack(pid) or {}).get("title") or f"№{pid}")
                except Exception:  # noqa: BLE001
                    names.append(f"№{pid}")
            add("kit", "EPG KIT: идёт сборка набора", ", ".join(names) + (f" и ещё {len(active) - 4}" if len(active) > 4 else ""),
                hint="Набор EPG KIT собирается с сайтов-источников по каналам (с паузами между запросами). Открыть раздел «EPG KIT» — там у набора виден процент.")

    def stalkerall():
        a = getattr(getattr(services, "stalker", None), "epgall", None)
        if a is not None and a.running:
            add("stalker-all", "EPG сталкер портала отдельно", "сборка из базы Stalker (раз в 3 часа, в фоне)",
                hint="Читает программу из базы портала за неделю назад и до 14 суток вперёд, собирает один xml.gz и нарезает в EPG-центре. Тяжёлая работа с низким приоритетом.")

    def player():
        pl = getattr(services, "playerlist", None)
        if pl is not None and pl.running:
            add("epg-player", "EPG Player", pl.phase or "сборка единого списка каналов",
                hint="Сопоставляет каналы IPTVX и Stalker и собирает общий файл программы (из Stalker, где его нет — из IPTVX). Идёт с низким приоритетом.")

    def epgimport():
        state = getattr(getattr(services, "epgimport", None), "state", None) or {}
        if state.get("status") == "running":
            add("epgimport", "Импорт EPG", state.get("message", ""))

    def autos():
        running = getattr(services.autoupdate, "running", None) if hasattr(services, "autoupdate") else None
        if running:
            add("auto", "Автообновление EPG каналов", f"каналов: {len(running)}")

    def speed():
        for sid, box in services.fleet.speed.items():
            if box["running"]:
                add("speed", "Замер скорости сервера", sid)

    for fn in (catalog, epgx, extepg, own, kit, stalkerall, player, epgimport, autos, speed):
        attempt(fn)
    return out
