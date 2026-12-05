"""Общий «ограничитель» скорости скачивания EPG: чтобы сбор программ не забивал весь канал сервера (кинозалы не тормозили)."""
from threading import Lock
from time import monotonic, sleep

_lock = Lock()
_limit_bps = 0.0   # 0 — без ограничения
_next_free = 0.0


def set_limit(mbit: float) -> None:
    global _limit_bps
    _limit_bps = max(0.0, float(mbit or 0)) * 1_000_000


def limit_mbit() -> float:
    return _limit_bps / 1_000_000


def pace(nbytes: int) -> float:
    """Вызывается после загрузки nbytes: если общая скорость выше лимита, подождёт. Возвращает, сколько ждали (сек)."""
    global _next_free
    if _limit_bps <= 0 or nbytes <= 0:
        return 0.0
    duration = nbytes * 8 / _limit_bps
    with _lock:
        now = monotonic()
        start = max(now, _next_free)
        _next_free = start + duration
        wait = min(start - now, 20.0)
    if wait > 0:
        sleep(wait)
    return wait
