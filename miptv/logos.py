"""Логотипы каналов: готовые (assets/logos), загруженные с компьютера (data/logos) и подбор по названию."""
import re
from pathlib import Path
from secrets import token_hex

BUILTIN = Path(__file__).resolve().parent.parent / "assets" / "logos"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,80}\.(?:png|jpg|webp)")
MAX_BYTES = 3 * 1024 * 1024
KINDS = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"))

# Порядок важен: более точные названия раньше общих.
RULES = (
    ("top comedy", "top-comedy"), ("top-comedy", "top-comedy"), ("stars", "stars"), ("comics", "comics"),
    ("premier", "premier"), ("vhs classic", "vhs-classic"), ("vhs-classic", "vhs-classic"),
    ("vhs action", "vhs-action"), ("vhs-action", "vhs-action"), ("vhs comedy", "vhs-comedy"),
    ("vhs-comedy", "vhs-comedy"), ("vhs мульт", "vhs-mult"), ("vhs-mult", "vhs-mult"), ("vhs", "vhs"),
    ("kinorating", "kinorating"), ("биограф", "biography"), ("боевик", "action"), ("вестерн", "western"),
    ("военн", "war"), ("детектив", "detective"), ("документ", "documentary"), ("малина", "raspberry"),
    ("истор", "history"), ("катастроф", "disaster"), ("франшиз", "franchise"), ("комеди", "comedy"),
    ("концерт", "concert"), ("криминал", "crime"), ("мелодрам", "melodrama"), ("мультфильм", "cartoons"),
    ("мульт", "cartoons"), ("мюзикл", "musical"), ("ссср", "ussr"), ("семейн", "family"),
    ("x-files", "xfiles"), ("xfiles", "xfiles"), ("секретные материалы", "xfiles"), ("друзья", "friends"),
    ("побег", "prison-break"), ("взрыв", "bigbang"), ("спорт", "sport"), ("триллер", "thriller"),
    ("ужас", "horror"), ("фантаст", "scifi"), ("эротик", "adult"), ("18+", "adult"), ("новый год", "newyear"),
    ("newyear", "newyear"),
)


def available():
    return {item.stem for item in BUILTIN.glob("*.png")} if BUILTIN.is_dir() else set()


def match(*texts):
    """Ключ готового логотипа по названию/идентификатору канала или None."""
    text = " ".join(str(item or "") for item in texts).lower()
    found = available()
    for needle, key in RULES:
        if needle in text and key in found:
            return key
    if "showtime" in text and "default" in found:
        return "default"
    return None


def kind(data):
    for magic, ext in KINDS:
        if data.startswith(magic):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def save(root, data):
    """Сохраняет загруженную картинку; возвращает имя файла. Только PNG/JPG/WEBP до 3 МБ."""
    if not data or len(data) > MAX_BYTES:
        raise ValueError("Файл пустой или больше 3 МБ")
    ext = kind(data)
    if not ext:
        raise ValueError("Нужна картинка PNG, JPG или WEBP")
    folder = Path(root) / "data" / "logos"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{token_hex(8)}.{ext}"
    (folder / name).write_bytes(data)
    return name


def find(root, name):
    """Путь к файлу логотипа или None: сначала загруженные, потом готовые."""
    if not NAME.fullmatch(name):
        return None
    for folder in (Path(root) / "data" / "logos", BUILTIN):
        path = folder / name
        if path.is_file() and not path.is_symlink():
            return path
    return None


def url(base, root, row):
    """Ссылка на логотип канала для плейлиста или пустая строка."""
    own = (row.get("logo") or "").strip()
    if own and find(root, own):
        return f"{base}/logo/{own}"
    key = match(row.get("name"), row.get("slug") or row.get("id"))
    return f"{base}/logo/{key}.png" if key else ""
