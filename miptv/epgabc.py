"""Разбивка XMLTV-источника по первой цифре/букве ID канала: у каждой группы свои XML и XML.GZ (для Stalker, плееров — по частям).

Что лежит на диске (data/epgabc/):
  <источник>/<группа>.xml.gz   — каналы и передачи этой группы (группа: 0…9, a…z или other)
  <источник>/meta.json         — когда собрано, из какого файла, сколько каналов/передач/байт в каждой группе
Несжатый .xml отдаётся «на лету» из .xml.gz, на диске не хранится. Сборка потоковая (iterparse + временные файлы), не держит
файл в памяти; новая папка собирается рядом и подменяется целиком, поэтому плеер никогда не видит полусобранный набор.
Исходный файл только читается.
"""
import gzip
import json
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from time import time

KEY = re.compile(r"[0-9a-z]|other")
HEADER = b'<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="miptv-abc" generator-info-url="https://panel.mlist.bid">\n'
FOOTER = b"</tv>\n"


def bucket(channel_id):
    """Группа канала по первому символу ID: цифра или латинская буква, всё остальное — other."""
    first = (channel_id or "").strip()[:1].lower()
    return first if re.fullmatch(r"[0-9a-z]", first) else "other"


def order(keys):
    """Цифры, затем буквы, затем other."""
    return sorted(keys, key=lambda k: (k == "other", not k.isdigit(), k))


def split_source(source_path, target, progress=None):
    """Разбивает один XMLTV-файл по группам в папку target. Возвращает словарь с цифрами."""
    started = time()
    target.mkdir(parents=True)
    total = Path(source_path).stat().st_size
    raw = open(source_path, "rb")
    stream = gzip.GzipFile(fileobj=raw) if str(source_path).endswith(".gz") else raw
    work = Path(tempfile.mkdtemp(prefix="abc-", dir=target))
    chan_files, prog_files, counts = {}, {}, {}

    def part(table, key, suffix):
        if key not in table:
            table[key] = open(work / f"{key}.{suffix}", "wb")
            counts.setdefault(key, {"channels": 0, "programmes": 0})
        return table[key]

    try:
        root, seen, step = None, set(), 0
        for event, node in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = node
                continue
            if node.tag == "channel":
                cid = node.get("id") or ""
                if cid and cid not in seen:
                    seen.add(cid)
                    key = bucket(cid)
                    part(chan_files, key, "c").write(ET.tostring(node, encoding="utf-8") + b"\n")
                    counts[key]["channels"] += 1
            elif node.tag == "programme":
                key = bucket(node.get("channel"))
                part(prog_files, key, "p").write(ET.tostring(node, encoding="utf-8") + b"\n")
                counts[key]["programmes"] += 1
            else:
                continue
            node.clear()
            step += 1
            if step % 2000 == 0:
                root.clear()  # уже обработанные элементы не копим в памяти
                if progress:
                    progress(raw.tell() / max(total, 1) * 0.6, "чтение исходного файла")
        for handle in [*chan_files.values(), *prog_files.values()]:
            handle.close()
        meta_groups = {}
        keys = order(counts)
        for number, key in enumerate(keys):
            if progress:
                progress(0.6 + 0.4 * number / max(len(keys), 1), "запись файлов групп")
            path = target / f"{key}.xml.gz"
            with gzip.GzipFile(path, "wb", compresslevel=6, mtime=0) as out:
                out.write(HEADER)
                for table, suffix in ((chan_files, "c"), (prog_files, "p")):
                    if key in table:
                        with open(work / f"{key}.{suffix}", "rb") as part_file:
                            shutil.copyfileobj(part_file, out, 1 << 20)
                out.write(FOOTER)
            meta_groups[key] = {**counts[key], "size_gz": path.stat().st_size}
    finally:
        for handle in [*chan_files.values(), *prog_files.values()]:
            if not handle.closed:
                handle.close()
        raw.close()
        shutil.rmtree(work, ignore_errors=True)
    if progress:
        progress(1.0, "готово")
    return {"updated": int(time()), "seconds": round(time() - started, 1), "groups": meta_groups,
            "channels": sum(g["channels"] for g in meta_groups.values()), "programmes": sum(g["programmes"] for g in meta_groups.values())}


class Abc:
    """Хранилище разбивок: по одной папке на источник."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.running = ""

    def live(self, source_id):
        return self.directory / source_id

    def meta(self, source_id):
        try:
            return json.loads((self.live(source_id) / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None

    def stale(self, source):
        """Разбивки нет или она собрана из другого файла источника."""
        path = Path(source["path"])
        try:
            info = path.stat()
        except OSError:
            return False
        meta = self.meta(source["id"])
        return not (meta and meta.get("src_mtime") == info.st_mtime and meta.get("src_size") == info.st_size)

    def build(self, source, progress=None):
        source_id = source["id"]
        live, fresh, old = self.live(source_id), self.directory / (source_id + ".new"), self.directory / (source_id + ".old")
        for folder in (fresh, old):
            shutil.rmtree(folder, ignore_errors=True)
        info = Path(source["path"]).stat()
        self.running = source_id
        try:
            meta = split_source(source["path"], fresh, progress)
            meta.update(src_mtime=info.st_mtime, src_size=info.st_size, src_name=source["name"])
            (fresh / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            if live.exists():
                live.rename(old)
            fresh.rename(live)
            shutil.rmtree(old, ignore_errors=True)
        except Exception:
            shutil.rmtree(fresh, ignore_errors=True)
            raise
        finally:
            self.running = ""
        return meta

    def file(self, source_id, key):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", source_id) or not KEY.fullmatch(key):
            return None
        path = self.live(source_id) / f"{key}.xml.gz"
        return path if path.is_file() else None
