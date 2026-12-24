from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
import json
import logging
import re
import sqlite3
from subprocess import TimeoutExpired
from threading import Event, RLock, Thread
from time import monotonic, sleep, time

from . import broken
from .config import SEGMENT, SLUG
from .media import MediaError, MediaInfo, describe_film, save_probe
from .portal import PortalDown, PortalError

LOG = logging.getLogger(__name__)
PREFETCH_SECONDS = 25
LOG_KEEP_SECONDS = 72 * 3600
PORTAL_RETRY_SECONDS = 60  # портал недоступен — пробуем снова раз в минуту, сколько нужно
# сколько раз подряд продолжаем один и тот же недоигранный фильм с того же места, прежде чем пропустить (30.11 ночью источник
# моргал 3,5 часа, и фильмы выбрасывались после трёх попыток — программа уезжала от эфира); между попытками пауза
RETRIES = 8
RETRY_PAUSE = 15
END_ZONE = 150  # секунд до конца фильма: обрыв/зависание здесь — фильм досмотрен, а не «битый» (110 фильмов попало в список зря)
STALL_SECONDS = 60  # поток не двигается (плейлист HLS не обновляется) — фильм считается зависшим
RETRY_DELAYS = (3, 10, 30)
IO_STALL_PCT = 40            # доля времени (за 10 с), когда все процессы сервера стоят в ожидании диска
FROZEN_STALL_SECONDS = 300   # при «замёрзшем» диске ждём дольше: ffmpeg жив и сам продолжит, перезапуск только добавит нагрузку


def disk_frozen(path="/proc/pressure/io"):
    """Диск сервера не отвечает (PSI io, строка full avg10). Нет PSI — считаем, что всё в порядке."""
    try:
        with open(path, encoding="ascii") as handle:
            for line in handle:
                if line.startswith("full"):
                    return float(re.search(r"avg10=([\d.]+)", line)[1]) >= IO_STALL_PCT
    except (OSError, TypeError, ValueError):
        pass
    return False


LINK_FAILS_LIMIT = 3
MUX_EARLY_SECONDS = 120  # падение мультиплексора раньше этого срока считается «фильм не принимается»
MUX_EARLY_LIMIT = 3      # столько раз подряд на одном фильме — фильм пропускается и уходит в «Битые фильмы»
BUSY_RETRY_SECONDS = 30  # база занята или сервер не успевает — это не вина канала, пробуем снова сколько нужно
REVIVE_AFTER = 300  # канал исчерпал быстрые попытки — сторож поднимет его снова через 5 минут
REVIVE_BATCH = 2   # и не больше двух каналов за проход, чтобы не запускать все ffmpeg разом


class SourceUnavailable(RuntimeError):
    pass


class LinkFailed(SourceUnavailable):
    """Портал не выдал ссылку на фильм: бывает у одного удалённого фильма, но подряд на разных — это сбой портала."""


@dataclass
class Prepared:
    film: dict
    url: str
    info: MediaInfo
    lease: ExitStack

    def close(self):
        self.lease.close()


def end_process(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


class Channel:
    def __init__(self, channel, database, config, schedule, pool, media, notify, retry_delays=RETRY_DELAYS):
        self.now_id = None
        self.skip_ids = set()   # фильмы, убранные из канала: если идёт такой — прерываем и идём дальше
        if not SLUG.fullmatch(channel):
            raise ValueError("Недопустимый идентификатор канала")
        self.id, self.db, self.config, self.schedule = channel, database, config, schedule
        self.pool, self.media, self.notify, self.retry_delays = pool, media, notify, retry_delays
        self.stop = Event()
        self.link_fails = 0
        self.early_mux = {}            # фильм -> сколько раз подряд мультиплексор падал вскоре после его старта
        self.remote_down_until = 0.0   # сервер эфира не ответил — до этого момента фильмы идут здесь
        self.running_on = None
        self.remote_note = None        # почему канал, назначенный на сервер эфира, сейчас идёт здесь
        self.film_process = None
        self.return_wait = 300.0       # через сколько секунд снова пробовать вернуться на сервер эфира (растёт при неудачах до 30 мин)
        self.return_at = 0.0
        self.hopping = False           # канал переносят на другой сервер: текущий фильм продолжится с того же места
        self.failed = False            # об остановке уже сообщили (переносится в новый поток при подъёме сторожем)
        self.ended_at = None           # когда поток канала закончился сам — для сторожа
        self.thread = Thread(target=self.run, daemon=True, name=f"channel-{channel}")
        self.lock = RLock()
        self.state, self.current, self.end, self.error = "starting", None, 0, None

    def title(self):
        row = self.db.one("SELECT name FROM channels WHERE id=?", (self.id,))
        return row["name"] if row else self.id

    def device(self):
        record = self.db.one("SELECT rules FROM channels WHERE id=?", (self.id,))
        try:
            return json.loads(record["rules"]).get("device") or None if record else None
        except (ValueError, TypeError):
            return None

    def server(self):
        """На каком сервере идёт тяжёлая часть эфира канала: None — здесь («Оператор»), иначе имя сервера эфира."""
        record = self.db.one("SELECT rules FROM channels WHERE id=?", (self.id,))
        try:
            wanted = json.loads(record["rules"]).get("server") if record else None
        except (ValueError, TypeError):
            wanted = None
        if not wanted or wanted == "operator" or monotonic() < self.remote_down_until:
            return None
        from .media import worker_ready
        return wanted if worker_ready(self.config, wanted) else None

    def back_to_server_due(self, began):
        """Пора ли вернуть канал на назначенный сервер эфира (проверка раз в ~20 с, попытки с нарастающей паузой 5→10→20→30 мин)."""
        now = monotonic()
        if now < self.remote_down_until or now < self.return_at or now - began < 30:
            return False
        self.return_at = now + 20      # саму базу читаем редко
        record = self.db.one("SELECT rules FROM channels WHERE id=?", (self.id,))
        try:
            wanted = json.loads(record["rules"]).get("server") if record else None
        except (ValueError, TypeError):
            wanted = None
        if not wanted or wanted == "operator":
            return False
        from .media import worker_ready
        if not worker_ready(self.config, wanted):
            return False
        self.return_at = now + self.return_wait
        self.log(f"Канал назначен на сервер «{wanted}», но идёт здесь — переношу обратно с этого же места")
        return True

    def status(self):
        next_film = self.schedule.peek(self.id)
        with self.lock:
            return dict(state=self.state, current=self.current, next=next_film["title"] if next_film else None,
                        seconds_left=max(0, int(self.end - time())) if self.current else 0, error=self.error,
                        server=self.running_on if self.current else None,
                        server_note=self.remote_note if self.current and not self.running_on else None,
                        device_mac=self.pool.owner_mac(self.id) if self.current else None)

    def on_change(self):
        """Подменяется супервизором: любое изменение состояния канала пересобирает EPG."""

    def set_state(self, state, current=None, end=0, error=None):
        with self.lock:
            changed = (self.state, self.current) != (state, current)
            self.state, self.current, self.end, self.error = state, current, end, error
        if changed:
            self.on_change()

    def log(self, message):
        """Строка журнала канала. Занятая база не должна обрывать идущий фильм — тогда строка остаётся в журнале службы."""
        try:
            self.save_log(message)
        except sqlite3.OperationalError as exc:
            LOG.warning("Канал %s: строка журнала не записана (%s)", self.id, exc)
        LOG.info("Канал %s: %s", self.id, message.replace("\r", " ").replace("\n", " "))

    def save_log(self, message):
        with self.db.write() as db:
            db.execute("INSERT INTO channel_log(channel,at,message) VALUES(?,?,?)", (self.id, time(), message))
            # журнал хранится сутки (и не больше 3000 записей на канал): к вечеру видно всё, что было днём; вчерашнее удаляется
            db.execute("DELETE FROM channel_log WHERE channel=? AND at < ?", (self.id, time() - LOG_KEEP_SECONDS))
            db.execute(
                """DELETE FROM channel_log WHERE channel=? AND id <
                   (SELECT id FROM channel_log WHERE channel=? ORDER BY id DESC LIMIT 1 OFFSET 2999)""",
                (self.id, self.id),
            )

    def incident(self, film, kind, minute=None, code=None, detail=""):
        """Сбой фильма — в вечный журнал (incidents); повторно падающий фильм попадает в «Битые фильмы»."""
        if not self.stop.is_set():
            try:
                broken.record(self.db, self.id, film, kind, minute, code, detail)
            except sqlite3.OperationalError as exc:
                LOG.warning("Канал %s: сбой не записан (%s)", self.id, exc)

    def prepare(self, film, timeout=60):
        if film["missing"] or film["suitable"] == 0:
            raise SourceUnavailable("Фильм больше недоступен или несовместим")
        with ExitStack() as stack:
            try:
                portal = stack.enter_context(self.pool.lease(self.stop, timeout=timeout, prefer=self.device(), owner=self.id,
                                                avoid=self.pool.scan_mac() if hasattr(self.pool, "scan_mac") else None))
            except PortalError:
                if timeout == 0:
                    return None
                raise
            try:
                url = portal.link(film["cmd"])
                if film["suitable"] == 1 and film["media"]:
                    info = MediaInfo(**json.loads(film["media"]))
                else:
                    info = self.media.probe(url)
                    save_probe(self.db, film, info)
            except PortalDown:
                raise  # портал лежит — это не вина фильма, фильм не пропускаем (канал подождёт и повторит)
            except (MediaError, PortalError) as exc:
                # раньше причина терялась («не удалось открыть» — и всё); сообщения портала/ffmpeg не содержат токенов
                kind = LinkFailed if "(create_link)" in str(exc) else SourceUnavailable
                raise kind(f"Не удалось открыть или проверить фильм: {str(exc)[:160]}") from None
            if not info.suitable:
                raise SourceUnavailable("Ошибка формата или фильм несовместим")
            return Prepared(film, url, info, stack.pop_all())

    def discard(self, prepared, film, reason):
        if prepared:
            prepared.close()
        if not self.stop.is_set():
            self.schedule.finish(self.id, film["id"], "skipped")
            self.log(f"Пропуск «{film['title']}» — {reason}")
            self.on_change()

    def clean_output(self, output):
        for item in output.iterdir():
            name = item.name.removesuffix(".tmp")
            if name == "index.m3u8" or SEGMENT.fullmatch(name):
                item.unlink(missing_ok=True)

    def errors_text(self):
        tail = getattr(self.media, "tail", None)
        text = tail(self.id, "film") if tail else ""
        return f" · ffmpeg: {text}" if text else ""

    def finish_mux(self, mux):
        """Мультиплексор фильма: закрыть вход, дать дописать последний сегмент; если завис — прервать."""
        try:
            if mux.stdin:
                mux.stdin.close()
        except OSError:
            pass
        deadline = monotonic() + 8
        while mux.poll() is None and monotonic() < deadline:
            sleep(0.1)
        end_process(mux)

    def run(self):
        try:
            self.broadcast()
        finally:
            self.ended_at = monotonic()

    def note(self, state, error=None):
        """Состояние и строка в журнале при сбое. Занятая база не должна убивать поток канала (22.12 в 01:08:
        «database is locked» внутри обработчика ошибки — и канал молча стоял до ручного запуска)."""
        try:
            self.set_state(state, error=error)
            if error:
                self.log(error)
        except Exception as exc:
            LOG.warning("Канал %s: не удалось записать состояние (%s): %s", self.id, type(exc).__name__, error)

    def broadcast(self):
        self.healthy = False
        attempt = 0

        def on_air():
            if self.failed:
                self.notify(f"miptv: канал {self.id} вернулся в эфир")
                self.failed = False

        while not self.stop.is_set():
            self.healthy = False
            failure = None
            try:
                self.set_state("starting")
                self.play(on_air)
            except (MediaError, PortalError, sqlite3.OperationalError, TimeoutExpired) as exc:
                failure = exc
                message = str(exc) if isinstance(exc, (MediaError, PortalError)) else f"Сервер перегружен ({type(exc).__name__}) — жду и повторяю"
            except Exception as exc:
                message = f"Внутренний сбой ({type(exc).__name__})"
            else:
                message = "Движок остановился"
            if self.stop.is_set():
                break
            self.note("error", message)
            if not self.failed:
                self.notify(f"miptv: канал {self.id} остановился")
                self.failed = True
            if isinstance(failure, PortalDown):
                # портал недоступен: канал не сдаётся, а раз в минуту пробует снова; расписание и фильмы не трогаем
                self.stop.wait(PORTAL_RETRY_SECONDS)
                continue
            if isinstance(failure, (sqlite3.OperationalError, TimeoutExpired)):
                self.stop.wait(BUSY_RETRY_SECONDS)
                continue
            if self.healthy:
                attempt = 0
            if attempt >= len(self.retry_delays):
                self.note("error", "Достигнут лимит автоматических перезапусков — попробую снова через 5 минут")
                return
            self.stop.wait(self.retry_delays[attempt])
            attempt += 1
        self.note("stopped")

    def play(self, on_air):
        output = self.config.root / "hls" / self.id
        output.mkdir(exist_ok=True)
        if output.is_symlink():
            raise MediaError("Неверный каталог HLS")
        self.clean_output(output)
        mux, started = None, False
        process, current, future, pending, prepared = None, None, None, None, None
        offset, misses = 0.0, 0
        crashes = {}
        cut_at = {}
        mux_died = False
        segment_seen = False
        survived = None
        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"prepare-{self.id}")
        try:
            while not self.stop.is_set():
                if misses >= 8:
                    raise MediaError("Слишком много недоступных фильмов подряд")
                self.schedule.fill(self.id)
                film = self.schedule.peek(self.id)
                if not film:
                    raise MediaError("Нет доступных фильмов по правилам канала")
                try:
                    if future:
                        prepared = future.result()
                        future = None
                        if prepared and (prepared.film["id"], prepared.film["cmd"]) != (film["id"], film["cmd"]):
                            prepared.close()
                            prepared = None
                    if not prepared and not self.stop.is_set():
                        prepared = self.prepare(film)
                except SourceUnavailable as exc:
                    self.link_fails = self.link_fails + 1 if isinstance(exc, LinkFailed) else 0
                    if self.link_fails >= LINK_FAILS_LIMIT:
                        # подряд на разных фильмах портал не выдаёт ссылки — это он, а не фильмы: ничего не пропускаем,
                        # канал ждёт минуту и пробует снова (так было 22.11 15:31–15:55: пропало ~50 фильмов)
                        if prepared:
                            prepared.close()
                        raise PortalDown("Портал не выдаёт ссылки на фильмы — жду и повторяю") from None
                    self.incident(pending if future else film, "source", detail=str(exc))
                    self.discard(prepared, pending if future else film, str(exc))
                    future, pending, prepared = None, None, None
                    misses += 1
                    continue
                pending = None
                self.link_fails = 0
                if self.stop.is_set():
                    break
                info = prepared.info
                if not self.schedule.claim(self.id, film, info.duration):
                    prepared.close()
                    prepared = None
                    continue
                current = film["id"]
                self.now_id = film["film_id"]   # id фильма (не записи расписания): по нему убранный из канала фильм узнаётся
                skip = min(film.get("resume") or 0, max(0, info.duration - 60))
                if skip > 0 and info.duration - skip < 120:
                    self.log(f"«{film['title']}» уже досмотрен почти до конца — иду к следующему")
                    self.schedule.finish(self.id, current, "played")
                    prepared.close()
                    prepared, current = None, None
                    self.now_id = None
                    continue
                remaining = info.duration - skip
                began, began_wall = monotonic(), time()
                stalled = False
                removed = False
                mux = self.media.hls(output, append=started, name=self.id, title=film["title"], service=self.title())
                started = True
                where = self.server()
                self.running_on = where
                if where:
                    self.remote_note = None
                process = self.media.film(prepared.url, info, offset, mux.stdin, skip, name=self.id,
                                          **({"remote": where} if where else {}))
                self.film_process = process
                self.set_state("playing", film["title"], time() + remaining)
                self.log(f"В эфире «{film['title']}» · {describe_film(info)}" + (f" · с {skip // 60:.0f} мин" if skip else "")
                         + (f" · сервер «{where}»" if where else ""))
                while process.poll() is None and not self.stop.wait(0.15):
                    if mux.poll() is not None:
                        # при остановке/обновлении админки мультиплексор может умереть раньше, чем канал получит сигнал «стоп»:
                        # подождём — иначе фильм ошибочно помечался «пропущен» и после перезапуска не продолжался
                        if self.stop.wait(3):
                            break
                        mux_died = True
                        if monotonic() - began < MUX_EARLY_SECONDS:
                            # мультиплексор не принял поток вскоре после старта; если так трижды подряд на одном фильме,
                            # виноват фильм (22.12 APOCALYPSE «Ледяной шторм»: падал через ~54 с, порог 30 с не срабатывал)
                            # (29.11 COMICS: «Черепашки-ниндзя» с 100-й минуты ровно перед концом файла),
                            # а не обновление панели: фильм пропускаем, а не пробуем с того же места до лимита перезапусков
                            fails = self.early_mux.get(film["film_id"], 0) + 1
                            self.early_mux = {film["film_id"]: fails}
                            if fails >= MUX_EARLY_LIMIT:
                                self.early_mux = {}
                                mux_died = False
                                self.log(f"«{film['title']}» не принимается в эфир (мультиплексор падает вскоре после старта) — пропускаю" + self.errors_text())
                                self.incident(film, "mux_reject", detail=self.errors_text())
                        # с причиной (хвост ffmpeg): 30.11 ночью причина обрывов осталась неизвестной, журнал ffmpeg перезаписывается
                        self.incident(film, "mux", None, detail=self.errors_text())
                        raise MediaError("HLS-мультиплексор завершился" + self.errors_text())
                    if film["film_id"] in self.skip_ids:
                        removed = True
                        end_process(process)
                        break
                    elapsed = monotonic() - began
                    if not where and self.back_to_server_due(began):
                        # канал назначен на сервер эфира, но идёт здесь (тот не ответил раньше): не ждать конца фильма (до 2–3 часов),
                        # а при первой возможности перенести с этого же места — иначе «Оператор» тащит чужую нагрузку
                        self.hopping = True
                        end_process(process)
                        break
                    if elapsed > remaining + 90:
                        end_process(process)
                        break
                    try:
                        moved = max(began_wall, (output / "index.m3u8").stat().st_mtime)
                    except OSError:
                        moved = began_wall
                    if time() - moved > STALL_SECONDS and (time() - moved > FROZEN_STALL_SECONDS or not disk_frozen()):
                        stalled = True
                        end_process(process)
                        break
                    if not segment_seen and (output / "index.m3u8").is_file():
                        segment_seen = True
                        survived = monotonic()
                        on_air()
                    if survived and monotonic() - survived >= 120:
                        self.healthy = True
                        if where:
                            self.return_wait = 300.0   # сервер эфира снова работает — паузу возврата сбрасываем
                    if future is None and remaining - elapsed <= PREFETCH_SECONDS:
                        pending = self.schedule.peek(self.id)
                        if pending:
                            future = worker.submit(self.prepare, pending, 0)
                code = process.poll()
                if self.stop.is_set():
                    break
                elapsed = monotonic() - began
                if self.hopping:
                    self.hopping = False
                    target = self.server()
                    self.log(f"Эфир переносится на сервер «{target or 'Оператор'}» — «{film['title']}» продолжается с этого места")
                    self.schedule.suspend(self.id, current)
                    offset += elapsed + 0.15
                elif removed:
                    self.skip_ids.discard(film["film_id"])
                    self.log(f"«{film['title']}» убран из канала — прерываю и иду дальше")
                    self.schedule.finish(self.id, current, "skipped")
                    offset += min(info.duration, elapsed) + 0.15
                elif where and code != 0 and elapsed < 30 and not stalled:
                    # ssh до сервера эфира не прошёл: фильм не пропускаем, 5 минут канал идёт здесь, потом снова пробует туда
                    self.remote_down_until = monotonic() + self.return_wait
                    self.return_at = self.remote_down_until
                    self.return_wait = min(self.return_wait * 2, 1800.0)
                    tail = self.errors_text()
                    self.remote_note = ("нет связи с хранилищем фильмов" if re.search(r"Connection|timed out|refused|Network", tail)
                                        else "ssh до сервера не прошёл" if code == 255 else f"ffmpeg там завершился с кодом {code}")
                    self.log(f"Сервер эфира «{where}» не смог начать фильм (код {code}) — «{film['title']}» идёт с «Оператора», через 5 минут снова попробую" + self.errors_text())
                    if skip > 0:
                        self.schedule.suspend(self.id, current)
                    else:
                        self.schedule.rewind(self.id, current)
                    offset += elapsed + 0.15
                elif (stalled or code not in (0, None)) and elapsed >= 30 and info.duration and skip + elapsed >= info.duration - END_ZONE:
                    # поток замер или ffmpeg споткнулся в самом конце: фильм по сути досмотрен — не «пропуск» и не повод считать файл битым
                    self.log(f"«{film['title']}» оборвался в конце ({(skip + elapsed) // 60:.0f} мин из {info.duration // 60:.0f}) — считаю досмотренным")
                    self.incident(film, "end", (skip + elapsed) // 60, code, f"из {info.duration // 60:.0f} мин" + self.errors_text())
                    self.schedule.finish(self.id, current, "played")
                    misses = 0
                    offset += max(remaining, elapsed) + 0.15
                elif stalled and elapsed < STALL_SECONDS + 20:
                    # за минуту не появилось ни одного сегмента: файл слишком тяжёлый/медленный на хранилище — не ждём, идём дальше
                    self.incident(film, "slow_start", 0, detail=f"не стартовал за {STALL_SECONDS} с" + self.errors_text())
                    self.discard(None, film, f"не стартовал за {STALL_SECONDS} с (большой или медленный файл — рекомендовано сжать/перекодировать)" + self.errors_text())
                    misses += 1
                    offset += min(info.duration, elapsed) + 0.15
                elif stalled and elapsed >= 30 and skip + elapsed < info.duration - 90 and crashes.get(film["id"], 0) < RETRIES:
                    # поток завис посреди фильма (сеть/источник моргнули): один раз продолжаем с этого же места, а не выбрасываем фильм
                    crashes[film["id"]] = crashes.get(film["id"], 0) + 1
                    self.log(f"Поток завис на {(skip + elapsed) // 60:.0f}-й минуте «{film['title']}» — продолжаю с этого места" + self.errors_text())
                    self.incident(film, "stall", (skip + elapsed) // 60, detail=self.errors_text())
                    self.schedule.suspend(self.id, current)
                    offset += elapsed + 0.15
                    self.stop.wait(RETRY_PAUSE)
                elif stalled:
                    self.incident(film, "stall_skip", (skip + elapsed) // 60, detail=self.errors_text())
                    self.discard(None, film, f"поток завис: плейлист не обновлялся {STALL_SECONDS} с" + self.errors_text())
                    misses += 1
                    offset += min(info.duration, elapsed) + 0.15
                elif (code == 0 and skip + elapsed < info.duration - 120 and info.duration - (skip + elapsed) <= 600
                      and skip + elapsed - cut_at.get(film["id"], -999) < 90):
                    # поток заново кончается там же, где и в прошлый раз: файл просто короче заявленной длительности — досматриваем
                    self.log(f"«{film['title']}»: файл кончается на {(skip + elapsed) // 60:.0f}-й минуте (заявлено {info.duration // 60:.0f}) — считаю досмотренным")
                    self.incident(film, "short", (skip + elapsed) // 60, 0, f"из {info.duration // 60:.0f} мин")
                    self.schedule.finish(self.id, current, "played")
                    misses = 0
                    offset += max(remaining, elapsed) + 0.15
                elif code == 0 and skip + elapsed < info.duration - 120 and crashes.get(film["id"], 0) < RETRIES:
                    # ffmpeg вышел «успешно», но фильм не досмотрен (его поток оборвался при обновлении или перезапуске панели
                    # раньше сигнала остановки): это не конец фильма — продолжаем с этого места, иначе фильм считается показанным,
                    # а программа (EPG) уезжает от эфира (30.11 «Американский пирог 3»: «сыгран» за 12 минут из 103)
                    crashes[film["id"]] = crashes.get(film["id"], 0) + 1
                    self.log(f"Поток «{film['title']}» закончился на {(skip + elapsed) // 60:.0f}-й минуте из {info.duration // 60:.0f} — продолжаю с этого места")
                    cut_at[film["id"]] = skip + elapsed
                    self.incident(film, "cut", (skip + elapsed) // 60, 0, f"из {info.duration // 60:.0f} мин")
                    self.schedule.suspend(self.id, current)
                    offset += elapsed + 0.15
                    self.stop.wait(RETRY_PAUSE)
                elif code == 0:
                    self.schedule.finish(self.id, current, "played")
                    misses = 0
                    offset += max(remaining, elapsed) + 0.15
                elif skip > 0 and elapsed < 30:
                    self.log("Не удалось продолжить фильм с середины — начинаю сначала")
                    self.schedule.rewind(self.id, current)
                    offset += elapsed + 0.15
                elif elapsed >= 30 and skip + elapsed < info.duration - 90 and crashes.get(film["id"], 0) < RETRIES:
                    # ffmpeg упал посреди фильма (например, код 183 — битый кусок звука в файле): фильм не выбрасываем,
                    # а продолжаем с этого же места; после трёх сбоев одного фильма — пропуск как раньше
                    crashes[film["id"]] = crashes.get(film["id"], 0) + 1
                    self.log(f"Сбой ffmpeg (код {code}) на {(skip + elapsed) // 60:.0f}-й минуте «{film['title']}» — продолжаю с этого места" + self.errors_text())
                    self.incident(film, "ffmpeg", (skip + elapsed) // 60, code, self.errors_text())
                    self.schedule.suspend(self.id, current)
                    offset += elapsed + 0.15
                    self.stop.wait(RETRY_PAUSE)
                else:
                    self.incident(film, "ffmpeg_skip", (skip + elapsed) // 60, code, self.errors_text())
                    self.discard(None, film, f"ffmpeg завершился с кодом {code}" + self.errors_text())
                    misses += 1
                    offset += min(info.duration, elapsed) + 0.15
                prepared.close()
                process, current, prepared = None, None, None
                self.now_id = None
                self.finish_mux(mux)
                mux = None
        finally:
            end_process(process)
            if mux:
                self.finish_mux(mux)
            if prepared:
                prepared.close()
            if current:
                # остановка канала или обрыв мультиплексора (обновление панели, перезапуск) — не вина фильма: он продолжится
                # с того же места, а не пропускается (22.11 20:49 так оборвался «Форсаж» на 40-й минуте)
                if self.stop.is_set() or mux_died:
                    self.schedule.suspend(self.id, current)
                else:
                    self.schedule.finish(self.id, current, "skipped")
            worker.shutdown(wait=True, cancel_futures=True)
            if future and not future.cancelled() and future.exception() is None:
                unused = future.result()
                if unused:
                    unused.close()
            self.clean_output(output)


class Supervisor:
    def __init__(self, database, config, schedule, pool, media, notify):
        self.db, self.config, self.schedule = database, config, schedule
        self.pool, self.media, self.notify = pool, media, notify
        self.channels = {}
        self.lock = RLock()
        self.on_change = lambda: None

    def restore(self, spacing=4.0, batch=2):
        """После перезапуска панели каналы запускаются по очереди (раньше — все разом, и 43 канала на 4 ядрах
        одновременно открывали фильмы: 28.11 сервер ушёл в нагрузку 70)."""
        self.schedule.recover()
        rows = self.db.all("SELECT id FROM channels WHERE desired=1")
        if not rows:
            return
        ids = [r["id"] for r in rows]
        for channel in ids[:batch]:
            self.control(channel, "start")
        if len(ids) > batch:
            Thread(target=self.restore_rest, args=(ids[batch:], spacing, batch), daemon=True, name="restore-channels").start()

    def restore_rest(self, ids, spacing, batch=2):
        """Остальные каналы — группами по batch раз в spacing секунд (44 канала ≈ 10 с): быстро для зрителей,
        но без одновременного старта всех ffmpeg. 30.11: после обновления 1.88 при группах по 4 раз в секунду нагрузка дошла до 61
        на 4 ядрах, поэтому теперь по 2 канала раз в 4 секунды (32 канала ≈ минута)."""
        self.restoring = Event()
        for start in range(0, len(ids), batch):
            if self.restoring.wait(spacing) or getattr(self, "closing", False):
                return
            for channel in ids[start:start + batch]:
                row = self.db.one("SELECT desired FROM channels WHERE id=?", (channel,))
                if row and row["desired"]:
                    self.control(channel, "start")

    def status(self, channel):
        with self.lock:
            runner = self.channels.get(channel)
            if runner:
                return runner.status()
            upcoming = self.schedule.peek(channel)
            return dict(state="stopped", current=None, next=upcoming["title"] if upcoming else None,
                        seconds_left=0, error=None, device_mac=None)

    def hop(self, channel):
        """Сервер эфира канала изменён: прерываем текущий процесс фильма — канал продолжит этот же фильм с того же
        места уже на новом сервере (стык как при обычной смене фильма)."""
        runner = self.channels.get(channel)
        process = runner.film_process if runner else None
        if runner and process and process.poll() is None:
            runner.hopping = True
            end_process(process)
            return True
        return False

    def skip_films(self, channel, film_ids):
        """Фильмы убрали из канала: если один из них идёт в эфире сейчас, канал его прерывает и переходит к следующему."""
        runner = self.channels.get(channel)
        if runner and runner.now_id in set(film_ids):
            runner.skip_ids.add(runner.now_id)

    def control(self, channel, action):
        with self.lock:
            old = self.channels.get(channel)
            if action == "start" and old and old.thread.is_alive() and not old.stop.is_set():
                return True
            with self.db.write() as db:
                db.execute("UPDATE channels SET desired=? WHERE id=?", (action != "stop", channel))
            if old and old.thread.is_alive():
                old.stop.set()
                old.thread.join(timeout=1)
                if old.thread.is_alive():
                    if action != "stop":
                        Thread(target=self.restart_when_stopped, args=(channel, old), daemon=True).start()
                    return True
            if action != "stop":
                self.start(channel)
            elif old:
                old.set_state("stopped")
            return True

    def start(self, channel):
        runner = Channel(channel, self.db, self.config, self.schedule, self.pool, self.media, self.notify)
        runner.on_change = lambda: self.on_change()
        previous = self.channels.get(channel)
        if previous:
            runner.failed = previous.failed
        self.channels[channel] = runner
        runner.thread.start()

    def restart_when_stopped(self, channel, old):
        old.thread.join()
        with self.lock:
            if self.channels.get(channel) is old and self.db.one("SELECT desired FROM channels WHERE id=?", (channel,))["desired"]:
                self.start(channel)

    def revive(self, after=REVIVE_AFTER, batch=REVIVE_BATCH):
        """Сторож: канал должен быть в эфире, а его поток закончился — запускаем снова (не более batch за проход)."""
        started = []
        with self.lock:
            if getattr(self, "closing", False):
                return started
            for channel, runner in list(self.channels.items()):
                if len(started) >= batch:
                    break
                if runner.thread.is_alive() or runner.stop.is_set() or runner.ended_at is None:
                    continue
                if monotonic() - runner.ended_at < after:
                    continue
                row = self.db.one("SELECT desired FROM channels WHERE id=?", (channel,))
                if not row or not row["desired"]:
                    continue
                self.start(channel)
                started.append(channel)
        for channel in started:
            LOG.info("Сторож поднял канал %s", channel)
        return started

    def forget(self, channel):
        with self.lock:
            runner = self.channels.get(channel)
            if runner and not runner.thread.is_alive():
                self.channels.pop(channel, None)

    def shutdown(self):
        self.closing = True
        if getattr(self, "restoring", None):
            self.restoring.set()
        with self.lock:
            for runner in self.channels.values():
                runner.stop.set()
            runners = list(self.channels.values())
        for runner in runners:
            runner.thread.join(timeout=3)
