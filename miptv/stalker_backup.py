"""Резервные копии базы портала Stalker: ПЕРЕД любым изменением панель снимает копию нужных таблиц.

Копия — сжатый JSON в data/stalker-backups/ (itv, ch_links, tv_genre, epg_setting). Одна копия на серию правок:
если с последней прошло меньше 10 минут, новая не нужна — она уже «до». Если копию снять не удалось,
изменение НЕ выполняется. Восстановление возвращает изменённые и удалённые строки (чужие новые строки не трогает)."""
import gzip
import json
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException

TABLES = ("itv", "ch_links", "tv_genre", "epg_setting")
MAX_AGE = 600
KEEP = 60
WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE")


class StalkerBackup:
    def __init__(self, service):
        self.service = service
        self.dir = Path(service.config.root) / "data/stalker-backups"
        self.last = 0.0
        self.enabled = False

    def enable(self):
        """Подключает защиту: любая запись в базу портала сначала снимает копию (или не выполняется вообще)."""
        if self.enabled:
            return
        self.enabled = True
        real = self.service.db.execute

        def guarded(sql, args=()):
            if sql.lstrip()[:7].upper().startswith(WRITES):
                self.ensure("перед изменением")
            return real(sql, args)
        self.service.db.execute = guarded

    def ensure(self, reason, max_age=MAX_AGE):
        if not self.service.db.configured:
            return None
        from time import time
        if time() - self.last < max_age:
            return None
        return self.snapshot(reason)

    def snapshot(self, reason="вручную"):
        from time import time
        try:
            tables = {t: self.service.db.all(f"SELECT * FROM `{t}`") for t in TABLES}
            self.dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            path, n = self.dir / f"{stamp}.json.gz", 1
            while path.exists():     # две копии в одну секунду (например, «перед восстановлением») не затирают друг друга
                n += 1
                path = self.dir / f"{stamp}-{n}.json.gz"
            tmp = path.with_suffix(".tmp")
            with gzip.open(tmp, "wt", encoding="utf-8") as handle:
                json.dump({"at": stamp, "reason": reason, "tables": tables}, handle, ensure_ascii=False, default=str)
            tmp.replace(path)
        except HTTPException:
            raise
        except Exception as error:  # noqa: BLE001
            raise HTTPException(503, "Не удалось снять резервную копию базы Stalker — изменение НЕ выполнено: " + str(error)[:120]) from None
        self.last = time()
        for old in sorted(self.dir.glob("*.json.gz"))[:-KEEP]:
            old.unlink(missing_ok=True)
        return path.name

    def list(self):
        out = []
        for path in sorted(self.dir.glob("*.json.gz"), reverse=True) if self.dir.exists() else []:
            out.append({"name": path.name, "at": datetime.strptime(path.name[:15], "%Y%m%d-%H%M%S").strftime("%Y-%m-%d %H:%M:%S"),
                        "size": path.stat().st_size})
        return out

    def load(self, name):
        path = self.dir / Path(name).name
        if not path.name.endswith(".json.gz") or not path.exists():
            raise HTTPException(404, "Копия не найдена")
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return json.load(handle)

    def restore(self, admin, name):
        data = self.load(name)
        self.snapshot("перед восстановлением")      # даже восстановление можно отменить
        changed = {}
        for table in TABLES:
            rows = data["tables"].get(table) or []
            now = {r["id"]: r for r in self.service.db.all(f"SELECT * FROM `{table}`")}
            todo = [r for r in rows if now.get(r["id"]) != r]
            self.service.restore_rows(table, todo, replace=True)
            changed[table] = len(todo)
        self.service.log(admin, "restore", "backup", name, f"Восстановление из копии {name}: " + ", ".join(f"{t} {n}" for t, n in changed.items() if n), None, changed)
        self.service.forget()
        return changed
