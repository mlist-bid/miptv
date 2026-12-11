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
        """Сообщение человеку, который сейчас в панели (по короткому коду вкладки). Показывается у него на весь экран."""
        now = time()
        with self.lock:
            target = next((k for k in self.clients if k.startswith(to_prefix) and now - self.clients[k]["seen"] <= ONLINE_SECONDS * 4), None)
            if not target:
                return None
            msg = {"id": self.next_id, "from": from_client, "to": target, "who": who, "text": clean(text, 500), "at": int(now), "seen_at": 0}
            self.next_id += 1
            self.messages.append(msg)
            del self.messages[:-100]
            return msg["id"]

    def mark_seen(self, client, msg_id):
        with self.lock:
            for m in self.messages:
                if m["id"] == msg_id and m["to"] == client and not m["seen_at"]:
                    m["seen_at"] = int(time())

    def mailbox(self, client):
        """(мне пришло и ещё не прочитано, мои отправленные за последние 10 минут со статусом)."""
        now = time()
        with self.lock:
            inbox = [dict(m) for m in self.messages if m["to"] == client and not m["seen_at"]]
            sent = [{"id": m["id"], "text": m["text"], "at": m["at"], "seen_at": m["seen_at"]} for m in self.messages
                    if m["from"] == client and now - m["at"] < 600]
        return inbox, sent[-5:]

    def beat(self, client, ip, page, title, hidden):
        now = time()
        with self.lock:
            row = self.clients.setdefault(client, {"since": now})
            row.update(ip=ip, page=page, title=title, hidden=bool(hidden), seen=now)
            for key in [k for k, v in self.clients.items() if now - v["seen"] > ONLINE_SECONDS * 4]:
                del self.clients[key]
            return self.snapshot(client, now)

    def snapshot(self, me, now=None):
        now = now or time()
        rows = [{"client": k[:6], "me": k == me, "ip": v["ip"], "page": v["page"], "title": v["title"], "hidden": v["hidden"],
                 "since": int(v["since"]), "idle": int(now - v["seen"])} for k, v in self.clients.items() if now - v["seen"] <= ONLINE_SECONDS]
        return sorted(rows, key=lambda r: (not r["me"], r["since"]))


def busy(services):
    """Список того, что прямо сейчас обновляется (каждый источник опрашивается отдельно, сбой одного не мешает остальным)."""
    out = []

    def add(kind, title, detail="", percent=None):
        out.append({"kind": kind, "title": title, "detail": detail, "percent": percent})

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
        if services.epg.pending and services.epg.pending.is_alive():
            add("epg", "Общий EPG панели", "пересборка поставлена в очередь")

    def kit():
        k = services.kit
        batch, scan = dict(k._batch), dict(k._scan)
        if batch.get("running"):
            add("kit", "EPG KIT: сборка наборов", f"{batch.get('done', 0)} из {batch.get('total', 0)}", 100 * batch.get("done", 0) / max(batch.get("total", 1), 1))
        if scan.get("running"):
            add("kit", "EPG KIT: проверка ID у всех", f"{scan.get('done', 0)} из {scan.get('total', 0)}", 100 * scan.get("done", 0) / max(scan.get("total", 1), 1))
        active = k.active_packs()
        if active and not batch.get("running"):
            add("kit", "EPG KIT: идёт сборка набора", f"наборов: {len(active)}")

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

    for fn in (catalog, epgx, extepg, own, kit, epgimport, autos, speed):
        attempt(fn)
    return out
