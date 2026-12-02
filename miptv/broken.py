"""Вечный журнал сбоев и список битых фильмов.

Журнал каналов (channel_log) хранит только 72 часа, и причину ночных сбоев потом было не восстановить. Здесь каждый сбой
записывается в таблицу incidents на 180 дней, а фильм, который падает повторно (на одном и том же месте, после пропуска, не
принимается мультиплексором), попадает в bad_films с причиной. Такой фильм не ставится в новые расписания и убирается из очереди:
иначе канал по 6 минут подряд повторяет заведомо битый фильм, а расписание (EPG) уезжает от эфира.
"""
import logging
from time import time

LOG = logging.getLogger(__name__)
KEEP_SECONDS = 180 * 86400
WINDOW = 7 * 86400
RESTART_WINDOW = 180      # секунд после «панель перезапущена»: обрывы в это время вызваны перезапуском, а не файлом
SAME_PLACE = 4            # минут: сбои в пределах такого разброса считаются «на одном и том же месте»

KINDS = {
    "stall": "завис поток",
    "stall_skip": "пропущен: поток завис",
    "ffmpeg": "сбой чтения (ffmpeg)",
    "ffmpeg_skip": "пропущен: сбой чтения",
    "cut": "поток оборвался",
    "mux_reject": "не принимается в эфир",
    "source": "не открывается / несовместим",
    "mux": "упал мультиплексор",
    "restart": "панель перезапущена",
}
# сбои, по которым судят о самом фильме; «mux» (общий обрыв) и «source» при временной недоступности портала сюда не входят
FILM_KINDS = ("stall", "stall_skip", "ffmpeg", "ffmpeg_skip", "cut", "mux_reject", "source")
HARD = ("stall_skip", "ffmpeg_skip", "mux_reject")


def restarts(db, since):
    """Времена перезапусков панели с момента since (с запасом: обрыв может случиться через минуту после перезапуска)."""
    return [r["at"] for r in db.all("SELECT at FROM incidents WHERE kind='restart' AND at>? ORDER BY at", (since - RESTART_WINDOW,))]


def caused(times, at):
    """True, если обрыв в момент at случился в первые минуты после перезапуска панели."""
    return any(0 <= at - t <= RESTART_WINDOW for t in times)


def record(db, channel, film, kind, minute=None, code=None, detail="", now=None):
    """Записывает сбой фильма и при необходимости заносит фильм в список битых. Никогда не бросает исключение."""
    now = time() if now is None else now
    try:
        film_id, title = film.get("film_id"), film.get("title") or ""
        with db.write() as conn:
            conn.execute("INSERT INTO incidents(at,channel,film_id,title,kind,minute,code,detail) VALUES(?,?,?,?,?,?,?,?)",
                         (now, channel, film_id, title, kind, minute, code, (detail or "")[:400]))
            conn.execute("DELETE FROM incidents WHERE at<?", (now - KEEP_SECONDS,))
            recent = conn.execute("SELECT 1 FROM incidents WHERE kind='restart' AND at>? AND at<=?",
                                  (now - RESTART_WINDOW, now)).fetchone()
            # сразу после перезапуска панели обрывы вызваны перезапуском — фильм виноватым не считаем
            if film_id is not None and kind in FILM_KINDS and not recent and kind != "restart":
                judge(conn, film_id, title, now)
    except Exception as exc:  # журнал не должен ронять эфир
        LOG.warning("Запись сбоя не удалась (%s)", type(exc).__name__)


def judge(conn, film_id, title, now):
    row = conn.execute("SELECT status,cleared_at FROM bad_films WHERE film_id=?", (film_id,)).fetchone()
    if row and row["status"] == "manual":
        return
    since = max(now - WINDOW, row["cleared_at"] or 0 if row else 0)
    events = conn.execute(
        "SELECT kind,minute,at FROM incidents WHERE film_id=? AND at>? AND kind IN (%s) ORDER BY at" % ",".join("?" * len(FILM_KINDS)),
        (film_id, since, *FILM_KINDS)).fetchall()
    reason = verdict(events)
    if not reason:
        return
    kind, minute, text = reason
    if row:
        conn.execute("UPDATE bad_films SET last_at=?, incidents=?, kind=?, reason=?, minute=?, status='bad', title=? WHERE film_id=?",
                     (now, len(events), kind, text, minute, title, film_id))
    else:
        conn.execute("INSERT INTO bad_films(film_id,title,first_at,last_at,incidents,kind,reason,minute) VALUES(?,?,?,?,?,?,?,?)",
                     (film_id, title, events[0]["at"], now, len(events), kind, text, minute))


def verdict(events):
    """(вид, минута, причина) если по сбоям видно, что виноват сам фильм; иначе None."""
    if not events:
        return None
    hard = [e for e in events if e["kind"] in HARD]
    minutes = sorted(e["minute"] for e in events if e["minute"] is not None)
    # три сбоя и более рядом по времени фильма — файл бьётся в одном месте
    for m in minutes:
        near = [x for x in minutes if abs(x - m) <= SAME_PLACE]
        if len(near) >= 3:
            return ("place", m, f"падает на {m}-й минуте: {len(near)} сбоя(-ев) за неделю — повреждён файл или участок на «Сталкере»")
    reject = [e for e in events if e["kind"] == "mux_reject"]
    if reject:
        return ("mux_reject", None, "мультиплексор не принимает фильм сразу после старта — несовместимые дорожки или битое начало файла")
    skipped = [e for e in events if e["kind"] in ("stall_skip", "ffmpeg_skip")]
    if skipped:
        text = "пропущен после повторных попыток: " + ("поток зависал" if skipped[-1]["kind"] == "stall_skip" else "ffmpeg не мог дочитать файл")
        return (skipped[-1]["kind"], skipped[-1]["minute"], text)
    if sum(1 for e in events if e["kind"] == "source") >= 2:
        return ("source", None, "дважды не открылся или признан несовместимым")
    if len(events) >= 5:
        return ("many", None, f"{len(events)} сбоев за неделю в разных местах")
    return None


def bad_ids(db):
    """Фильмы, исключённые из расписаний (для планировщика)."""
    return {r["film_id"] for r in db.all("SELECT film_id FROM bad_films WHERE status IN ('bad','manual')")}


def listing(db):
    now = time()
    rows = db.all("SELECT * FROM bad_films ORDER BY (status='cleared'), last_at DESC")
    for row in rows:
        row["last"] = db.all("SELECT at,channel,kind,minute,code,detail FROM incidents WHERE film_id=? ORDER BY at DESC LIMIT 6", (row["film_id"],))
        for item in row["last"]:
            item["kind_title"] = KINDS.get(item["kind"], item["kind"])
        film = db.one("SELECT missing,suitable FROM films WHERE id=?", (row["film_id"],))
        row["gone"] = bool(film and film["missing"])
    return {"films": rows, "now": now}


def clear(db, film_id, now=None):
    """Вернуть фильм в эфир: сбои до этого момента больше не считаются."""
    now = time() if now is None else now
    with db.write() as conn:
        conn.execute("UPDATE bad_films SET status='cleared', cleared_at=? WHERE film_id=?", (now, film_id))


def mark(db, film_id, now=None):
    """Пометить фильм битым вручную (например, замечен при просмотре)."""
    now = time() if now is None else now
    with db.write() as conn:
        film = conn.execute("SELECT title FROM films WHERE id=?", (film_id,)).fetchone()
        if not film:
            raise KeyError(film_id)
        conn.execute("""INSERT INTO bad_films(film_id,title,first_at,last_at,incidents,kind,reason,status) VALUES(?,?,?,?,0,'manual','помечен вручную','manual')
                        ON CONFLICT(film_id) DO UPDATE SET status='manual', last_at=excluded.last_at, kind='manual', reason='помечен вручную'""",
                     (film_id, film["title"], now, now))
