from contextlib import contextmanager
import sqlite3

MIGRATIONS = (
    """
    CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE films(
        id INTEGER PRIMARY KEY, portal_id TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
        original_title TEXT NOT NULL, year INTEGER, minutes REAL, cmd TEXT NOT NULL,
        hd INTEGER NOT NULL, category TEXT NOT NULL, added REAL NOT NULL,
        missing INTEGER NOT NULL DEFAULT 0, suitable INTEGER, media TEXT
    );
    CREATE TABLE genres(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
    CREATE TABLE film_genres(
        film_id INTEGER REFERENCES films(id), genre_id INTEGER REFERENCES genres(id),
        PRIMARY KEY(film_id,genre_id)
    );
    CREATE TABLE channels(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, rules TEXT NOT NULL, mode TEXT NOT NULL,
        position INTEGER NOT NULL DEFAULT 0, desired INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE schedule(
        id INTEGER PRIMARY KEY, channel TEXT NOT NULL REFERENCES channels(id),
        film_id INTEGER NOT NULL REFERENCES films(id), position INTEGER NOT NULL,
        seconds REAL NOT NULL, starts REAL, ends REAL, manual INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','playing','played','skipped'))
    );
    CREATE INDEX schedule_channel ON schedule(channel,state,position);
    CREATE INDEX schedule_time ON schedule(starts,ends);
    CREATE TABLE channel_log(
        id INTEGER PRIMARY KEY, channel TEXT NOT NULL REFERENCES channels(id),
        at REAL NOT NULL, message TEXT NOT NULL
    );
    CREATE INDEX channel_log_latest ON channel_log(channel,id);
    CREATE TABLE subscribers(
        id TEXT PRIMARY KEY, login TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
        access TEXT NOT NULL, expires TEXT, active INTEGER NOT NULL, notes TEXT NOT NULL
    );
    CREATE TABLE admins(login TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
    CREATE TABLE sessions(
        digest TEXT PRIMARY KEY, kind TEXT NOT NULL, owner TEXT NOT NULL,
        expires REAL NOT NULL, csrf TEXT, device TEXT
    );
    CREATE INDEX sessions_owner ON sessions(kind,owner);
    """,
    """
    ALTER TABLE films ADD COLUMN folded_title TEXT NOT NULL DEFAULT '';
    CREATE INDEX films_category ON films(category,missing);
    """,
    """
    ALTER TABLE subscribers ADD COLUMN identity_ref TEXT;
    """,
    """
    ALTER TABLE subscribers ADD COLUMN mlist_user_id INTEGER;
    CREATE TABLE mlist_audit(
        id INTEGER PRIMARY KEY, at INTEGER NOT NULL, admin TEXT NOT NULL,
        table_name TEXT NOT NULL, row_id INTEGER NOT NULL, action TEXT NOT NULL,
        before_json TEXT NOT NULL, after_json TEXT NOT NULL
    );
    CREATE TABLE mlist_notification(day TEXT PRIMARY KEY);
    """,
    """
    CREATE TABLE notices(
        id INTEGER PRIMARY KEY, at REAL NOT NULL, admin TEXT NOT NULL, kind TEXT NOT NULL,
        title_ru TEXT NOT NULL, body_ru TEXT NOT NULL, title_uk TEXT NOT NULL DEFAULT '', body_uk TEXT NOT NULL DEFAULT '',
        audience TEXT NOT NULL, logins TEXT NOT NULL DEFAULT '[]', expires REAL, revoked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE notice_reads(
        notice_id INTEGER NOT NULL REFERENCES notices(id), subscriber_id TEXT NOT NULL, at REAL NOT NULL,
        PRIMARY KEY(notice_id, subscriber_id)
    );
    """,
    """
    ALTER TABLE films ADD COLUMN rating_imdb REAL;
    ALTER TABLE films ADD COLUMN rating_kp REAL;
    ALTER TABLE films ADD COLUMN country TEXT;
    """,
    """
    ALTER TABLE schedule ADD COLUMN resume REAL NOT NULL DEFAULT 0;
    CREATE TABLE channel_films(
        channel TEXT NOT NULL REFERENCES channels(id), film_id INTEGER NOT NULL REFERENCES films(id),
        position INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(channel, film_id)
    );
    """,
    """
    ALTER TABLE channels ADD COLUMN slug TEXT;
    ALTER TABLE channels ADD COLUMN epg_id TEXT NOT NULL DEFAULT '';
    UPDATE channels SET slug=id;
    CREATE UNIQUE INDEX channels_slug ON channels(slug);
    CREATE TABLE viewers(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, token TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1,
        created REAL NOT NULL, expires TEXT, note TEXT NOT NULL DEFAULT '',
        last_seen REAL, last_ip TEXT, last_channel TEXT
    );
    """,
    """
    ALTER TABLE viewers ADD COLUMN max_connections INTEGER NOT NULL DEFAULT 1;
    """,
    """
    ALTER TABLE films ADD COLUMN series TEXT;
    ALTER TABLE films ADD COLUMN season INTEGER;
    ALTER TABLE films ADD COLUMN episode INTEGER;
    CREATE INDEX films_series ON films(series,season,episode);
    """,
    # 1.25: канал из сериала при сохранении формы терял порядок серий (sequential) — чиним и сбрасываем перемешанную очередь
    """
    UPDATE channels SET rules=json_set(rules,'$.sequential',json('true'),'$.shuffle',json('false'))
      WHERE EXISTS (SELECT 1 FROM json_each(channels.rules,'$.categories') WHERE value LIKE 'Сериал: %');
    DELETE FROM schedule WHERE state='queued' AND manual=0
      AND channel IN (SELECT id FROM channels WHERE EXISTS (SELECT 1 FROM json_each(channels.rules,'$.categories') WHERE value LIKE 'Сериал: %'))
    """,
    # 1.50: актёры/режиссёр из карточек портала (поиск по людям) и черновики списков на сервере
    """
    ALTER TABLE films ADD COLUMN actors TEXT;
    ALTER TABLE films ADD COLUMN director TEXT;
    ALTER TABLE films ADD COLUMN people_folded TEXT NOT NULL DEFAULT '';
    CREATE TABLE drafts(name TEXT PRIMARY KEY, data TEXT NOT NULL, updated REAL NOT NULL)
    """,
    # 1.56: импорт фильмов из чужого EPG/плейлиста
    """
    CREATE TABLE epg_sources(id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE, title TEXT NOT NULL DEFAULT '', fetched REAL, programmes INTEGER NOT NULL DEFAULT 0, error TEXT);
    CREATE TABLE epg_channels(source INTEGER NOT NULL, channel_id TEXT NOT NULL, name TEXT NOT NULL, films INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(source,channel_id));
    CREATE TABLE epg_films(source INTEGER NOT NULL, channel_id TEXT NOT NULL, title TEXT NOT NULL, start REAL NOT NULL, stop REAL NOT NULL);
    CREATE INDEX epg_films_channel ON epg_films(source,channel_id,start);
    CREATE TABLE epg_links(channel TEXT PRIMARY KEY, source INTEGER NOT NULL, epg_channel TEXT NOT NULL, epg_name TEXT NOT NULL DEFAULT '', updated REAL NOT NULL)
    """,
    # 1.57: к каналу можно привязать несколько EPG-источников; автообновление по дням и часу
    """
    CREATE TABLE epg_links2(channel TEXT NOT NULL, source INTEGER NOT NULL, epg_channel TEXT NOT NULL, epg_name TEXT NOT NULL DEFAULT '',
                            updated REAL NOT NULL, PRIMARY KEY(channel,source,epg_channel));
    INSERT INTO epg_links2 SELECT channel,source,epg_channel,epg_name,updated FROM epg_links;
    DROP TABLE epg_links;
    ALTER TABLE epg_links2 RENAME TO epg_links;
    CREATE TABLE epg_auto(channel TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, days TEXT NOT NULL DEFAULT '1',
                          hour INTEGER NOT NULL DEFAULT 3, last_run REAL, last_result TEXT NOT NULL DEFAULT '')
    """,
    # 1.60: по каждому источнику канала — сколько фильмов добавлено в список, когда последний раз добавлено и проверено
    """
    ALTER TABLE epg_links ADD COLUMN added INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE epg_links ADD COLUMN last_added REAL;
    ALTER TABLE epg_links ADD COLUMN checked REAL
    """,
    # 1.64: автоматическое пересканирование каталога (портала) по дням недели и часу
    """
    CREATE TABLE scan_auto(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, days TEXT NOT NULL DEFAULT '1',
                           hour INTEGER NOT NULL DEFAULT 5, mode TEXT NOT NULL DEFAULT 'new', last_run REAL, last_result TEXT NOT NULL DEFAULT '');
    INSERT INTO scan_auto(id) VALUES(1)
    """,
    # 1.65: новинки каталога по каналам (куда попал фильм после сканирования); свой фильм в канале-сериале можно вставить после выбранной серии
    """
    CREATE TABLE film_news(film_id INTEGER NOT NULL, channel TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(film_id,channel));
    ALTER TABLE channel_films ADD COLUMN after_film INTEGER
    """,
    # 1.68: фильмы, убранные из канала вручную (даже если подходят по правилам); повторное «добавить» возвращает фильм
    """
    CREATE TABLE channel_exclude(channel TEXT NOT NULL, film_id INTEGER NOT NULL, at REAL NOT NULL, PRIMARY KEY(channel,film_id))
    """,
    # 1.71: раздел «Сталкер портал» — журнал действий с копией «до» (откат), что создала наша панель, замеры онлайн/нагрузки
    """
    CREATE TABLE stalker_ops(id INTEGER PRIMARY KEY, at REAL NOT NULL, admin TEXT NOT NULL, action TEXT NOT NULL,
                             kind TEXT NOT NULL, target TEXT NOT NULL, title TEXT NOT NULL,
                             before_json TEXT NOT NULL, after_json TEXT NOT NULL, undone REAL);
    CREATE INDEX stalker_ops_target ON stalker_ops(kind,target);
    CREATE TABLE stalker_own(kind TEXT NOT NULL, ref TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(kind,ref));
    CREATE TABLE stalker_samples(at INTEGER PRIMARY KEY, online INTEGER, cpu REAL, load1 REAL, mem_used REAL, rx INTEGER, tx INTEGER)
    """,
    # 1.72: логины Stalker абонента приложения (несколько приставок); база плейлистов — запись разрешена (просьба владельца)
    """
    CREATE TABLE subscriber_stalker(subscriber_id TEXT NOT NULL, stalker_id INTEGER NOT NULL, login TEXT NOT NULL,
                                    mac TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(subscriber_id, stalker_id));
    INSERT OR IGNORE INTO settings(key, value) VALUES('MLIST_READONLY', '0')
    """,
    # 1.80: новости приложения — каждая увиденная версия (основная/бета) с её «что нового»
    """
    CREATE TABLE app_versions(channel TEXT NOT NULL, version TEXT NOT NULL, date TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
                              tv TEXT, phone TEXT, seen REAL NOT NULL, PRIMARY KEY(channel, version))
    """,
    # 1.83: сообщения от абонентов
    """
    CREATE TABLE feedback(
        id INTEGER PRIMARY KEY, at REAL NOT NULL, subscriber_id TEXT NOT NULL, login TEXT NOT NULL,
        kind TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '',
        ip TEXT NOT NULL DEFAULT '', device TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
        lang TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','done'))
    );
    CREATE INDEX feedback_status ON feedback(status,id);
    """,
    """
    CREATE TABLE app_logs(
        id INTEGER PRIMARY KEY, at REAL NOT NULL, subscriber_id TEXT NOT NULL, login TEXT NOT NULL,
        ip TEXT NOT NULL DEFAULT '', device TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
        report TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','done'))
    );
    CREATE INDEX app_logs_status ON app_logs(status,id);
    """,
    # 1.83: избранное абонента приложения (на логин, для всех его устройств)
    """
    CREATE TABLE app_favorites(subscriber_id TEXT NOT NULL, rec_id TEXT NOT NULL, rev INTEGER NOT NULL, data TEXT NOT NULL,
                               updated REAL NOT NULL, PRIMARY KEY(subscriber_id, rec_id))
    """,
    # 1.84: к сообщению о проблеме прикладывается журнал устройства
    """
    ALTER TABLE feedback ADD COLUMN log_id INTEGER
    """,
    # 1.87: свой логотип канала (имя файла в data/logos); пусто — подбирается готовый по названию
    """
    ALTER TABLE channels ADD COLUMN logo TEXT NOT NULL DEFAULT ''
    """,
    # 1.105: вечный журнал сбоев (channel_log хранит только 72 часа), список битых фильмов и замеры связи/нагрузки «Оператора»
    """
    CREATE TABLE incidents(id INTEGER PRIMARY KEY, at REAL NOT NULL, channel TEXT NOT NULL, film_id INTEGER, title TEXT NOT NULL DEFAULT '',
                           kind TEXT NOT NULL, minute INTEGER, code INTEGER, detail TEXT NOT NULL DEFAULT '');
    CREATE INDEX incidents_at ON incidents(at);
    CREATE INDEX incidents_film ON incidents(film_id,at);
    CREATE TABLE bad_films(film_id INTEGER PRIMARY KEY, title TEXT NOT NULL, first_at REAL NOT NULL, last_at REAL NOT NULL,
                           incidents INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL, reason TEXT NOT NULL, minute INTEGER,
                           status TEXT NOT NULL DEFAULT 'bad' CHECK(status IN ('bad','manual','cleared')), cleared_at REAL);
    CREATE TABLE health_samples(at INTEGER PRIMARY KEY, load1 REAL, cpu_idle REAL, iowait REAL, steal REAL, mem_free REAL,
                                link_ms REAL, playing INTEGER, stale INTEGER, procs INTEGER)
    """,
    # 1.106: насколько замер опоздал (сама панель/сервер замирали)
    """
    ALTER TABLE health_samples ADD COLUMN lag REAL
    """,
    # 1.108: сеть, диск, ssh-сессии и память самой панели — чтобы объяснять сбои без догадок
    "ALTER TABLE health_samples ADD COLUMN disk_free REAL",
    "ALTER TABLE health_samples ADD COLUMN net_rx REAL",
    "ALTER TABLE health_samples ADD COLUMN net_tx REAL",
    "ALTER TABLE health_samples ADD COLUMN ssh INTEGER",
    "ALTER TABLE health_samples ADD COLUMN rss REAL",
    "ALTER TABLE health_samples ADD COLUMN fds INTEGER",
    # 1.162: история нагрузки наших серверов (раздел «Сервер»), раз в минуту, хранится 7 дней
    """
    CREATE TABLE IF NOT EXISTS fleet_samples(at INTEGER NOT NULL, server TEXT NOT NULL, cpu REAL, mem REAL, rx INTEGER, tx INTEGER, load1 REAL,
                               gpu REAL, temp REAL, conn INTEGER, PRIMARY KEY(at, server))
    """,
    """
    CREATE TABLE IF NOT EXISTS admin_log(
        id INTEGER PRIMARY KEY, at INTEGER NOT NULL, admin TEXT NOT NULL, ip TEXT NOT NULL DEFAULT '', method TEXT NOT NULL,
        path TEXT NOT NULL, status INTEGER NOT NULL, page TEXT NOT NULL DEFAULT '', label TEXT NOT NULL, detail TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS admin_log_at ON admin_log(at);
    """,
    # 1.175: пометки «переносить / не нужно» для сравнения Сталкера и плейлиста
    "CREATE TABLE IF NOT EXISTS sync_marks(stalker_id INTEGER PRIMARY KEY, mark TEXT NOT NULL, at INTEGER NOT NULL)",
)


class Database:
    def __init__(self, path):
        self.path = path
        with self.read() as db:
            db.execute("PRAGMA journal_mode=WAL")
        with self.write() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError("Версия БД новее версии приложения")
            for index, migration in enumerate(MIGRATIONS[version:], version + 1):
                for statement in migration.split(";"):
                    if statement.strip():
                        try:
                            db.execute(statement)
                        except sqlite3.OperationalError as exc:
                            # колонка уже добавлена (1.105 поставлялась в двух вариантах) — это не ошибка миграции
                            if "duplicate column name" not in str(exc):
                                raise
                if index == 2:
                    db.executemany(
                        "UPDATE films SET folded_title=? WHERE id=?",
                        ((f"{r['title']} {r['original_title']}".casefold(), r["id"])
                         for r in db.execute("SELECT id,title,original_title FROM films").fetchall()),
                    )
                db.execute(f"PRAGMA user_version={index}")

    @contextmanager
    def read(self, timeout=30):
        db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        # WAL + NORMAL: запись не ждёт физического сброса на диск при каждой мелочи (только при переносе журнала в базу).
        # База при отключении питания не портится, могут пропасть лишь последние секунды. С FULL при «замерзании» диска
        # (22–24.12 около 01:00) каждая запись висела минутами, база была «locked», и каналы падали один за другим
        db.execute("PRAGMA synchronous=NORMAL")
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def write(self):
        # запись ждёт до 2 минут: долгие записи (импорт телепрограммы, сканирование каталога) раньше обрывали каналы
        # ошибкой «database is locked» через 30 с — канал перезапускался посреди фильма
        with self.read(timeout=120) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def all(self, sql, args=()):
        with self.read() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def one(self, sql, args=()):
        with self.read() as db:
            row = db.execute(sql, args).fetchone()
            return dict(row) if row else None
