from dataclasses import asdict, dataclass
from base64 import b64encode
import json
import math
import re
import os
import subprocess

from .portal import UA

INPUT = ["-rw_timeout", "25000000", "-protocol_whitelist", "http,https,tcp,tls,crypto",
         "-user_agent", UA]


class MediaError(RuntimeError):
    pass


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    video: str
    width: int | None
    height: int | None
    audio: list
    audio_index: int | None
    audio_mode: str | None

    @property
    def suitable(self):
        return self.video == "h264" and self.audio_mode is not None and self.duration > 0


def select_streams(payload):
    streams = payload.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = []
    for stream in streams:
        if stream.get("codec_type") != "audio":
            continue
        tags = {k.lower(): str(v) for k, v in (stream.get("tags") or {}).items()}
        language, title = tags.get("language", ""), tags.get("title", "")
        russian = language.casefold() in ("rus", "ru") or bool(re.search(r"рус|russian|\brus\b", title, re.I))
        audio.append(dict(codec=stream.get("codec_name"), language=language, title=title, russian=russian))
    index = next((i for i, a in enumerate(audio) if a["russian"]), 0) if audio else None
    codec = audio[index]["codec"] if index is not None else None
    mode = None
    if codec and codec not in {"unknown", "none"}:
        mode = "copy" if codec in {"aac", "ac3", "eac3", "mp3"} else "aac"
    try:
        duration = float(payload.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    if not math.isfinite(duration) or duration < 0:
        duration = 0
    return MediaInfo(duration, video.get("codec_name", ""), video.get("width"),
                     video.get("height"), audio, index, mode)


def audio_plan(info):
    """Какие исходные дорожки идут в выходные 1 и 2: (русская, украинская или None). Номера — индексы звука в файле с нуля."""
    def is_lang(index, codes, pattern):
        track = info.audio[index]
        return track.get("language", "").casefold() in codes or bool(re.search(pattern, track.get("title", ""), re.I))
    russian = info.audio_index
    ukrainian = next((i for i in range(len(info.audio)) if i != russian and is_lang(i, ("ukr", "ua", "uk"), r"укр|ukrain")), None)
    return russian, ukrainian


def describe_film(info):
    """Одна строка для журнала: размер видео, дорожки в файле и что пошло в эфир."""
    russian, ukrainian = audio_plan(info)
    source = ", ".join(f"{(t.get('language') or '?')}/{t.get('codec') or '?'}" for t in info.audio) or "нет звука"
    out = "1 — русская (в файле №%s)" % (russian + 1) if russian is not None else "нет звука"
    out += "; 2 — украинская (№%s)" % (ukrainian + 1) if ukrainian is not None else "; 2 — копия русской"
    return f"{info.width}x{info.height} {info.video} · в файле: {source} · в эфир: {out}"


class Media:
    def __init__(self, config, run=subprocess.run, spawn=subprocess.Popen):
        self.config, self.run, self.spawn = config, run, spawn

    def probe(self, url):
        binary = self.config.get("FFPROBE", str(self.config.root / "bin/ffprobe"))
        args = [binary, "-v", "error", *INPUT, "-print_format", "json", "-show_streams",
                "-show_format", url]
        try:
            result = self.run(args, env=self.config.media_env(), stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=60, check=True)
            return select_streams(json.loads(result.stdout))
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
            raise MediaError("ffprobe не смог прочитать фильм") from None

    def hls(self, path, append=False, name="", title="", service=""):
        """HLS-мультиплексор одного фильма. Следующий фильм запускается с append=True: плейлист и нумерация сегментов
        продолжаются, а на стыке ставится EXT-X-DISCONTINUITY — без этой метки VLC и другие плееры зависают при смене
        параметров видео и их приходилось перезапускать вручную."""
        flags = "delete_segments+omit_endlist+independent_segments+program_date_time+temp_file"
        number = [] if append else ["-hls_start_number_source", "epoch"]
        if append:
            flags += "+append_list+discont_start"
        title = " ".join(str(title).split())[:120]
        service = " ".join(str(service).split())[:120]
        # VLC берёт «Название» и имя в списке воспроизведения из service_name, а «Издателя» — из service_provider.
        # Чтобы название фильма не подменяло имя канала в списке, в service_name — имя канала, а фильм — в service_provider.
        tags = ["-metadata", f"service_name={service or name}", "-metadata", f"service_provider={title or 'miptv'}"] if (service or name or title) else []
        return self.start(
            ["-fflags", "+genpts", "-f", "mpegts", "-i", "pipe:0", "-map", "0", "-c", "copy", *tags,
             "-f", "hls", "-hls_time", "6", "-hls_list_size", "12", "-hls_flags", flags, *number,
             "-hls_segment_filename", str(path / "seg_%010d.ts"), str(path / "index.m3u8")], stdin=subprocess.PIPE, stderr=self.errors(name, "mux"),
        )

    def film(self, url, info, offset, output, seek=0, name="", remote=None):
        """Раскладка звука у ВСЕХ фильмов одинакова: видео (copy) + ровно 2 дорожки AAC 48 кГц стерео с настоящим звуком:
        1 — русская, 2 — украинская (если в фильме есть). Если украинской нет, вторая дорожка — копия русской (без тишины и
        без чужих языков), чтобы набор дорожек не менялся: HLS-мультиплексор запоминает его по первому фильму."""
        caps = worker_caps(self.config, remote) if remote else set()
        russian, ukrainian = audio_plan(info)
        slots = [russian, russian if ukrainian is None else ukrainian]
        maps = ["-map", "0:v:0"]
        for slot in slots:
            maps += ["-map", f"0:a:{slot}"]
        names = [("rus", "Русский"), ("ukr", "Українська") if ukrainian is not None else ("rus", "Русский (дубль)")]
        tags = []
        for number, (code, title) in enumerate(names):
            tags += [f"-metadata:s:a:{number}", f"language={code}", f"-metadata:s:a:{number}", f"title={title}"]
        sound = ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "128k", "-ac", "2", "-ar", "48000", *tags]
        start = ["-ss", f"{seek:.0f}"] if seek and seek > 0 else []
        # источник (портал) нередко закрывает соединение посреди фильма — за сутки ~100 «обрывов» по всем каналам, каждый давал
        # перезапуск мультиплексора и зависание картинки у зрителей. ffmpeg сам переподключается с того же байта (Range);
        # если сервер Range не поддерживает, ffmpeg завершается как раньше, и канал продолжает «с этого места» по старой схеме.
        # ТОЛЬКО на этом сервере: на «Сталкере» принудительная команда (worker.py) пускает лишь свой список флагов и на любой другой
        # отвечает «отказ» (код 2) — из-за этого с 1.169.6 22 канала ушли со «Сталкера» на «Оператора» и перегрузили его
        again = ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_at_eof", "1", "-reconnect_delay_max", "8"] if str(url).startswith("http") and (not remote or "flex" in caps) else []
        fix_ps = [] if remote and "flex" not in caps else ["-bsf:v", "h264_mp4toannexb,dump_extra=freq=keyframe"]
        args = ["-loglevel", "info", "-nostats", "-re", *INPUT, *again, "-err_detect", "ignore_err", *start, "-i", url, *maps,
                "-c:v", "copy",
                # SPS/PPS в каждый ключевой кадр: у фильмов с «плавным обновлением» (intra-refresh, нет IDR) и после перехода на
                # середину фильма (-ss) параметры кадра были только в самом первом пакете, и плеер, подключившийся позже, писал
                # «non-existing PPS 0 referenced» — ни картинки, ни звука (11.12 ShowTime APOCALYPSE, «Земля будущего»)
                *fix_ps, *sound, "-disposition:a:0", "default", "-disposition:a:1", "0",
                "-sn", "-dn", "-muxdelay", "0", "-muxpreload", "0",
                "-output_ts_offset", f"{offset + 1.4:.3f}", "-f", "mpegts", "pipe:1"]
        if remote:
            bad = [a for a in args if a.startswith("-") and not a.lstrip("-").replace(".", "").isdigit()
                   and a not in WORKER_FLAGS | (WORKER_FLEX if "flex" in caps else set()) and not re.match(r"^-metadata:s:a:\d$", a)]
            if bad:  # не отправлять на «Сталкер» то, что его worker.py отклонит: лучше идти здесь, чем падать там
                raise MediaError("Флаги не разрешены на сервере эфира: " + " ".join(bad))
            # тяжёлая часть (чтение фильма и перекодирование звука) идёт на другом сервере; сюда приходит готовый
            # MPEG-TS через ssh, а HLS-мультиплексор (копирование, дёшево) и отдача потока остаются здесь
            return self.remote(remote, args, stdout=output, stderr=self.errors(name, "film"))
        return self.start(args, stdout=output, stderr=self.errors(name, "film"))

    def remote(self, server, args, **streams):
        command = worker_command(self.config, server, "film " + b64encode(json.dumps(args).encode()).decode())
        if not command:
            raise MediaError(f"Сервер эфира «{server}» не подключён")
        defaults = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            return self.spawn(command, **(defaults | streams))
        except OSError:
            raise MediaError("Не удалось запустить ssh до сервера эфира") from None

    def errors(self, name, kind):
        """Куда писать сообщения ffmpeg: logs/ffmpeg-<канал>-<film|mux>.log (film — с начала каждого фильма, mux — дописывается,
        до 512 КБ). Без этого причину зависания не видно. Нет каталога/прав — молча в никуда."""
        if not name:
            return subprocess.DEVNULL
        try:
            path = self.config.root / "logs" / f"ffmpeg-{name}-{kind}.log"
            mode = "w" if kind == "film" or (path.exists() and path.stat().st_size > 512 * 1024) else "a"
            return open(path, mode, encoding="utf-8", errors="replace")
        except OSError:
            return subprocess.DEVNULL

    def tail(self, name, kind="film", lines=4):
        """Последние строки журнала ffmpeg канала (для записи в журнал при сбое)."""
        try:
            text = (self.config.root / "logs" / f"ffmpeg-{name}-{kind}.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        keep = [line.strip() for line in text.splitlines() if line.strip() and "-disposition" not in line]
        return " | ".join(keep[-lines:])[-500:]

    def start(self, args, **streams):
        binary = self.config.get("FFMPEG", str(self.config.root / "bin/ffmpeg"))
        defaults = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            extra = {"preexec_fn": lambda: os.nice(10)} if self.spawn is subprocess.Popen else {}
            # ffmpeg идёт с пониженным приоритетом: сайт, портал и база оператора не должны ждать эфир
            return self.spawn([binary, "-hide_banner", "-loglevel", "warning", "-nostdin", *args],
                              env=self.config.media_env(), **(defaults | streams | extra))
        except OSError:
            raise MediaError("Не удалось запустить ffmpeg") from None


# флаги, которые пропускает worker.py на «Сталкере» (копия его FLAGS; менять только вместе с ним, см. tests/test_v1169.py)
WORKER_FLAGS = {"-loglevel", "-nostats", "-re", "-rw_timeout", "-protocol_whitelist", "-user_agent", "-err_detect", "-ss", "-i",
                "-map", "-c:v", "-c:a", "-aac_coder", "-b:a", "-ac", "-ar", "-disposition:a:0", "-disposition:a:1", "-sn", "-dn",
                "-muxdelay", "-muxpreload", "-output_ts_offset", "-f", "-fflags"}
# то, что worker.py на сервере эфира пускает ТОЛЬКО после обновления (команда «caps» отвечает «flex»)
WORKER_FLEX = {"-bsf:v", "-reconnect", "-reconnect_streamed", "-reconnect_at_eof", "-reconnect_delay_max"}
_caps_cache = {}
WORKERS = {"stalker": {"title": "Сталкер", "host": "5.9.79.186", "port": "8439"}}


def worker_paths(config, server):
    base = config.root / "data" / "worker" / server
    return base / "key", base / "known_hosts"


def worker_ready(config, server):
    if server not in WORKERS:
        return False
    key, hosts = worker_paths(config, server)
    return key.is_file() and hosts.is_file()


def worker_caps(config, server, ttl=120.0):
    """Что умеет принудительная команда на сервере эфира: «flex» — новые флаги ffmpeg (bsf, reconnect). Старая версия worker.py на
    «caps» отвечает отказом — тогда новые флаги не шлём (иначе ffmpeg там завершится с кодом 2). Ответ запоминается на ttl секунд."""
    import time
    hit = _caps_cache.get(server)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    caps = set()
    command = worker_command(config, server, "caps")
    if command:
        try:
            out = subprocess.run(command, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout
            caps = set(out.split())
        except (OSError, subprocess.SubprocessError):
            caps = set()
    _caps_cache[server] = (time.monotonic(), caps)
    return caps


def worker_command(config, server, remote_command):
    """ssh до сервера эфира: ключ панели с принудительной командой на той стороне (там разрешено только ffmpeg фильма)."""
    if not worker_ready(config, server):
        return None
    key, hosts = worker_paths(config, server)
    spec = WORKERS[server]
    return ["ssh", "-T", "-i", str(key), "-p", spec["port"], "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={hosts}",
            "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3", "-o", "LogLevel=ERROR", "root@" + spec["host"], remote_command]


def save_probe(database, film, info):
    with database.write() as db:
        db.execute(
            "UPDATE films SET suitable=?,media=?,minutes=COALESCE(?,minutes) WHERE id=? AND cmd=?",
            (info.suitable, json.dumps(asdict(info), ensure_ascii=False),
             info.duration / 60 if info.duration else None, film["film_id"], film["cmd"]),
        )
