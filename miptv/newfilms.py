"""Новинки каталога: после сканирования портала новые фильмы распределяются по каналам, которым они подходят по правилам.

Каналы со своим списком (франшизы, «только свои») и каналы-сериалы не трогаются: туда фильмы добавляет человек.
Канал, в который попал фильм, получает пересборку очереди и EPG.
"""
import json
import logging
from time import time

LOG = logging.getLogger("miptv.newfilms")


def distribute(services, since):
    """Распределяет по каналам фильмы, добавленные в каталог не раньше since. Возвращает {'films': N, 'channels': {id: n}}."""
    db = services.db
    ids = [row["id"] for row in db.all(
        "SELECT id FROM films WHERE added>=? AND missing=0 AND series IS NULL AND COALESCE(suitable,1)=1", (since,))]
    result = {}
    if not ids:
        return {"films": 0, "channels": result, "free": 0}
    wanted = set(ids)
    now = time()
    matched_channels = []
    with db.read() as conn:
        for record in db.all("SELECT id,rules FROM channels"):
            rules = json.loads(record["rules"])
            if rules.get("franchise") or rules.get("manual_only") or rules.get("sequential"):
                continue
            hit = [row["id"] for row in services.schedule.pool(conn, record["id"], rules) if row["id"] in wanted]
            if hit:
                matched_channels.append((record["id"], hit))
    with db.write() as conn:
        for channel_id, hit in matched_channels:
            for film_id in hit:
                conn.execute("INSERT OR IGNORE INTO film_news(film_id,channel,at) VALUES(?,?,?)", (film_id, channel_id, now))
            services.schedule.invalidate_auto(channel_id, conn, "в канал попали новинки каталога")
            result[channel_id] = len(hit)
            conn.execute("INSERT INTO channel_log(channel,at,message) VALUES(?,?,?)",
                         (channel_id, now, f"Новинки каталога: в канал попало фильмов — {len(hit)}"))
    if result:
        services.epg.request(services.schedule)
    placed = {fid for _, hit in matched_channels for fid in hit}
    return {"films": len(ids), "channels": result, "free": len([i for i in ids if i not in placed])}
