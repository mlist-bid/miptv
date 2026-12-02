import json
import random
from time import time

LEGACY_CATEGORY = "Мировое кино"
FUTURE = 15 * 24 * 3600  # планируем на 15 суток вперёд: EPG отдаётся на 14 дней
HISTORY = 24 * 3600
DEFAULT_SECONDS = 90 * 60
QUEUE_LIMIT = 2000


class QueueError(ValueError):
    pass


def rows(db, channel):
    return db.execute(
        """SELECT s.*,f.title,f.year,f.cmd,f.missing,f.suitable,f.media,
                  (SELECT group_concat(g.name, ', ') FROM film_genres fg
                   JOIN genres g ON g.id=fg.genre_id WHERE fg.film_id=f.id) AS genres
           FROM schedule s JOIN films f ON f.id=s.film_id
           WHERE s.channel=? AND s.state='queued' ORDER BY s.position,s.id""",
        (channel,),
    ).fetchall()


def reflow(db, channel, now):
    end = db.execute("SELECT MAX(ends) FROM schedule WHERE channel=? AND state='playing'", (channel,)).fetchone()[0]
    cursor = max(now, end or now)
    for i, row in enumerate(rows(db, channel), 1):
        # Фильм, прерванный перезапуском, продолжится с того места: его начало остаётся прежним, конец не сдвигается.
        resume = min(row["resume"] or 0, max(0, row["seconds"] - 1)) if i == 1 else 0
        begin = cursor - resume
        end_at = begin + row["seconds"]
        db.execute("UPDATE schedule SET position=?,starts=?,ends=? WHERE id=?", (i, begin, end_at, row["id"]))
        cursor = end_at
    return cursor


MOVED_TO_END = 1_000_000   # место в channel_films от этого числа — фильм поставлен «в конец списка» вручную


class Schedule:
    def __init__(self, database, clock=time):
        self.db, self.clock = database, clock

    @staticmethod
    def rules_candidates(db, rules):
        where, args = ["f.missing=0", "COALESCE(f.suitable,1)=1", "f.id NOT IN (SELECT film_id FROM bad_films WHERE status IN ('bad','manual'))"], []
        for key, op, column in (
            ("min_year", ">=", "year"), ("max_year", "<=", "year"),
            ("min_minutes", ">=", "minutes"), ("max_minutes", "<=", "minutes"),
        ):
            if rules.get(key) is not None:
                where.append(f"f.{column}{op}?")
                args.append(rules[key])
        for key, op in (("min_rating", ">="), ("max_rating", "<=")):
            if rules.get(key) is not None:
                where.append(f"COALESCE(f.rating_imdb,f.rating_kp){op}?")
                args.append(rules[key])
        # Категория портала («Мировое кино», «Украинское кино»…). Ключа нет (старый канал) — только «Мировое кино»;
        # пустой список — все категории.
        categories = rules.get("categories", [LEGACY_CATEGORY])
        if categories:
            where.append("f.category IN (" + ",".join("?" for _ in categories) + ")")
            args.extend(categories)
        genres = rules.get("genres", [])
        if genres:
            marks = ",".join("?" for _ in genres)
            where.append(f"EXISTS(SELECT 1 FROM film_genres WHERE film_id=f.id AND genre_id IN ({marks}))")
            args.extend(genres)
        adult_category = any("взросл" in str(name).casefold() for name in categories)
        if not rules.get("allow_adult") and "Эротика" not in rules.get("genre_names", []) and not adult_category:
            where.append(
                "NOT EXISTS(SELECT 1 FROM film_genres fg JOIN genres g ON g.id=fg.genre_id "
                "WHERE fg.film_id=f.id AND g.name='Эротика')"
            )
        # Канал-сериал (sequential): серии идут по порядку — сезон за сезоном, серия за серией
        order = "f.season,f.episode,f.id" if rules.get("sequential") else "f.folded_title,f.id"
        order_args = []
        pairs = [p for p in (rules.get("season_order") or []) if isinstance(p, (list, tuple)) and len(p) == 2][:900]
        if rules.get("sequential") and pairs:
            # порядок сезонов задан вручную (в том числе вперемешку между сериалами)
            order = ("CASE f.category||'|'||f.season " + " ".join("WHEN ? THEN %d" % i for i in range(len(pairs))) +
                     " ELSE 99999 END,f.season,f.episode,f.id")
            order_args = [f"{category}|{season}" for category, season in pairs]
        elif rules.get("sequential") and len(categories or []) > 1:
            # канал из нескольких сериалов: сначала весь первый сериал (сезон за сезоном), потом второй… в порядке добавления
            order = "CASE f.category " + " ".join("WHEN ? THEN %d" % i for i in range(len(categories))) + " ELSE 999 END," + order
            order_args = list(categories)
        return db.execute(
            "SELECT f.id,f.minutes FROM films f WHERE " + " AND ".join(where) + " ORDER BY " + order, [*args, *order_args],
        ).fetchall()

    @classmethod
    def pool(cls, db, channel, rules):
        """Все фильмы канала: отбор по правилам + свои фильмы, добавленные вручную. «Только мои» — без отбора."""
        extras = db.execute(
            """SELECT f.id,f.minutes,c.position FROM channel_films c JOIN films f ON f.id=c.film_id
               WHERE c.channel=? AND f.missing=0 AND COALESCE(f.suitable,1)=1 AND f.id NOT IN (SELECT film_id FROM bad_films WHERE status IN ('bad','manual')) ORDER BY c.position,f.folded_title""", (channel,)).fetchall()
        found = {}
        tail = [row for row in extras if row["position"] >= MOVED_TO_END]
        gone_to_end = {row["id"] for row in tail}
        for row in extras:
            if row["position"] < 0:   # «в начало списка»: свои фильмы с отрицательным местом идут раньше отбора по правилам
                found.setdefault(row["id"], row)
        if not rules.get("manual_only"):
            for row in cls.rules_candidates(db, rules):
                if row["id"] not in gone_to_end:
                    found.setdefault(row["id"], row)
        for row in extras:
            if row["position"] < MOVED_TO_END:
                found.setdefault(row["id"], row)
        for row in tail:   # «в конец списка»: переставленные в конец, даже если подходят и под правила
            found.setdefault(row["id"], row)
        for (gone,) in db.execute("SELECT e.film_id FROM channel_exclude e WHERE e.channel=? AND NOT EXISTS "
                                 "(SELECT 1 FROM channel_films c WHERE c.channel=e.channel AND c.film_id=e.film_id)", (channel,)).fetchall():
            found.pop(gone, None)   # убрано из канала вручную: не возвращается ни по правилам, ни из своего списка
        order = list(found.values())
        if rules.get("sequential"):
            # свой фильм в канале-сериале можно вставить после выбранной серии (между сезонами): after_film — id серии
            tail = {}
            for fid, anchor in db.execute("SELECT film_id,after_film FROM channel_films WHERE channel=? AND after_film IS NOT NULL ORDER BY position",
                                          (channel,)).fetchall():
                ids = [row["id"] for row in order]
                target = tail.get(anchor, anchor)
                if anchor == 0 and fid in ids:   # 0 — перед самой первой серией
                    row = order.pop(ids.index(fid))
                    at = [r["id"] for r in order].index(target) + 1 if target in ids and target != 0 else 0
                    order.insert(at, row)
                    tail[0] = fid
                elif fid in ids and target in ids and fid != target:
                    row = order.pop(ids.index(fid))
                    order.insert([r["id"] for r in order].index(target) + 1, row)
                    tail[anchor] = fid
        return order

    def fill(self, channel):
        now = self.clock()
        with self.db.write() as db:
            record = db.execute("SELECT rules FROM channels WHERE id=?", (channel,)).fetchone()
            if record is None:
                raise QueueError("Канал не найден")
            db.execute(
                """UPDATE schedule SET state='skipped',starts=NULL,ends=NULL WHERE channel=?
                   AND state='queued' AND film_id IN(SELECT id FROM films WHERE missing=1 OR suitable=0
                   OR id IN(SELECT film_id FROM bad_films WHERE status IN ('bad','manual')))""",
                (channel,),
            )
            # убранный из канала фильм не должен возвращаться в эфир даже после перезапуска (прерванный фильм встаёт в голову очереди)
            db.execute(
                """UPDATE schedule SET state='skipped',starts=NULL,ends=NULL WHERE channel=? AND state='queued'
                   AND film_id IN(SELECT e.film_id FROM channel_exclude e WHERE e.channel=? AND NOT EXISTS
                   (SELECT 1 FROM channel_films c WHERE c.channel=e.channel AND c.film_id=e.film_id))""",
                (channel, channel),
            )
            until = reflow(db, channel, now)
            if until >= now + FUTURE:
                return 0
            rules = json.loads(record["rules"])
            candidates = self.pool(db, channel, rules)
            if rules.get("sequential"):
                return self.fill_sequential(db, channel, candidates, until, now)
            # Без повторов: идём по всем фильмам канала, каждый один раз за круг; новый круг начинается,
            # только когда показаны все фильмы отбора. Показанные раньше фильмы не возвращаются в расписание.
            seen = {r[0] for r in db.execute(
                "SELECT DISTINCT film_id FROM schedule WHERE channel=? AND state IN('queued','playing','played')", (channel,))}
            position = db.execute(
                "SELECT COUNT(*) FROM schedule WHERE channel=? AND state='queued'", (channel,),
            ).fetchone()[0]
            added = 0
            days = rules.get("no_repeat_days", 0)
            history = {r[0]: r[1] for r in db.execute(
                "SELECT film_id,MAX(ends) FROM schedule WHERE channel=? AND state IN('queued','playing','played') GROUP BY film_id", (channel,))}
            while candidates and until < now + FUTURE and position < QUEUE_LIMIT:
                fresh = [film for film in candidates if film["id"] not in seen]
                if not fresh:  # все фильмы показаны — новый круг
                    last = db.execute("SELECT film_id FROM schedule WHERE channel=? AND state IN('queued','playing','played') "
                                      "ORDER BY COALESCE(ends,0) DESC,id DESC LIMIT 1", (channel,)).fetchone()
                    seen = {last[0]} if last and len(candidates) > 1 else set()
                    fresh = [film for film in candidates if film["id"] not in seen
                             and not (days and (history.get(film["id"]) or float("-inf")) > until - days * 86400)]
                    if not fresh:
                        break
                if rules.get("shuffle", True):
                    random.shuffle(fresh)
                for film in fresh:
                    seconds = max(1, film["minutes"] * 60) if film["minutes"] else DEFAULT_SECONDS
                    position += 1
                    db.execute(
                        "INSERT INTO schedule(channel,film_id,position,seconds,starts,ends) VALUES(?,?,?,?,?,?)",
                        (channel, film["id"], position, seconds, until, until + seconds),
                    )
                    until += seconds
                    seen.add(film["id"])
                    history[film["id"]] = until
                    added += 1
                    if until >= now + FUTURE or position >= QUEUE_LIMIT:
                        break
            return added

    @staticmethod
    def fill_sequential(db, channel, candidates, until, now):
        """Сериал по кругу: серии строго по порядку; после последней серии — снова первая. Продолжает с места,
        где кончилась очередь (после последней запланированной серии), поэтому порядок не сбивается при дополнении."""
        if not candidates:
            return 0
        order = [film["id"] for film in candidates]
        last = db.execute(
            "SELECT film_id FROM schedule WHERE channel=? AND state IN('queued','playing','played') "
            "ORDER BY COALESCE(ends,0) DESC,id DESC LIMIT 1", (channel,)).fetchone()
        index = order.index(last[0]) if last and last[0] in order else -1
        position = db.execute("SELECT COUNT(*) FROM schedule WHERE channel=? AND state='queued'", (channel,)).fetchone()[0]
        added = 0
        while until < now + FUTURE and position < QUEUE_LIMIT:
            index = (index + 1) % len(candidates)
            film = candidates[index]
            seconds = max(1, film["minutes"] * 60) if film["minutes"] else DEFAULT_SECONDS
            position += 1
            db.execute("INSERT INTO schedule(channel,film_id,position,seconds,starts,ends) VALUES(?,?,?,?,?,?)",
                       (channel, film["id"], position, seconds, until, until + seconds))
            until += seconds
            added += 1
        return added

    def invalidate_auto(self, channel, db, reason="изменены настройки или состав канала"):
        db.execute("DELETE FROM schedule WHERE channel=? AND state='queued' AND manual=0", (channel,))
        # причина сброса — в журнал канала: иначе потом не понять, почему программа в плеере разошлась с эфиром
        db.execute("INSERT INTO channel_log(channel,at,message) VALUES(?,?,?)",
                   (channel, self.clock(), "Очередь будущих фильмов пересобрана: " + reason + ". EPG обновится через 2–3 минуты"))
        reflow(db, channel, self.clock())

    def edit(self, channel, action, film_id=None, entry_id=None, order=None):
        now = self.clock()
        with self.db.write() as db:
            if not db.execute("SELECT 1 FROM channels WHERE id=?", (channel,)).fetchone():
                raise QueueError("Канал не найден")
            queued = rows(db, channel)
            ids = [r["id"] for r in queued]
            if action in {"add", "add_next"}:
                film = db.execute("SELECT minutes FROM films WHERE id=? AND missing=0 AND COALESCE(suitable,1)=1",
                                  (film_id,)).fetchone()
                if not film or len(ids) >= QUEUE_LIMIT:
                    raise QueueError("Фильм недоступен или очередь заполнена")
                seconds = max(1, film["minutes"] * 60) if film["minutes"] else DEFAULT_SECONDS
                entry_id = db.execute(
                    "INSERT INTO schedule(channel,film_id,position,seconds,manual) VALUES(?,?,?,?,1)",
                    (channel, film_id, len(ids) + 1, seconds),
                ).lastrowid
                ids.insert(0 if action == "add_next" else len(ids), entry_id)
            elif action in {"next", "remove"}:
                if entry_id not in ids:
                    raise QueueError("Очередь изменилась. Обновите страницу")
                ids.remove(entry_id)
                if action == "next":
                    ids.insert(0, entry_id)
                    db.execute("UPDATE schedule SET manual=1 WHERE id=?", (entry_id,))
                else:
                    db.execute("DELETE FROM schedule WHERE id=?", (entry_id,))
            elif action == "reorder":
                if order is None or len(order) != len(ids) or set(order) != set(ids):
                    raise QueueError("Очередь изменилась. Обновите страницу")
                previous = {entry: i for i, entry in enumerate(ids)}
                db.executemany("UPDATE schedule SET manual=1 WHERE id=?",
                               ((entry,) for i, entry in enumerate(order) if previous[entry] != i))
                ids = order
            else:
                raise QueueError("Неизвестное действие")
            db.executemany("UPDATE schedule SET position=? WHERE id=?", ((i, entry) for i, entry in enumerate(ids, 1)))
            reflow(db, channel, now)

    def peek(self, channel):
        with self.db.read() as db:
            row = db.execute(
                """SELECT s.id,s.film_id,s.resume,f.title,f.cmd,f.suitable,f.media,f.missing
                   FROM schedule s JOIN films f ON f.id=s.film_id
                   WHERE s.channel=? AND s.state='queued' ORDER BY s.position,s.id LIMIT 1""", (channel,),
            ).fetchone()
            return dict(row) if row else None

    def claim(self, channel, film, seconds):
        now = self.clock()
        with self.db.write() as db:
            head = db.execute(
                """SELECT s.id,s.resume,f.cmd,f.missing,f.suitable FROM schedule s JOIN films f ON f.id=s.film_id
                   WHERE s.channel=? AND state='queued' ORDER BY position,s.id LIMIT 1""", (channel,),
            ).fetchone()
            if not head or head["id"] != film["id"] or head["cmd"] != film["cmd"] or head["missing"] or head["suitable"] == 0:
                return False
            resume = min(head["resume"] or 0, max(0, seconds - 60))
            db.execute("UPDATE schedule SET state='playing',starts=?,ends=?,seconds=?,resume=? WHERE id=?",
                       (now - resume, now - resume + seconds, seconds, resume, head["id"]))
            db.execute("UPDATE schedule SET seconds=? WHERE state='queued' AND film_id=?", (seconds, film["film_id"]))
            reflow(db, channel, now)
            return True

    def finish(self, channel, entry, state):
        now = self.clock()
        with self.db.write() as db:
            if state == "played":
                db.execute("UPDATE schedule SET state='played',ends=max(starts+0.001,?) WHERE id=? AND state='playing'",
                           (now, entry))
            else:
                db.execute(
                    "UPDATE schedule SET state='skipped',starts=NULL,ends=NULL WHERE id=? AND state IN ('queued','playing')",
                    (entry,),
                )
            reflow(db, channel, now)

    def suspend(self, channel, entry):
        """Канал остановили или перезапустили: текущий фильм возвращается в начало очереди и продолжится с того же места."""
        now = self.clock()
        with self.db.write() as db:
            self._suspend(db, entry, now)
            reflow(db, channel, now)

    @staticmethod
    def _suspend(db, entry, now):
        row = db.execute("SELECT starts,seconds FROM schedule WHERE id=? AND state='playing'", (entry,)).fetchone()
        if not row:
            return
        elapsed = max(0, now - (row["starts"] or now))
        if elapsed >= row["seconds"] - 45:
            db.execute("UPDATE schedule SET state='played',ends=max(starts+0.001,?) WHERE id=?", (now, entry))
        else:
            db.execute("UPDATE schedule SET state='queued',position=0,resume=? WHERE id=?", (elapsed, entry))

    def rewind(self, channel, entry):
        """Продолжить с середины не вышло: тот же фильм сначала."""
        now = self.clock()
        with self.db.write() as db:
            db.execute("UPDATE schedule SET state='queued',position=0,resume=0 WHERE id=? AND state='playing'", (entry,))
            reflow(db, channel, now)

    def recover(self):
        """После перезапуска сервера: фильм, который шёл, продолжается с текущего момента по часам эфира (расписание не сдвигается)."""
        now = self.clock()
        with self.db.write() as db:
            for entry, in db.execute("SELECT id FROM schedule WHERE state='playing'").fetchall():
                self._suspend(db, entry, now)
            for channel, in db.execute("SELECT id FROM channels").fetchall():
                reflow(db, channel, now)

    def view(self, channel, state="queued"):
        if state == "queued":
            with self.db.read() as db:
                return [{k: v for k, v in dict(r).items() if k not in {"cmd", "media"}} for r in rows(db, channel)]
        return programme(self.db, self.clock(), channel)


def programme(database, now, channel=None):
    return database.all(
        """SELECT s.channel,s.starts,s.ends,s.state,f.title,f.original_title,f.year,
                  (SELECT group_concat(g.name, ', ') FROM film_genres fg
                   JOIN genres g ON g.id=fg.genre_id WHERE fg.film_id=f.id) AS genres
           FROM schedule s JOIN films f ON f.id=s.film_id
           WHERE s.ends>? AND s.starts<? AND s.state IN ('queued','playing','played')
             AND (? IS NULL OR s.channel=?)
           ORDER BY s.channel,s.starts,s.id""", (now - HISTORY, now + FUTURE, channel, channel),
    )
