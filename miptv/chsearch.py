"""Глобальный поиск канала по названию или ID — по всем собранным источникам: наборы EPG KIT, IPTVX, IPTVX Free, EPG.one и остальные."""
from __future__ import annotations

import re

LIMIT = 300
_cache: dict = {}  # путь файла -> (mtime, список каналов): чтобы не читать большие списки на каждый поиск


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").casefold().replace("ё", "е")).strip()


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _epgx_channels(epgx, path):
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    hit = _cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = epgx.read_json(path)
    except Exception:  # noqa: BLE001
        return []
    rows = [{"id": str(c.get("id", "")), "names": list(c.get("names") or []), "last": c.get("last"),
             "key": _norm(" ".join([str(c.get("id", ""))] + list(c.get("names") or [])))} for c in data.get("channels", [])]
    _cache[str(path)] = (mtime, rows)
    return rows


def search(services, query: str, limit: int = LIMIT) -> dict:
    """Возвращает {query, total, rows}: строки с источником, датой обновления и ссылками (панель и публичный сайт)."""
    q = _norm(query)
    if len(q) < 2:
        return {"query": query, "total": 0, "rows": [], "truncated": False}
    rows: list[dict] = []
    store = services.kit.store
    pat = _like(q)
    kit_rows = store.all(
        """SELECT c.id, c.name, c.slug, c.source_number, c.region, c.pack_id, c.source_id, c.checked_at, c.enabled, c.last_error,
                  p.title AS pack_title, p.slug AS pack_slug, p.enabled AS pack_enabled, p.last_build_at,
                  s.name AS source_name,
                  (SELECT COUNT(*) FROM programmes g WHERE g.channel_id=c.id) AS programmes,
                  (SELECT MAX(g.stop_utc) FROM programmes g WHERE g.channel_id=c.id) AS last_programme
           FROM channels c JOIN packs p ON p.id=c.pack_id LEFT JOIN sources s ON s.id=c.source_id
           WHERE lower(c.name) LIKE ? ESCAPE '\\' OR lower(c.slug) LIKE ? ESCAPE '\\' OR lower(c.source_number) LIKE ? ESCAPE '\\'
           ORDER BY p.title, c.name LIMIT ?""", (pat, pat, pat, limit + 1))
    # lower() в SQLite не знает кириллицу — добираем совпадения без учёта регистра на стороне Python
    if len(kit_rows) < limit:
        seen = {r["id"] for r in kit_rows}
        for r in store.all(
                """SELECT c.id, c.name, c.slug, c.source_number, c.region, c.pack_id, c.source_id, c.checked_at, c.enabled, c.last_error,
                          p.title AS pack_title, p.slug AS pack_slug, p.enabled AS pack_enabled, p.last_build_at, s.name AS source_name,
                          (SELECT COUNT(*) FROM programmes g WHERE g.channel_id=c.id) AS programmes,
                          (SELECT MAX(g.stop_utc) FROM programmes g WHERE g.channel_id=c.id) AS last_programme
                   FROM channels c JOIN packs p ON p.id=c.pack_id LEFT JOIN sources s ON s.id=c.source_id"""):
            if r["id"] not in seen and q in _norm(" ".join([r["name"], r["slug"], str(r["source_number"] or "")])):
                kit_rows.append(r)
    for r in kit_rows:
        rows.append({
            "kind": "kit", "group": "EPG KIT", "source": f"{r['pack_title']} · {r['source_name'] or '—'}", "name": r["name"],
            "id": r["slug"], "number": str(r["source_number"] or ""), "region": r.get("region") or "",
            "programmes": r["programmes"] or 0, "last_programme": r["last_programme"], "updated": r["checked_at"] or r["last_build_at"],
            "enabled": bool(r["enabled"] and r["pack_enabled"]), "error": r.get("last_error") or "",
            "panel": f"#epg/kit/{r['pack_id']}/guide/channel/{r['id']}", "view": f"/kit/view/{r['pack_slug']}/{r['id']}",
        })
    epgx = services.epgx
    for src in epgx.sources():
        try:
            if not epgx.enabled(src["id"]):
                continue
            path = epgx.public_path(src["id"], "channels.json.gz")
        except Exception:  # noqa: BLE001
            continue
        if path is None or not path.is_file():
            continue
        meta = epgx.meta(src["id"]) or {}
        for c in _epgx_channels(epgx, path):
            if q in c["key"]:
                rows.append({
                    "kind": "epgx", "group": "Файлы EPG", "source": src["name"], "name": ", ".join(c["names"][:3]) or c["id"], "id": c["id"],
                    "number": "", "region": "", "programmes": None, "last_programme": c["last"], "updated": meta.get("updated"),
                    "enabled": True, "error": "", "panel": "", "view": f"/epgx/view/{src['id']}/{c['id']}",
                    "source_view": f"/epgx/view/{src['id']}/?q={c['id']}",
                })
    total = len(rows)
    rows.sort(key=lambda r: (r["name"].casefold() != q, r["kind"], r["source"].casefold(), r["name"].casefold()))
    return {"query": query, "total": total, "rows": rows[:limit], "truncated": total > limit}
