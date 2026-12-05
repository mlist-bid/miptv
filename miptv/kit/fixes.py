"""Поправки скриптов KIT, которые пережили обновление KIT оператора.

Сайты меняют вёрстку, а скрипты у оператора остаются старыми. Здесь — точечные замены «было → стало»:
правка применяется только если старый текст ещё есть в файле (если оператор прислал уже свежий скрипт — ничего не трогаем),
и повторно при каждом обновлении KIT, поэтому после «обновил KIT в панели» ошибок не возвращается.
"""
from __future__ import annotations

from datetime import date, timedelta

# (префикс ключа скрипта, файл, было, стало)
_HOPHOP_TOKEN_URL = (
    "url = \"https://oyna.server-api.lfstrm.tv/user/v1/asset-tokens/v2?device.drm=wvm&app.version=3.10.7"
    "&app.hash=6a41e94c&app.buildDate=1787560360000&app.id=sequoia&app.buildType=portal&app.whitelabel=oyna"
    "&app.hostname=&app.env=&device.type=pc&device.brand=pc&device.model=none"
    "&device.uuid=d72cc7d0-ca36-45a9-a389-8c1e24b94b2d\""
)
FIXES: list[tuple[str, str, str, str]] = [
    # magentatv.de: CSRF-токен теперь приходит в теле ответа Authenticate («csrfToken»), а не в cookie
    ("web.magentatv.de", "schedule.ini",
     'var = Cookie[url_default, "https://api.prod.sngtv.magentatv.de/EPG/JSON/Authenticate", "CSRFSESSION"]',
     '!begin = "\\"csrfToken\\":\\""\r\n\t!end = "\\""'),
    # teleboy.ch: в ответе API поле «subtitle» больше не первое — элемент теперь начинается с «id»
    ("teleboy.ch", "schedule.ini", 'start = "{\\"subtitle\\":"', 'start = "{\\"id\\":"'),
    # hophop.tv: токен теперь отдаёт отдельный запрос, в HTML страницы его уже нет
    ("hophop.tv", "schedule.ini", 'url = "https://hophop.tv/channels/now"', _HOPHOP_TOKEN_URL),
]


def apply_fixes(key: str, files: dict[str, str]) -> tuple[dict[str, str], bool]:
    """Возвращает (файлы, изменилось ли что-то)."""
    out = dict(files)
    changed = False
    low = (key or "").lower()
    for prefix, fname, old, new in FIXES:
        if not low.startswith(prefix):
            continue
        text = out.get(fname)
        if text and old in text:
            out[fname] = text.replace(old, new)
            changed = True
    return out, changed


_BG_MONTHS = ["Януари", "Февруари", "Март", "Април", "Май", "Юни", "Юли", "Август", "Септември", "Октомври", "Ноември", "Декември"]
_BG_DAYS = ["Понеделник", "Вторник", "Сряда", "Четвъртък", "Петък", "Събота", "Неделя"]


def virtual_file(name: str) -> str | None:
    """Файлы, которых нет в присланном KIT, но которые скрипт ждёт (генерируем на лету, чтобы не устаревали)."""
    if name.lower() == "dates.txt":  # tv-programa-bg: день недели в адресе и подпись даты на странице
        today = date.today()
        lines = []
        for i in range(-3, 15):
            d = today + timedelta(days=i)
            # скрипт ищет подряд «["дата">|url=…|» и «["дата">|site3=…|» — по одной строке на каждое поле
            lines.append(f'["{d:%Y-%m-%d}">|url={_BG_DAYS[d.weekday()]}|]')
            lines.append(f'["{d:%Y-%m-%d}">|site3={d.day} {_BG_MONTHS[d.month - 1]} {d.year}|]')
        return "\n".join(lines)
    return None
