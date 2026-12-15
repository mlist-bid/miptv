

def test_culprits_names_heaviest_processes_and_disk_waiters():
    from miptv.health import culprits
    before = {1: ("ffmpeg", "R", 100), 2: ("python3", "S", 50), 3: ("tar", "D", 0)}
    after = {1: ("ffmpeg", "R", 400), 2: ("python3", "S", 60), 3: ("tar", "D", 20), 4: ("ffmpeg", "D", 10)}
    text = culprits(before, after)
    assert text.startswith("ffmpeg ×2") and "ждут диск: 1" in text and "tar" in text
