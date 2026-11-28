"""Сериалы портала Stalker → каналы «серия за серией».

Как портал отдаёт сериалы (проверено на реальном портале, скрипты miptv-series*.sh):
- каждый СЕЗОН — отдельная карточка «Название [S07] …» со списком номеров серий (поле series: [1, 2, …]);
- в cmd лежит прямая ссылка на первую серию (…/S07E01.mkv); ссылка на серию N — тот же путь с номером N
  (…/S07E02.mkv), токен выдаёт обычный create_link, как для фильмов;
- вложенных сезонов и серий портал не отдаёт, но поиск по названию (параметр search) работает.
Поэтому серии не сканируются целиком: сериал ищется по названию, а серии создаются в каталоге только для выбранного."""
from dataclasses import dataclass, field
import re
from threading import Event
from time import time

from .portal import PortalError

CATEGORY_PREFIX = "Сериал: "
SEARCH_PAGES = 5            # до 5 страниц по 14 карточек за один поиск
SEARCH_PAUSE = 1.0          # пауза между запросами к порталу (портал не нагружаем)
EPISODE_URL = re.compile(r"[Ee](\d+)(\.[A-Za-z0-9]{2,5})$")
SEASON_TAG = re.compile(r"\[S(\d+)\]", re.I)
TAIL_TAGS = re.compile(r"(?:\s*\[[^\]]*\])+\s*$")
FALLBACK_MINUTES = 40       # пока длительность неизвестна (дальше уточняется по первой серии сезона и при показе)

CYRILLIC = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґ",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                     "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya", "i", "yi", "ye", "g"]))


@dataclass
class Season:
    item_id: str
    name: str
    season: int
    episodes: list
    year: int | None
    cmd: str
    category: str = ""


@dataclass
class Show:
    base: str
    seasons: list = field(default_factory=list)

    @property
    def short(self):
        """Русское название (до « / »), как в таблице эфира и в EPG."""
        return self.base.split(" / ")[0].strip() or self.base

    @property
    def category(self):
        return CATEGORY_PREFIX + self.short

    def public(self):
        years = [s.year for s in self.seasons if s.year]
        return {"base": self.base, "title": self.short, "category": self.category,
                "seasons": [{"item_id": s.item_id, "season": s.season, "episodes": len(s.episodes), "year": s.year,
                             "name": s.name} for s in self.seasons],
                "episodes": sum(len(s.episodes) for s in self.seasons),
                "years": f"{min(years)}–{max(years)}" if years and min(years) != max(years) else (str(years[0]) if years else "")}


def number(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def base_name(name):
    """«Друзья / Друзі [S01] [ua] [ru]» → «Друзья / Друзі»."""
    text = str(name or "").strip()
    match = SEASON_TAG.search(text)
    text = text[:match.start()] if match else TAIL_TAGS.sub("", text)
    return " ".join(text.split())


def season_number(item):
    match = SEASON_TAG.search(str(item.get("name") or ""))
    if match:
        return int(match.group(1))
    found = re.search(r"/[Ss](\d+)/[^/]*$", str(item.get("cmd") or ""))
    return int(found.group(1)) if found else 1


def episode_url(cmd, episode):
    """Ссылка на серию: в имени файла первой серии меняется номер (E01 → E02), ширина номера сохраняется."""
    match = EPISODE_URL.search(cmd)
    if not match:
        raise PortalError("Не удаётся определить имя файла серии")
    return cmd[:match.start(1)] + str(int(episode)).zfill(len(match.group(1))) + match.group(2)


def usable(item):
    episodes = item.get("series")
    return (isinstance(episodes, list) and len(episodes) > 0 and isinstance(item.get("cmd"), str)
            and bool(EPISODE_URL.search(item["cmd"])) and item.get("id") is not None)


def group(items):
    """Карточки-сезоны → сериалы (по базовому названию), сезоны по порядку, без повторов."""
    shows, seen = {}, set()
    for item in items:
        if not usable(item) or str(item["id"]) in seen:
            continue
        seen.add(str(item["id"]))
        base = base_name(item.get("name"))
        if not base:
            continue
        episodes = sorted({n for n in (number(x) for x in item["series"]) if n and n > 0})
        if not episodes:
            continue
        shows.setdefault(base.casefold(), Show(base)).seasons.append(Season(
            str(item["id"]), str(item.get("name") or ""), season_number(item), episodes, number(item.get("year")),
            item["cmd"].strip(), str(item.get("category_id") or "")))
    for show in shows.values():
        # один и тот же сезон бывает в двух карточках (разные озвучки/категории): берём первую, чтобы серии не удваивались
        unique = {}
        for season in show.seasons:
            unique.setdefault(season.season, season)
        show.seasons = sorted(unique.values(), key=lambda s: s.season)
    return sorted(shows.values(), key=lambda s: s.short.casefold())


def search(portal, query, stop=None):
    """Поиск на портале по названию (во всех категориях): список сериалов с сезонами. Запросов немного, с паузой."""
    items, seen = [], set()
    with portal.scan_requests(stop or Event(), SEARCH_PAUSE):
        for page in range(1, SEARCH_PAGES + 1):
            response = portal.call("vod", "get_ordered_list", category="*", search=query, sortby="added", p=page)
            data = response.get("data") if isinstance(response, dict) else None
            if not data:
                break
            fresh = [item for item in data if str(item.get("id")) not in seen]
            if not fresh:
                break
            seen.update(str(item.get("id")) for item in fresh)
            items.extend(fresh)
            total = number(response.get("total_items"))
            if total and len(seen) >= total:
                break
    return group(items)


def slugify(text):
    """Идентификатор канала из названия: латиница, цифры, дефис."""
    out = "".join(CYRILLIC.get(ch, ch) for ch in text.casefold())
    out = re.sub(r"[^a-z0-9]+", "-", out).strip("-")[:40]
    return out or "series"


def episode_title(show, season, episode):
    return f"{show.short} · {season} сезон, {episode} серия"


def import_show(db, show, seasons, minutes_by_season=None):
    """Создаёт серии выбранных сезонов в каталоге (films): вне обычного каталога (колонка series), со своей
    «категорией» «Сериал: <название>», из которой канал берёт серии по порядку. Повторный вызов обновляет ссылки."""
    minutes_by_season = minutes_by_season or {}
    added = 0
    now = time()
    with db.write() as conn:
        for item in seasons:
            minutes = minutes_by_season.get(item.item_id) or FALLBACK_MINUTES
            for episode in item.episodes:
                title = episode_title(show, item.season, episode)
                key = f"{item.item_id}:{episode}"
                exists = conn.execute("SELECT 1 FROM films WHERE portal_id=?", (key,)).fetchone()
                conn.execute(
                    """INSERT INTO films(portal_id,title,original_title,year,minutes,cmd,hd,category,added,folded_title,
                                         series,season,episode)
                       VALUES(?,?,?,?,?,?,0,?,?,?,?,?,?) ON CONFLICT(portal_id) DO UPDATE SET
                       title=excluded.title,original_title=excluded.original_title,year=excluded.year,
                       cmd=excluded.cmd,category=excluded.category,missing=0,folded_title=excluded.folded_title,
                       series=excluded.series,season=excluded.season,episode=excluded.episode,
                       minutes=CASE WHEN films.cmd=excluded.cmd AND films.media IS NOT NULL THEN films.minutes
                                    ELSE excluded.minutes END,
                       suitable=CASE WHEN films.cmd=excluded.cmd THEN films.suitable END,
                       media=CASE WHEN films.cmd=excluded.cmd THEN films.media END""",
                    (key, title, show.base, item.year, minutes, episode_url(item.cmd, episode), show.category, now,
                     f"{title} {show.base}".casefold(), show.base, item.season, episode),
                )
                added += not exists
    return added
