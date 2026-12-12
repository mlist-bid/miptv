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
    # tvarenasport.hr-ba: три канала Боснии имели другие id (arena4premium, arena5premium, arenasport7) и получали имя «Arena Sportarena4premium Bosnia»
    ("tvarenasport.hr-ba", "channels.ini", '"chanel-a3p" ]', '"chanel-a3p","arena4premium","arena5premium","arenasport7" ]'),
    ("tvarenasport.hr-ba", "channels.ini", '"Arena 3 Premium" ]', '"Arena 3 Premium","Arena 4 Premium","Arena 5 Premium"," 7" ]'),
    # dishtv.in (autotime): в «start» стоит время Индии (UTC+5:30) с пометкой Z — как в КИТ, вычитаем 5:30 и считаем результат в UTC
    ("dishtv.in", "schedule.ini", '\tresult = Date.Parse(Var[time], "yyyy-MM-ddTHH:mm:ssZ")\r\n\tincludes date',
     '\tresult = AddHours(Date.Parse(Var[time], "yyyy-MM-ddTHH:mm:ssZ"), -5.5)\r\n\tincludes date\r\n\tutc'),
]


# Полная замена файла, если в нём ещё старая вёрстка сайта: (префикс скрипта, файл, «старый признак», новый текст)
_SWEET_SCHEDULE = 'version="2.00"\n[settings]\n\tread line\n\tupdate all days\n\tthreads count = 1\n\n[url default] cookie[url_default]\n\twait = 0.8\n\n[url]\n\turl = "https://staticeu.sweet.tv/tv/epg/v3/" + Channel.Number + "/" + Date(Date.Current, "dd-MM-yyyy") + "/uk.json"\n\n  [container] all turn\n\tstart = "{\\"id\\":"\n\n  [container] var[title]\n\t!begin = "\\"text\\":"\n\t!begin = "\\""\n\t!end = "\\",\\"time_start\\":"\n\ttrim spaces\n  [title]\n\tresult = Var[title]\n\n\tseries end="# сезон, # и # с."\n\tseries end="# сезон, # і # с."\n\tseries end="# сезон, #-# с."\n\tseries end="# сезон, # с."\n\tseries end="# и # с."\n\tseries end="# і # с."\n\tseries end="#-# с."\n\tseries end="# с."\n\tseries end="# сезон, # эп."\n\tseries end="# эп."\n\tseries end="серия #."\n\tseries end="# ч."\n\n\tseries from="# сезон, # и # с. "\n\tseries from="# сезон, # і # с. "\n\tseries from="# сезон, #-# с. "\n\tseries from="# сезон, # с. "\n\tseries from="# и # с. "\n\tseries from="# і # с. "\n\tseries from="#-# с. "\n\tseries from="# с. "\n\tseries from="# сезон, # эп. "\n\tseries from="# эп. "\n\tseries from="серия #. "\n\tseries from="# ч. "\n\n\tcategory movie="х/ф"\n\tcategory movie="д/ф"\n\tcategory serial="т/с"\n\tcategory serial="х/с"\n\tcategory serial="д/с"\n\tcategory kids="м/ф"\n\tcategory kids="м/с"\n\tcategory kids="мульт"\n\tcategory sports="спорт"\n\tcategory sports="футбол"\n\tcategory sports="хоккей"\n\tcategory sports="uefa"\n\tcategory news="новост"\n\tcategory news="факты"\n\tcategory news="тсн"\n\tcategory news="новини"\n\tcategory news="час"\n\tcategory news="час новин"\n\tcategory news="время"\n\tcategory news="известия"\n\tcategory special="істори"\n\tcategory special="планет"\n\tcategory special="розруш"\n\tcategory special="знаки"\n\tcategory special="катастроф"\n\n  [container] var[time]\n\t!begin = "\\"time_start\\":"\n\t!end = ","\n  [time]\n\tresult = Date.AddSeconds(Date.Parse("01.01.1970", "dd.MM.yyyy"), Var[time])\n\tutc\n\tincludes date\n\n  [date current]\n\tresult = Date.Current\n\n;;  [container] var[series]\n;;\t!begin = ""\n;;\t!end = ""\n;  [series]\n;\tresult = Var[series]\n\n;;  [container] var[desc]\n;;\t!begin = ""\n;;\t!end = ""\n;  [desc]\n;\tresult = Var[desc]\n\n;;  [container] var[category]\n;;\t!begin = ""\n;;\t!end = ""\n;  [category]\n;\tresult = Var[category]\n\n;;  [container] arr[genre] ;all\n;;\t!begin = ""\n;;\t!end = ""\n;;\tsplit = ""\n;  [genre]\n;\tresult = Arr[genre]\n\n;;  [container] arr[director] ;all\n;;\t!begin = ""\n;;\t!end = ""\n;;\tsplit = ""\n;  [director]\n;\tresult = Arr[director]\n\n;;  [container] arr[actor] ;all\n;;\t!begin = ""\n;;\t!end = ""\n;;\tsplit = ""\n;  [actor]\n;\tresult = Arr[actor]\n\n;;  [container] var[country]\n;;\t!begin = ""\n;;\t!end = ""\n;  [country]\n;\tresult = Try(Var[country])\n\n;;  [container] var[year]\n;;\t!begin = ""\n;;\t!end = ""\n;  [year]\n;\tresult = Try(Var[year])\n\n;;  [container] var[rating]\n;;\t!begin = ""\n;;\t!end = ""\n;  [rating]\n;\tresult = ToRating(Var[rating], 10)\n\n;;  [container] var[other]\n;;\t!begin = ""\n;;\t!end = ""\n;  [other]\n;\tresult = Try(Var[other])\n'
# tv-programa-bg (тв-програма.bg): сайт перешёл на абсолютные ссылки /predavane/…, название и описание идут в одном <a> через « - »;
# жанр — первое слово описания («Филм, САЩ…», «Новинарска…»). Скрипт пересобран целиком.
_TVP_BG_SCHEDULE = 'version="2.00"\n[settings]\n\tchar set = "utf-8"\n\tupdate all days\n\n[url provider]\n\turl = Path.Provider + "/dates.txt"\n\n[page] var[weekday]\n\t!begin = "[\\"" + Date(Date.Current, "yyyy-MM-dd") + "\\">" + "|url="\n\t!end = "|"\n\ttrim spaces\n\n[page] var[label]\n\t!begin = "[\\"" + Date(Date.Current, "yyyy-MM-dd") + "\\">" + "|site3="\n\t!end = "|"\n\ttrim spaces\n\n[url]\n\turl = Channel.Number + Var[weekday] + "/"\n\n[global]\n\tstart = "</strong>, " + Var[label] + "</p>"\n\tfinish = "</table>"\n\n[container] all turn\n\tstart = "<td class=\\"timeHolder\\""\n\n[container] var[time]\n\t!begin = "<div class=\\"programTime\\">"\n\t!end = "</div>"\n\tdecode html\n\tremove xml tags\n\tremove duplicate spaces\n\ttrim spaces\n\n[container] var[title]\n\t!begin = "/predavane/"\n\t!end = "</a>"\n\tremove before = ">"\n\tdecode html\n\tremove xml tags\n\tremove duplicate spaces\n\ttrim spaces\n\tremove after = " - "\n\ttrim spaces\n\n[container] var[desc]\n\t!begin = "/predavane/"\n\t!end = "</a>"\n\tremove before = ">"\n\tdecode html\n\tremove xml tags\n\tremove duplicate spaces\n\ttrim spaces\n\t!begin = " - "\n\ttrim spaces\n\n[time]\n\tresult = Date.Parse(Var[time], "HH:mm")\n\n[title]\n\tresult = Var[title]\n\n[desc]\n\tresult = Try(Var[desc])\n\n[category]\n\tcategory sports = "спорт"\n\tcategory sports = "футбол"\n\tcategory sports = "баскетбол"\n\tcategory sports = "тенис"\n\tcategory news = "новинарска"\n\tcategory news = "новини"\n\tcategory news = "информационна емисия"\n\tcategory kids = "детски"\n\tcategory kids = "анимация"\n\tcategory kids = "анимационн"\n\tcategory serial = "сериал"\n\tcategory serial = "сез.1"\n\tcategory serial = "сез.2"\n\tcategory serial = "сез.3"\n\tcategory movie = "филм"\n\tcategory movie = "драма"\n\tcategory movie = "комедия"\n\tcategory movie = "трилър"\n\tcategory movie = "екшън"\n\tcategory special = "документал"\n\tcategory special = "научнопопуляр"\n\tcategory special = "пътепис"\n\tcategory special = "природа"\n'
REPLACE_FILES: list[tuple[str, str, str, str]] = [
    ("tv-programa-bg", "schedule.ini", '<a href=\\"/predavane/', _TVP_BG_SCHEDULE.replace("\n", "\r\n")),
    # sweet.tv: гид теперь берётся из статического JSON staticeu.sweet.tv/tv/epg/v3/<id>/<дата>/uk.json (скрипт оператора из рабочего KIT; время — UTC из epoch вместо +3 ч его KIT)
    ("sweet.tv", "schedule.ini", "epg-list_", _SWEET_SCHEDULE.replace("\n", "\r\n")),
    ("sweet.tv", "schedule.ini", "BroadcastEvent", _SWEET_SCHEDULE.replace("\n", "\r\n")),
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
    for prefix, fname, marker, new_text in REPLACE_FILES:
        if low.startswith(prefix) and marker in (out.get(fname) or ""):
            out[fname] = new_text
            changed = True
    return out, changed


# на странице месяц с маленькой буквы («11 декември 2026»); с большой подпись даты не находилась и передач «не нашлось»
_BG_MONTHS = ["януари", "февруари", "март", "април", "май", "юни", "юли", "август", "септември", "октомври", "ноември", "декември"]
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
