"""Интерпретатор скриптов KIT (schedule.ini, channels.ini, regions.ini, icons.ini)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
import html
import re
import threading
from time import sleep
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None



from .localproxy import handle as handle_local_proxy, is_local_proxy_url

_META_CHARSET = re.compile(rb"""charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.I)
_CZECH_LETTERS = set("ěščřžýáíéúůďťňóĚŠČŘŽÝÁÍÉÚŮĎŤŇÓ")


def smart_decode(raw: bytes, declared: str = "", header_charset: str = "") -> str:
    """Расшифровка ответа сайта. Явно заданная кодировка скрипта главнее; иначе utf-8,
    потом charset из заголовка/meta, потом чешская/центральноевропейская (cp1250 / iso-8859-2)
    или кириллица (cp1251) — что похоже на правду. Так чешские сайты не превращаются в кракозябры."""
    declared = (declared or "").strip().lower()
    if declared in ("utf-8", "utf8"):
        loose = raw.decode("utf-8", errors="replace")   # скрипт прямо сказал «utf-8» — верим, битые байты не повод читать иначе
        if loose.count("\ufffd") * 50 <= max(1, sum(1 for c in loose if ord(c) > 127)):
            return loose.removeprefix("\ufeff")
    if declared and declared not in ("utf-8", "utf8"):
        try:
            strict = raw.decode("utf-8")  # скрипт заявил старую кодировку, а сайт на деле отдаёт UTF-8 — верим самим байтам
            if any(ord(c) > 127 for c in strict):
                return strict.removeprefix("\ufeff")
        except UnicodeDecodeError:
            pass
        try:
            return raw.decode(declared, errors="replace")
        except LookupError:
            pass
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # почти весь текст — корректный UTF-8, но попался битый байт (обрыв, смесь кодировок на сайте): раньше страница целиком
        # читалась как cp1250 и болгарские названия превращались в «ÐÄŻÐ¾Ð…» (tv.traveltv.bg). Верим UTF-8, битое — в «�».
        loose = raw.decode("utf-8", errors="replace")
        high = sum(1 for c in loose if ord(c) > 127 and c != "\ufffd")
        bad = loose.count("\ufffd")
        if high >= 20 and bad * 50 <= high:
            return loose.removeprefix("\ufeff")
    candidates = []
    if header_charset:
        candidates.append(header_charset)
    m = _META_CHARSET.search(raw[:4096])
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    for enc in candidates:
        enc = enc.strip().lower()
        if enc in ("utf-8", "utf8"):
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    # кодировка нигде не указана: сравниваем кириллицу и чешский
    cyr = raw.decode("cp1251", errors="replace")
    letters = [c for c in cyr if c.isalpha()]
    if letters and sum("\u0400" <= c <= "\u04ff" for c in letters) / len(letters) > 0.5:
        return cyr
    try:
        return raw.decode("cp1250")
    except UnicodeDecodeError:
        return raw.decode("iso-8859-2", errors="replace")


class DslError(Exception):
    """Ошибка разбора или выполнения скрипта KIT."""


class UnsupportedProviderError(DslError):
    """Источник требует Chromium / WebView ([web] или chromium в имени)."""


@dataclass
class ChannelItem:
    number: str
    name: str
    icon_url: str = ""


@dataclass
class RegionItem:
    number: str
    name: str


@dataclass
class ProgrammeItem:
    start_utc: float
    stop_utc: float | None
    title: str
    subtitle: str = ""
    series: str = ""
    category: str = ""
    genres: list[str] = field(default_factory=list)
    description: str = ""
    country: str = ""
    year: int | None = None
    rating: str = ""
    director: list[str] = field(default_factory=list)
    actor: list[str] = field(default_factory=list)
    image_url: str = ""


PROVIDER_PREFIX = "__kit_provider__/"
_TL = threading.local()  # fetcher текущего потока: из него Cookie[…] читает куки скачанных страниц

MONTHS = {
    "ru": {
        "январь": 1, "января": 1, "февраль": 2, "февраля": 2, "март": 3, "марта": 3,
        "апрель": 4, "апреля": 4, "май": 5, "мая": 5, "июнь": 6, "июня": 6,
        "июль": 7, "июля": 7, "август": 8, "августа": 8, "сентябрь": 9, "сентября": 9,
        "октябрь": 10, "октября": 10, "ноябрь": 11, "ноября": 11, "декабрь": 12, "декабря": 12,
    },
    "uk": {
        "січень": 1, "січня": 1, "лютий": 2, "лютого": 2, "березень": 3, "березня": 3,
        "квітень": 4, "квітня": 4, "травень": 5, "травня": 5, "червень": 6, "червня": 6,
        "липень": 7, "липня": 7, "серпень": 8, "серпня": 8, "вересень": 9, "вересня": 9,
        "жовтень": 10, "жовтня": 10, "листопад": 11, "листопада": 11, "грудень": 12, "грудня": 12,
    },
    "it": {
        "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6,
        "luglio": 7, "agosto": 8, "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12,
        "gen": 1, "feb": 2, "mar": 3, "apr": 4, "mag": 5, "giu": 6,
        "lug": 7, "ago": 8, "set": 9, "ott": 10, "nov": 11, "dic": 12,
    },
    "en": {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
        "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
        "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    },
}


# Названия месяцев других языков (1.169): раньше были только ru/uk/it/en — у остальных (ro, pl, cs, de, fr, bg, …) дата со словом-месяцем
# не читалась, и ВСЕ дни страницы склеивались в один день (digisport.ro: 7 дней в одном сегодняшнем дне, передачи наползали друг на друга).
_MONTH_NAMES = {
    "ro": "ianuarie februarie martie aprilie mai iunie iulie august septembrie octombrie noiembrie decembrie",
    "pl": "stycznia|styczeń lutego|luty marca|marzec kwietnia|kwiecień maja|maj czerwca|czerwiec lipca|lipiec sierpnia|sierpień września|wrzesień października|październik listopada|listopad grudnia|grudzień",
    "cs": "ledna|leden února|únor března|březen dubna|duben května|květen června|červen července|červenec srpna|srpen září října|říjen listopadu|listopad prosince|prosinec",
    "sk": "januára|január februára|február marca|marec apríla|apríl mája|máj júna|jún júla|júl augusta|august septembra|september októbra|október novembra|november decembra|december",
    "hu": "január február március április május június július augusztus szeptember október november december",
    "de": "januar|jänner februar|feber märz|maerz april mai juni juli august september oktober november dezember",
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre|setiembre octubre noviembre diciembre",
    "pt": "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro",
    "nl": "januari februari maart april mei juni juli augustus september oktober november december",
    "sv": "januari februari mars april maj juni juli augusti september oktober november december",
    "da": "januar februar marts april maj juni juli august september oktober november december",
    "no": "januar februar mars april mai juni juli august september oktober november desember",
    "fi": "tammikuuta|tammikuu helmikuuta|helmikuu maaliskuuta|maaliskuu huhtikuuta|huhtikuu toukokuuta|toukokuu kesäkuuta|kesäkuu heinäkuuta|heinäkuu elokuuta|elokuu syyskuuta|syyskuu lokakuuta|lokakuu marraskuuta|marraskuu joulukuuta|joulukuu",
    "tr": "ocak şubat mart nisan mayıs haziran temmuz ağustos eylül ekim kasım aralık",
    "el": "ιανουαρίου|ιανουάριος φεβρουαρίου|φεβρουάριος μαρτίου|μάρτιος απριλίου|απρίλιος μαΐου|μάιος ιουνίου|ιούνιος ιουλίου|ιούλιος αυγούστου|αύγουστος σεπτεμβρίου|σεπτέμβριος οκτωβρίου|οκτώβριος νοεμβρίου|νοέμβριος δεκεμβρίου|δεκέμβριος",
    "bg": "януари февруари март април май юни юли август септември октомври ноември декември",
    "sr": "januar|јануар|januara|јануара februar|фебруар|februara|фебруара mart|март|marta|марта april|април|aprila|априла maj|мај|maja|маја jun|јун|juni|juna|јуна jul|јул|juli|jula|јула avgust|август|avgusta|августа septembar|септембар|septembra|септембра oktobar|октобар|oktobra|октобра novembar|новембар|novembra|новембра decembar|децембар|decembra|децембра",
    "hr": "siječanj|siječnja|sijecnja veljača|veljače|veljace ožujak|ožujka|ozujka travanj|travnja svibanj|svibnja lipanj|lipnja srpanj|srpnja kolovoz|kolovoza rujan|rujna listopad|listopada studeni|studenoga|studenog prosinac|prosinca",
    "sl": "januar februar marec april maj junij julij avgust september oktober november december",
    "lt": "sausio|sausis vasario|vasaris kovo|kovas balandžio|balandis gegužės|gegužė birželio|birželis liepos|liepa rugpjūčio|rugpjūtis rugsėjo|rugsėjis spalio|spalis lapkričio|lapkritis gruodžio|gruodis",
    "lv": "janvāris|janvāra februāris|februāra marts|marta aprīlis|aprīļa maijs|maija jūnijs|jūnija jūlijs|jūlija augusts|augusta septembris|septembra oktobris|oktobra novembris|novembra decembris|decembra",
    "et": "jaanuar veebruar märts aprill mai juuni juuli august september oktoober november detsember",
    "be": "студзеня|студзень лютага|люты сакавіка|сакавік красавіка|красавік мая|май чэрвеня|чэрвень ліпеня|ліпень жніўня|жнівень верасня|верасень кастрычніка|кастрычнік лістапада|лістапад снежня|снежань",
    "hy": "հունվար|հունվարի փետրվար|փետրվարի մարտ|մարտի ապրիլ|ապրիլի մայիս|մայիսի հունիս|հունիսի հուլիս|հուլիսի օգոստոս|օգոստոսի սեպտեմբեր|սեպտեմբերի հոկտեմբեր|հոկտեմբերի նոյեմբեր|նոյեմբերի դեկտեմբեր|դեկտեմբերի",
    "ka": "იანვარი|იანვარს თებერვალი|თებერვალს მარტი|მარტს აპრილი|აპრილს მაისი|მაისს ივნისი|ივნისს ივლისი|ივლისს აგვისტო|აგვისტოს სექტემბერი|სექტემბერს ოქტომბერი|ოქტომბერს ნოემბერი|ნოემბერს დეკემბერი|დეკემბერს",
    "kk": "қаңтар ақпан наурыз сәуір мамыр маусым шілде тамыз қыркүйек қазан қараша желтоқсан",
}


def _fold(text: str) -> str:
    """Без диакритики и в нижнем регистре: «Decembrie»/«décembre»/«grudzień» сравниваются по буквам без значков."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", str(text).casefold()) if not unicodedata.combining(c))


for _lang, _line in _MONTH_NAMES.items():
    _map = MONTHS.setdefault(_lang, {})
    for _num, _group in enumerate(_line.split(), start=1):
        for _name in _group.split("|"):
            _map[_name.casefold()] = _num
            _map[_fold(_name)] = _num
            if _name.isascii() and len(_name) > 4:
                _map.setdefault(_name[:3].casefold(), _num)   # «dec», «gru», «ian»

ALL_MONTHS: dict[str, int] = {}
for _lang_map in MONTHS.values():
    ALL_MONTHS.update(_lang_map)

WEEKDAYS_FULL = {
    "ru": ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"],
    "uk": ["понеділок", "вівторок", "середа", "четвер", "п'ятниця", "субота", "неділя"],
    "it": ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
}
WEEKDAYS_SHORT = {
    "ru": ["пн", "вт", "ср", "чт", "пт", "сб", "вс"],
    "uk": ["пн", "вт", "ср", "чт", "пт", "сб", "нд"],
    "it": ["lun", "mar", "mer", "gio", "ven", "sab", "dom"],
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
}
MONTHS_FULL = {
    "ru": ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"],
    "uk": ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"],
    "it": ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
}

CATEGORY_NAMES = {
    "movie": "Фильмы",
    "serial": "Сериалы",
    "kids": "Детские",
    "sports": "Спорт",
    "news": "Новости",
    "special": "Познавательные",
}


# Сайты вида vsetv.com показывают время в поясе, который угадывают по IP посетителя
# (<select name="timezone"> с отмеченным пунктом). KIT этого не учитывает — у кооператора
# страница приходила в другом поясе, и программа Украины уезжала на часы. Читаем пояс со страницы.
VSETV_TZ = {
    "1": "Europe/Kyiv", "2": "Europe/London", "3": "Europe/Berlin", "4": "Europe/Sofia",
    "5": "Europe/Chisinau", "6": "Europe/Minsk", "7": "Europe/Riga", "8": "Asia/Jerusalem",
    "9": "Asia/Tbilisi", "10": "Asia/Tashkent", "11": "Asia/Aqtobe", "12": "Asia/Almaty",
    "13": "Europe/Kaliningrad", "14": "Europe/Moscow", "15": "Asia/Yekaterinburg", "16": "Asia/Omsk",
    "17": "Asia/Krasnoyarsk", "18": "Asia/Irkutsk", "19": "Asia/Yakutsk", "20": "Asia/Vladivostok",
    "21": "Asia/Srednekolymsk", "22": "Asia/Baku", "23": "Europe/Samara", "24": "Asia/Kamchatka",
}
_PAGE_TZ_RE = re.compile(r'<select[^>]*name=["\']?timezone["\']?[^>]*>(.*?)</select>', re.I | re.S)
_PAGE_TZ_SEL_RE = re.compile(r'<option[^>]*value=["\']?(\d+)["\']?[^>]*\bselected\b', re.I)


def detect_page_timezone(page_text: str) -> ZoneInfo | None:
    """Пояс времени, в котором сайт отдал страницу (если сайт это пишет), иначе None."""
    if not page_text or "timezone" not in page_text:
        return None
    m = _PAGE_TZ_RE.search(page_text)
    if not m:
        return None
    sel = _PAGE_TZ_SEL_RE.search(m.group(1))
    name = VSETV_TZ.get(sel.group(1)) if sel else None
    try:
        return ZoneInfo(name) if name else None
    except Exception:  # noqa: BLE001
        return None


def is_chromium_provider(provider_key: str, files: dict[str, str] | None = None) -> bool:
    if "chrom" in (provider_key or "").lower():
        return True
    if files:
        for name in ("schedule.ini", "channels.ini", "regions.ini", "icons.ini"):
            text = files.get(name, "")
            for line in text.splitlines():
                s = _strip_comment(line).strip()
                if re.match(r"^\[(?:fd\s+)?web(?:\s+[^\]]*)?\]$", s, re.I):
                    return True
    return False


def _strip_comment(line: str) -> str:
    in_quotes = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and in_quotes and i + 1 < len(line):
            i += 2
            continue
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ";" and not in_quotes:
            return line[:i]
        i += 1
    return line


def _unescape_string(raw: str) -> str:
    out = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "r":
                out.append("\r")
            elif nxt == "t":
                out.append("\t")
            elif nxt == '"':
                out.append('"')
            elif nxt == "\\":
                out.append("\\")
            elif nxt == "/":
                out.append("/")
            else:
                out.append("\\" + nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_UESC = re.compile(r"\\u([0-9a-fA-F]{4})")


def fix_unicode_escapes(s: str) -> str:
    """Буквальные \\uXXXX (в том числе пары-суррогаты для эмодзи) превращает в настоящие символы."""
    if "\\u" not in s:
        return s

    def pair(m):
        hi, lo = int(m.group(1), 16), int(m.group(2), 16)
        return chr(0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00))

    s = re.sub(r"\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})", pair, s)
    return _UESC.sub(lambda m: chr(int(m.group(1), 16)) if not 0xD800 <= int(m.group(1), 16) <= 0xDFFF else "", s)


_MOJIBAKE = re.compile(r"[ÐÑÃÂ][\x80-\xbf\u0080-\u00bf€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ]")
_HTML_HEAD = re.compile(r"""^\s*(?:<a\s+)?href\s*=\s*['"][^'"]*['"][^>]*>""", re.I)
_HTML_TAG = re.compile(r"</?[A-Za-z][^<>]{0,200}>")


def fix_mojibake(s: str) -> str:
    """Текст в UTF-8, прочитанный как cp1252/latin-1 («ÐÑÐ¾Ð…»), возвращает в нормальный вид. Здоровый текст не трогает."""
    if not s or not _MOJIBAKE.search(s):
        return s
    try:
        fixed = bytes(ord(c) if ord(c) < 256 else c.encode("cp1252")[0] for c in s).decode("utf-8")
    except (UnicodeError, ValueError):
        return s
    return fixed if len(_MOJIBAKE.findall(fixed)) < len(_MOJIBAKE.findall(s)) else s


def clean_text(s: str) -> str:
    """Название/описание передачи: \\uXXXX → буквы, исправление кодировки, обрезки HTML-ссылок вроде «href='…'>Название»."""
    s = fix_mojibake(fix_unicode_escapes(s or ""))
    if "<" in s or "href" in s:
        s = _HTML_TAG.sub("", _HTML_HEAD.sub("", s))
    return s.strip()


def _decode_escape(s: str) -> str:
    s = fix_unicode_escapes(s)
    s = s.replace("\\/", "/").replace('\\"', '"').replace("\\'", "'")
    s = s.replace("\\n", "\n").replace("\\r", "\r").replace("\\t", "\t")
    s = s.replace("\\\\", "\\")
    return s


def _decode_unicode(s: str) -> str:
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)


# ---------- парсер выражений ----------
_TOKEN_RE = re.compile(
    r'\s*(?:'
    r'(?P<STR>"(?:\\.|[^"\\])*")'
    r'|(?P<NUM>\d+(?:\.\d+)?)'
    r'|(?P<IDENT>[A-Za-z_][A-Za-z0-9_.]*)'
    r'|(?P<OP><>|<=|>=|!=|[<>+\-*/=,\[\]()])'
    r')'
)


def _tokenize(expr: str) -> list[tuple[str, str]]:
    tokens = []
    pos = 0
    while pos < len(expr):
        if expr[pos].isspace():
            pos += 1
            continue
        m = _TOKEN_RE.match(expr, pos)
        if not m:
            raise DslError(f"Неожиданный символ в выражении: {expr[pos:]!r}")
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "STR":
            val = _unescape_string(val[1:-1])
        tokens.append((kind, val))
        pos = m.end()
    return tokens


class _ExprParser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self, kind=None, val=None):
        tok = self.peek()
        if tok is None:
            raise DslError("Неожиданный конец выражения")
        if kind and tok[0] != kind:
            raise DslError(f"Ожидался {kind}, получен {tok}")
        if val and tok[1] != val:
            raise DslError(f"Ожидалось {val!r}, получено {tok[1]!r}")
        self.pos += 1
        return tok

    def parse(self):
        node = self.parse_eq()
        if self.pos != len(self.tokens):
            raise DslError(f"Лишние лексемы в выражении: {self.tokens[self.pos:]}")
        return node

    def parse_eq(self):
        left = self.parse_add()
        while self.peek() is not None and self.peek()[0] == "OP" and self.peek()[1] in ("=", "<", ">", "<=", ">=", "<>", "!="):
            op = self.take()[1]
            right = self.parse_add()
            left = ("eq", left, right) if op == "=" else ("cmp", op, left, right)
        return left

    def _starts_operand(self) -> bool:
        tok = self.peek()
        return tok is not None and (tok[0] in ("STR", "NUM", "IDENT") or tok == ("OP", "("))

    def parse_add(self):
        left = self.parse_mul()
        while True:
            if self.peek() in (("OP", "+"), ("OP", "-")):
                op = self.take()[1]
                if op == "+" and self.peek() is None:  # висящий «+» в конце строки (как в КИТе) — просто конец
                    break
                right = self.parse_mul()
                left = ("bin", op, left, right)
            elif self._starts_operand():  # два выражения подряд без «+» склеиваются, как в КИТе
                left = ("bin", "+", left, self.parse_mul())
            else:
                break
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.peek() in (("OP", "*"), ("OP", "/")):
            op = self.take()[1]
            left = ("bin", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.peek() == ("OP", "-"):
            self.take()
            return ("neg", self.parse_unary())
        if self.peek() == ("OP", "+"):
            self.take()
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise DslError("Пустое выражение")
        kind, val = tok
        if kind == "STR":
            self.take()
            return ("lit", val)
        if kind == "NUM":
            self.take()
            return ("lit", float(val) if "." in val else int(val))
        if kind == "OP" and val == "(":
            self.take()
            inner = self.parse_eq()
            self.take("OP", ")")
            return inner
        if kind == "IDENT":
            self.take()
            nxt = self.peek()
            if nxt == ("OP", "["):
                self.take()
                args = []
                if self.peek() != ("OP", "]"):
                    # Для Var[name] / Arr[name] имя переменной может содержать дефисы (date-active, fd-data)
                    if val.lower() in ("var", "arr"):
                        saved = self.pos
                        parts = []
                        while self.peek() is not None and self.peek() not in (("OP", "]"), ("OP", ","), ("OP", "("), ("OP", "+")):
                            parts.append(self.take()[1])
                        if parts and self.peek() == ("OP", "]"):
                            self.take("OP", "]")
                            return ("index", val, [("lit", "".join(str(p) for p in parts))])
                        self.pos = saved
                    args.append(self.parse_eq())
                    while self.peek() == ("OP", ","):
                        self.take()
                        args.append(self.parse_eq())
                self.take("OP", "]")
                return ("index", val, args)
            if nxt == ("OP", "("):
                self.take()
                args = []
                if self.peek() != ("OP", ")"):
                    args.append(self.parse_eq())
                    while self.peek() == ("OP", ","):
                        self.take()
                        args.append(self.parse_eq())
                self.take("OP", ")")
                return ("call", val, args)
            return ("ident", val)
        raise DslError(f"Неожиданная лексема: {tok}")


def parse_expr(expr: str):
    return _ExprParser(_tokenize(expr)).parse()


# ---------- форматирование и разбор дат (.NET style) ----------
_FMT_TOKEN_RE = re.compile(r"yyyy|yy|MMMM|MMM|MM|M|dddd|ddd|dd|d|HH|H|hh|h|mm|m|ss|s|fff|zzz|Z")


def _format_dotnet_date(dt: datetime, fmt: str = "dd.MM.yyyy HH:mm:ss", lang: str = "ru") -> str:
    lang_code = (lang or "ru").split("-")[0].lower()
    if lang_code not in MONTHS_FULL:
        lang_code = "en"
    wd = dt.weekday()
    m_idx = dt.month - 1

    def repl(m):
        tok = m.group(0)
        if tok == "yyyy":
            return f"{dt.year:04d}"
        if tok == "yy":
            return f"{dt.year % 100:02d}"
        if tok == "MMMM":
            return MONTHS_FULL[lang_code][m_idx]
        if tok == "MMM":
            return MONTHS_FULL[lang_code][m_idx][:3]
        if tok == "MM":
            return f"{dt.month:02d}"
        if tok == "M":
            return str(dt.month)
        if tok == "dddd":
            return WEEKDAYS_FULL[lang_code][wd]
        if tok == "ddd":
            return WEEKDAYS_SHORT[lang_code][wd]
        if tok == "dd":
            return f"{dt.day:02d}"
        if tok == "d":
            return str(dt.day)
        if tok == "HH":
            return f"{dt.hour:02d}"
        if tok == "H":
            return str(dt.hour)
        if tok == "hh":
            h12 = dt.hour % 12 or 12
            return f"{h12:02d}"
        if tok == "h":
            return str(dt.hour % 12 or 12)
        if tok == "mm":
            return f"{dt.minute:02d}"
        if tok == "m":
            return str(dt.minute)
        if tok == "ss":
            return f"{dt.second:02d}"
        if tok == "s":
            return str(dt.second)
        if tok == "fff":
            return f"{dt.microsecond // 1000:03d}"
        return tok

    return _FMT_TOKEN_RE.sub(repl, fmt)


def _lenient_float(raw) -> float:
    """Число из строки как в КИТе: «1796324400,» или «5 мин» → берём ведущее число, пусто → 0."""
    if isinstance(raw, (int, float)):
        return float(raw)
    m = re.match(r"\s*([+-]?\d+(?:[.,]\d+)?)", str(raw))
    return float(m.group(1).replace(",", ".")) if m else 0.0


def _parse_dotnet_date(text: str, fmt: str, lang: str = "ru", ref_dt: datetime | None = None) -> datetime:
    text = (text or "").strip()
    if not text:
        raise ValueError("Пустая дата")
    lang_code = (lang or "ru").split("-")[0].lower()
    months_map = dict(ALL_MONTHS)
    if lang_code in MONTHS:
        months_map.update(MONTHS[lang_code])

    # Строим регулярное выражение по .NET формату
    parts = []
    groups = []
    pos = 0
    while pos < len(fmt):
        if fmt[pos] == "'":  # 'T' — текст в одинарных кавычках берётся как есть (.NET)
            close = fmt.find("'", pos + 1)
            if close != -1:
                parts.append(re.escape(fmt[pos + 1:close]))
                pos = close + 1
                continue
        m = _FMT_TOKEN_RE.match(fmt, pos)
        if m:
            tok = m.group(0)
            gname = f"g{len(groups)}"
            groups.append((gname, tok))
            if tok == "yyyy":
                parts.append(f"(?P<{gname}>\\d{{4}})")
            elif tok == "yy":
                parts.append(f"(?P<{gname}>\\d{{2}})")
            elif tok in ("MMMM", "MMM"):
                parts.append(f"(?P<{gname}>[^\\d\\s,/.-]+)")
            elif tok in ("dddd", "ddd"):
                parts.append(f"(?P<{gname}>[^\\d\\s,]+)")
            elif tok in ("MM", "dd", "HH", "hh", "mm", "ss"):
                parts.append(f"(?P<{gname}>\\d{{1,2}})")
            elif tok in ("M", "d", "H", "h", "m", "s"):
                parts.append(f"(?P<{gname}>\\d{{1,2}})")
            elif tok == "fff":
                parts.append(f"(?P<{gname}>\\d{{1,6}})")
            elif tok == "Z":
                parts.append(f"(?P<{gname}>Z|[+-]\\d{{2}}:?\\d{{2}})?")
            elif tok == "zzz":
                parts.append(f"(?P<{gname}>[+-]\\d{{2}}:?\\d{{2}})")
            pos = m.end()
        else:
            ch = fmt[pos]
            if ch.isspace():
                parts.append(r"\s+")
            else:
                parts.append(re.escape(ch))
            pos += 1
    pattern = "^" + "".join(parts) + "$"
    match = re.match(pattern, text, re.I)
    if not match:
        raise ValueError(f"Дата {text!r} не подходит под формат {fmt!r}")

    ref = ref_dt or datetime.now()
    year = ref.year
    has_year = False
    month = 1
    has_month = False
    day = 1
    hour = 0
    minute = 0
    second = 0
    tz_info = None

    for gname, tok in groups:
        val = match.group(gname)
        if val is None:
            continue
        if tok == "yyyy":
            year = int(val)
            has_year = True
        elif tok == "yy":
            year = 2000 + int(val)
            has_year = True
        elif tok in ("MM", "M"):
            month = int(val)
            has_month = True
        elif tok in ("MMMM", "MMM"):
            key = val.casefold().rstrip(".")
            if key not in months_map:
                key = _fold(key)
            if key not in months_map:
                raise ValueError(f"Неизвестный месяц {val!r}")
            month = months_map[key]
            has_month = True
        elif tok in ("dd", "d"):
            day = int(val)
        elif tok in ("HH", "H", "hh", "h"):
            hour = int(val)
        elif tok in ("mm", "m"):
            minute = int(val)
        elif tok in ("ss", "s"):
            second = int(val)
        elif tok == "Z":
            if val.upper() == "Z":
                tz_info = timezone.utc

    if not has_year and has_month and ref_dt is not None:
        if month == 1 and ref.month == 12:
            year += 1
        elif month == 12 and ref.month == 1:
            year -= 1
    if not has_month and ("HH" in fmt or "H" in fmt):
        return datetime(ref.year, ref.month, ref.day, hour, minute, second, tzinfo=tz_info)
    return datetime(year, month, day, hour, minute, second, tzinfo=tz_info)


# ---------- структура скрипта ----------
@dataclass
class IniSection:
    kind: str  # settings, black list, url provider, url default, url, page, global, container, fd ..., time, date, title, ...
    header: str
    flags: list[str]
    target_kind: str | None = None  # var / arr / name / cookie
    target_name: str | None = None
    lines: list[tuple[str, str, str | None]] = field(default_factory=list)  # (raw_key, norm_key, expr_str)


def _split_passes(sections: list[IniSection]) -> list[list[IniSection]]:
    """Делит секции на проходы: новый [url] после [title] начинает следующий проход; всё до первого [url] — общий префикс."""
    first = next((i for i, s in enumerate(sections) if s.kind == "url"), None)
    if first is None:
        return [sections]
    prefix, rest = sections[:first], sections[first:]
    passes: list[list[IniSection]] = []
    cur: list[IniSection] = []
    seen_title = False
    for sec in rest:
        if sec.kind == "url" and seen_title:
            passes.append(cur)
            cur, seen_title = [], False
        cur.append(sec)
        if sec.kind == "title":
            seen_title = True
    passes.append(cur)
    return [prefix + p for p in passes] if len(passes) > 1 else [sections]


def parse_ini(text: str) -> list[IniSection]:
    sections: list[IniSection] = []
    current: IniSection | None = None
    for raw_line in text.splitlines():
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        if line.startswith("[") and "]" in line:
            # Разбор заголовка вида: [container] var[title], [global] all turn, [url] cookie[cook]
            m = re.match(r"^\[([^\]]+)\]\s*(.*)$", line)
            head = m.group(1).strip().lower()
            rest = m.group(2).strip()
            target_kind = None
            target_name = None
            tm = re.search(r"(var|arr|cookie|name)\s*\[([^\]]+)\]", rest, re.I)
            if tm:
                target_kind = tm.group(1).lower()
                target_name = tm.group(2).strip()
                rest = (rest[:tm.start()] + " " + rest[tm.end():]).strip()
            flags = [f.lower() for f in rest.split() if f]
            current = IniSection(kind=head, header=line, flags=flags, target_kind=target_kind, target_name=target_name)
            sections.append(current)
            continue
        if current is None:
            # Верхняя строка вроде version="2.00"
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            raw_key = k.strip()
            current.lines.append((raw_key, re.sub(r"\s+\(", "(", raw_key.lower()), v.strip()))
        else:
            current.lines.append((line, line.lower(), None))
    return sections


# ---------- HTTP-загрузчик по умолчанию ----------
class HttpxFetcher:
    """HTTP-клиент для скриптов KIT (таймаут, куки, паузы, чёрный список хостов)."""

    def __init__(self, timeout: float = 30.0, user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"):
        self.timeout = timeout
        self.user_agent = user_agent
        self.clients: dict[str, "httpx.Client"] = {}

    def _client(self, cookie_jar: str, proxy: str = ""):
        if httpx is None:
            raise DslError("Модуль httpx не установлен")
        if proxy:  # отдельный клиент (и отдельные куки) для сайтов, которые качаем через прокси
            pkey = cookie_jar + "|proxy"
            if pkey not in self.clients:
                import ssl
                ctx = ssl.create_default_context()
                try:
                    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
                except ssl.SSLError:
                    pass
                ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
                self.clients[pkey] = httpx.Client(follow_redirects=True, verify=ctx, proxy=proxy, headers={"User-Agent": self.user_agent})
            return self.clients[pkey]
        if cookie_jar not in self.clients:
            import ssl
            ctx = ssl.create_default_context()
            try:  # старые сайты с короткими ключами DH (ошибка DH_KEY_TOO_SMALL)
                ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
            except ssl.SSLError:
                pass
            ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
            self.clients[cookie_jar] = httpx.Client(follow_redirects=True, verify=ctx, headers={"User-Agent": self.user_agent})
        return self.clients[cookie_jar]

    def fetch(self, url: str, method: str = "GET", headers: dict[str, str] | None = None,
              data: str | None = None, timeout: float = 30.0, charset: str = "utf-8",
              cookie_jar: str = "default", blacklist: set[str] | None = None) -> str:
        host = (urlsplit(url).hostname or "").lower()
        if blacklist and host in blacklist:
            raise DslError(f"Хост {host} в чёрном списке")
        from .proxy import proxy_for
        client = self._client(cookie_jar or "default", proxy_for(host))
        req_headers = dict(headers or {})
        if is_local_proxy_url(url):  # «прокси-скрипты» КИТ (.bat) встроены в панель — см. localproxy.py
            def get_text(target: str) -> str:
                r = client.get(target, headers={"User-Agent": "Mozilla/5.0"}, timeout=min(timeout, 25.0))
                r.raise_for_status()
                return r.content.decode("utf-8", errors="replace")
            return handle_local_proxy(url, get_text) or ""
        if method.upper() == "POST":
            resp = client.post(url, headers=req_headers, content=(data or "").encode(charset or "utf-8", "replace"), timeout=timeout)
        else:
            resp = client.get(url, headers=req_headers, timeout=timeout)
        resp.raise_for_status()
        raw = resp.content
        from .throttle import pace
        pace(len(raw))  # доля канала, выделенная под EPG (панель → Сервер → Скорость канала)
        return smart_decode(raw, charset, resp.charset_encoding or "")

    def close(self):
        for c in self.clients.values():
            c.close()
        self.clients.clear()


# ---------- среда выполнения скрипта ----------
class _EvalContext:
    def __init__(self, vars_map: dict[str, str], arrs_map: dict[str, list[str]],
                 channel: ChannelItem | None, region: RegionItem | None,
                 idx_url: int = 0, idx_container: int = 0,
                 now_dt: datetime | None = None, current_dt: datetime | None = None,
                 day_idx: int = 0, lang: str = "ru", tz_name: str = "Europe/Kyiv",
                 title_val: str = "", series_val: str = ""):
        self.vars = vars_map
        self.arrs = arrs_map
        self.channel = channel or ChannelItem("", "")
        self.region = region or RegionItem("0", "")
        self.idx_url = idx_url
        self.idx_container = idx_container
        self.idx_var = 0
        self.now_dt = now_dt or datetime.now()
        self.current_dt = current_dt or self.now_dt
        self.day_idx = day_idx
        self.lang = lang or "ru"
        self.tz_name = tz_name or "Europe/Kyiv"
        self.title_val = title_val
        self.series_val = series_val

    def _arr_arg(self, node):
        """Массив из аргумента: имя массива (Arr[name, 0], Arr.Length[name]) или выражение, дающее список."""
        if node[0] == "ident":
            low = node[1].lower()
            for k, v in self.arrs.items():
                if str(k).lower() == low:
                    return v
        if node[0] == "lit" and str(node[1]) in self.arrs:
            return self.arrs[str(node[1])]
        return self.eval(node)

    def eval(self, node):
        kind = node[0]
        if kind == "lit":
            return node[1]
        if kind == "neg":
            v = self.eval(node[1])
            return -float(v) if isinstance(v, float) or "." in str(v) else -int(v)
        if kind == "ident":
            name = node[1]
            low = name.lower()
            if low == "channel.number":
                return self.channel.number
            if low == "channel.name":
                return self.channel.name
            if low == "region.number":
                return self.region.number
            if low == "region.name":
                return self.region.name
            if low == "path.provider":
                return PROVIDER_PREFIX.rstrip("/")
            if low == "idx.url":
                return self.idx_url
            if low == "week.current":  # номер недели обновления: 0 — текущая, 1 — следующая (цикл по [url])
                return self.idx_url
            if low == "idx.container":
                return self.idx_container
            if low == "idx.var":
                return self.idx_var
            if low == "date.minvalue":
                return datetime(1, 1, 1)
            if low in ("date.now", "now"):
                return self.now_dt
            if low in ("date.current", "current"):
                return self.current_dt
            if low in ("date.startweek", "startweek"):
                d = self.now_dt - timedelta(days=self.now_dt.weekday())
                return datetime(d.year, d.month, d.day)
            if low in ("settings.updatenextweek", "settings.updateall"):
                return False  # «обновлять на 2 недели» у нас не включается — берём короткий цикл
            if low == "timezone":
                z = ZoneInfo(self.tz_name)
                off = datetime.now(z).utcoffset() or timedelta(0)
                return off.total_seconds() / 3600.0
            if low == "title":
                return self.title_val
            if low == "series":
                return self.series_val
            raise DslError(f"Неизвестный идентификатор: {name}")
        if kind == "eq":
            l = self.eval(node[1])
            r = self.eval(node[2])
            return str(l) == str(r)
        if kind == "cmp":
            op = node[1]
            l = self.eval(node[2])
            r = self.eval(node[3])
            try:
                a, b = float(str(l).replace(",", ".")), float(str(r).replace(",", "."))
            except ValueError:
                a, b = str(l), str(r)
            if isinstance(l, datetime) and isinstance(r, datetime):
                a, b = l, r
            return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b, "<>": a != b, "!=": a != b}[op]
        if kind == "bin":
            op, ln, rn = node[1], node[2], node[3]
            l = self.eval(ln)
            r = self.eval(rn)
            if op == "+":
                if isinstance(l, (int, float)) and not isinstance(l, bool) and isinstance(r, (int, float)) and not isinstance(r, bool):
                    return l + r
                return f"{l}{r}"
            if op == "-":
                return float(l) - float(r)
            if op in ("*", "/"):
                a, b = float(str(l).replace(",", ".")), float(str(r).replace(",", "."))
                if op == "*":
                    res = a * b
                else:
                    if b == 0:
                        raise DslError("Деление на ноль в выражении")
                    res = a / b
                return int(res) if res == int(res) else res
        if kind == "index":
            target, args = node[1].lower(), node[2]
            if target == "var":
                key = str(self.eval(args[0]))
                return self.vars.get(key, "")
            if target in ("arr.length", "arr.count"):
                v = self._arr_arg(args[0]) if args else None
                return len(v) if isinstance(v, list) else 0
            if target == "arr.join":
                v = self._arr_arg(args[0]) if args else []
                sep = str(self.eval(args[1])) if len(args) > 1 else ", "
                return sep.join(str(x) for x in v) if isinstance(v, list) else str(v)
            if target == "arr.find":
                v = self._arr_arg(args[0]) if args else []
                needle = str(self.eval(args[1])) if len(args) > 1 else ""
                if isinstance(v, list):
                    for i, x in enumerate(v):
                        if str(x) == needle:
                            return i
                return -1
            if target == "arr.new":
                return [self.eval(a) for a in args]
            if target == "page":  # Page[имя] — страница, скачанная блоком «[url] name[имя]»
                a0 = args[0] if args else ("lit", "")
                key = str(a0[1]) if a0[0] in ("ident", "lit") else str(self.eval(a0))
                for k, v in self.vars.items():
                    if k.lower() == "__page:" + key.lower():
                        return v
                return ""
            if target == "cookie":  # Cookie[банка, адрес, имя] — значение куки; Cookie[банка] — все куки банки строкой
                f = getattr(_TL, "fetcher", None)
                clients = getattr(f, "clients", None) or {}
                jar_name = (str(args[0][1]) if args[0][0] in ("ident", "lit") else str(self.eval(args[0]))) if args else "default"
                client = clients.get(jar_name + "|proxy") or clients.get(jar_name)
                if client is None:
                    return ""
                if len(args) >= 3:
                    want = str(self.eval(args[2]))
                    for c in client.cookies.jar:
                        if c.name == want:
                            return c.value or ""
                    return ""
                return "; ".join(f"{c.name}={c.value}" for c in client.cookies.jar)
            if target == "arr":
                if len(args) == 1:
                    key = str(self.eval(args[0]))
                    return self.arrs.get(key, [])
                arr_val = self._arr_arg(args[0])
                idx = int(self.eval(args[1]))
                if isinstance(arr_val, list) and 0 <= idx < len(arr_val):
                    return arr_val[idx]
                return ""
            raise DslError(f"Неизвестный массив/индексатор: {node[1]}")
        if kind == "call":
            fn = node[1].lower()
            args = node[2]
            if fn == "try":
                for arg in args:
                    try:
                        return self.eval(arg)
                    except Exception:  # noqa: BLE001
                        continue
                return ""
            if fn == "compare":
                cond = self.eval(args[0])
                truthy = cond if isinstance(cond, bool) else str(cond).lower() not in ("", "false", "0")
                return self.eval(args[1] if truthy else args[2])
            if fn in ("trunc", "int", "floor"):
                try:
                    return int(float(str(self.eval(args[0])).replace(",", ".")))
                except ValueError:
                    return 0
            if fn == "str":
                v = self.eval(args[0])
                if isinstance(v, bool):
                    return "True" if v else "False"
                if isinstance(v, datetime):
                    return _format_dotnet_date(v, "dd.MM.yyyy HH:mm:ss", self.lang)
                return str(v)
            if fn == "num":
                raw = self.eval(args[0])
                if isinstance(raw, bool):
                    return int(raw)
                v = str(raw).strip()
                try:
                    return int(v)
                except ValueError:
                    return int(_lenient_float(v))
            if fn in ("date.totalmilliseconds", "date.totalseconds", "date.totalminutes", "date.totalhours", "date.totaldays"):
                a, b = self.eval(args[0]), self.eval(args[1])
                secs = (a - b).total_seconds()
                div = {"date.totalmilliseconds": 0.001, "date.totalseconds": 1, "date.totalminutes": 60,
                       "date.totalhours": 3600, "date.totaldays": 86400}[fn]
                return secs / div
            if fn in ("date.addminutes", "addminutes"):
                return self.eval(args[0]) + timedelta(minutes=_lenient_float(self.eval(args[1])))
            if fn in ("date.adddays", "adddays"):
                dt = self.eval(args[0])
                n = int(_lenient_float(self.eval(args[1])))
                return dt + timedelta(days=n)
            if fn in ("date.addhours", "addhours"):
                dt = self.eval(args[0])
                n = _lenient_float(self.eval(args[1]))
                return dt + timedelta(hours=n)
            if fn in ("date.addseconds", "addseconds"):
                dt = self.eval(args[0])
                n = _lenient_float(self.eval(args[1]))
                return dt + timedelta(seconds=n)
            if fn in ("date.addmilliseconds", "addmilliseconds"):
                dt = self.eval(args[0])
                n = _lenient_float(self.eval(args[1]))
                return dt + timedelta(milliseconds=n)
            if fn in ("date.addyears", "addyears"):
                dt = self.eval(args[0])
                n = int(float(str(self.eval(args[1])).strip() or 0))
                try:
                    return dt.replace(year=dt.year + n)
                except ValueError:  # 29 февраля
                    return dt.replace(year=dt.year + n, day=28)
            if fn in ("date.month", "date.get.month"):
                return self.eval(args[0]).month
            if fn == "notempty":
                v = self.eval(args[0])
                empty = v is None or (isinstance(v, str) and not v.strip())
                return self.eval(args[1]) if not empty else ""
            if fn == "tolower":
                return str(self.eval(args[0])).lower()
            if fn == "toupper":
                return str(self.eval(args[0])).upper()
            if fn == "str.length":
                return len(str(self.eval(args[0])))
            if fn == "round":
                x = float(str(self.eval(args[0])).replace(",", ".") or 0)
                nd = int(float(str(self.eval(args[1])))) if len(args) > 1 else 0
                r = round(x, nd)
                return int(r) if nd == 0 else r
            if fn == "fraction":
                try:
                    x = float(str(self.eval(args[0])).replace(",", ".") or 0)
                except ValueError:
                    x = 0.0
                return x - int(x)
            if fn == "torating":
                try:
                    x = float(str(self.eval(args[0])).replace(",", ".") or 0)
                    mx = float(str(self.eval(args[1]))) if len(args) > 1 else 10.0
                except ValueError:
                    return ""
                return f"{x:g}/{mx:g}"
            if fn == "date":
                dt = self.eval(args[0])
                if not isinstance(dt, datetime):
                    raise DslError(f"Date() ожидает дату, получено {dt!r}")
                fmt = str(self.eval(args[1])) if len(args) >= 2 else "dd.MM.yyyy HH:mm:ss"
                lang = str(self.eval(args[2])) if len(args) >= 3 else self.lang
                return _format_dotnet_date(dt, fmt, lang)
            if fn in ("date.parse", "parse"):
                txt = str(self.eval(args[0]))
                lang = str(self.eval(args[2])) if len(args) >= 3 else self.lang
                if len(args) >= 2:
                    fmt = str(self.eval(args[1]))
                    return _parse_dotnet_date(txt, fmt, lang, ref_dt=self.current_dt)
                for fallback_fmt in ("dd.MM.yyyy HH:mm:ss", "dd.MM.yyyy", "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd", "dd/MM/yyyy", "HH:mm"):
                    try:
                        return _parse_dotnet_date(txt, fallback_fmt, lang, ref_dt=self.current_dt)
                    except ValueError:
                        continue
                raise DslError(f"Не удалось разобрать дату: {txt!r}")
            if fn == "data.day":
                if 0 <= self.day_idx < len(args):
                    return self.eval(args[self.day_idx])
                return ""
            if fn == "isdaylighttime":
                dt = self.eval(args[0])
                z = ZoneInfo(self.tz_name)
                aware = dt.replace(tzinfo=z) if dt.tzinfo is None else dt.astimezone(z)
                return bool(aware.dst())
            raise DslError(f"Неизвестная функция: {node[1]}")
        raise DslError(f"Неизвестный узел AST: {kind}")


def _find_nth(haystack: str, needle: str, n: int) -> int:
    pos = -1
    start = 0
    for _ in range(max(1, n)):
        idx = haystack.find(needle, start)
        if idx == -1:
            return -1
        pos = idx
        start = idx + len(needle)
    return pos


def _split_balanced(text: str, opener: str, closer: str) -> list[str]:
    """Контейнер «tag»: парные скобки/теги с вложенностью — берётся каждый внешний блок целиком (например {…{…}…})."""
    out: list[str] = []
    depth = 0
    begin = 0
    i = 0
    while i < len(text):
        if text.startswith(opener, i) and (opener != closer):
            if depth == 0:
                begin = i
            depth += 1
            i += len(opener)
        elif text.startswith(closer, i):
            if depth > 0:
                depth -= 1
                if depth == 0:
                    out.append(text[begin:i + len(closer)])
            i += len(closer)
        else:
            i += 1
    return out


def _split_containers(text: str, start_markers: list[str], finish_marker: str | None = None) -> list[str]:
    if not text or not start_markers:
        return []
    positions = []
    for marker in start_markers:
        if not marker:
            continue
        idx = 0
        while True:
            found = text.find(marker, idx)
            if found == -1:
                break
            positions.append((found, len(marker)))
            idx = found + len(marker)
    if not positions:
        return []
    positions.sort(key=lambda item: (item[0], -item[1]))
    # Убираем дубликаты на одной и той же позиции
    uniq = []
    last = -1
    for pos, length in positions:
        if pos != last:
            uniq.append(pos)
            last = pos
    chunks = []
    for i, pos in enumerate(uniq):
        end = uniq[i + 1] if i + 1 < len(uniq) else len(text)
        chunk = text[pos:end]
        if finish_marker:
            fidx = chunk.find(finish_marker)
            if fidx != -1:
                chunk = chunk[:fidx]
        chunks.append(chunk)
    return chunks


def _run_var_block(section: IniSection, scope_text: str, ctx: _EvalContext) -> str | list[str]:
    """Выполняет блок var[...] или arr[...] на тексте scope_text."""
    if section.target_kind == "arr" and not section.lines:
        return [scope_text] if scope_text else []  # «[page] arr[pages] append» без правил — вся страница одним элементом
    if section.target_kind == "arr" and "all" not in section.flags and any(k == "cycle" and v for _, k, v in section.lines) \
            and any(k == "var" and v and "idx.var" in v.lower() for _, k, v in section.lines):
        # arr[x] с cycle и var = …Idx.Var…: массив строится поэлементно (по одному значению на шаг цикла, пустые остаются — важен порядок)
        count = max(0, int(_lenient_float(ctx.eval(parse_expr(next(v for _, k, v in section.lines if k == "cycle" and v))))))
        var_expr = next(v for _, k, v in section.lines if k == "var" and v)
        rest = [ln for ln in section.lines if ln[1] not in ("cycle", "var")]
        out_items: list[str] = []
        old_idx = ctx.idx_var
        for i in range(count):
            ctx.idx_var = i
            out_items.append(_apply_clean_lines(str(ctx.eval(parse_expr(var_expr))), rest, ctx))
        ctx.idx_var = old_idx
        return out_items
    is_arr = section.target_kind == "arr" and "all" in section.flags
    working = scope_text
    # Проверим явный var = ... в начале
    lines = section.lines
    idx = 0
    if lines and lines[0][1] == "var":
        working = str(ctx.eval(parse_expr(lines[0][2])))
        idx = 1
    elif section.target_kind == "arr" and "all" not in section.flags and any(k == "var" and v for _, k, v in lines) \
            and all(k in ("cycle", "var", "split") for _, k, _ in lines):
        # arr[x]: cycle/split стоят перед var (telenet.tv) — порядок строк не важен
        working = str(ctx.eval(parse_expr(next(v for _, k, v in lines if k == "var" and v))))
        lines = [ln for ln in lines if ln[1] != "var"]

    if is_arr:
        # Для arr[...] all с !begin/!end собираем все совпадения в цикле
        items: list[str] = []
        begins = []
        end_expr = None
        clean_lines = []
        repeat = 1
        for raw_k, k, v in lines[idx:]:
            if k == "cycle" and v:  # cycle у блока массива — список повторяется N раз (недельные сетки: время одно на 7 дней)
                try:
                    repeat = max(1, int(float(str(ctx.eval(parse_expr(v))))))
                except (ValueError, DslError):
                    repeat = 1
                continue
            if k in ("!begin", "begin") and end_expr is None and not clean_lines:
                begins.append(str(ctx.eval(parse_expr(v))))
            elif k in ("!end", "end") and end_expr is None and not clean_lines:
                end_expr = str(ctx.eval(parse_expr(v)))
            else:
                clean_lines.append((raw_k, k, v))
        if begins and end_expr is not None:
            cursor = 0
            while cursor < len(working):
                pos = cursor
                ok = True
                for b in begins:
                    found = working.find(b, pos)
                    if found == -1:
                        ok = False
                        break
                    pos = found + len(b)
                if not ok:
                    break
                eidx = working.find(end_expr, pos)
                if eidx == -1:
                    break
                piece = _apply_clean_lines(working[pos:eidx], clean_lines, ctx)
                if piece:
                    items.append(piece)
                cursor = eidx + len(end_expr)
            return items * repeat

    val = _apply_clean_lines(working, lines[idx:], ctx)
    if section.target_kind == "arr":
        if not val:
            return []
        sep = ","
        for _, k, expr in lines:
            if k == "split" and expr:
                sep = str(ctx.eval(parse_expr(expr))) or ","
        parts = [p.strip() for p in val.split(sep) if p.strip()]
        for _, k, expr in lines:
            if k == "cycle" and expr:  # список повторяется N раз (telenet.tv: «00;06;12;18» × 14 дней)
                try:
                    parts = parts * max(1, int(_lenient_float(ctx.eval(parse_expr(expr)))))
                except (ValueError, DslError):
                    pass
        return parts
    return val


def lines_after(lines, key, expr):
    """Строки блока, идущие после первой строки (key, expr) — нужно, чтобы понять, есть ли «remove to» после «remove from»."""
    out, seen = [], False
    for item in lines:
        if seen:
            out.append(item)
        elif item[1] == key and item[2] == expr:
            seen = True
    return out


def _apply_clean_lines(val: str, lines: list[tuple[str, str, str | None]], ctx: _EvalContext) -> str:
    pending_replace: str | list[str] | None = None
    for _, k, expr in lines:
        # Обработка пар replace words / replace to
        if k == "replace words":
            pending_replace = str(ctx.eval(parse_expr(expr)))
            continue
        if k == "replace to":
            repl = str(ctx.eval(parse_expr(expr)))
            if pending_replace is not None:
                val = val.replace(str(pending_replace), repl)
                pending_replace = None
            continue
        if k == "replace words()":
            pending_replace = [str(x) for x in ctx.eval(parse_expr(expr))]
            continue
        if k == "replace to()":
            repls = [str(x) for x in ctx.eval(parse_expr(expr))]
            if isinstance(pending_replace, list) and repls:
                for i, needle in enumerate(pending_replace):
                    to_val = repls[i] if i < len(repls) else repls[-1]
                    val = val.replace(needle, to_val)
                pending_replace = None
            continue

        # !begin / begin / !begin(N) / !begin min()
        m_begin = re.fullmatch(r"!?begin(?:\((\d+)\))?", k)
        if m_begin:
            needle = str(ctx.eval(parse_expr(expr)))
            nth = int(m_begin.group(1) or 1)
            idx = _find_nth(val, needle, nth)
            val = val[idx + len(needle):] if idx != -1 else ""
            continue
        if k in ("!begin min()", "begin min()"):
            candidates = [str(x) for x in ctx.eval(parse_expr(expr))]
            best = None
            for cand in candidates:
                idx = val.find(cand)
                if idx != -1 and (best is None or idx < best[0]):
                    best = (idx, len(cand))
            val = val[best[0] + best[1]:] if best is not None else ""
            continue
        if k in ("!end min()", "end min()"):
            cands = [str(x) for x in ctx.eval(parse_expr(expr))]
            pos = [val.find(c) for c in cands if c and val.find(c) != -1]
            val = val[:min(pos)] if pos else ""
            continue
        if k in ("!begin max()", "begin max()"):  # из нескольких вариантов берём тот, что встретился позже всех
            cands = [str(x) for x in ctx.eval(parse_expr(expr))]
            hits = [(val.find(c), len(c)) for c in cands if c and val.find(c) != -1]
            if hits:
                at, ln = max(hits)
                val = val[at + ln:]
            else:
                val = ""
            continue
        if k == "remove from":
            pending_from = str(ctx.eval(parse_expr(expr)))
            idx = val.find(pending_from) if pending_from else -1
            nxt = next((kk for _, kk, _e in lines_after(lines, k, expr) if kk == "remove to"), None)
            if idx != -1 and nxt is None:
                val = val[:idx]
            continue
        if k == "remove to":
            to_n = str(ctx.eval(parse_expr(expr)))
            fr = next((str(ctx.eval(parse_expr(e))) for _, kk, e in lines if kk == "remove from" and e), "")
            a = val.find(fr) if fr else 0
            if a != -1:
                b = val.find(to_n, a + len(fr)) if to_n else -1
                if b != -1:
                    val = val[:a] + val[b + len(to_n):]
            continue
        if k == "remove duplicate words":
            w = str(ctx.eval(parse_expr(expr)))
            if w:
                val = re.sub("(?:" + re.escape(w) + ")+", w, val)
            continue
        m_end = re.fullmatch(r"!?end(?:\((\d+)\))?", k)
        if m_end:
            needle = str(ctx.eval(parse_expr(expr)))
            nth = int(m_end.group(1) or 1)
            idx = _find_nth(val, needle, nth)
            val = val[:idx] if idx != -1 else ""
            continue
        m_rb = re.fullmatch(r"!?remove before(?:\((\d+)\))?", k)
        if m_rb:
            needle = str(ctx.eval(parse_expr(expr)))
            nth = int(m_rb.group(1) or 1)
            idx = _find_nth(val, needle, nth)
            if idx != -1:
                val = val[idx + len(needle):]
            continue
        m_ra = re.fullmatch(r"!?remove after(?:\((\d+)\))?", k)
        if m_ra:
            needle = str(ctx.eval(parse_expr(expr)))
            nth = int(m_ra.group(1) or 1)
            idx = _find_nth(val, needle, nth)
            if idx != -1:
                val = val[:idx]
            continue
        if k == "insert before":
            prefix = str(ctx.eval(parse_expr(expr)))
            if val:
                val = prefix + val
            continue
        if k == "insert after":
            suffix = str(ctx.eval(parse_expr(expr)))
            if val:
                val = val + suffix
            continue
        if k == "remove xml tags":
            val = re.sub(r"<[^>]+>", "", val)
            val = re.sub(r"<[^<>]*$", "", val)  # оборванный в конце тег («00:00 <div») тоже убираем
            if ">" in val and ("<" not in val or val.find(">") < val.find("<")):
                val = re.sub(r"^[^<>\n]{0,80}>", "", val)
            continue
        if k == "decode html":
            val = html.unescape(val)
            continue
        if k == "decode unicode":
            val = _decode_unicode(val)
            continue
        if k == "decode escape":
            val = _decode_escape(val)
            continue
        if k == "decode url":
            val = unquote(val)
            continue
        if k == "trim spaces":
            val = val.strip()
            continue
        if k == "remove spaces":
            val = re.sub(r"\s+", "", val)
            continue
        if k == "remove duplicate spaces":
            val = re.sub(r"[ \t\r\n]+", " ", val)
            continue
        if k == "remove tabs":
            val = val.replace("\t", "")
            continue
        if k == "remove letters":
            # только БУКВЫ (как в КИТ): цифры и знаки остаются — «Четвъртък 18.12.2026» → «18.12.2026», «США, 2010» → «2010»
            val = re.sub(r"[^\W\d_]+", "", val)
            val = re.sub(r"^[^\d]+|[^\d]+$", "", val)
            continue
        if k == "trim letters":
            chars = str(ctx.eval(parse_expr(expr)))
            val = val.strip(chars)
            continue
        if k == "to upper":
            val = val.upper()
            continue
        if k in ("to lower", "to lower case", "lower"):
            val = val.lower()   # не было: tv.dir.bg искал «вчера/днес/утре» в «Вчера/Днес/Утре» и все дни склеивались на один
            continue
        if k == "remove words":
            w = str(ctx.eval(parse_expr(expr)))
            val = val.replace(w, "")
            continue
        if k == "remove words()":
            words = [str(x) for x in ctx.eval(parse_expr(expr))]
            for w in words:
                val = val.replace(w, "")
            continue
        if k == "clear if":
            target = str(ctx.eval(parse_expr(expr)))
            if val == target:
                val = ""
            continue
        if k in ("clear if like", "clear var if like", "!clear if like", "!clear var if like"):
            negated = k.startswith("!")
            needle = str(ctx.eval(parse_expr(expr)))
            cond = needle in val
            if (not cond) if negated else cond:
                val = ""
            continue
        if k in ("next if like", "!next if like"):
            negated = k.startswith("!")
            needle = str(ctx.eval(parse_expr(expr)))
            cond = needle in val
            if (not cond) if negated else cond:
                return ""
            continue
    return val


def _extract_series_and_category(title: str, title_sec: IniSection | None) -> tuple[str, str, str]:
    """Применяет series format и category <type> к заголовку, если указаны в [title]."""
    series = ""
    category = ""
    if title_sec is None:
        return title, series, category
    for _, k, expr in title_sec.lines:
        if k == "series format" and not series and expr:
            fmt = str(parse_expr(expr)[1])
            pat = re.escape(fmt).replace(r"\#", r"(\d+)")
            m = re.search(pat, title)
            if m:
                series = m.group(0).strip()
        elif k.startswith("category ") and not category and expr:
            cat_key = k.split(None, 1)[1]
            needle = str(parse_expr(expr)[1]).casefold()
            if needle and needle in title.casefold():
                category = CATEGORY_NAMES.get(cat_key, cat_key)
    return title, series, category


def _category_from_text(category_sec: IniSection | None, title: str, desc: str) -> str:
    """Категория по строкам «category <тип> = "слово"» в секции [category]: ищем слово в названии и в начале описания
    (сайты вроде тв-програма.bg пишут жанр первым словом описания: «Филм, САЩ, 2003.», «Новинарска, информационна емисия…»)."""
    if category_sec is None:
        return ""
    hay = (title + " | " + desc[:90]).casefold()
    for _, k, expr in category_sec.lines:
        if k.startswith("category ") and expr:
            needle = str(parse_expr(expr)[1]).casefold()
            if needle and needle in hay:
                cat_key = k.split(None, 1)[1]
                return CATEGORY_NAMES.get(cat_key, cat_key)
    return ""


class KitScriptRunner:
    """Выполняет KIT-скрипты провайдера с заданным HTTP-загрузчиком и локальными файлами провайдера."""

    def __init__(self, provider_key: str, files: dict[str, str], fetcher=None, tz_name: str = "Europe/Kyiv",
                 rate_pause: float = 0.0):
        self.provider_key = provider_key
        self.files = files or {}
        self.own_fetcher = fetcher is None
        self.fetcher = fetcher or HttpxFetcher()
        self.tz_name = tz_name
        self.rate_pause = rate_pause

    def close(self):
        if self.own_fetcher and hasattr(self.fetcher, "close"):
            self.fetcher.close()

    def _fetch_resource(self, url: str, method: str, headers: dict[str, str], data: str | None,
                        timeout: float, charset: str, cookie_jar: str, blacklist: set[str],
                        wait_s: float = 0.0) -> str:
        if url.startswith(PROVIDER_PREFIX):
            rel = url[len(PROVIDER_PREFIX):].lstrip("/")
            if rel in self.files:
                return self.files[rel]
            from .fixes import virtual_file
            generated = virtual_file(rel)
            if generated is not None:
                return generated
            raise DslError(f"Файл провайдера не найден: {rel}")
        if url.rstrip("/") == PROVIDER_PREFIX.rstrip("/"):
            return ""  # Path.Provider без имени файла — это папка скрипта, скачивать нечего
        if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
            # относительный адрес (sweet.tv: номер канала — «/ru/tv/…») — достраиваем от последней скачанной страницы
            from urllib.parse import urljoin
            base = getattr(self, "_last_abs_url", "")
            if url.startswith("//"):
                url = "https:" + url
            elif base:
                url = urljoin(base, url)
        if re.match(r"^https?://", url, re.I):
            self._last_abs_url = url
        _TL.fetcher = self.fetcher
        pause = max(wait_s, self.rate_pause)
        if pause > 0:
            sleep(pause)
        if callable(self.fetcher) and not hasattr(self.fetcher, "fetch"):
            return self.fetcher(url, method=method, headers=headers, data=data, timeout=timeout, charset=charset)
        return self.fetcher.fetch(
            url, method=method, headers=headers, data=data, timeout=timeout,
            charset=charset, cookie_jar=cookie_jar, blacklist=blacklist,
        )

    def _run_settings_and_provider(self, sections: list[IniSection], ctx: _EvalContext) -> dict:
        settings = {
            "charset": "utf-8",
            "lang": "ru",
            "update_all_days": False,
            "blacklist": set(),
            "default_wait": 0.0,
            "default_timeout": 30.0,
            "default_headers": {},
            "default_cookie": "default",
        }
        provider_page_text = ""
        provider_texts: list[str] = [""]
        in_provider_block = False

        for sec in sections:
            if sec.kind == "settings":
                in_provider_block = False
                for _, k, expr in sec.lines:
                    if k == "char set" and expr:
                        settings["charset"] = str(ctx.eval(parse_expr(expr)))
                    elif k == "language" and expr:
                        settings["lang"] = str(ctx.eval(parse_expr(expr)))
                        ctx.lang = settings["lang"]
                    elif k == "update all days":
                        settings["update_all_days"] = True
                    elif k == "update one day":
                        settings["update_all_days"] = False
            elif sec.kind == "black list":
                for _, k, expr in sec.lines:
                    if k == "host" and expr:
                        settings["blacklist"].add(str(ctx.eval(parse_expr(expr))).lower())
            elif sec.kind == "url default":
                in_provider_block = False
                if sec.target_kind == "cookie" and sec.target_name:
                    settings["default_cookie"] = sec.target_name
                for raw_k, k, expr in sec.lines:
                    if k == "wait" and expr:
                        settings["default_wait"] = float(str(ctx.eval(parse_expr(expr))) or 0)
                    elif k == "time out" and expr:
                        settings["default_timeout"] = float(str(ctx.eval(parse_expr(expr))) or 30)
                    elif raw_k.startswith('"') and expr:
                        hname = raw_k.strip('"')
                        if hname.lower() not in ("authority", "method", "accept-encoding"):
                            settings["default_headers"][hname] = str(ctx.eval(parse_expr(expr)))
            elif sec.kind in ("url provider", "url channel"):  # «url channel» — то же, но уже в контексте канала
                in_provider_block = True
                cycle = 1
                for _, k, expr in sec.lines:
                    if k == "cycle" and expr:
                        cycle = max(1, int(float(str(ctx.eval(parse_expr(expr))))))
                provider_texts = []
                last_error = None
                for cyc in range(cycle):  # cycle — сколько раз запросить адрес (Idx.Url = 0, 1, …), как в КИТе
                    ctx.idx_url = cyc
                    if not any(k in ("url", "page") and expr for _, k, expr in sec.lines):
                        break
                    try:
                        # тот же разбор, что у обычного [url]: заголовки, "method"="POST", post data, cookie, time out, wait
                        provider_texts.append(self._fetch_from_url_sec(sec, settings, ctx))
                    except Exception as exc:  # noqa: BLE001
                        last_error = exc
                        if cycle == 1:
                            raise
                ctx.idx_url = 0
                if last_error is not None and not provider_texts:
                    raise last_error
                provider_page_text = provider_texts[-1] if provider_texts else ""
                if not provider_texts:
                    provider_texts = [""]
            elif sec.kind == "page" and in_provider_block and sec.target_name:
                if sec.target_kind == "arr":
                    merged: list = []
                    for text in provider_texts:
                        val = _run_var_block(sec, text, ctx)
                        merged.extend(val if isinstance(val, list) else [])
                        if "append" not in sec.flags:
                            merged = list(val) if isinstance(val, list) else []
                    ctx.arrs[sec.target_name] = merged
                else:
                    ctx.vars[sec.target_name] = str(_run_var_block(sec, provider_page_text, ctx))
            elif sec.kind in ("url", "global", "container", "web"):
                in_provider_block = False
        return settings

    def run_regions(self, now: datetime | None = None) -> list[RegionItem]:
        if is_chromium_provider(self.provider_key, self.files):
            raise UnsupportedProviderError("unsupported: browser (источник требует Chromium)")
        text = self.files.get("regions.ini", "")
        if not text.strip():
            return [RegionItem("0", "all")]
        sections = parse_ini(text)
        ctx = _EvalContext({}, {}, None, None, now_dt=now)
        settings = self._run_settings_and_provider(sections, ctx)
        page_text = ""
        url_secs = [s for s in sections if s.kind == "url"]
        if url_secs:
            page_text = self._fetch_from_url_sec(url_secs[0], settings, ctx)
        container_sec = next((s for s in sections if s.kind == "container"), None)
        num_sec = next((s for s in sections if s.kind == "number"), None)
        name_sec = next((s for s in sections if s.kind == "name"), None)
        var_secs = [s for s in sections if s.kind == "container" and s.target_kind in ("var", "arr")]
        chunks = self._iter_containers(container_sec, page_text, ctx)
        out = []
        for idx, chunk in chunks:
            cctx = _EvalContext(dict(ctx.vars), dict(ctx.arrs), None, None, idx_container=idx, now_dt=ctx.now_dt, lang=settings["lang"], tz_name=self.tz_name)
            for vs in var_secs:
                val = _run_var_block(vs, chunk, cctx)
                if vs.target_kind == "arr":
                    cctx.arrs[vs.target_name] = val if isinstance(val, list) else []
                else:
                    cctx.vars[vs.target_name] = str(val)
            number = self._eval_result(num_sec, cctx)
            name = self._eval_result(name_sec, cctx)
            if number or name:
                out.append(RegionItem(number=str(number), name=str(name)))
        return out or [RegionItem("0", "all")]

    def run_channels(self, region: RegionItem | str | None = None, now: datetime | None = None) -> list[ChannelItem]:
        if is_chromium_provider(self.provider_key, self.files):
            raise UnsupportedProviderError("unsupported: browser (источник требует Chromium)")
        text = self.files.get("channels.ini", "")
        if not text.strip():
            return []
        if isinstance(region, str):
            reg = RegionItem(region, region)
        elif isinstance(region, RegionItem):
            reg = region
        else:
            reg = RegionItem("1", "")
        sections = parse_ini(text)
        ctx = _EvalContext({}, {}, None, reg, now_dt=now)
        settings = self._run_settings_and_provider(sections, ctx)
        pages = self._run_url_pipeline(sections, settings, ctx)
        out: list[ChannelItem] = []
        for page_text, pctx in pages:
            out.extend(self._extract_channels_from_page(sections, page_text, pctx, settings))
        # Иконки из icons.ini, если есть
        icons_ini = self.files.get("icons.ini", "")
        if icons_ini.strip() and out:
            try:
                icon_map = self._run_icons(icons_ini, reg, now)
                for ch in out:
                    if not ch.icon_url:
                        ch.icon_url = icon_map.get(ch.name.casefold(), "")
            except Exception:  # noqa: BLE001
                pass
        return out

    def _run_icons(self, icons_ini: str, reg: RegionItem, now: datetime | None) -> dict[str, str]:
        sections = parse_ini(icons_ini)
        ctx = _EvalContext({}, {}, None, reg, now_dt=now)
        settings = self._run_settings_and_provider(sections, ctx)
        pages = self._run_url_pipeline(sections, settings, ctx)
        mapping = {}
        container_sec = next((s for s in sections if s.kind == "container" and s.target_kind is None), None)
        var_secs = [s for s in sections if s.kind == "container" and s.target_kind in ("var", "arr")]
        name_sec = next((s for s in sections if s.kind == "name"), None)
        icon_sec = next((s for s in sections if s.kind == "icon url"), None)
        for page_text, pctx in pages:
            for idx, chunk in self._iter_containers(container_sec, page_text, pctx):
                cctx = _EvalContext(dict(pctx.vars), dict(pctx.arrs), None, reg, idx_container=idx, now_dt=pctx.now_dt, lang=settings["lang"], tz_name=self.tz_name)
                for vs in var_secs:
                    val = _run_var_block(vs, chunk, cctx)
                    if vs.target_kind == "arr":
                        cctx.arrs[vs.target_name] = val if isinstance(val, list) else []
                    else:
                        cctx.vars[vs.target_name] = str(val)
                cname = self._eval_result(name_sec, cctx).strip()
                curl = ""
                if icon_sec:
                    for _, k, expr in icon_sec.lines:
                        if k == "url" and expr:
                            curl = str(cctx.eval(parse_expr(expr))).strip()
                if cname and curl:
                    mapping[cname.casefold()] = curl
        return mapping

    def _extract_channels_from_page(self, sections: list[IniSection], page_text: str, ctx: _EvalContext, settings: dict) -> list[ChannelItem]:
        global_sec = next((s for s in sections if s.kind == "global" and s.target_kind is None), None)
        scope = self._apply_single_global(global_sec, page_text, ctx) if global_sec else page_text
        container_sec = next((s for s in sections if s.kind == "container" and s.target_kind is None), None)
        var_secs = [s for s in sections if s.kind == "container" and s.target_kind in ("var", "arr")]
        num_sec = next((s for s in sections if s.kind == "number"), None)
        name_sec = next((s for s in sections if s.kind == "name"), None)
        icon_sec = next((s for s in sections if s.kind == "icon url"), None)
        out = []
        for idx, chunk in self._iter_containers(container_sec, scope, ctx):
            if self._container_skipped(container_sec, chunk, ctx):
                continue
            cctx = _EvalContext(dict(ctx.vars), dict(ctx.arrs), ctx.channel, ctx.region, idx_container=idx, now_dt=ctx.now_dt, lang=settings["lang"], tz_name=self.tz_name)
            for vs in var_secs:
                val = _run_var_block(vs, chunk, cctx)
                if vs.target_kind == "arr":
                    cctx.arrs[vs.target_name] = val if isinstance(val, list) else []
                else:
                    cctx.vars[vs.target_name] = str(val)
            num = self._eval_result(num_sec, cctx).strip()
            name = self._eval_result(name_sec, cctx).strip()
            icon = ""
            if icon_sec:
                for _, k, expr in icon_sec.lines:
                    if k == "url" and expr:
                        icon = str(cctx.eval(parse_expr(expr))).strip()
            if name and num:
                out.append(ChannelItem(number=num, name=name, icon_url=icon))
        return out

    def _fetch_from_url_sec(self, sec: IniSection, settings: dict, ctx: _EvalContext) -> str:
        url_expr = None
        page_expr = None
        wait_s = settings["default_wait"]
        timeout = settings["default_timeout"]
        headers = dict(settings["default_headers"])
        post_data = None
        forced_method = ""
        cookie_jar = sec.target_name if sec.target_kind in ("cookie", "name") and sec.target_name else settings["default_cookie"]
        for raw_k, k, expr in sec.lines:
            if k == "url" and expr:
                url_expr = expr
            elif k == "page" and expr:
                page_expr = expr  # page = Arr[pages, Idx.Url]: берём уже скачанную страницу, в сеть не ходим
            elif k == "wait" and expr:
                wait_s = float(str(ctx.eval(parse_expr(expr))) or 0)
            elif k == "time out" and expr:
                timeout = float(str(ctx.eval(parse_expr(expr))) or 30)
            elif k == "post data" and expr:
                post_data = str(ctx.eval(parse_expr(expr)))
            elif raw_k.startswith('"') and expr:
                hname = raw_k.strip('"')
                if hname.lower() == "method":
                    forced_method = str(ctx.eval(parse_expr(expr))).strip().upper()
                elif hname.lower() not in ("authority", "accept-encoding"):
                    headers[hname] = str(ctx.eval(parse_expr(expr)))
        if not url_expr:
            return str(ctx.eval(parse_expr(page_expr))) if page_expr else ""
        url = str(ctx.eval(parse_expr(url_expr))).strip()
        if not url:
            return ""
        method = "POST" if post_data is not None else (forced_method if forced_method == "POST" else "GET")
        if method != "GET" and post_data is None:
            post_data = ""
        # [black list] в KIT относится к добавочным запросам (описания, картинки); основная страница передач запрашивается всегда
        return self._fetch_resource(url, method, headers, post_data, timeout, settings["charset"], cookie_jar, set(), wait_s)

    def _run_url_pipeline(self, sections: list[IniSection], settings: dict, ctx: _EvalContext, prev_page: str = "") -> list[tuple[str, _EvalContext]]:
        url_indices = [i for i, s in enumerate(sections) if s.kind == "url"]
        if not url_indices:
            return [("", ctx)]
        pages = []
        last_page = prev_page
        skipped_404 = None
        for pos_idx, sec_i in enumerate(url_indices):
            sec = sections[sec_i]
            next_url_i = url_indices[pos_idx + 1] if pos_idx + 1 < len(url_indices) else len(sections)
            cycle = 1
            has_cycle = False
            for _, k, expr in sec.lines:
                if k == "cycle" and expr:
                    cycle = max(1, int(float(str(ctx.eval(parse_expr(expr))))))
                    has_cycle = True
            if not has_cycle and any(k == "url" and expr and "week.current" in expr.lower() for _, k, expr in sec.lines):
                cycle = 2  # адрес зависит от Week.Current: качаем текущую и следующую неделю
            is_last_url = pos_idx == len(url_indices) - 1
            for cyc in range(cycle):
                uctx = _EvalContext(
                    dict(ctx.vars), dict(ctx.arrs), ctx.channel, ctx.region,
                    idx_url=cyc, now_dt=ctx.now_dt, current_dt=ctx.current_dt,
                    day_idx=ctx.day_idx, lang=settings["lang"], tz_name=self.tz_name,
                )
                try:
                    page_text = self._fetch_from_url_sec(sec, settings, uctx)
                except Exception as exc:  # noqa: BLE001
                    # Из серии страниц одна может отсутствовать (прошедшие сутки у telenet.tv → 404) — это не ошибка источника.
                    if cycle > 1 and "404" in str(exc):
                        skipped_404 = exc
                        continue
                    raise
                if not page_text and last_page and not any(k in ("url", "page") and expr for _, k, expr in sec.lines):
                    page_text = last_page  # пустой [url] без адреса — работаем с уже скачанной страницей (как в КИТе)
                last_page = page_text
                if sec.target_name and sec.target_kind in ("name", "cookie"):
                    uctx.vars["__page:" + sec.target_name] = page_text
                # Выполняем [page] var[...] сразу после этого [url]
                for sub in sections[sec_i + 1:next_url_i]:
                    if sub.kind == "page" and sub.target_kind in ("var", "arr") and sub.target_name:
                        val = _run_var_block(sub, page_text, uctx)
                        if sub.target_kind == "arr":
                            uctx.arrs[sub.target_name] = val if isinstance(val, list) else []
                        else:
                            uctx.vars[sub.target_name] = str(val)
                ctx.vars.update(uctx.vars)
                ctx.arrs.update(uctx.arrs)
                if is_last_url:
                    pages.append((page_text, uctx))
        if not pages and skipped_404 is not None:
            raise skipped_404  # все страницы серии отсутствуют — это уже ошибка
        return pages or [(last_page, ctx)]

    def _apply_single_global(self, sec: IniSection, text: str, ctx: _EvalContext) -> str:
        res = text
        start_end = 0
        for _, k, expr in sec.lines:
            m_st = re.fullmatch(r"!?start(?:\((\d+)\))?", k)
            if m_st and expr:
                needle = str(ctx.eval(parse_expr(expr)))
                nth = int(m_st.group(1) or 1)
                idx = _find_nth(res, needle, nth)
                res = res[idx:] if idx != -1 else ""
                start_end = len(needle) if idx != -1 else 0
            elif k in ("finish", "!finish") and expr:
                needle = str(ctx.eval(parse_expr(expr)))
                idx = res.find(needle, start_end) if needle else -1  # пустое finish = «до конца»; ищем после start (finish может начинаться так же, как start)
                if idx != -1:
                    res = res[:idx]
            elif k in ("finish min()", "!finish min()") and expr:
                pos = [res.find(str(x)) for x in ctx.eval(parse_expr(expr)) if str(x) and res.find(str(x)) != -1]
                if pos:
                    res = res[:min(pos)]
        return res

    def _iter_containers(self, sec: IniSection | None, text: str, ctx: _EvalContext) -> list[tuple[int, str]]:
        if sec is None:
            return []
        starts = []
        finish = None
        cycle = None
        for _, k, expr in sec.lines:
            if k in ("start", "!start") and expr:
                starts.append(str(ctx.eval(parse_expr(expr))))
            elif k in ("start()", "!start()", "start min()", "!start min()") and expr:
                starts.extend(str(x) for x in ctx.eval(parse_expr(expr)))
            elif k in ("finish", "!finish") and expr:
                finish = str(ctx.eval(parse_expr(expr))) or None
            elif k == "cycle" and expr:
                cycle = max(0, int(float(str(ctx.eval(parse_expr(expr))))))
        if cycle is not None and not starts:
            return [(i, text) for i in range(cycle)]
        if "tag" in sec.flags and len(starts) == 1 and starts[0] and finish:
            return list(enumerate(_split_balanced(text, starts[0], finish)))
        return list(enumerate(_split_containers(text, starts, finish)))

    def _container_skipped(self, sec: IniSection | None, chunk: str, ctx: _EvalContext) -> bool:
        if sec is None:
            return False
        for _, k, expr in sec.lines:
            if k in ("next if like", "!next if like") and expr:
                neg = k.startswith("!")
                needle = str(ctx.eval(parse_expr(expr)))
                cond = needle in chunk
                if (not cond) if neg else cond:
                    return True
        return False

    def _eval_result(self, sec: IniSection | None, ctx: _EvalContext) -> str:
        if sec is None:
            return ""
        for _, k, expr in sec.lines:
            if k == "result" and expr:
                v = ctx.eval(parse_expr(expr))
                if isinstance(v, list):
                    return ", ".join(str(x) for x in v if x)
                return str(v)
        return ""

    def run_schedule(self, channel: ChannelItem | dict, days: int | list[date] = 1,
                     now: datetime | None = None, fetch_details: bool = False,
                     _sections: list[IniSection] | None = None) -> list[ProgrammeItem]:
        if is_chromium_provider(self.provider_key, self.files):
            raise UnsupportedProviderError("unsupported: browser (источник требует Chromium)")
        text = self.files.get("schedule.ini", "")
        if not text.strip():
            raise DslError("Отсутствует schedule.ini")
        if isinstance(channel, dict):
            ch = ChannelItem(
                number=str(channel.get("source_number") or channel.get("number") or ""),
                name=str(channel.get("name") or ""),
                icon_url=str(channel.get("icon_url") or ""),
            )
            reg_num = str(channel.get("region") or "1")
        else:
            ch = channel
            reg_num = "1"
        reg = RegionItem(reg_num, "")
        tz = ZoneInfo(self.tz_name)
        now_dt = now or datetime.now(tz).replace(tzinfo=None)
        if isinstance(days, int):
            day_list = [now_dt.date() + timedelta(days=i) for i in range(max(1, days))]
        else:
            day_list = list(days) or [now_dt.date()]

        sections = _sections if _sections is not None else parse_ini(text)
        if _sections is None:
            passes = _split_passes(sections)
            if len(passes) > 1:
                # Скрипт из нескольких независимых «проходов» (Arena Sport: по проходу на день): каждый проход = свой [url] ... [title].
                merged: list[ProgrammeItem] = []
                for ps in passes:
                    merged.extend(self.run_schedule(channel, days, now, fetch_details, _sections=ps))
                merged.sort(key=lambda p: p.start_utc)
                out2: list[ProgrammeItem] = []
                for p in merged:
                    if out2 and abs(out2[-1].start_utc - p.start_utc) < 1 and out2[-1].title == p.title:
                        continue
                    out2.append(p)
                for i, p in enumerate(out2[:-1]):
                    if p.stop_utc is None or p.stop_utc > out2[i + 1].start_utc:
                        p.stop_utc = out2[i + 1].start_utc
                return out2
        base_ctx = _EvalContext({}, {}, ch, reg, now_dt=now_dt, current_dt=datetime.combine(day_list[0], dtime.min), lang="ru", tz_name=self.tz_name)
        settings = self._run_settings_and_provider(sections, base_ctx)

        # Определяем, нужно ли повторять [url] для каждого дня
        url_secs = [s for s in sections if s.kind == "url"]
        last_url_has_cycle = False
        if url_secs:
            for _, k, expr in url_secs[-1].lines:
                if k == "cycle" and expr:
                    last_url_has_cycle = True

        iter_days = day_list if (settings["update_all_days"] and not last_url_has_cycle) else [day_list[0]]

        # Если [url] несколько (напр. guida.tv: первый получает список дат, второй — сами дни),
        # первый блок [url] выполняем один раз, последний — по дням!
        programmes: list[ProgrammeItem] = []
        fd_cache: dict[str, dict] = {}

        if len(url_secs) > 1:
            # Выполнить предваряющие [url] (до последнего) один раз
            last_url_idx = sections.index(url_secs[-1])
            pre_sections = sections[:last_url_idx]
            pre_pages = self._run_url_pipeline(pre_sections, settings, base_ctx)
            prev_page = pre_pages[-1][0] if pre_pages else ""
            tail_sections = sections[last_url_idx:]
        else:
            tail_sections = sections

        for d in iter_days:
            day_offset = (d - now_dt.date()).days
            dctx = _EvalContext(
                dict(base_ctx.vars), dict(base_ctx.arrs), ch, reg,
                now_dt=now_dt, current_dt=datetime.combine(d, dtime.min),
                day_idx=max(0, day_offset), lang=settings["lang"], tz_name=self.tz_name,
            )
            # Если последний [url] использует Data.Day и вернул пусто при day_offset > 0, пропускаем
            last_u = next((s for s in tail_sections if s.kind == "url"), None)
            if last_u and day_offset > 0:
                uexpr = next((expr for _, k, expr in last_u.lines if k == "url" and expr), "")
                if "data.day(" in uexpr.lower():
                    # Проверим, пуст ли Data.Day(...) отдельно
                    m_dd = re.search(r"Data\.Day\([^)]*\)", uexpr, re.I)
                    if m_dd and str(dctx.eval(parse_expr(m_dd.group(0)))) == "":
                        continue
            try:
                pages = self._run_url_pipeline(tail_sections, settings, dctx, prev_page if len(url_secs) > 1 else "")
            except Exception as exc:  # noqa: BLE001
                # Дальние дни сайт ещё не опубликовал (404): если ближние дни уже собраны — это не ошибка источника (как в KIT).
                if day_offset > 0 and programmes and "404" in str(exc):
                    continue
                raise
            for page_text, pctx in pages:
                if not page_text:
                    continue
                page_tz = detect_page_timezone(page_text) or tz
                programmes.extend(self._parse_schedule_page(tail_sections, page_text, pctx, settings, page_tz, fd_cache, fetch_details))

        # Сортируем по start_utc, убираем дубли и вычисляем stop_utc по следующей передаче
        programmes.sort(key=lambda p: p.start_utc)
        deduped: list[ProgrammeItem] = []
        for p in programmes:
            if deduped and abs(deduped[-1].start_utc - p.start_utc) < 1 and deduped[-1].title == p.title:
                continue
            deduped.append(p)
        for i, p in enumerate(deduped):
            if p.stop_utc is None or p.stop_utc <= p.start_utc:
                if i + 1 < len(deduped):
                    nxt = deduped[i + 1].start_utc
                    # Не более 8 часов на одну передачу по умолчанию (maxDuration="8")
                    p.stop_utc = min(nxt, p.start_utc + 8 * 3600) if nxt > p.start_utc else p.start_utc + 3600
                else:
                    p.stop_utc = p.start_utc + 3600
        return deduped

    def _parse_schedule_page(self, sections: list[IniSection], page_text: str, pctx: _EvalContext,
                             settings: dict, tz: ZoneInfo, fd_cache: dict, fetch_details: bool) -> list[ProgrammeItem]:
        # Находим секции страницы и контейнеров
        page_date_sec = next((s for s in sections if s.kind == "date"), None)
        time_sec = next((s for s in sections if s.kind == "time"), None)
        date_current_sec = next((s for s in sections if s.kind == "date current"), None)
        title_sec = next((s for s in sections if s.kind == "title"), None)
        series_sec = next((s for s in sections if s.kind == "series"), None)
        desc_sec = next((s for s in sections if s.kind == "desc"), None)
        genre_sec = next((s for s in sections if s.kind == "genre"), None)
        category_sec = next((s for s in sections if s.kind == "category"), None)
        year_sec = next((s for s in sections if s.kind == "year"), None)
        country_sec = next((s for s in sections if s.kind == "country"), None)
        director_sec = next((s for s in sections if s.kind == "director"), None)
        actor_sec = next((s for s in sections if s.kind == "actor"), None)
        image_sec = next((s for s in sections if s.kind == "image url"), None)

        has_utc = bool(time_sec and any(k == "utc" for _, k, _ in time_sec.lines))
        includes_date = bool(time_sec and any(k == "includes date" for _, k, _ in time_sec.lines))

        # Базовая дата страницы (до [global] all turn)
        base_date_dt = pctx.current_dt
        # Выполним [global] var[...] которые стоят ДО [global] all turn, если есть
        global_all_sec = next((s for s in sections if s.kind == "global" and "all" in s.flags and s.target_kind is None), None)
        single_globals = [s for s in sections if s.kind == "global" and s.target_kind in (None, "name") and "all" not in s.flags]
        global_vars = [s for s in sections if s.kind == "global" and s.target_kind in ("var", "arr")]

        # Применяем одиночный [global] (start/finish сужение страницы)
        scope = page_text
        # [global] var[...] читается с того места страницы, где он стоит в файле: если ниже ещё есть сужающие [global],
        # переменную считаем сразу на текущем (шире) тексте — иначе её данные (напр. дата в шапке) уже отрезаны.
        glob_order = [s for s in sections if s.kind == "global" and s.target_kind in (None, "name") and "all" not in s.flags]
        last_narrow_pos = max((sections.index(g) for g in glob_order), default=-1)
        for sec_g in sections:
            if sec_g.kind != "global":
                continue
            # «[global] name[имя]» (yes-ru.co.il) — такой же сужающий блок, имя только метка; раньше игнорировался и у всех каналов была одна программа
            if sec_g.target_kind in (None, "name") and "all" not in sec_g.flags:
                scope = self._apply_single_global(sec_g, scope, pctx)
            elif sec_g.target_kind in ("var", "arr") and sections.index(sec_g) < last_narrow_pos:
                val_g = _run_var_block(sec_g, scope, pctx)
                if sec_g.target_kind == "arr":
                    pctx.arrs[sec_g.target_name] = val_g if isinstance(val_g, list) else []
                else:
                    pctx.vars[sec_g.target_name] = str(val_g)
                global_vars = [g for g in global_vars if g is not sec_g]

        if global_all_sec is not None:
            global_chunks = self._iter_containers(global_all_sec, scope, pctx)
        else:
            global_chunks = self._split_by_date_header(sections, page_date_sec, global_vars, scope, pctx) or [(0, scope)]

        container_sec = next((s for s in sections if s.kind == "container" and s.target_kind is None), None)
        cont_vars = [s for s in sections if s.kind == "container" and s.target_kind in ("var", "arr")]

        # Секции [fd ...]
        fd_url_sec = next((s for s in sections if s.kind == "fd url"), None)
        fd_cache_sec = next((s for s in sections if s.kind == "fd cache"), None)

        out: list[ProgrammeItem] = []
        date_failed = ""
        skipped_days = 0
        last_date_error = ""
        for _, gchunk in global_chunks:
            gctx = _EvalContext(
                dict(pctx.vars), dict(pctx.arrs), pctx.channel, pctx.region,
                now_dt=pctx.now_dt, current_dt=pctx.current_dt, day_idx=pctx.day_idx,
                lang=settings["lang"], tz_name=self.tz_name,
            )
            for gv in global_vars:
                val = _run_var_block(gv, gchunk, gctx)
                if gv.target_kind == "arr":
                    gctx.arrs[gv.target_name] = val if isinstance(val, list) else []
                else:
                    gctx.vars[gv.target_name] = str(val)

            g_date = base_date_dt
            if page_date_sec:
                for _, k, expr in page_date_sec.lines:
                    if k == "result" and expr:
                        try:
                            dv = gctx.eval(parse_expr(expr))
                            if isinstance(dv, datetime) and dv.year >= 1900:  # Date.MinValue = «дату не разобрали» — остаёмся на дне запроса
                                g_date = dv
                                gctx.current_dt = dv
                        except Exception as exc:  # noqa: BLE001
                            if len(global_chunks) > 1:
                                # Дней несколько, а дату этого дня не разобрали: раньше все такие дни склеивались в один (передачи
                                # разных дней наползали друг на друга). Теперь день пропускаем и говорим об этом в ошибке.
                                date_failed = str(exc)[:120]
            if date_failed:
                skipped_days += 1
                last_date_error = date_failed
                date_failed = ""
                continue

            # Сдвиг [date current] (например, AddHours(Date.Current, -1 - Var[summertime]))
            dc_shift = timedelta(0)
            if date_current_sec:
                for _, k, expr in date_current_sec.lines:
                    if k == "result" and expr:
                        try:
                            dc_val = gctx.eval(parse_expr(expr))
                            if isinstance(dc_val, datetime):
                                dc_shift = dc_val - gctx.current_dt
                        except Exception:  # noqa: BLE001
                            pass

            prev_time_of_day: dtime | None = None
            day_rollover = 0

            for cidx, chunk in self._iter_containers(container_sec, gchunk, gctx):
                if self._container_skipped(container_sec, chunk, gctx):
                    continue
                cctx = _EvalContext(
                    dict(gctx.vars), dict(gctx.arrs), gctx.channel, gctx.region,
                    idx_container=cidx, now_dt=gctx.now_dt, current_dt=g_date,
                    day_idx=gctx.day_idx, lang=settings["lang"], tz_name=self.tz_name,
                )
                for cv in cont_vars:
                    val = _run_var_block(cv, chunk, cctx)
                    if cv.target_kind == "arr":
                        cctx.arrs[cv.target_name] = val if isinstance(val, list) else []
                    else:
                        cctx.vars[cv.target_name] = str(val)

                # Время передачи
                dt_val = None
                if time_sec:
                    for _, k, expr in time_sec.lines:
                        if k == "result" and expr:
                            try:
                                res = cctx.eval(parse_expr(expr))
                                if isinstance(res, datetime):
                                    dt_val = res
                            except Exception:  # noqa: BLE001
                                dt_val = None
                if dt_val is None:
                    continue

                if includes_date:
                    if dt_val.tzinfo is not None:
                        start_utc = dt_val.timestamp()
                    elif has_utc:
                        start_utc = dt_val.replace(tzinfo=timezone.utc).timestamp()
                    else:
                        start_utc = dt_val.replace(tzinfo=tz).timestamp()
                else:
                    tod = dt_val.time()
                    if prev_time_of_day is not None:
                        prev_mins = prev_time_of_day.hour * 60 + prev_time_of_day.minute
                        curr_mins = tod.hour * 60 + tod.minute
                        if curr_mins < prev_mins - 360:  # переход через полночь (>6 ч назад)
                            day_rollover += 1
                    prev_time_of_day = tod
                    local_dt = datetime.combine(g_date.date() + timedelta(days=day_rollover), tod)
                    if has_utc:
                        utc_dt = (local_dt + dc_shift).replace(tzinfo=timezone.utc)
                        start_utc = utc_dt.timestamp()
                    else:
                        start_utc = local_dt.replace(tzinfo=tz).timestamp()

                raw_title = self._eval_result(title_sec, cctx).strip()
                if not raw_title:
                    continue
                title, auto_series, auto_cat = _extract_series_and_category(raw_title, title_sec)
                cctx.title_val = title
                series = self._eval_result(series_sec, cctx).strip() or auto_series
                cctx.series_val = series
                category = self._eval_result(category_sec, cctx).strip() or auto_cat
                desc = self._eval_result(desc_sec, cctx).strip()
                if not category:
                    category = _category_from_text(category_sec, raw_title, desc)
                country = self._eval_result(country_sec, cctx).strip()
                rating = ""
                year_val = None
                if year_sec:
                    ym = re.search(r"\b(19\d{2}|20\d{2})\b", self._eval_result(year_sec, cctx))
                    if ym:
                        year_val = int(ym.group(1))

                genres = []
                if genre_sec:
                    for _, k, expr in genre_sec.lines:
                        if k == "result" and expr:
                            gv = cctx.eval(parse_expr(expr))
                            genres = [str(x).strip() for x in (gv if isinstance(gv, list) else [gv]) if str(x).strip()]
                if not category and genres:
                    category = genres[0]

                directors = []
                if director_sec:
                    for _, k, expr in director_sec.lines:
                        if k == "result" and expr:
                            dv = cctx.eval(parse_expr(expr))
                            directors = [str(x).strip() for x in (dv if isinstance(dv, list) else [dv]) if str(x).strip()]

                actors = []
                if actor_sec:
                    for _, k, expr in actor_sec.lines:
                        if k == "result" and expr:
                            av = cctx.eval(parse_expr(expr))
                            actors = [str(x).strip() for x in (av if isinstance(av, list) else [av]) if str(x).strip()]

                img_url = ""
                if image_sec:
                    for _, k, expr in image_sec.lines:
                        if k == "url" and expr:
                            img_url = str(cctx.eval(parse_expr(expr))).strip()

                # Опциональная дозагрузка [fd url] (полное описание)
                if fetch_details and fd_url_sec:
                    fd_data = self._fetch_fd(sections, cctx, fd_url_sec, fd_cache_sec, settings, fd_cache)
                    if fd_data:
                        if fd_data.get("desc"):
                            desc = (fd_data["desc"] + ("\n" + desc if desc else "")).strip() if not desc else fd_data["desc"]
                        if fd_data.get("genres") and not genres:
                            genres = fd_data["genres"]
                            if not category and genres:
                                category = genres[0]
                        if fd_data.get("country") and not country:
                            country = fd_data["country"]
                        if fd_data.get("year") and not year_val:
                            year_val = fd_data["year"]
                        if fd_data.get("image") and not img_url:
                            img_url = fd_data["image"]

                out.append(ProgrammeItem(
                    start_utc=start_utc,
                    stop_utc=None,
                    title=title,
                    series=series,
                    category=category,
                    genres=genres,
                    description=desc,
                    country=country,
                    year=year_val,
                    rating=rating,
                    director=directors,
                    actor=actors,
                    image_url=img_url,
                ))
        if skipped_days and not out:
            raise DslError(f"Не разобрана дата дней на странице ({last_date_error}) — нет названия месяца для языка «{settings['lang']}»")
        return out

    def _split_by_date_header(self, sections, page_date_sec, global_vars, scope, pctx):
        """Страница с несколькими днями подряд и датой в заголовке каждого дня (tv.dir.bg: «Вчера», «Днес», «Утре», 13.12 …) без
        «[global] all turn»: раньше дата бралась из ПЕРВОГО заголовка и все дни склеивались на одну дату — со сдвигом на день
        (передачи «вчера» попадали в «сегодня»). Теперь страница режется по заголовкам: у каждой части своя дата, как в КИТ."""
        if not page_date_sec:
            return None
        used = set()
        for _, k, expr in page_date_sec.lines:
            if k == "result" and expr:
                used.update(re.findall(r"Var\s*\[\s*([^\]\s]+)\s*\]", expr))
        for gv in global_vars:
            if gv.target_kind != "var" or gv.target_name not in used:
                continue
            if any(c.kind == "container" and c.target_name == gv.target_name for c in sections):
                continue   # у каждой передачи своя дата (raiplay.it) — режем не надо
            marker = None
            for _, k, expr in gv.lines:
                if k == "!begin" and expr:
                    try:
                        marker = str(pctx.eval(parse_expr(expr)))
                    except Exception:  # noqa: BLE001
                        marker = None
                    break
            if not marker:
                continue
            starts = [m.start() for m in re.finditer(re.escape(marker), scope)]
            if len(starts) < 2:
                continue
            bounds = [0] + starts[1:] + [len(scope)]
            parts = [(i, scope[bounds[i]:bounds[i + 1]]) for i in range(len(starts))]
            # режем, только если в КАЖДОЙ части заголовок читается и значения разные (иначе это одноразовая дата страницы,
            # а маркер встречается ещё в мета-тегах и т. п. — superguidatv.it)
            try:
                values = []
                for _, part in parts:
                    probe_ctx = _EvalContext(dict(pctx.vars), dict(pctx.arrs), pctx.channel, pctx.region, now_dt=pctx.now_dt,
                                             current_dt=pctx.current_dt, day_idx=pctx.day_idx, lang=pctx.lang, tz_name=self.tz_name)
                    values.append(str(_run_var_block(gv, part, probe_ctx)).strip())
            except Exception:  # noqa: BLE001
                continue
            if not all(values) or len(set(values)) < 2:
                continue
            return parts
        return None

    def _fetch_fd(self, sections: list[IniSection], cctx: _EvalContext, fd_url_sec: IniSection,
                  fd_cache_sec: IniSection | None, settings: dict, fd_cache: dict) -> dict | None:
        cache_key = self._eval_result(fd_cache_sec, cctx).strip() if fd_cache_sec else ""
        if cache_key and cache_key in fd_cache:
            return fd_cache[cache_key]
        url_expr = next((expr for _, k, expr in fd_url_sec.lines if k == "url" and expr), None)
        if not url_expr:
            return None
        url = str(cctx.eval(parse_expr(url_expr))).strip()
        if not url or not url.startswith(("http://", "https://")):
            return None
        wait_s = next((float(str(cctx.eval(parse_expr(expr))) or 0) for _, k, expr in fd_url_sec.lines if k == "wait" and expr), 0.0)
        timeout = next((float(str(cctx.eval(parse_expr(expr))) or 30) for _, k, expr in fd_url_sec.lines if k == "time out" and expr), 30.0)
        try:
            fd_html = self._fetch_resource(url, "GET", settings["default_headers"], None, timeout, settings["charset"], settings["default_cookie"], settings["blacklist"], wait_s)
        except Exception:  # noqa: BLE001
            return None
        fctx = _EvalContext(dict(cctx.vars), dict(cctx.arrs), cctx.channel, cctx.region, now_dt=cctx.now_dt, current_dt=cctx.current_dt, lang=settings["lang"], tz_name=self.tz_name, title_val=cctx.title_val, series_val=cctx.series_val)
        fd_scope = fd_html
        for sec in sections:
            if sec.kind == "fd global" and sec.target_kind is None:
                fd_scope = self._apply_single_global(sec, fd_scope, fctx)
            elif sec.kind in ("fd page", "fd global") and sec.target_kind in ("var", "arr") and sec.target_name:
                val = _run_var_block(sec, fd_scope if sec.kind == "fd global" else fd_html, fctx)
                if sec.target_kind == "arr":
                    fctx.arrs[sec.target_name] = val if isinstance(val, list) else []
                else:
                    fctx.vars[sec.target_name] = str(val)
        fd_desc_sec = next((s for s in sections if s.kind == "fd"), None)
        fd_genre_sec = next((s for s in sections if s.kind == "fd genre"), None)
        fd_year_sec = next((s for s in sections if s.kind == "fd year"), None)
        fd_country_sec = next((s for s in sections if s.kind == "fd country"), None)
        fd_img_sec = next((s for s in sections if s.kind == "fd image url"), None)
        data = {"desc": self._eval_result(fd_desc_sec, fctx).strip(), "genres": [], "country": self._eval_result(fd_country_sec, fctx).strip(), "year": None, "image": ""}
        if fd_genre_sec:
            for _, k, expr in fd_genre_sec.lines:
                if k == "result" and expr:
                    gv = fctx.eval(parse_expr(expr))
                    data["genres"] = [str(x).strip() for x in (gv if isinstance(gv, list) else [gv]) if str(x).strip()]
        if fd_year_sec:
            ym = re.search(r"\b(19\d{2}|20\d{2})\b", self._eval_result(fd_year_sec, fctx))
            if ym:
                data["year"] = int(ym.group(1))
        if fd_img_sec:
            for _, k, expr in fd_img_sec.lines:
                if k == "url" and expr:
                    data["image"] = str(fctx.eval(parse_expr(expr))).strip()
        if cache_key:
            fd_cache[cache_key] = data
        return data


def run_channels(provider: dict, region: RegionItem | str | None = None, fetcher=None, tz_name: str = "Europe/Kyiv") -> list[ChannelItem]:
    runner = KitScriptRunner(provider["key"], provider.get("files", {}), fetcher=fetcher, tz_name=tz_name)
    try:
        return runner.run_channels(region=region)
    finally:
        runner.close()


def run_schedule(provider: dict, channel: ChannelItem | dict, days: int | list[date] = 1,
                 fetcher=None, tz_name: str = "Europe/Kyiv", fetch_details: bool = False) -> list[ProgrammeItem]:
    runner = KitScriptRunner(provider["key"], provider.get("files", {}), fetcher=fetcher, tz_name=tz_name)
    try:
        return runner.run_schedule(channel=channel, days=days, fetch_details=fetch_details)
    finally:
        runner.close()
