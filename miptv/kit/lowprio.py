"""Фоновая работа с EPG не должна отнимать процессор и диск у эфира.

Эфир — десятки процессов ffmpeg с приоритетом nice 10. Сбор EPG (разбор XML, запись в базу) шёл с обычным приоритетом
и на 4 ядрах отбирал процессор у каналов — картинка вставала. Теперь:
- enter(): текущий поток получает самый низкий приоритет процессора (nice 19) и «простаивающий» приоритет диска;
  потоки, которые он создаёт, наследуют его, поэтому достаточно обернуть вход рабочего потока (wrap);
- pace(): общий «потолок» процессора для всего сбора EPG — не более N % одного ядра (панель → EPG → Настройки EPG);
  если сбор съел больше, поток коротко спит."""
from __future__ import annotations

import os
import threading
from time import monotonic, sleep, thread_time

NICE = 19
_lock = threading.Lock()
_pct = 0.0           # 0 — без потолка
_win_start = 0.0
_win_used = 0.0
_last: dict[int, float] = {}


def set_cpu_pct(pct: float) -> None:
    global _pct
    _pct = max(0.0, float(pct or 0))


def cpu_pct() -> float:
    return _pct


def enter() -> None:
    """Понизить приоритет текущего потока (процессор и диск). Ошибки игнорируются (не Linux, нет прав)."""
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), NICE)
    except (AttributeError, OSError):
        pass
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        # ioprio_set(IOPRIO_WHO_PROCESS=1, tid, IOPRIO_CLASS_IDLE=3 << 13); номер вызова 251 на x86_64, 30 на aarch64
        import platform
        number = {"x86_64": 251, "aarch64": 30}.get(platform.machine())
        if number:
            libc.syscall(number, 1, threading.get_native_id(), 3 << 13)
    except Exception:  # noqa: BLE001
        pass


def wrap(fn):
    """Обёртка для target потока: сначала понижает приоритет, потом работает."""
    def run(*args, **kwargs):
        enter()
        return fn(*args, **kwargs)
    run.__name__ = getattr(fn, "__name__", "run")
    return run


def pace() -> float:
    """Вызывать в тяжёлых циклах. Если сбор EPG занял процессора больше потолка — подождать. Возвращает паузу (сек)."""
    global _win_start, _win_used
    if _pct <= 0:
        return 0.0
    ident, now_cpu, now = threading.get_ident(), thread_time(), monotonic()
    with _lock:
        prev = _last.get(ident, now_cpu)
        _last[ident] = now_cpu
        if not _win_start or now - _win_start > 10:
            _win_start, _win_used = now, 0.0
            return 0.0
        _win_used += max(0.0, now_cpu - prev)
        need = _win_used * 100.0 / _pct - (now - _win_start)
    if need > 0:
        need = min(need, 2.0)
        sleep(need)
        return need
    return 0.0
