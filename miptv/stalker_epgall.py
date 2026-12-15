"""«EPG сталкер портала отдельно»: один XMLTV-файл (xml.gz) со всеми каналами, которые уходят в Stalker.

Берём каждый включённый источник из таблицы epg_setting портала, у которого есть файл на самой панели (наборы EPG KIT и общий EPG
панели «…/epg.xml»), и сливаем их в один файл. ID каналов получают префикс источника — ровно как их видит Stalker (itv.xmltv_id).
Файл пересобирается, когда обновился любой из исходных файлов или набор источников изменился, и публикуется в EPG-центре
(источник «stalker-all»), откуда его берут приставки. Ничего в Stalker не пишется.
"""
import gzip
import json
import logging
import re
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from time import time
from urllib.parse import urlsplit

LOG = logging.getLogger(__name__)
SOURCE_ID = "stalker-all"
TITLE = "EPG сталкер портала отдельно"
MIN_GAP = 600  # не чаще раза в 10 минут


class StalkerEpgAll:
    def __init__(self, services):
        self.s = services
        self.dir = Path(services.config.root) / "data" / "stalker-epg-all"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "stalker-all.xml.gz"
        self.state_path = self.dir / "state.json"
        self.lock = threading.Lock()
        self.running = False
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}

    # ---------- входные файлы ----------
    def inputs(self):
        """[{prefix, path, title}] — включённые источники Stalker, чей файл лежит на панели."""
        out = []
        kit_dir = self.s.kit.out_dir
        for row in self.s.stalker.db.all("SELECT id, uri, id_prefix, status FROM epg_setting ORDER BY id"):
            uri = row["uri"] or ""
            prefix = row["id_prefix"] or ""
            if uri.startswith("-") or row["status"] or not prefix:
                continue
            m = re.search(r"/kit/([^/?#]+?)\.xml(?:\.gz)?(?:[?#]|$)", uri)
            if m:
                path = kit_dir / (m.group(1) + ".xml.gz")
                title = m.group(1)
            elif urlsplit(uri).path.rstrip("/") == "/epg.xml":
                path, title = self.s.epg.path("all", True), "общий EPG панели"
            else:
                continue
            if path.is_file():
                out.append({"prefix": prefix, "path": path, "title": title, "source": row["id"]})
        return out

    def signature(self, files):
        return [[str(f["path"]), f["prefix"], int(f["path"].stat().st_mtime), f["path"].stat().st_size] for f in files]

    def due(self):
        try:
            files = self.inputs()
        except Exception:  # noqa: BLE001 — Stalker недоступен
            return False
        return bool(files) and (self.signature(files) != self.state.get("signature") or not self.path.is_file())

    # ---------- сборка ----------
    def build(self, force=False):
        if not self.lock.acquire(blocking=False):
            return self.status()
        try:
            if not force and time() - self.state.get("built_at", 0) < MIN_GAP:
                return self.status()
            self.running = True
            files = self.inputs()
            if not files:
                raise RuntimeError("Нет ни одного источника Stalker с файлом на панели")
            started = time()
            tmp = self.path.with_suffix(".tmp")
            seen, channels, programmes, per_source = set(), 0, 0, []
            names = {}
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as out:
                out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="miptv stalker-all">\n')
                # программы пишем после всех каналов (так принято в XMLTV)
                body = tmp.with_suffix(".body")
                with gzip.open(body, "wt", encoding="utf-8", compresslevel=1) as prog:
                    for f in files:
                        prefix, n_ch, n_pr = f["prefix"], 0, 0
                        with gzip.open(f["path"], "rb") as src:
                            for _event, el in ET.iterparse(src, events=("end",)):
                                if el.tag == "channel":
                                    cid = prefix + (el.get("id") or "")
                                    if cid not in seen:
                                        seen.add(cid)
                                        el.set("id", cid)
                                        name = el.findtext("display-name") or ""
                                        names[cid] = name
                                        out.write(ET.tostring(el, encoding="unicode"))
                                        out.write("\n")
                                        n_ch += 1
                                    el.clear()
                                elif el.tag == "programme":
                                    cid = prefix + (el.get("channel") or "")
                                    if cid in seen:
                                        el.set("channel", cid)
                                        prog.write(ET.tostring(el, encoding="unicode"))
                                        prog.write("\n")
                                        n_pr += 1
                                    el.clear()
                        channels += n_ch
                        programmes += n_pr
                        per_source.append({"prefix": prefix, "title": f["title"], "channels": n_ch, "programmes": n_pr})
                with gzip.open(body, "rt", encoding="utf-8") as prog:
                    while True:
                        data = prog.read(1 << 20)
                        if not data:
                            break
                        out.write(data)
                body.unlink(missing_ok=True)
                out.write("</tv>\n")
            tmp.replace(self.path)
            self.state = {"built_at": time(), "seconds": round(time() - started, 1), "channels": channels, "programmes": programmes,
                          "size": self.path.stat().st_size, "signature": self.signature(files), "sources": per_source, "error": ""}
            self.save()
            self.publish()
            return self.status()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("EPG сталкер портала отдельно: сборка не удалась (%s)", type(exc).__name__)
            self.state["error"] = f"{type(exc).__name__}: {exc}"[:200]
            self.state["built_at"] = max(self.state.get("built_at", 0), time() - MIN_GAP + 120)   # повтор не раньше чем через 2 минуты
            self.save()
            return self.status()
        finally:
            self.running = False
            self.lock.release()

    def publish(self):
        """Первый раз включаем источник в EPG-центре, дальше его нарезкой управляет сам EPG-центр."""
        if self.state.get("published"):
            return
        try:
            self.s.epgx.set_enabled(SOURCE_ID, True)
            self.state["published"] = True
            self.save()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("EPG сталкер портала отдельно: не включился в EPG-центре (%s)", type(exc).__name__)

    def build_async(self, force=False):
        threading.Thread(target=self.build, args=(force,), daemon=True).start()

    def tick(self):
        if not self.lock.locked() and time() - self.state.get("built_at", 0) >= MIN_GAP and self.due():
            self.build()

    def save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)

    def status(self):
        st = {k: v for k, v in self.state.items() if k != "signature"}
        st.update(id=SOURCE_ID, title=TITLE, running=self.running, exists=self.path.is_file(),
                  url="/epgx/view/" + SOURCE_ID + "/", file="/api/admin/stalker/epgall/file")
        return st
