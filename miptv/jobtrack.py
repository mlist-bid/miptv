"""Журнал запусков для «Календаря»: когда задача началась, сколько шла, какая была нагрузка процессора и с какого сервера.

Модули просто оборачивают работу в `with jobtrack.track(ключ, название, вид):`; пока панель не подключила журнал (`setup`), это ничего не делает.
"""
import os
import threading
import time as _time
from contextlib import contextmanager

_db = None
_server_of = lambda job: "operator"  # noqa: E731
KEEP_DAYS = 120
SAMPLE_EVERY = 5.0


def setup(db, server_of):
    global _db, _server_of
    with db.write() as conn:
        conn.executescript(
            """CREATE TABLE IF NOT EXISTS job_runs(
                   id INTEGER PRIMARY KEY, job TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '',
                   server TEXT NOT NULL DEFAULT 'operator', scheduled INTEGER NOT NULL DEFAULT 0, started REAL NOT NULL, finished REAL,
                   ok INTEGER, note TEXT NOT NULL DEFAULT '', cpu_avg REAL, cpu_max REAL, load1 REAL);
               CREATE INDEX IF NOT EXISTS job_runs_job ON job_runs(job, started);
               CREATE TABLE IF NOT EXISTS job_prefs(job TEXT PRIMARY KEY, server TEXT NOT NULL DEFAULT 'operator');""")
        for column in ("channels", "programmes"):
            try:
                conn.execute(f"ALTER TABLE job_runs ADD COLUMN {column} INTEGER")
            except Exception:  # noqa: BLE001 — колонка уже есть
                pass
        conn.execute("DELETE FROM job_runs WHERE started<?", (_time.time() - KEEP_DAYS * 86400,))
        conn.execute("UPDATE job_runs SET finished=started, ok=0, note='панель перезапустилась во время работы' WHERE finished IS NULL")
    _db, _server_of = db, server_of


def error_summary(errors, limit=3):
    """Короткая причина сбоя для журнала: первые ошибки вида «адрес: что случилось»."""
    items = []
    for e in errors or []:
        if isinstance(e, dict):
            where = str(e.get("url") or e.get("channel") or e.get("name") or "")
            where = where.split("//")[-1].split("/")[0] or where
            text = f"{where}: {e.get('error') or e.get('message') or ''}".strip(": ")
        else:
            text = str(e)
        if text and text not in items:
            items.append(text[:140])
    if not items:
        return ""
    more = len(errors) - len(items)
    return f" · ошибок {len(errors)}: " + "; ".join(items[:limit]) + (f" и ещё {more}" if more > 0 and len(items) >= limit else "")


class Handle:
    """ok и note можно менять внутри блока: по умолчанию успех, а исключение отмечает запуск как неудачный."""
    def __init__(self):
        self.ok, self.note = True, ""
        self.channels = self.programmes = None


def _busy(before, after):
    from .health import cpu_shares
    idle, _wait, _steal = cpu_shares(before, after)
    return None if idle is None else max(0.0, 100.0 - idle)


@contextmanager
def track(job, title, kind, scheduled=False):
    handle = Handle()
    if _db is None:
        yield handle
        return
    started = _time.time()
    try:
        with _db.write() as conn:
            run_id = conn.execute("INSERT INTO job_runs(job,title,kind,server,scheduled,started) VALUES(?,?,?,?,?,?)",
                                  (job, title, kind, _server_of(job), int(bool(scheduled)), started)).lastrowid
    except Exception:  # noqa: BLE001 — журнал не должен мешать самой работе
        yield handle
        return
    samples, stop = [], threading.Event()

    def sampler():
        from .health import read_cpu
        before = read_cpu()
        while not stop.wait(SAMPLE_EVERY):
            after = read_cpu()
            value = _busy(before, after)
            if value is not None:
                samples.append(value)
            before = after

    thread = threading.Thread(target=sampler, daemon=True, name="jobtrack")
    thread.start()
    try:
        yield handle
    except BaseException as error:
        handle.ok = False
        handle.note = handle.note or f"ошибка: {type(error).__name__}"
        raise
    finally:
        stop.set()
        try:
            load1 = os.getloadavg()[0]
        except (OSError, AttributeError):
            load1 = None
        avg = sum(samples) / len(samples) if samples else None
        try:
            with _db.write() as conn:
                conn.execute("UPDATE job_runs SET finished=?,ok=?,note=?,cpu_avg=?,cpu_max=?,load1=?,channels=?,programmes=? WHERE id=?",
                             (_time.time(), int(bool(handle.ok)), (handle.note or "")[:400], avg, max(samples) if samples else None, load1,
                              handle.channels, handle.programmes, run_id))
        except Exception:  # noqa: BLE001
            pass
