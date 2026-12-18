

def test_culprits_names_heaviest_processes_and_disk_waiters():
    from miptv.health import culprits
    before = {1: ("ffmpeg", "R", 100), 2: ("python3", "S", 50), 3: ("tar", "D", 0)}
    after = {1: ("ffmpeg", "R", 400), 2: ("python3", "S", 60), 3: ("tar", "D", 20), 4: ("ffmpeg", "D", 10)}
    text = culprits(before, after)
    assert text.startswith("ffmpeg ×2") and "ждут диск: 1" in text and "tar" in text


def test_thread_culprits_names_busy_thread_and_place():
    import sys
    import threading
    from miptv.health import thread_culprits
    me = threading.current_thread()
    before = {me.native_id: (me.name, 100)}
    after = {me.native_id: (me.name, 400)}          # +3 с процессора за 4 с = 75% ядра
    text = thread_culprits(before, after, 4, frames=sys._current_frames())
    assert "75% ядра" in text and "test_health.py" in text
    assert thread_culprits({}, after, 4) == "" and thread_culprits(before, after, 0) == ""
    assert thread_culprits(before, {me.native_id: (me.name, 101)}, 4) == ""   # почти не грузит — не пишем
