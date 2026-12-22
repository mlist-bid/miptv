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
    "load": "перегрузка сервера (что грузило — в описании)",
    "slow_start": "не стартовал за минуту (тяжёлый файл)",
    "end": "оборвался в самом конце — досмотрен",
    "short": "файл короче заявленного — досмотрен",
}
END_MINUTES = 3           # сбой в последние минуты фильма — он по сути досмотрен: бракованным файл не считаем
SESSION_GAP = 2 * 3600    # сбои с промежутком меньше — один и тот же показ фильма (повторные попытки подряд)
# сбои, по которым судят о самом фильме; «mux» (общий обрыв) и «source» при временной недоступности портала сюда не входят
FILM_KINDS = ("slow_start", "stall", "stall_skip", "ffmpeg", "ffmpeg_skip", "cut", "mux_reject", "source")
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
    total = duration_minutes(conn, film_id)
    if total:  # сбои в последние минуты фильма (старые записи, до исправления) — не вина файла
        events = [e for e in events if e["minute"] is None or e["minute"] < total - END_MINUTES]
    reason = verdict(events)
    if not reason:
        if row and row["status"] == "bad":
            conn.execute("UPDATE bad_films SET status='cleared', cleared_at=?, reason=? WHERE film_id=?",
                         (now, "возвращён автоматически: сбои были в конце фильма или единичные, файл рабочий", film_id))
        return
    kind, minute, text = reason
    if row:
        conn.execute("UPDATE bad_films SET last_at=?, incidents=?, kind=?, reason=?, minute=?, status='bad', title=? WHERE film_id=?",
                     (now, len(events), kind, text, minute, title, film_id))
    else:
        conn.execute("INSERT INTO bad_films(film_id,title,first_at,last_at,incidents,kind,reason,minute) VALUES(?,?,?,?,?,?,?,?)",
                     (film_id, title, events[0]["at"], now, len(events), kind, text, minute))


def duration_minutes(conn, film_id):
    """Длительность фильма в минутах по данным проверки (None, если неизвестна)."""
    try:
        import json
        row = conn.execute("SELECT media FROM films WHERE id=?", (film_id,)).fetchone()
        minutes = float(json.loads(row["media"]).get("duration") or 0) / 60 if row and row["media"] else 0
        return minutes or None
    except (ValueError, TypeError, KeyError):
        return None


def sessions(events):
    """Сколько отдельных показов было у фильма: сбои подряд с паузой меньше SESSION_GAP — один показ."""
    count, last = 0, None
    for e in events:
        if last is None or e["at"] - last > SESSION_GAP:
            count += 1
        last = e["at"]
    return count


def recheck(db, now=None):
    """Пересмотр красного списка по текущим правилам: фильмы, у которых сбои были лишь в конце или единичные, возвращаются в эфир."""
    now = time() if now is None else now
    freed = 0
    with db.write() as conn:
        for row in conn.execute("SELECT film_id,title FROM bad_films WHERE status='bad'").fetchall():
            judge(conn, row["film_id"], row["title"], now)
        freed = conn.execute("SELECT COUNT(*) AS n FROM bad_films WHERE status='cleared' AND cleared_at=?", (now,)).fetchone()["n"]
    return freed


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
    if sum(1 for e in events if e["kind"] == "slow_start") >= 2:
        return ("slow_start", None, "не стартует за минуту: файл слишком большой или хранилище отдаёт его медленно")
    reject = [e for e in events if e["kind"] == "mux_reject"]
    if reject:
        return ("mux_reject", None, "мультиплексор не принимает фильм вскоре после старта — несовместимые дорожки или битое начало файла")
    skipped = [e for e in events if e["kind"] in ("stall_skip", "ffmpeg_skip")]
    if skipped:
        text = "пропущен после повторных попыток: " + ("поток зависал" if skipped[-1]["kind"] == "stall_skip" else "ffmpeg не мог дочитать файл")
        return (skipped[-1]["kind"], skipped[-1]["minute"], text)
    if sum(1 for e in events if e["kind"] == "source") >= 2:
        return ("source", None, "дважды не открылся или признан несовместимым")
    if len(events) >= 5 and sessions(events) >= 2:
        return ("many", None, f"{len(events)} сбоев в разных местах за {sessions(events)} разных показа(-ов) — файл или источник нестабилен")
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
        film = db.one("SELECT missing,suitable,media FROM films WHERE id=?", (row["film_id"],))
        row["gone"] = bool(film and film["missing"])
        row["duration_min"] = None
        try:
            import json
            row["duration_min"] = round(float(json.loads(film["media"]).get("duration") or 0) / 60) or None if film and film["media"] else None
        except (ValueError, TypeError):
            pass
        row["advice"] = advice(row)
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


def advice(row):
    """Что делать с фильмом из красного списка — по виду сбоя и по тому, что написал ffmpeg."""
    kind, last = row.get("kind"), row.get("last") or []
    text = " ".join((i.get("detail") or "") for i in last).lower()
    codes = {i.get("code") for i in last}
    if row.get("gone"):
        return "Фильма уже нет на «Сталкере» — его можно просто удалить из каналов, эфир он не ломает."
    if "404" in text or "not found" in text:
        return "Файл удалён или переименован на хранилище: пересканируйте каталог (Кинозалы → Сканировать), ссылка обновится или фильм уберётся сам."
    if kind == "slow_start":
        return "Файл слишком тяжёлый для быстрого старта: сожмите его (H.264, битрейт поменьше) или перекодируйте в H.264 + AAC и замените на «Сталкере»."
    if kind == "mux_reject":
        return "Эфир не принимает дорожки файла: перекодируйте фильм в H.264 + AAC (стерео) и замените файл на «Сталкере»."
    if kind == "source":
        return "Фильм не открывается через портал: проверьте его на «Сталкере» (карточка и воспроизведение); при отсутствии ссылки — пересканируйте каталог."
    if kind == "place":
        where = f"на {row['minute']}-й минуте" if row.get("minute") else "в начале"
        if row.get("minute") is not None and row["minute"] <= 3:
            return "Фильм не стартует за минуту (тяжёлый файл или медленное хранилище): сожмите/перекодируйте его в H.264 + AAC с меньшим битрейтом и замените на «Сталкере»."
        return f"Файл бьётся {where}: участок повреждён. Перекодируйте фильм (ffmpeg -i файл -c:v libx264 -c:a aac) и замените на «Сталкере»; временно можно оставить в красном списке."
    if kind == "many":
        extra = " Код 183 в журнале — битый кусок звука: перекодируйте звуковую дорожку в AAC." if 183 in codes else ""
        return "Фильм обрывается в разных местах в разные дни: либо нестабилен источник/хранилище, либо файл. Перекодируйте и замените файл; если сбои у многих фильмов сразу — смотрите раздел «Связь и нагрузка»." + extra
    if kind in ("stall_skip", "ffmpeg_skip"):
        return "Поток встал или ffmpeg вышел с ошибкой после повторных попыток: перекодируйте фильм (H.264 + AAC) или замените файл. Если это одиночный случай — «Вернуть в эфир»."
    return "Нажмите «Вернуть в эфир», чтобы проверить заново; если снова упадёт — перекодируйте или замените файл."
