"""Хранилище данных EPG KIT (отдельная БД data/epgkit.db)."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import re
import sqlite3
from time import time

from .errtext import classify
import unicodedata
from zoneinfo import ZoneInfo

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "є": "ye", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "і": "i", "ї": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh",
    "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e",
    "ю": "yu", "я": "ya",
}

KEEP_PAST_DAYS = 2
KEEP_FUTURE_DAYS = 21
KEEP_RUNS_DAYS = 60

MIGRATIONS = (
    """
    CREATE TABLE packs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        tz TEXT NOT NULL DEFAULT 'Europe/Kyiv',
        created_at REAL NOT NULL,
        last_build_at REAL,
        last_build_ok INTEGER,
        schedule_hours TEXT NOT NULL DEFAULT '9'
    );
    CREATE TABLE providers(
        key TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        files_json TEXT NOT NULL,
        version TEXT NOT NULL DEFAULT '',
        imported_at REAL NOT NULL
    );
    CREATE TABLE sources(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pack_id INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('kit', 'xmltv')),
        provider_key TEXT,
        config_json TEXT NOT NULL DEFAULT '{}',
        enabled INTEGER NOT NULL DEFAULT 1,
        last_run_at REAL,
        last_ok INTEGER,
        last_error TEXT,
        last_channels INTEGER NOT NULL DEFAULT 0,
        last_programmes INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX sources_pack ON sources(pack_id);
    CREATE TABLE channels(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pack_id INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
        source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
        slug TEXT NOT NULL,
        name TEXT NOT NULL,
        source_number TEXT NOT NULL DEFAULT '',
        region TEXT NOT NULL DEFAULT '',
        icon_url TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '',
        position INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        UNIQUE(pack_id, slug)
    );
    CREATE INDEX channels_pack_source ON channels(pack_id, source_id);
    CREATE TABLE programmes(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        start_utc REAL NOT NULL,
        stop_utc REAL NOT NULL,
        title TEXT NOT NULL,
        subtitle TEXT NOT NULL DEFAULT '',
        series TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        country TEXT NOT NULL DEFAULT '',
        year INTEGER,
        rating TEXT NOT NULL DEFAULT '',
        image_url TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX programmes_channel_start ON programmes(channel_id, start_utc);
    CREATE TABLE runs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pack_id INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
        source_id INTEGER REFERENCES sources(id) ON DELETE SET NULL,
        started_at REAL NOT NULL,
        finished_at REAL,
        ok INTEGER,
        channels INTEGER NOT NULL DEFAULT 0,
        programmes INTEGER NOT NULL DEFAULT 0,
        errors_json TEXT NOT NULL DEFAULT '[]'
    );
    CREATE INDEX runs_pack_started ON runs(pack_id, started_at);
    """,
    # 2: префикс источника на «Сталкере» (только для справки: Сталкер сам приписывает «префикс_» к id канала)
    "ALTER TABLE packs ADD COLUMN stalker_prefix TEXT NOT NULL DEFAULT '';",
    # 3: 1.115 — группы наборов («Балканы»), расписание по дням недели (набор и источник), метка «новый» у канала, каталог каналов сайта
    """ALTER TABLE packs ADD COLUMN group_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE packs ADD COLUMN schedule_days TEXT NOT NULL DEFAULT '';
    ALTER TABLE sources ADD COLUMN schedule_days TEXT NOT NULL DEFAULT '';
    ALTER TABLE sources ADD COLUMN schedule_hours TEXT NOT NULL DEFAULT '';
    ALTER TABLE channels ADD COLUMN is_new INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE catalog(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
        number TEXT NOT NULL,
        name TEXT NOT NULL,
        region TEXT NOT NULL DEFAULT '',
        icon_url TEXT NOT NULL DEFAULT '',
        first_seen REAL NOT NULL,
        last_seen REAL NOT NULL,
        is_new INTEGER NOT NULL DEFAULT 0,
        UNIQUE(source_id, number, region)
    );
    CREATE INDEX catalog_source ON catalog(source_id)""",
    # 4: 1.117 — «скрыть ошибки источника» (источник устарел, но пока не удалён)
    "ALTER TABLE sources ADD COLUMN hide_errors INTEGER NOT NULL DEFAULT 0;",
    # 5: 1.125 — удалённые источники (чтобы повторный импорт KIT их не возвращал)
    """CREATE TABLE removed_sources(
        pack_id INTEGER NOT NULL REFERENCES packs(id) ON DELETE CASCADE,
        provider_key TEXT NOT NULL,
        name TEXT NOT NULL DEFAULT '',
        removed_at REAL NOT NULL,
        PRIMARY KEY(pack_id, provider_key)
    )""",
    # 6: 1.128 — переименованные на сайте каналы (видно «было → стало»)
    """ALTER TABLE catalog ADD COLUMN prev_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE catalog ADD COLUMN is_renamed INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE catalog ADD COLUMN renamed_at REAL""",
    # 7: 1.157 — сверка каналов набора с каналами Stalker (ID ЭПГ портала), только справочно
    """CREATE TABLE stalker_pack(
        pack_id INTEGER PRIMARY KEY REFERENCES packs(id) ON DELETE CASCADE,
        prefix TEXT NOT NULL DEFAULT '',
        checked_at REAL NOT NULL,
        total INTEGER NOT NULL DEFAULT 0,
        found INTEGER NOT NULL DEFAULT 0,
        missing INTEGER NOT NULL DEFAULT 0,
        extra_json TEXT NOT NULL DEFAULT '[]'
    );
    CREATE TABLE stalker_match(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        itv_id INTEGER,
        number INTEGER,
        name TEXT NOT NULL DEFAULT '',
        xmltv_id TEXT NOT NULL DEFAULT '',
        status INTEGER,
        match TEXT NOT NULL DEFAULT 'exact'
    );
    CREATE INDEX stalker_match_channel ON stalker_match(channel_id)""",
    # 8: 1.158 — когда канал проверялся, чем кончилась проверка, и «игнорировать ошибку» (оператор знает, что программа появится позже)
    """ALTER TABLE channels ADD COLUMN checked_at REAL;
    ALTER TABLE channels ADD COLUMN last_error TEXT NOT NULL DEFAULT '';
    ALTER TABLE channels ADD COLUMN ignore_error INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE channels ADD COLUMN ignore_note TEXT NOT NULL DEFAULT ''""",
    # 9: 1.159 — сопоставление с TV Guide на ПК оператора (id канала в файле mip_*.xml → ID в Stalker)
    """CREATE TABLE pc_pack(
        pack_id INTEGER PRIMARY KEY REFERENCES packs(id) ON DELETE CASCADE,
        pc_key TEXT NOT NULL DEFAULT '',
        prefix TEXT NOT NULL DEFAULT '',
        checked_at REAL NOT NULL,
        total INTEGER NOT NULL DEFAULT 0,
        in_pc INTEGER NOT NULL DEFAULT 0,
        in_stalker INTEGER NOT NULL DEFAULT 0,
        pc_total INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE pc_match(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        pc_id TEXT NOT NULL DEFAULT '',
        pc_name TEXT NOT NULL DEFAULT '',
        xmltv_id TEXT NOT NULL DEFAULT '',
        itv_id INTEGER,
        number INTEGER,
        st_name TEXT NOT NULL DEFAULT '',
        status INTEGER
    );
    CREATE INDEX pc_match_channel ON pc_match(channel_id)""",
    # 10: 1.159.4 — из какого файла ПК взят канал (у «сборных» наборов бывает чужой файл)
    "ALTER TABLE pc_match ADD COLUMN pc_key TEXT NOT NULL DEFAULT ''",
    """ALTER TABLE stalker_pack ADD COLUMN all_json TEXT NOT NULL DEFAULT '[]';
    CREATE TABLE stalker_pick(
        channel_id INTEGER PRIMARY KEY REFERENCES channels(id) ON DELETE CASCADE,
        xmltv_id TEXT NOT NULL,
        picked_at REAL
    )""",
    # 11: 1.166 — сдвиг времени передач в часах: у набора и у каждого источника (складываются)
    """ALTER TABLE packs ADD COLUMN time_shift REAL NOT NULL DEFAULT 0;
    ALTER TABLE sources ADD COLUMN time_shift REAL NOT NULL DEFAULT 0""",
    # 12: 1.168 — «зона источника»: сдвиг считается сам по зоне и сам меняется при переходе на летнее/зимнее время
    """ALTER TABLE packs ADD COLUMN shift_zone TEXT NOT NULL DEFAULT ''""",
    # 13: 1.169 — когда канал стал «новинкой» (список «Новинки телеканалов»)
    "ALTER TABLE channels ADD COLUMN new_at REAL NOT NULL DEFAULT 0;",
    # 14: 1.169 — канал на сайте сменил ID (номер), название то же
    """ALTER TABLE catalog ADD COLUMN id_changed INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE catalog ADD COLUMN prev_number TEXT NOT NULL DEFAULT '';
    ALTER TABLE catalog ADD COLUMN changed_at REAL""",
)


def clean_shift(value) -> float:
    """Сдвиг времени в часах: от -24 до +24, шаг 0.25 (бывают полчаса и 45 минут)."""
    try:
        hours = float(str(value).replace(",", ".").replace("+", "").strip() or 0)
    except ValueError:
        raise ValueError("Сдвиг времени: число часов, например -2 или 1.5") from None
    if not -24 <= hours <= 24:
        raise ValueError("Сдвиг времени: от -24 до +24 часов")
    return round(hours * 4) / 4


def zone_term(tz_name: str, zone: str, ts: float) -> int:
    """Авто-сдвиг в секундах: во сколько часы пояса набора (Киев) опережают часы зоны источника В ЭТОТ момент.
    Ереван без перехода: зимой Киев +2, Ереван +4 → −2 ч; летом Киев +3 → −1 ч. Пусто — авто-сдвига нет."""
    if not zone:
        return 0
    a = datetime.fromtimestamp(ts, resolve_zone(tz_name or "Europe/Kyiv")).utcoffset()
    b = datetime.fromtimestamp(ts, resolve_zone(zone)).utcoffset()
    return int((a - b).total_seconds())


def clean_zone(value) -> str:
    value = str(value or "").strip()
    if value:
        try:
            ZoneInfo(value)
        except Exception:  # noqa: BLE001
            raise ValueError("Зона источника: название вида Asia/Yerevan") from None
    return value


def transliterate_slug(name: str, fallback: str = "channel") -> str:
    """Формирует латинский slug из укр/рус/итал/лат названия ('1+1 Україна' -> '1plus1-ukraina')."""
    text = (name or "").strip().lower().replace("+", "plus")
    out = []
    for ch in text:
        if ch in "łđøæß":
            out.append({"ł": "l", "đ": "d", "ø": "o", "æ": "ae", "ß": "ss"}[ch])
        elif ch in TRANSLIT:
            out.append(TRANSLIT[ch])
        else:
            norm = unicodedata.normalize("NFKD", ch)
            for part in norm:
                if not unicodedata.combining(part):
                    out.append(part)
    slug = re.sub(r"[^a-z0-9]+", "-", "".join(out)).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug[:64].rstrip("-")) or fallback


def validate_slug(value: str) -> str:
    cleaned = re.sub(r"\s+", "-", (value or "").strip()).lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", cleaned, re.ASCII):
        raise ValueError("Идентификатор (slug): латиница, цифры, - или _")
    return cleaned


def normalize_days(raw) -> str:
    """Дни недели расписания: '1,4' (1=пн … 7=вс); пусто = каждый день."""
    if isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = str(raw or "").replace(";", ",").split(",")
    days = sorted({int(p.strip()) for p in parts if p.strip().isdigit() and 1 <= int(p.strip()) <= 7})
    return "" if len(days) in (0, 7) else ",".join(str(d) for d in days)


def resolve_zone(tz_name: str):
    try:
        return ZoneInfo(tz_name or "Europe/Kyiv")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def parse_schedule_times(raw: str, default: str = "9") -> list[tuple[int, int]]:
    """Время автосбора: «9», «7:30», «7.30», «4,16:15» → [(часы, минуты)]. Нечитаемое пропускается (для пустого — default)."""
    out = set()
    for part in str(raw if raw is not None else "").replace(";", ",").split(","):
        m = re.fullmatch(r"\s*(\d{1,2})(?:\s*[:.]\s*(\d{1,2}))?\s*", part)
        if m and 0 <= int(m.group(1)) <= 23 and (m.group(2) is None or 0 <= int(m.group(2)) <= 59):
            out.add((int(m.group(1)), int(m.group(2) or 0)))
    return sorted(out) or ([] if default == "" else parse_schedule_times(default, "9"))


def parse_day_times(raw: str) -> dict[int, list[tuple[int, int]]] | None:
    """Своё время на каждый день недели: «1=9:30|2+5=10:30,16» → {1: [(9,30)], 2: [(10,30),(16,0)], 5: [...]}.
    Без знака «=» — обычное расписание, возвращает None."""
    text = str(raw or "")
    if "=" not in text:
        return None
    out: dict[int, list[tuple[int, int]]] = {}
    for group in text.split("|"):
        if "=" not in group:
            continue
        days_part, times_part = group.split("=", 1)
        times = parse_schedule_times(times_part, "")
        for d in re.split(r"[+,;\s]+", days_part):
            if d.isdigit() and 1 <= int(d) <= 7 and times:
                out[int(d)] = times
    return out


def _normalize_day_times(text: str) -> str:
    groups, seen = [], set()
    for group in [g for g in text.split("|") if g.strip()]:
        if "=" not in group:
            raise ValueError("Не понял расписание по дням «" + group.strip() + "». Пишите так: 1=9:30|2+5=10:30 (1 — понедельник … 7 — воскресенье)")
        days_part, times_part = group.split("=", 1)
        days = sorted({int(d) for d in re.split(r"[+,;\s]+", days_part) if d.isdigit() and 1 <= int(d) <= 7})
        if not days:
            raise ValueError("В расписании по дням не указан день недели: «" + group.strip() + "»")
        if seen & set(days):
            raise ValueError("У одного дня недели два разных времени в расписании — оставьте одно")
        seen |= set(days)
        groups.append("+".join(map(str, days)) + "=" + normalize_schedule_times(times_part))
    if not groups:
        raise ValueError("Пустое расписание по дням")
    return "|".join(groups)


def normalize_schedule_times(raw, allow_empty: bool = False) -> str:
    """Для сохранения: «7:30, 16» → «7:30,16»; ошибка ввода — понятное сообщение, а не тихая замена на 9:00.
    Расписание «своё время на день недели»: «1=9:30|2+5=10:30»."""
    text = str(raw or "").strip()
    if "=" in text:
        return _normalize_day_times(text)
    if not text:
        if allow_empty:
            return ""
        raise ValueError("Укажите время обновления, например 9 или 7:30 (можно несколько через запятую: 4,16:30)")
    parts = [x for x in re.split(r"[,;]", text) if x.strip()]
    times = parse_schedule_times(text, "")
    bad = [x.strip() for x in parts if not parse_schedule_times(x, "")]
    if bad or not times:
        raise ValueError("Не понял время «" + (bad[0] if bad else text) + "». Пишите часы 0–23 и минуты 0–59 так: 9 или 7:30")
    return ",".join(str(h) if m == 0 else f"{h}:{m:02d}" for h, m in times)


def _norm_name(x: str) -> str:
    return re.sub(r"[\W_]+", "", (x or "").casefold())


def _garbage_name(x: str) -> bool:
    """Название, испорченное старой версией сбора: буквальные \\uXXXX или U+FFFD («иероглифы»)."""
    return "\ufffd" in x or "\\u0" in x or "\\u1" in x


def real_rename(old: str, new: str) -> bool:
    """Настоящее переименование — не исправление кракозябр и не смена регистра/пробелов/знаков."""
    if not old or old == new or _garbage_name(old) or _norm_name(old) == _norm_name(new):
        return False
    from .dsl import fix_unicode_escapes
    return _norm_name(fix_unicode_escapes(old)) != _norm_name(new)


class KitStore:
    def __init__(self, path):
        self.path = path
        self.options: dict = {}  # общие параметры EPG KIT (задаёт сервис), читает генератор XMLTV
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.read() as db:
            db.execute("PRAGMA journal_mode=WAL")
        with self.write() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError("Версия БД epgkit новее версии приложения")
            for index, migration in enumerate(MIGRATIONS[version:], version + 1):
                for statement in migration.split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.execute(f"PRAGMA user_version={index}")
        self._apply_script_fixes()
        self._clean_false_renames()

    def _clean_false_renames(self) -> None:
        """«Переименованы» только из-за кракозябр в старых данных (\\u0421…, �) или регистра — не изменения, снимаем метку."""
        try:
            from .dsl import fix_unicode_escapes
            for r in self.all("SELECT id, name FROM catalog WHERE instr(name, '\\u0')>0 OR instr(name, '\\u1')>0"):
                with self.write() as db:
                    db.execute("UPDATE catalog SET name=? WHERE id=?", (fix_unicode_escapes(r["name"]), r["id"]))
            for r in self.all("SELECT id, name, prev_name FROM catalog WHERE is_renamed=1"):
                if not real_rename(r["prev_name"], r["name"]):
                    with self.write() as db:
                        db.execute("UPDATE catalog SET is_renamed=0 WHERE id=?", (r["id"],))
        except Exception:  # noqa: BLE001
            pass

    def _apply_script_fixes(self) -> None:
        """При запуске: известные поправки скриптов применяются и к уже загруженным провайдерам."""
        from .fixes import apply_fixes
        try:
            rows = self.all("SELECT key, files_json FROM providers")
            for row in rows:
                files = json.loads(row["files_json"])
                fixed, changed = apply_fixes(row["key"], files)
                if changed:
                    with self.write() as db:
                        db.execute("UPDATE providers SET files_json=? WHERE key=?", (json.dumps(fixed, ensure_ascii=False), row["key"]))
        except Exception:  # noqa: BLE001  поправки — приятное дополнение, запуск панели от них не зависит
            pass

    @contextmanager
    def read(self, timeout=30):
        db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=NORMAL")   # как в основной базе: не ждать диск при каждой записи
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def write(self):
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

    # ---------- наборы (packs) ----------
    def pack_counts(self, fresh: bool = False) -> dict:
        """Число источников/каналов/передач по наборам — одним проходом и с кэшем на 15 с
        (иначе страница наборов считает передачи 54 раза и виснет, пока идёт сбор)."""
        now = time()
        cached = getattr(self, "_counts_cache", None)
        if cached and not fresh and now - cached[0] < 15:
            return cached[1]
        out: dict[int, dict] = {}
        for r in self.all("SELECT pack_id, COUNT(*) AS n FROM sources GROUP BY pack_id"):
            out.setdefault(r["pack_id"], {})["sources"] = r["n"]
        for r in self.all("SELECT pack_id, COUNT(*) AS n FROM channels WHERE enabled=1 GROUP BY pack_id"):
            out.setdefault(r["pack_id"], {})["channels"] = r["n"]
        for r in self.all("""SELECT c.pack_id AS pack_id, COUNT(*) AS n FROM programmes pr
                             JOIN channels c ON c.id=pr.channel_id WHERE c.enabled=1 GROUP BY c.pack_id"""):
            out.setdefault(r["pack_id"], {})["programmes"] = r["n"]
        self._counts_cache = (now, out)
        return out

    def list_packs(self):
        rows = self.all("SELECT p.* FROM packs p ORDER BY p.id")
        counts = self.pack_counts()
        for r in rows:
            c = counts.get(r["id"], {})
            r["sources_count"] = c.get("sources", 0)
            r["channels_count"] = c.get("channels", 0)
            r["programmes_count"] = c.get("programmes", 0)
        return rows

    def get_pack(self, pack_id: int):
        return self.one("SELECT * FROM packs WHERE id=?", (pack_id,))

    def get_pack_by_slug(self, slug: str):
        return self.one("SELECT * FROM packs WHERE slug=?", (slug,))

    def create_pack(self, title: str, slug: str | None = None, tz: str = "Europe/Kyiv",
                    enabled: bool = True, schedule_hours: str = "9", stalker_prefix: str = "",
                    group_name: str = "") -> dict:
        title = (title or "").strip()
        if not title:
            raise ValueError("Укажите название набора")
        base_slug = validate_slug(slug) if slug else transliterate_slug(title, fallback="pack")
        final_slug = self._unique_pack_slug(base_slug)
        now = time()
        with self.write() as db:
            cur = db.execute(
                "INSERT INTO packs(slug,title,enabled,tz,created_at,schedule_hours,schedule_days) VALUES(?,?,?,?,?,?,?)",
                (final_slug, title, int(bool(enabled)), tz or "Europe/Kyiv", now, str(schedule_hours or "9"), "1"),  # новые наборы — раз в неделю, по понедельникам
            )
            pack_id = cur.lastrowid
        extra = {}
        if stalker_prefix:
            extra["stalker_prefix"] = stalker_prefix
        if group_name:
            extra["group_name"] = group_name
        if extra:
            return self.update_pack(pack_id, **extra)
        return self.get_pack(pack_id)

    def _unique_pack_slug(self, base: str) -> str:
        existing = {r["slug"] for r in self.all("SELECT slug FROM packs")}
        if base not in existing:
            return base
        n = 2
        while f"{base}-{n}" in existing:
            n += 1
        return f"{base}-{n}"

    def update_pack(self, pack_id: int, **fields) -> dict | None:
        current = self.get_pack(pack_id)
        if not current:
            return None
        updates = {}
        if "title" in fields and fields["title"] is not None:
            t = str(fields["title"]).strip()
            if not t:
                raise ValueError("Название не может быть пустым")
            updates["title"] = t
        if "slug" in fields and fields["slug"] is not None:
            s = validate_slug(fields["slug"])
            dup = self.one("SELECT id FROM packs WHERE slug=? AND id!=?", (s, pack_id))
            if dup:
                raise ValueError("Такой slug уже занят другим набором")
            updates["slug"] = s
        if "enabled" in fields and fields["enabled"] is not None:
            updates["enabled"] = int(bool(fields["enabled"]))
        if "tz" in fields and fields["tz"] is not None:
            updates["tz"] = str(fields["tz"]).strip() or "Europe/Kyiv"
        if "schedule_hours" in fields and fields["schedule_hours"] is not None:
            updates["schedule_hours"] = normalize_schedule_times(fields["schedule_hours"])
        if "group_name" in fields and fields["group_name"] is not None:
            updates["group_name"] = str(fields["group_name"]).strip()[:80]
        if "schedule_days" in fields and fields["schedule_days"] is not None:
            updates["schedule_days"] = normalize_days(fields["schedule_days"])
        if "time_shift" in fields and fields["time_shift"] is not None:
            updates["time_shift"] = clean_shift(fields["time_shift"])
        if "shift_zone" in fields and fields["shift_zone"] is not None:
            updates["shift_zone"] = clean_zone(fields["shift_zone"])
        if "stalker_prefix" in fields and fields["stalker_prefix"] is not None:
            pref = str(fields["stalker_prefix"]).strip()
            if pref and not re.fullmatch(r"[A-Za-z0-9._-]{1,40}_?", pref):
                raise ValueError("Префикс: только латиница, цифры, точка, дефис, подчёркивание")
            updates["stalker_prefix"] = pref
        if "last_build_at" in fields:
            updates["last_build_at"] = fields["last_build_at"]
        if "last_build_ok" in fields:
            updates["last_build_ok"] = None if fields["last_build_ok"] is None else int(bool(fields["last_build_ok"]))
        if updates:
            cols = ", ".join(f"{k}=?" for k in updates)
            with self.write() as db:
                db.execute(f"UPDATE packs SET {cols} WHERE id=?", (*updates.values(), pack_id))
        return self.get_pack(pack_id)

    def delete_pack(self, pack_id: int) -> bool:
        with self.write() as db:
            cur = db.execute("DELETE FROM packs WHERE id=?", (pack_id,))
            return cur.rowcount > 0

    # ---------- провайдеры (скрипты KIT) ----------
    def list_providers(self):
        return self.all("SELECT key, title, version, imported_at FROM providers ORDER BY key")

    def get_provider(self, key: str):
        row = self.one("SELECT * FROM providers WHERE key=?", (key,))
        if row:
            row["files"] = json.loads(row["files_json"])
        return row

    def provider_usage(self, key: str) -> int:
        r = self.one("SELECT COUNT(*) AS n FROM sources WHERE provider_key=?", (key,))
        return r["n"] if r else 0

    def delete_provider(self, key: str) -> None:
        with self.write() as db:
            db.execute("DELETE FROM providers WHERE key=?", (key,))

    def upsert_provider(self, key: str, title: str, files: dict[str, str], version: str = "", imported_at: float | None = None):
        now = imported_at if imported_at is not None else time()
        from .fixes import apply_fixes
        files, _ = apply_fixes(key, files)  # известные поломки скриптов (сайт сменил вёрстку) чиним при каждом обновлении KIT
        payload = json.dumps(files, ensure_ascii=False)
        with self.write() as db:
            db.execute(
                """INSERT INTO providers(key,title,files_json,version,imported_at) VALUES(?,?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET title=excluded.title, files_json=excluded.files_json,
                   version=excluded.version, imported_at=excluded.imported_at""",
                (key, title or key, payload, version, now),
            )
        return self.get_provider(key)

    # ---------- источники (sources) ----------
    def list_sources(self, pack_id: int):
        rows = self.all("SELECT * FROM sources WHERE pack_id=? ORDER BY id", (pack_id,))
        for r in rows:
            r["config"] = json.loads(r["config_json"] or "{}")
            ch_count = self.one("SELECT COUNT(*) AS cnt FROM channels WHERE source_id=?", (r["id"],))
            r["channels_count"] = ch_count["cnt"] if ch_count else 0
        return rows

    def get_source(self, source_id: int):
        row = self.one("SELECT * FROM sources WHERE id=?", (source_id,))
        if row:
            row["config"] = json.loads(row["config_json"] or "{}")
        return row

    def create_source(self, pack_id: int, name: str, kind: str, provider_key: str | None = None,
                      config: dict | None = None, enabled: bool = True) -> dict:
        if kind not in ("kit", "xmltv"):
            raise ValueError("Тип источника должен быть 'kit' или 'xmltv'")
        name = (name or "").strip() or (provider_key or "Источник")
        cfg = json.dumps(config or {}, ensure_ascii=False)
        with self.write() as db:
            cur = db.execute(
                "INSERT INTO sources(pack_id,name,kind,provider_key,config_json,enabled) VALUES(?,?,?,?,?,?)",
                (pack_id, name, kind, provider_key, cfg, int(bool(enabled))),
            )
            sid = cur.lastrowid
        return self.get_source(sid)

    def update_source(self, source_id: int, **fields) -> dict | None:
        current = self.get_source(source_id)
        if not current:
            return None
        updates = {}
        if "name" in fields and fields["name"] is not None:
            t = str(fields["name"]).strip()
            if not t:
                raise ValueError("Название источника не может быть пустым")
            updates["name"] = t
        if "enabled" in fields and fields["enabled"] is not None:
            updates["enabled"] = int(bool(fields["enabled"]))
        if "provider_key" in fields and fields["provider_key"] is not None:
            updates["provider_key"] = fields["provider_key"]
        if "config" in fields and fields["config"] is not None:
            updates["config_json"] = json.dumps(fields["config"], ensure_ascii=False)
        if "hide_errors" in fields and fields["hide_errors"] is not None:
            updates["hide_errors"] = int(bool(fields["hide_errors"]))
        if "time_shift" in fields and fields["time_shift"] is not None:
            updates["time_shift"] = clean_shift(fields["time_shift"])
        if "schedule_days" in fields and fields["schedule_days"] is not None:
            updates["schedule_days"] = normalize_days(fields["schedule_days"])
        if "schedule_hours" in fields and fields["schedule_hours"] is not None:
            updates["schedule_hours"] = normalize_schedule_times(fields["schedule_hours"], allow_empty=True)
        for col in ("last_run_at", "last_ok", "last_error", "last_channels", "last_programmes"):
            if col in fields:
                updates[col] = fields[col]
        if updates:
            cols = ", ".join(f"{k}=?" for k in updates)
            with self.write() as db:
                db.execute(f"UPDATE sources SET {cols} WHERE id=?", (*updates.values(), source_id))
        return self.get_source(source_id)

    def clear_kit_content(self, pack_id: int) -> tuple[int, int]:
        """Переимпорт с заменой: удаляет каналы и KIT-источники набора (XMLTV-источники и сам набор не трогает)."""
        with self.write() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM sources WHERE pack_id=? AND kind='kit'", (pack_id,))]
            n_ch = 0
            for sid in ids:
                n_ch += db.execute("DELETE FROM channels WHERE source_id=?", (sid,)).rowcount
                db.execute("DELETE FROM sources WHERE id=?", (sid,))
            return len(ids), n_ch

    # ---------- сохранение ваших настроек при повторном импорте с заменой ----------
    def snapshot_kit_state(self, pack_id: int) -> dict:
        """Запоминает, что оператор уже настроил: выключенные источники и каналы, свои названия и ID, расписания."""
        sources, channels = {}, {}
        for r in self.all("SELECT * FROM sources WHERE pack_id=? AND kind='kit'", (pack_id,)):
            sources[r["provider_key"]] = {"enabled": r["enabled"], "schedule_days": r["schedule_days"],
                                          "schedule_hours": r["schedule_hours"], "hide_errors": r["hide_errors"]}
            for c in self.all("SELECT * FROM channels WHERE source_id=?", (r["id"],)):
                channels[(r["provider_key"], str(c["source_number"] or ""), str(c["region"] or ""), "" if c["source_number"] else c["name"])] = {
                    "enabled": c["enabled"], "slug": c["slug"], "name": c["name"], "position": c["position"]}
        return {"sources": sources, "channels": channels}

    def restore_kit_state(self, pack_id: int, snap: dict) -> dict:
        """Возвращает сохранённое после импорта: выключенное остаётся выключенным, свои названия и ID не теряются."""
        off_sources = off_channels = renamed = 0
        for src in self.all("SELECT * FROM sources WHERE pack_id=? AND kind='kit'", (pack_id,)):
            old = snap["sources"].get(src["provider_key"])
            if not old:
                continue
            fields = {k: old[k] for k in ("schedule_days", "schedule_hours", "hide_errors")}
            if not old["enabled"]:
                fields["enabled"] = False
                off_sources += 1
            self.update_source(src["id"], **fields)
            for c in self.all("SELECT * FROM channels WHERE source_id=?", (src["id"],)):
                key = (src["provider_key"], str(c["source_number"] or ""), str(c["region"] or ""), "" if c["source_number"] else c["name"])
                keep = snap["channels"].get(key)
                if not keep:
                    continue
                changes = {}
                if not keep["enabled"]:
                    changes["enabled"] = False
                    off_channels += 1
                if keep["name"] != c["name"]:
                    changes["name"] = keep["name"]
                if keep["slug"] != c["slug"]:
                    changes["slug"] = keep["slug"]
                if changes:
                    try:
                        self.update_channel(c["id"], **changes)
                        renamed += 1 if ("name" in changes or "slug" in changes) else 0
                    except ValueError:
                        changes.pop("slug", None)
                        if changes:
                            self.update_channel(c["id"], **changes)
        return {"sources_off": off_sources, "channels_off": off_channels, "renamed": renamed}

    # ---------- массовые действия ----------
    def bulk_sources(self, pack_id: int, action: str, ids: list[int] | None = None) -> int:
        """enable / disable / clear_errors / hide_errors / show_errors для источников набора (ids=None — все)."""
        where, args = "pack_id=?", [pack_id]
        if ids is not None:
            ids = [int(i) for i in ids]
            if not ids:
                return 0
            where += " AND id IN (%s)" % ",".join("?" for _ in ids)
            args += ids
        sets = {"enable": "enabled=1", "disable": "enabled=0", "hide_errors": "hide_errors=1", "show_errors": "hide_errors=0",
                "clear_errors": "last_ok=NULL, last_error=NULL"}
        if action not in sets:
            raise ValueError("Неизвестное действие")
        if action == "clear_errors":
            where += " AND (last_ok=0 OR last_error IS NOT NULL)"
        if action == "enable":  # источники, которым нужен браузер, массово не включаем: они всё равно не соберутся
            where += " AND COALESCE(last_error,'') NOT LIKE 'unsupported: browser%'"
        with self.write() as db:
            return db.execute(f"UPDATE sources SET {sets[action]} WHERE {where}", args).rowcount

    def bulk_sources_any(self, action: str, ids: list[int]) -> int:
        """Действие над источниками из разных наборов сразу: enable / disable / hide_errors / show_errors / clear_errors / delete."""
        ids = [int(i) for i in ids]
        if not ids:
            return 0
        if action == "delete":
            return sum(1 for i in ids if self.delete_source(i))
        sets = {"enable": "enabled=1", "disable": "enabled=0", "hide_errors": "hide_errors=1", "show_errors": "hide_errors=0",
                "clear_errors": "last_ok=NULL, last_error=NULL"}
        if action not in sets:
            raise ValueError("Неизвестное действие")
        marks = ",".join("?" for _ in ids)
        with self.write() as db:
            n = db.execute(f"UPDATE sources SET {sets[action]} WHERE id IN ({marks})", ids).rowcount
            if action in ("hide_errors", "clear_errors"):  # красное убираем сразу: новый сбор его уже не вернёт (для скрытых)
                db.execute(f"UPDATE packs SET last_build_ok=NULL WHERE last_build_ok=0 AND id IN (SELECT pack_id FROM sources WHERE id IN ({marks}))", ids)
            return n

    def bulk_packs(self, action: str, ids: list[int] | None = None, schedule_days: str | None = None, schedule_hours: str | None = None) -> int:
        """enable / disable наборов; clear_errors — стереть отметки и записи об ошибках (новый сбор покажет актуальные)."""
        if action not in ("enable", "disable", "clear_errors", "hide_errors", "show_errors", "weekly", "schedule"):
            raise ValueError("Неизвестное действие")
        packs = [p["id"] for p in self.list_packs() if ids is None or p["id"] in {int(i) for i in ids}]
        if not packs:
            return 0
        marks = ",".join("?" for _ in packs)
        with self.write() as db:
            if action == "schedule":  # одно расписание сразу всем (или отмеченным) наборам
                hours = normalize_schedule_times(schedule_hours or "9")
                return db.execute(f"UPDATE packs SET schedule_days=?, schedule_hours=? WHERE id IN ({marks})",
                                  (normalize_days(schedule_days), hours, *packs)).rowcount
            if action == "weekly":  # «обновлять только по понедельникам в 9:00» (отдельные наборы потом можно вернуть на каждый день)
                return db.execute(f"UPDATE packs SET schedule_days='1', schedule_hours='9' WHERE id IN ({marks})", packs).rowcount
            if action in ("hide_errors", "show_errors"):
                changed = db.execute(f"UPDATE sources SET hide_errors=? WHERE pack_id IN ({marks})", (int(action == "hide_errors"), *packs)).rowcount
                if action == "hide_errors":  # скрыли — красное сразу убираем, новый сбор его уже не вернёт
                    db.execute(f"UPDATE runs SET errors_json='[]' WHERE pack_id IN ({marks})", packs)
                    db.execute(f"UPDATE sources SET last_ok=NULL, last_error=NULL WHERE pack_id IN ({marks}) AND (last_ok=0 OR last_error IS NOT NULL)", packs)
                    db.execute(f"UPDATE packs SET last_build_ok=NULL WHERE id IN ({marks}) AND last_build_ok=0", packs)
                return changed
            if action == "clear_errors":
                db.execute(f"UPDATE runs SET errors_json='[]' WHERE pack_id IN ({marks})", packs)
                db.execute(f"UPDATE sources SET last_ok=NULL, last_error=NULL WHERE pack_id IN ({marks}) AND (last_ok=0 OR last_error IS NOT NULL)", packs)
                return db.execute(f"UPDATE packs SET last_build_ok=NULL WHERE id IN ({marks}) AND last_build_ok=0", packs).rowcount
            return db.execute(f"UPDATE packs SET enabled=? WHERE id IN ({marks})", (int(action == "enable"), *packs)).rowcount

    def delete_source(self, source_id: int) -> bool:
        with self.write() as db:
            row = db.execute("SELECT pack_id, name, provider_key FROM sources WHERE id=?", (source_id,)).fetchone()
            cur = db.execute("DELETE FROM sources WHERE id=?", (source_id,))
            if row and row["provider_key"]:  # запоминаем: при новом импорте этот источник не создаём заново
                db.execute("INSERT OR REPLACE INTO removed_sources(pack_id, provider_key, name, removed_at) VALUES(?,?,?,?)",
                           (row["pack_id"], row["provider_key"], row["name"] or row["provider_key"], time()))
            return cur.rowcount > 0

    def removed_keys(self, pack_id: int) -> set[str]:
        return {r["provider_key"] for r in self.all("SELECT provider_key FROM removed_sources WHERE pack_id=?", (pack_id,))}

    def list_removed(self) -> list[dict]:
        return self.all("""SELECT r.pack_id, r.provider_key, r.name, r.removed_at, p.title AS pack_title
                           FROM removed_sources r JOIN packs p ON p.id=r.pack_id ORDER BY r.removed_at DESC""")

    def unremove_source(self, pack_id: int, provider_key: str) -> bool:
        with self.write() as db:
            return db.execute("DELETE FROM removed_sources WHERE pack_id=? AND provider_key=?", (pack_id, provider_key)).rowcount > 0

    def error_journal(self) -> list[dict]:
        """Что плохо собирается: по каждому набору — источники с ошибкой и сводка ошибок последнего сбора."""
        out = []
        for pack in self.list_packs():
            bad = []
            for src in self.list_sources(pack["id"]):
                if src.get("last_ok") == 0 or src.get("last_error"):
                    n = (self.one("SELECT COUNT(*) AS n FROM channels WHERE source_id=?", (src["id"],)) or {"n": 0})["n"]
                    info = classify(src.get("last_error") or "не собрался")
                    bad.append({"id": src["id"], "name": src["name"], "kind": src["kind"], "error": src.get("last_error") or "не собрался",
                                "category": info["kind"], "label": info["label"], "advice": info["advice"], "fix": info["fix"],
                                "browser": str(src.get("last_error") or "").startswith("unsupported: browser"),
                                "enabled": bool(src["enabled"]), "hidden": bool(src.get("hide_errors")),
                                "last_run_at": src.get("last_run_at"), "channels": n})
            run = self.one("SELECT id, started_at, finished_at, ok, errors_json FROM runs WHERE pack_id=? AND finished_at IS NOT NULL ORDER BY started_at DESC LIMIT 1", (pack["id"],))
            groups = {}
            if run:
                try:
                    errs = json.loads(run["errors_json"] or "[]")
                except Exception:  # noqa: BLE001
                    errs = []
                for e in errs:
                    if e.get("muted"):
                        continue
                    g = groups.setdefault(e.get("source") or "—", {"source": e.get("source") or "—", "count": 0, "sample": "", "items": []})
                    g["count"] += 1
                    if len(g["items"]) < 200:
                        g["items"].append({"channel": e.get("channel") or "", "error": e.get("error") or "", "url": e.get("url") or ""})
                    g["sample"] = g["sample"] or " · ".join(x for x in (e.get("channel"), e.get("error")) if x)[:200]
            ignored = self.all(
                """SELECT c.id, c.name, c.ignore_note, s.name AS source FROM channels c JOIN sources s ON s.id=c.source_id
                   WHERE c.pack_id=? AND c.ignore_error=1 ORDER BY s.name, c.name""", (pack["id"],))
            if bad or groups or ignored:
                out.append({"pack_id": pack["id"], "pack": pack["title"], "enabled": bool(pack["enabled"]),
                            "last_build_at": pack.get("last_build_at"), "sources": bad, "run_errors": list(groups.values()),
                            "ignored": [{"channel_id": r["id"], "channel": r["name"], "source": r["source"], "note": r["ignore_note"]} for r in ignored]})
        return out

    # ---------- каналы (channels) ----------
    def unique_channel_slug(self, pack_id: int, name_or_slug: str, exclude_id: int | None = None, db=None) -> str:
        base = transliterate_slug(name_or_slug, fallback="ch")
        query = "SELECT slug FROM channels WHERE pack_id=?" + (" AND id!=?" if exclude_id is not None else "")
        args = (pack_id, exclude_id) if exclude_id is not None else (pack_id,)
        if db is not None:
            taken = {r[0] for r in db.execute(query, args).fetchall()}
        else:
            taken = {r["slug"] for r in self.all(query, args)}
        if base not in taken:
            return base
        n = 2
        while f"{base}-{n}" in taken:
            n += 1
        return f"{base}-{n}"

    def list_channels(self, pack_id: int, now: float | None = None) -> list[dict]:
        now = time() if now is None else now
        rows = self.all(
            """SELECT c.*, s.name AS source_name, s.kind AS source_kind,
                      COUNT(p.id) AS programmes_count,
                      MIN(p.start_utc) AS first_programme_at,
                      MAX(p.stop_utc) AS last_programme_at
               FROM channels c
               JOIN sources s ON s.id = c.source_id
               LEFT JOIN programmes p ON p.channel_id = c.id
               WHERE c.pack_id=?
               GROUP BY c.id
               ORDER BY c.position, c.id""",
            (pack_id,),
        )
        three_days = now + 3 * 86400
        for r in rows:
            cnt = r["programmes_count"] or 0
            last_at = r["last_programme_at"]
            r["no_programmes"] = cnt == 0
            r["short_programmes"] = cnt == 0 or (last_at is not None and last_at < three_days)
        return rows

    def get_channel(self, channel_id: int):
        return self.one("SELECT * FROM channels WHERE id=?", (channel_id,))

    def upsert_channel(self, pack_id: int, source_id: int, name: str, source_number: str = "",
                       region: str = "", icon_url: str = "", category: str = "", position: int = 0,
                       enabled: bool = True, slug: str | None = None) -> dict:
        name = (name or "").strip() or source_number or "Канал"
        with self.write() as db:
            existing = None
            if source_number:
                # один и тот же номер бывает в разных регионах (Arena Sport 1 Croatia / Bosnia) — это РАЗНЫЕ каналы
                rows = db.execute(
                    "SELECT * FROM channels WHERE pack_id=? AND source_id=? AND source_number=? AND (region=? OR region='' OR ?='')",
                    (pack_id, source_id, source_number, str(region or ""), str(region or "")),
                ).fetchall()
                existing = next((r for r in rows if r["region"] == str(region or "")), rows[0] if rows else None)
            else:
                existing = db.execute(
                    "SELECT * FROM channels WHERE pack_id=? AND source_id=? AND name=?",
                    (pack_id, source_id, name),
                ).fetchone()
            if existing is not None:
                # Повторный импорт/сбор НЕ меняет существующий slug канала!
                db.execute(
                    """UPDATE channels SET name=?, region=COALESCE(NULLIF(?,''),region),
                       icon_url=COALESCE(NULLIF(?,''),icon_url), category=COALESCE(NULLIF(?,''),category)
                       WHERE id=?""",
                    (name, str(region or ""), icon_url or "", category or "", existing["id"]),
                )
                ch_id = existing["id"]
            else:
                if slug:
                    cand = validate_slug(slug)
                    taken = db.execute("SELECT 1 FROM channels WHERE pack_id=? AND slug=?", (pack_id, cand)).fetchone()
                    final_slug = self.unique_channel_slug(pack_id, cand, db=db) if taken else cand
                else:
                    final_slug = self.unique_channel_slug(pack_id, name, db=db)
                cur = db.execute(
                    """INSERT INTO channels(pack_id,source_id,slug,name,source_number,region,icon_url,category,position,enabled)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (pack_id, source_id, final_slug, name, str(source_number or ""), str(region or ""),
                     icon_url or "", category or "", int(position), int(bool(enabled))),
                )
                ch_id = cur.lastrowid
        return self.get_channel(ch_id)

    def update_channel(self, channel_id: int, **fields) -> dict | None:
        current = self.get_channel(channel_id)
        if not current:
            return None
        updates = {}
        if "name" in fields and fields["name"] is not None:
            t = str(fields["name"]).strip()
            if not t:
                raise ValueError("Название канала не может быть пустым")
            updates["name"] = t
        if "slug" in fields and fields["slug"] is not None:
            s = validate_slug(fields["slug"])
            dup = self.one("SELECT id FROM channels WHERE pack_id=? AND slug=? AND id!=?",
                           (current["pack_id"], s, channel_id))
            if dup:
                raise ValueError("Такой slug уже занят другим каналом в наборе")
            updates["slug"] = s
        if "enabled" in fields and fields["enabled"] is not None:
            updates["enabled"] = int(bool(fields["enabled"]))
        if "is_new" in fields and fields["is_new"] is not None:
            updates["is_new"] = int(bool(fields["is_new"]))
            if updates["is_new"]:
                updates["new_at"] = time()
        if "category" in fields and fields["category"] is not None:
            updates["category"] = str(fields["category"]).strip()
        if "icon_url" in fields and fields["icon_url"] is not None:
            updates["icon_url"] = str(fields["icon_url"]).strip()
        if "position" in fields and fields["position"] is not None:
            updates["position"] = int(fields["position"])
        if updates:
            cols = ", ".join(f"{k}=?" for k in updates)
            with self.write() as db:
                db.execute(f"UPDATE channels SET {cols} WHERE id=?", (*updates.values(), channel_id))
        return self.get_channel(channel_id)

    def mark_channel_check(self, channel_id: int, error: str = "", now: float | None = None):
        """Запомнить, когда канал последний раз обновлялся и чем это кончилось (error пустой — всё хорошо)."""
        now = time() if now is None else now
        with self.write() as db:
            db.execute("UPDATE channels SET checked_at=?, last_error=? WHERE id=?", (now, (error or "")[:500], channel_id))

    def set_channel_ignore(self, channel_id: int, flag: bool, note: str = "") -> dict | None:
        """«Игнорировать ошибку»: канал больше не краснит набор. Уже записанные ошибки канала гасим сразу."""
        ch = self.get_channel(channel_id)
        if not ch:
            return None
        with self.write() as db:
            db.execute("UPDATE channels SET ignore_error=?, ignore_note=? WHERE id=?", (int(bool(flag)), (note or "")[:200] if flag else "", channel_id))
        if flag:
            self.resolve_channel_errors(channel_id)
        return self.get_channel(channel_id)

    def ignore_errors_by_name(self, pack_id: int, source_name: str, channel_name: str, note: str = "") -> int:
        """«Игнорировать ошибку» из журнала: канал ищем по набору, имени источника и имени канала."""
        rows = self.all(
            """SELECT c.id FROM channels c JOIN sources s ON s.id=c.source_id
               WHERE c.pack_id=? AND c.name=? AND (?='' OR s.name=?)""", (pack_id, channel_name, source_name, source_name))
        for r in rows:
            self.set_channel_ignore(r["id"], True, note)
        return len(rows)

    def resolve_channel_errors(self, channel_id: int) -> int:
        """Гасит (muted) ошибки канала в последних сборах и, если у источника больше нет живых ошибок, снимает его красный статус."""
        ch = self.get_channel(channel_id)
        if not ch:
            return 0
        src = self.get_source(ch["source_id"])
        if not src:
            return 0
        runs = self.all("SELECT id, source_id, errors_json FROM runs WHERE pack_id=? AND finished_at IS NOT NULL ORDER BY started_at DESC, id DESC LIMIT 8", (ch["pack_id"],))
        muted_n = 0
        alive = 0
        seen_latest = False
        for r in runs:
            try:
                errs = json.loads(r["errors_json"] or "[]")
            except Exception:  # noqa: BLE001
                continue
            if r["source_id"] and r["source_id"] != src["id"]:
                continue
            changed = False
            for e in errs:
                if (e.get("source") or src["name"]) != src["name"]:
                    continue
                if e.get("channel") == ch["name"] and not e.get("muted"):
                    e["muted"] = True
                    changed = True
                    muted_n += 1
            if changed:
                with self.write() as db:
                    db.execute("UPDATE runs SET errors_json=? WHERE id=?", (json.dumps(errs, ensure_ascii=False), r["id"]))
            if not seen_latest:
                seen_latest = True
                alive = sum(1 for e in errs if not e.get("muted") and (e.get("source") or src["name"]) == src["name"])
        if seen_latest and alive == 0 and (src.get("last_error") or src.get("last_ok") == 0):
            self.update_source(src["id"], last_ok=1, last_error=None)
        return muted_n

    def delete_channel(self, channel_id: int) -> bool:
        with self.write() as db:
            cur = db.execute("DELETE FROM channels WHERE id=?", (channel_id,))
            return cur.rowcount > 0

    def bulk_channels(self, pack_id: int, ids: list[int], action: str) -> int:
        """Массово: enable / disable / delete / seen (снять метку «новый») для каналов набора."""
        ids = [int(i) for i in ids if str(i).lstrip("-").isdigit()]
        if not ids:
            return 0
        marks = ",".join("?" for _ in ids)
        with self.write() as db:
            if action == "enable":
                cur = db.execute(f"UPDATE channels SET enabled=1, is_new=0 WHERE pack_id=? AND id IN ({marks})", (pack_id, *ids))
            elif action == "disable":
                cur = db.execute(f"UPDATE channels SET enabled=0 WHERE pack_id=? AND id IN ({marks})", (pack_id, *ids))
            elif action == "seen":
                cur = db.execute(f"UPDATE channels SET is_new=0 WHERE pack_id=? AND id IN ({marks})", (pack_id, *ids))
            elif action == "delete":
                cur = db.execute(f"DELETE FROM channels WHERE pack_id=? AND id IN ({marks})", (pack_id, *ids))
            else:
                raise ValueError("Неизвестное действие")
            return cur.rowcount

    # ---------- каталог каналов сайта (то, что умеет отдать источник; из него оператор выбирает нужные) ----------
    def save_catalog(self, source_id: int, items: list[dict], region: str = "", now: float | None = None) -> dict:
        """Сохраняет результат сканирования сайта. Каналы, которых раньше не было (при повторном скане), получают метку is_new."""
        now = time() if now is None else now
        had_before = bool(self.one("SELECT 1 AS x FROM catalog WHERE source_id=? LIMIT 1", (source_id,)))
        new_count = 0
        renamed_count = 0
        with self.write() as db:
            for it in items:
                number = str(it.get("number") or "")
                row = db.execute("SELECT id FROM catalog WHERE source_id=? AND number=? AND region=?",
                                 (source_id, number, str(region))).fetchone()
                if row:
                    new_name = it.get("name") or number
                    old = db.execute("SELECT name FROM catalog WHERE id=?", (row["id"],)).fetchone()
                    if old and old["name"] and had_before and real_rename(old["name"], new_name):
                        db.execute("UPDATE catalog SET prev_name=?, is_renamed=1, renamed_at=? WHERE id=?", (old["name"], now, row["id"]))
                        renamed_count += 1
                    db.execute("UPDATE catalog SET name=?, icon_url=COALESCE(NULLIF(?,''),icon_url), last_seen=? WHERE id=?",
                               (new_name, it.get("icon_url") or "", now, row["id"]))
                else:
                    is_new = 1 if had_before else 0
                    new_count += is_new
                    db.execute(
                        "INSERT INTO catalog(source_id,number,name,region,icon_url,first_seen,last_seen,is_new) VALUES(?,?,?,?,?,?,?,?)",
                        (source_id, number, it.get("name") or number, str(region), it.get("icon_url") or "", now, now, is_new))
            idc = 0
            if had_before and new_count:
                # «новый» канал с тем же названием, что у пропавшего с сайта, — это не новинка, а смена ID на сайте
                fresh = db.execute("SELECT * FROM catalog WHERE source_id=? AND region=? AND is_new=1 AND first_seen=?", (source_id, str(region), now)).fetchall()
                gone = db.execute("SELECT * FROM catalog WHERE source_id=? AND region=? AND last_seen<? AND id_changed=0", (source_id, str(region), now)).fetchall()
                by_name = {}
                for g in gone:
                    by_name.setdefault(" ".join((g["name"] or "").casefold().split()), []).append(g)
                for f in fresh:
                    cand = by_name.get(" ".join((f["name"] or "").casefold().split()))
                    if cand:
                        old = cand.pop(0)
                        db.execute("UPDATE catalog SET is_new=0, id_changed=1, prev_number=?, changed_at=? WHERE id=?", (old["number"], now, f["id"]))
                        idc += 1
                        new_count -= 1
        return {"total": len(items), "new": new_count, "renamed": renamed_count, "id_changed": idc}

    def list_catalog(self, source_id: int) -> list[dict]:
        rows = self.all(
            """SELECT k.*, (SELECT MIN(c.id) FROM channels c WHERE c.source_id=k.source_id AND c.source_number=k.number AND (c.region=k.region OR c.region='' OR k.region='')) AS channel_id,
                      (k.last_seen < (SELECT MAX(last_seen) FROM catalog m WHERE m.source_id=k.source_id)) AS gone
               FROM catalog k WHERE k.source_id=? ORDER BY k.name COLLATE NOCASE""", (source_id,))
        for r in rows:
            r["added"] = r["channel_id"] is not None
        return rows

    # ---------- «Новинки телеканалов»: что появилось после сканирования сайтов ----------
    def novelties(self) -> list[dict]:
        """Все изменения на сайтах: новые каналы (type=new), переименованные (renamed), сменившие ID (idchange). Свежие сверху."""
        out = []
        base = """SELECT k.id, k.number, k.name, k.region, k.first_seen, k.renamed_at, k.changed_at, k.prev_name, k.prev_number,
                      s.id AS source_id, s.name AS source, p.id AS pack_id, p.title AS pack, p.group_name AS grp,
                      (SELECT MIN(c.id) FROM channels c WHERE c.source_id=k.source_id AND c.source_number=k.number AND (c.region=k.region OR c.region='' OR k.region='')) AS channel_id,
                      (SELECT c.enabled FROM channels c WHERE c.id=(SELECT MIN(c2.id) FROM channels c2 WHERE c2.source_id=k.source_id AND c2.source_number=k.number AND (c2.region=k.region OR c2.region='' OR k.region=''))) AS ch_enabled,
                      (SELECT c.id FROM channels c WHERE c.source_id=k.source_id AND c.source_number=k.prev_number AND k.prev_number<>'' LIMIT 1) AS old_channel_id
               FROM catalog k JOIN sources s ON s.id=k.source_id JOIN packs p ON p.id=s.pack_id """
        def row(r, typ, at, extra=None):
            d = {"key": f"{typ}:{r['id']}", "kind": "site", "type": typ, "id": r["id"], "name": r["name"], "region": r["region"], "number": r["number"],
                 "at": at or 0, "pack_id": r["pack_id"], "pack": r["pack"], "group": r["grp"], "source_id": r["source_id"], "source": r["source"],
                 "channel_id": r["channel_id"], "in_pack": r["channel_id"] is not None,
                 "enabled": bool(r["ch_enabled"]) if r["channel_id"] is not None else False}
            if extra:
                d.update(extra)
            return d
        for r in self.all(base + "WHERE k.is_new=1"):
            out.append(row(r, "new", r["first_seen"]))
        for r in self.all(base + "WHERE k.is_renamed=1 AND k.is_new=0"):
            out.append(row(r, "renamed", r["renamed_at"] or r["first_seen"], {"prev_name": r["prev_name"], "channel_id": r["channel_id"]}))
        for r in self.all(base + "WHERE k.id_changed=1"):
            out.append(row(r, "idchange", r["changed_at"] or r["first_seen"],
                           {"prev_number": r["prev_number"], "old_channel_id": r["old_channel_id"], "channel_id": r["old_channel_id"] or r["channel_id"],
                            "in_pack": (r["old_channel_id"] or r["channel_id"]) is not None}))
        for r in self.all(
            """SELECT c.id, c.name, c.region, c.source_number, c.new_at, c.enabled, s.id AS source_id, s.name AS source,
                      p.id AS pack_id, p.title AS pack, p.group_name AS grp
               FROM channels c JOIN sources s ON s.id=c.source_id JOIN packs p ON p.id=c.pack_id
               WHERE c.is_new=1 AND NOT EXISTS (SELECT 1 FROM catalog k WHERE k.source_id=c.source_id AND k.number=c.source_number AND k.is_new=1)"""):
            out.append({"key": f"channel:{r['id']}", "kind": "channel", "type": "new", "id": r["id"], "name": r["name"], "region": r["region"], "number": r["source_number"],
                        "at": r["new_at"] or 0, "pack_id": r["pack_id"], "pack": r["pack"], "group": r["grp"], "source_id": r["source_id"],
                        "source": r["source"], "channel_id": r["id"], "in_pack": True, "enabled": bool(r["enabled"])})
        out.sort(key=lambda x: (-(x["at"] or 0), x["pack"], x["name"].casefold()))
        return out

    def novelties_page(self, typ: str = "", pack_id: int = 0, q: str = "", page: int = 1, size: int = 50) -> dict:
        """Страница списка для панели: фильтры, счётчики по типам и наборам. Всё считается на сервере — браузеру не отдаём тысячи строк."""
        allitems = self.novelties()
        q = (q or "").strip().casefold()
        def match_q(i):
            return not q or q in " ".join(str(i.get(k) or "") for k in ("name", "source", "pack", "group", "prev_name", "number", "prev_number")).casefold()
        base = [i for i in allitems if (not pack_id or i["pack_id"] == pack_id) and match_q(i)]
        counts = {"all": len(base)}
        for t in ("new", "renamed", "idchange"):
            counts[t] = sum(1 for i in base if i["type"] == t)
        packs: dict[int, dict] = {}
        for i in allitems:
            if (not typ or i["type"] == typ) and match_q(i):
                packs.setdefault(i["pack_id"], {"id": i["pack_id"], "title": i["pack"], "n": 0})["n"] += 1
        rows = [i for i in base if not typ or i["type"] == typ]
        size = max(10, min(200, int(size or 50)))
        pages = max(1, -(-len(rows) // size))
        page = max(1, min(int(page or 1), pages))
        return {"items": rows[(page - 1) * size: page * size], "total": len(rows), "page": page, "pages": pages, "size": size,
                "counts": counts, "packs": sorted(packs.values(), key=lambda x: x["title"].casefold()), "count": len(allitems)}

    def add_novelties(self, items: list[dict]) -> int:
        """Применить: новый → добавить в набор (включить в телепрограмму); переименован → взять новое имя; сменил ID → привязать канал набора к новому ID."""
        done = 0
        now = time()
        for it in items:
            typ = it.get("type") or "new"
            if it.get("kind") == "site":
                k = self.one("SELECT * FROM catalog WHERE id=?", (int(it["id"]),))
                if not k:
                    continue
                if typ == "renamed":
                    with self.write() as db:
                        db.execute("UPDATE channels SET name=? WHERE source_id=? AND source_number=? AND (region=? OR region='' OR ?='')", (k["name"], k["source_id"], k["number"], k["region"], k["region"]))
                        db.execute("UPDATE catalog SET is_renamed=0 WHERE id=?", (k["id"],))
                    done += 1
                    continue
                if typ == "idchange":
                    with self.write() as db:
                        old = db.execute("SELECT id FROM channels WHERE source_id=? AND source_number=?", (k["source_id"], k["prev_number"])).fetchone()
                        taken = db.execute("SELECT id FROM channels WHERE source_id=? AND source_number=?", (k["source_id"], k["number"])).fetchone()
                        if old and not taken:
                            db.execute("UPDATE channels SET source_number=? WHERE id=?", (k["number"], old["id"]))
                        db.execute("UPDATE catalog SET id_changed=0 WHERE id=?", (k["id"],))
                    done += 1
                    continue
                ch = self.one("SELECT id FROM channels WHERE source_id=? AND source_number=? AND (region=? OR region='' OR ?='') ORDER BY id", (k["source_id"], k["number"], k["region"], k["region"]))
                if ch is None:
                    self.add_catalog_channels(k["source_id"], [k["id"]])
                    ch = self.one("SELECT id FROM channels WHERE source_id=? AND source_number=? AND (region=? OR region='' OR ?='') ORDER BY id", (k["source_id"], k["number"], k["region"], k["region"]))
                if ch:
                    with self.write() as db:
                        db.execute("UPDATE channels SET enabled=1, is_new=1, new_at=? WHERE id=?", (now, ch["id"]))
                        db.execute("UPDATE catalog SET is_new=0 WHERE id=?", (k["id"],))
                    done += 1
            elif it.get("kind") == "channel":
                with self.write() as db:
                    done += db.execute("UPDATE channels SET enabled=1 WHERE id=?", (int(it["id"]),)).rowcount
        return done

    def dismiss_novelties(self, items: list[dict]) -> int:
        """«Убрать из списка»: канал остаётся среди обычных, ничего не меняется. Одной транзакцией — быстро и для тысяч записей."""
        done = 0
        with self.write() as db:
            for it in items:
                typ = it.get("type") or "new"
                if it.get("kind") == "site":
                    k = db.execute("SELECT * FROM catalog WHERE id=?", (int(it["id"]),)).fetchone()
                    if not k:
                        continue
                    if typ == "renamed":
                        db.execute("UPDATE catalog SET is_renamed=0 WHERE id=?", (k["id"],))
                    elif typ == "idchange":
                        db.execute("UPDATE catalog SET id_changed=0 WHERE id=?", (k["id"],))
                    else:
                        db.execute("UPDATE catalog SET is_new=0 WHERE id=?", (k["id"],))
                        db.execute("UPDATE channels SET is_new=0 WHERE source_id=? AND source_number=? AND (region=? OR region='' OR ?='')", (k["source_id"], k["number"], k["region"], k["region"]))
                    done += 1
                elif it.get("kind") == "channel":
                    done += db.execute("UPDATE channels SET is_new=0 WHERE id=?", (int(it["id"]),)).rowcount
        return done

    def clear_catalog_new(self, source_id: int):
        with self.write() as db:
            db.execute("UPDATE catalog SET is_new=0, is_renamed=0 WHERE source_id=?", (source_id,))

    def accept_catalog_renames(self, source_id: int, catalog_ids: list[int]) -> int:
        """Принять новое название с сайта: переименовать уже добавленный в набор канал и снять метку."""
        done = 0
        for cid in catalog_ids:
            k = self.one("SELECT * FROM catalog WHERE id=? AND source_id=?", (int(cid), source_id))
            if not k:
                continue
            with self.write() as db:
                db.execute("UPDATE channels SET name=? WHERE source_id=? AND source_number=? AND (region=? OR region='' OR ?='')", (k["name"], source_id, k["number"], k["region"], k["region"]))
                db.execute("UPDATE catalog SET is_renamed=0 WHERE id=?", (k["id"],))
            done += 1
        return done

    def add_catalog_channels(self, source_id: int, catalog_ids: list[int]) -> list[dict]:
        source = self.get_source(source_id)
        if not source:
            raise KeyError("Источник не найден")
        added = []
        for cid in catalog_ids:
            k = self.one("SELECT * FROM catalog WHERE id=? AND source_id=?", (int(cid), source_id))
            if not k:
                continue
            ch = self.upsert_channel(source["pack_id"], source_id, k["name"], source_number=k["number"],
                                     region=k["region"], icon_url=k["icon_url"], enabled=True)
            added.append(ch)
            with self.write() as db:
                if k["is_new"]:      # найден при скане как новый — канал в наборе получает метку NEW (видно в «Новинках» и в телепрограмме)
                    db.execute("UPDATE channels SET is_new=1, new_at=? WHERE id=?", (time(), ch["id"]))
                db.execute("UPDATE catalog SET is_new=0 WHERE id=?", (k["id"],))
        return added

    # ---------- передачи (programmes) ----------
    def replace_channel_programmes(self, channel_id: int, items: list[dict], now: float | None = None):
        now = time() if now is None else now
        win_start = now - KEEP_PAST_DAYS * 86400
        win_end = now + KEEP_FUTURE_DAYS * 86400
        filtered = [
            it for it in items
            if it["stop_utc"] > it["start_utc"] and it["stop_utc"] >= win_start and it["start_utc"] <= win_end
        ]
        if not filtered:
            return 0
        min_start = min(it["start_utc"] for it in filtered)
        max_start = max(it["start_utc"] for it in filtered)
        with self.write() as db:
            db.execute(
                "DELETE FROM programmes WHERE channel_id=? AND start_utc>=? AND start_utc<=?",
                (channel_id, min_start, max_start),
            )
            db.executemany(
                """INSERT INTO programmes(channel_id,start_utc,stop_utc,title,subtitle,series,category,description,country,year,rating,image_url)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    (
                        channel_id,
                        float(it["start_utc"]),
                        float(it["stop_utc"]),
                        it["title"],
                        it.get("subtitle", "") or "",
                        it.get("series", "") or "",
                        it.get("category", "") or "",
                        it.get("description", "") or "",
                        it.get("country", "") or "",
                        it.get("year"),
                        str(it.get("rating", "") or ""),
                        it.get("image_url", "") or "",
                    )
                    for it in filtered
                ),
            )
            db.execute(
                "DELETE FROM programmes WHERE channel_id=? AND (stop_utc<? OR start_utc>?)",
                (channel_id, win_start, win_end),
            )
            # у одного канала две передачи не могут начинаться в одну секунду: остаток старого сбора убираем
            db.execute(
                "DELETE FROM programmes WHERE channel_id=? AND id NOT IN "
                "(SELECT MAX(id) FROM programmes WHERE channel_id=? GROUP BY start_utc)",
                (channel_id, channel_id),
            )
        return len(filtered)

    def clear_programmes(self, pack_ids: list[int] | None = None) -> dict:
        """Стирает собранные передачи (каналы, источники и настройки остаются) — у выбранных наборов или у всех."""
        self._counts_cache = None
        with self.write() as db:
            if pack_ids is None:
                n = db.execute("DELETE FROM programmes").rowcount
                db.execute("UPDATE sources SET last_programmes=0")
            else:
                ids = [int(i) for i in pack_ids]
                marks = ",".join("?" * len(ids)) or "NULL"
                n = db.execute(
                    f"DELETE FROM programmes WHERE channel_id IN (SELECT id FROM channels WHERE pack_id IN ({marks}))", ids).rowcount
                db.execute(f"UPDATE sources SET last_programmes=0 WHERE pack_id IN ({marks})", ids)
        return {"programmes_removed": n}

    def repair_data(self) -> dict:
        """Разовая «чистка»: буквальные \\uXXXX → буквы; битые строки (U+FFFD после неверной кодировки) и
        одновременные передачи одного канала удаляются — свежий сбор вернёт их правильными."""
        from .dsl import clean_text, fix_unicode_escapes
        fixed = 0
        with self.write() as db:
            # кракозябры вида «ÐÑÐ¾…» и обрывки «href='…'>Название» в уже собранных передачах (1.163)
            for r in db.execute(
                "SELECT id,title,subtitle,description FROM programmes WHERE title LIKE '%href=%' OR description LIKE '%href=%' OR title LIKE '%Ð%' "
                "OR title LIKE '%Ñ%' OR title LIKE '%Ã%' OR description LIKE '%Ð%' OR description LIKE '%Ñ%'"
            ).fetchall():
                new = (clean_text(r["title"] or ""), clean_text(r["subtitle"] or ""), clean_text(r["description"] or ""))
                if new != (r["title"] or "", r["subtitle"] or "", r["description"] or ""):
                    db.execute("UPDATE programmes SET title=?,subtitle=?,description=? WHERE id=?", (*new, r["id"]))
                    fixed += 1
            rows = db.execute(
                "SELECT id,title,subtitle,description FROM programmes WHERE title LIKE '%\\u0%' OR subtitle LIKE '%\\u0%' OR description LIKE '%\\u0%'"
            ).fetchall()
            for r in rows:
                db.execute("UPDATE programmes SET title=?,subtitle=?,description=? WHERE id=?",
                           (fix_unicode_escapes(r["title"] or ""), fix_unicode_escapes(r["subtitle"] or ""),
                            fix_unicode_escapes(r["description"] or ""), r["id"]))
                fixed += 1
            broken = db.execute(
                "DELETE FROM programmes WHERE instr(title, char(65533))>0 OR instr(description, char(65533))>0 OR instr(subtitle, char(65533))>0"
            ).rowcount
            dup = db.execute(
                "DELETE FROM programmes WHERE id NOT IN (SELECT MAX(id) FROM programmes GROUP BY channel_id, start_utc)"
            ).rowcount
        return {"escapes_fixed": fixed, "broken_removed": broken, "duplicates_removed": dup}

    def shift_seconds(self, pack_id: int) -> dict:
        """{id канала: сдвиг в секундах} = сдвиг набора + сдвиг его источника. Пустой словарь, если везде 0."""
        pack = self.one("SELECT time_shift FROM packs WHERE id=?", (pack_id,)) or {}
        base = float(pack.get("time_shift") or 0)
        rows = self.all("SELECT c.id, s.time_shift AS ss FROM channels c JOIN sources s ON s.id=c.source_id WHERE c.pack_id=?", (pack_id,))
        out = {r["id"]: round((base + float(r["ss"] or 0)) * 3600) for r in rows}
        return out if any(out.values()) else {}

    def shifts_overview(self) -> dict:
        """Где стоит сдвиг времени: наборы (ручной + зона источника) и источники внутри наборов."""
        packs = self.all("SELECT id, title, group_name, tz, time_shift, shift_zone FROM packs ORDER BY group_name, title")
        for p in packs:
            p["auto_now_h"] = zone_term(p["tz"], p["shift_zone"], time()) / 3600
        sources = self.all("SELECT s.id, s.name, s.time_shift, p.title AS pack FROM sources s JOIN packs p ON p.id=s.pack_id WHERE s.time_shift != 0 ORDER BY p.title, s.name")
        return {"packs": packs, "sources": sources}

    def pack_shift(self, pack_id: int) -> int:
        """Ручной сдвиг самого набора в секундах (для отметки в шапке страницы набора)."""
        pack = self.one("SELECT time_shift FROM packs WHERE id=?", (pack_id,)) or {}
        return round(float(pack.get("time_shift") or 0) * 3600)

    def channel_shift(self, channel_id: int) -> int:
        row = self.one("SELECT c.pack_id FROM channels c WHERE c.id=?", (channel_id,))
        return self.shift_seconds(row["pack_id"]).get(channel_id, 0) if row else 0

    def get_channel_guide(self, channel_id: int, day_str: str, tz_name: str = "Europe/Kyiv") -> list[dict]:
        tz = resolve_zone(tz_name)
        day_date = datetime.strptime(day_str, "%Y-%m-%d").date()
        start_dt = datetime.combine(day_date, datetime.min.time(), tz)
        end_dt = start_dt + timedelta(days=1)
        return self.all(
            """SELECT * FROM programmes
               WHERE channel_id=? AND stop_utc>? AND start_utc<?
               ORDER BY start_utc""",
            (channel_id, start_dt.timestamp(), end_dt.timestamp()),
        )

    def get_pack_programmes(self, pack_id: int, now: float | None = None) -> tuple[list[dict], list[dict]]:
        now = time() if now is None else now
        win_start = now - KEEP_PAST_DAYS * 86400
        win_end = now + KEEP_FUTURE_DAYS * 86400
        channels = self.all(
            "SELECT * FROM channels WHERE pack_id=? AND enabled=1 ORDER BY position, id",
            (pack_id,),
        )
        progs = self.all(
            """SELECT p.*, c.slug AS channel_slug
               FROM programmes p
               JOIN channels c ON c.id = p.channel_id
               WHERE c.pack_id=? AND c.enabled=1 AND p.stop_utc>=? AND p.start_utc<=?
               ORDER BY c.position, c.id, p.start_utc""",
            (pack_id, win_start, win_end),
        )
        return channels, progs

    # ---------- сверка со Stalker ----------
    def save_stalker_match(self, pack_id: int, prefix: str, channels: list[dict], found: dict, extra: list[dict], now: float | None = None, all_rows: list[dict] | None = None):
        now = time() if now is None else now
        ids = [c["id"] for c in channels]
        with self.write() as db:
            db.execute("DELETE FROM stalker_match WHERE channel_id IN (SELECT id FROM channels WHERE pack_id=?)", (pack_id,))
            for cid, rows in found.items():
                for r in rows:
                    db.execute("INSERT INTO stalker_match(channel_id,itv_id,number,name,xmltv_id,status,match) VALUES(?,?,?,?,?,?,?)",
                               (cid, r.get("id"), r.get("number"), r.get("name") or "", r.get("xmltv_id") or "", r.get("status"), r.get("match") or "exact"))
            slim = [{"id": r.get("id"), "number": r.get("number"), "name": r.get("name") or "", "xmltv_id": r.get("xmltv_id") or "",
                     "status": r.get("status")} for r in extra]
            allr = [{"id": r.get("id"), "number": r.get("number"), "name": r.get("name") or "", "xmltv_id": r.get("xmltv_id") or "",
                     "status": r.get("status")} for r in (all_rows or [])]
            db.execute(
                """INSERT INTO stalker_pack(pack_id,prefix,checked_at,total,found,missing,extra_json,all_json) VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(pack_id) DO UPDATE SET prefix=excluded.prefix, checked_at=excluded.checked_at, total=excluded.total,
                   found=excluded.found, missing=excluded.missing, extra_json=excluded.extra_json, all_json=excluded.all_json""",
                (pack_id, prefix, now, len(ids), len([i for i in ids if i in found]), len([i for i in ids if i not in found]),
                 json.dumps(slim, ensure_ascii=False), json.dumps(allr, ensure_ascii=False)))

    def get_stalker_pack(self, pack_id: int):
        row = self.one("SELECT * FROM stalker_pack WHERE pack_id=?", (pack_id,))
        if row:
            row["extra"] = json.loads(row.pop("extra_json") or "[]")
            row["all"] = json.loads(row.pop("all_json", None) or "[]")
        return row

    # ---------- ручной выбор ID Stalker (запоминается, сверка его больше не меняет) ----------
    def stalker_picks(self, pack_id: int) -> dict[int, str]:
        return {r["channel_id"]: r["xmltv_id"] for r in self.all(
            "SELECT p.channel_id, p.xmltv_id FROM stalker_pick p JOIN channels c ON c.id=p.channel_id WHERE c.pack_id=?", (pack_id,))}

    def set_stalker_pick(self, channel_id: int, xmltv_id: str | None, now: float | None = None) -> bool:
        """Запомнить выбранный ID (xmltv_id) или снять выбор (None). У канала остаётся только выбранное совпадение."""
        now = time() if now is None else now
        with self.write() as db:
            if not xmltv_id:
                db.execute("DELETE FROM stalker_pick WHERE channel_id=?", (channel_id,))
                return True
            have = db.execute("SELECT COUNT(*) FROM stalker_match WHERE channel_id=? AND xmltv_id=?", (channel_id, xmltv_id)).fetchone()[0]
            if not have:
                return False
            db.execute("DELETE FROM stalker_match WHERE channel_id=? AND xmltv_id<>?", (channel_id, xmltv_id))
            db.execute("UPDATE stalker_match SET match='manual' WHERE channel_id=?", (channel_id,))
            db.execute("INSERT INTO stalker_pick(channel_id,xmltv_id,picked_at) VALUES(?,?,?) ON CONFLICT(channel_id) DO UPDATE SET xmltv_id=excluded.xmltv_id, picked_at=excluded.picked_at",
                       (channel_id, xmltv_id, now))
        return True

    def stalker_matches(self, pack_id: int) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        for r in self.all("""SELECT m.* FROM stalker_match m JOIN channels c ON c.id=m.channel_id WHERE c.pack_id=? ORDER BY m.id""", (pack_id,)):
            out.setdefault(r["channel_id"], []).append(r)
        return out

    # ---------- сопоставление с TV Guide ПК ----------
    def save_pc_match(self, pack_id: int, pc_key: str, prefix: str, channels: list[dict], rows: list[dict], pc_total: int, now: float | None = None):
        now = time() if now is None else now
        with self.write() as db:
            db.execute("DELETE FROM pc_match WHERE channel_id IN (SELECT id FROM channels WHERE pack_id=?)", (pack_id,))
            have_pc, have_st = set(), set()
            for r in rows:
                st = r.get("stalker") or {}
                if r["pc_id"]:
                    have_pc.add(r["channel_id"])
                if st:
                    have_st.add(r["channel_id"])
                db.execute("INSERT INTO pc_match(channel_id,pc_id,pc_name,xmltv_id,itv_id,number,st_name,status,pc_key) VALUES(?,?,?,?,?,?,?,?,?)",
                           (r["channel_id"], r["pc_id"], r["pc_name"], r["xmltv_id"], st.get("id"), st.get("number"), st.get("name") or "", st.get("status"), r.get("pc_key") or ""))
            db.execute(
                """INSERT INTO pc_pack(pack_id,pc_key,prefix,checked_at,total,in_pc,in_stalker,pc_total) VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(pack_id) DO UPDATE SET pc_key=excluded.pc_key, prefix=excluded.prefix, checked_at=excluded.checked_at,
                   total=excluded.total, in_pc=excluded.in_pc, in_stalker=excluded.in_stalker, pc_total=excluded.pc_total""",
                (pack_id, pc_key, prefix, now, len(channels), len(have_pc), len(have_st), pc_total))

    def get_pc_pack(self, pack_id: int):
        return self.one("SELECT * FROM pc_pack WHERE pack_id=?", (pack_id,))

    def pc_matches(self, pack_id: int) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        for r in self.all("""SELECT m.* FROM pc_match m JOIN channels c ON c.id=m.channel_id WHERE c.pack_id=? ORDER BY m.id""", (pack_id,)):
            out.setdefault(r["channel_id"], []).append(r)
        return out

    # ---------- история сборов (runs) ----------
    def start_run(self, pack_id: int, source_id: int | None = None, now: float | None = None) -> int:
        now = time() if now is None else now
        with self.write() as db:
            cur = db.execute(
                "INSERT INTO runs(pack_id,source_id,started_at) VALUES(?,?,?)",
                (pack_id, source_id, now),
            )
            return cur.lastrowid

    def finish_run(self, run_id: int, ok: bool, channels: int, programmes: int, errors: list[dict], now: float | None = None):
        now = time() if now is None else now
        with self.write() as db:
            db.execute(
                "UPDATE runs SET finished_at=?, ok=?, channels=?, programmes=?, errors_json=? WHERE id=?",
                (now, int(bool(ok)), int(channels), int(programmes), json.dumps(errors, ensure_ascii=False), run_id),
            )

    def list_runs(self, pack_id: int | None = None, limit: int = 100) -> list[dict]:
        if pack_id is not None:
            rows = self.all(
                """SELECT r.*, s.name AS source_name, p.title AS pack_title
                   FROM runs r
                   LEFT JOIN sources s ON s.id = r.source_id
                   LEFT JOIN packs p ON p.id = r.pack_id
                   WHERE r.pack_id=? ORDER BY r.started_at DESC, r.id DESC LIMIT ?""",
                (pack_id, limit),
            )
        else:
            rows = self.all(
                """SELECT r.*, s.name AS source_name, p.title AS pack_title
                   FROM runs r
                   LEFT JOIN sources s ON s.id = r.source_id
                   LEFT JOIN packs p ON p.id = r.pack_id
                   ORDER BY r.started_at DESC, r.id DESC LIMIT ?""",
                (limit,),
            )
        for r in rows:
            r["errors"] = json.loads(r["errors_json"] or "[]")
        return rows

    def prune(self, now: float | None = None):
        now = time() if now is None else now
        win_start = now - KEEP_PAST_DAYS * 86400
        win_end = now + KEEP_FUTURE_DAYS * 86400
        runs_cutoff = now - KEEP_RUNS_DAYS * 86400
        with self.write() as db:
            db.execute("DELETE FROM programmes WHERE stop_utc<? OR start_utc>?", (win_start, win_end))
            db.execute("DELETE FROM runs WHERE started_at<?", (runs_cutoff,))
