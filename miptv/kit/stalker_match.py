"""Сверка каналов набора EPG KIT с каналами портала Stalker (только чтение).

В Stalker у канала есть поле xmltv_id вида «<префикс источника>_<число>» (Ital_680). Здесь для набора находится
префикс (по совпадению названий) и для каждого канала набора — каналы Stalker с тем же названием."""
from __future__ import annotations

import html as _html
import json
import re
from pathlib import Path

_TAG = re.compile(r"<[^>]+>")
_BRACKETS = re.compile(r"\[[^\]]*\]")
_QUALITY = {"hd", "fhd", "uhd", "sd", "4k", "hq"}


# Кириллица, похожая на латиницу («2х2» с русской х и «2x2» с латинской — один и тот же канал): сравниваем как латиницу
_LOOK = str.maketrans("авекмнорстух", "abekmhopctyx")


def norm(name: str, loose: bool = False) -> str:
    """Название для сравнения: без HTML, без [it], в нижнем регистре, без знаков. loose — ещё и без HD/SD/4K."""
    text = _BRACKETS.sub(" ", _TAG.sub(" ", _html.unescape(name or ""))).lower().replace("&", " and ").replace("+", " plus ")
    text = text.translate(_LOOK)
    words = re.sub(r"[^\w]+", " ", text).replace("_", " ").split()
    if loose:
        words = [w for w in words if w not in _QUALITY]
    return " ".join(words)


def _rows_with_prefix(rows: list[dict], prefix: str) -> list[dict]:
    return [r for r in rows if (r.get("xmltv_id") or "").startswith(prefix)]


def detect_prefix(channel_names: list[str], rows: list[dict], prefixes: list[str]) -> str:
    """Какой префикс Stalker относится к набору: лучше всего совпадают названия (точность × полнота)."""
    mine = {norm(n, True) for n in channel_names if norm(n, True)}
    best, best_score = "", 0.0
    for prefix in prefixes:
        if not prefix:
            continue
        theirs = {norm(r["name"], True) for r in _rows_with_prefix(rows, prefix)} - {""}
        hit = len(mine & theirs)
        if not hit:
            continue
        precision, recall = hit / len(theirs), hit / len(mine)
        score = 2 * precision * recall / (precision + recall)
        if score > best_score:
            best, best_score = prefix, score
    return best if best_score >= 0.3 else ""  # слабое совпадение — набор «сборный» (несколько стран), общий префикс не назначаем


def weak_name(name: str) -> bool:
    """Название из одних цифр или 1–2 символов («20», «27», «K2») нельзя искать по чужим странам: совпадёт с чем попало."""
    n = norm(name)
    return len(n) < 3 or n.isdigit()


def match_channels(channels: list[dict], rows: list[dict], prefix: str, prefixes: list[str] | None = None) -> tuple[dict[int, list[dict]], list[dict]]:
    """channel_id → найденные каналы Stalker (match: exact — то же название, loose — отличается только HD/SD),
    и «лишние» — каналы Stalker с этим префиксом, которым нет пары в наборе."""
    pool = _rows_with_prefix(rows, prefix) if prefix else []
    exact: dict[str, list[dict]] = {}
    loose: dict[str, list[dict]] = {}
    for r in pool:
        exact.setdefault(norm(r["name"]), []).append(r)
        loose.setdefault(norm(r["name"], True), []).append(r)
    found: dict[int, list[dict]] = {}
    used: set[int] = set()
    # самый надёжный путь: ID в Stalker = префикс источника + slug канала (IPTVXONE: «1.iptvx_» + «euronews-en»)
    by_xml: dict[str, list[dict]] = {}
    for r in rows:
        by_xml.setdefault(r.get("xmltv_id") or "", []).append(r)
    for ch in channels:
        slug = ch.get("slug") or ""
        if not slug:
            continue
        for pf in {*(prefixes or []), prefix}:
            hits = by_xml.get(f"{pf}{slug}") if pf else None
            if hits:
                found.setdefault(ch["id"], []).extend({**r, "match": "id"} for r in hits)
    for ch in channels:
        if ch["id"] in found:
            used.update(r["id"] for r in found[ch["id"]])
            continue
        hits = [(r, "exact") for r in exact.get(norm(ch["name"]), [])] if norm(ch["name"]) else []
        if not hits and norm(ch["name"], True):
            hits = [(r, "loose") for r in loose.get(norm(ch["name"], True), [])]
        if hits:
            found[ch["id"]] = [{**r, "match": kind} for r, kind in hits]
            used.update(r["id"] for r, _ in hits)
    extra = [r for r in pool if r["id"] not in used]
    # у «сборных» наборов (IPTVXONE, VSE_TV…) каналы из разных стран: не найденное в своём префиксе ищем по названию во всём портале
    g_exact: dict[str, list[dict]] = {}
    for r in rows:
        if norm(r["name"]):
            g_exact.setdefault(norm(r["name"]), []).append(r)
    for ch in channels:
        if ch["id"] in found or not norm(ch["name"]) or weak_name(ch["name"]):
            continue
        hits = g_exact.get(norm(ch["name"]))
        if hits:
            found[ch["id"]] = [{**r, "match": "other"} for r in hits]
    return found, extra


# ---------- сопоставление с TV Guide ПК ----------
# На ПК оператора для каждого набора лежит файл TvGuide/mip_*.xml: <channel id="12"> — число, которое стоит после префикса
# в xmltv_id канала Stalker (armenia_12). Названия в файле — те же, что у провайдера, поэтому находим через них.
_PC_FILE = Path(__file__).with_name("pc_guide.json")


def load_pc_guide() -> dict[str, list[list[str]]]:
    """{имя файла ПК без mip_ и .xml: [[id, название], ...]} — снято с папок TvGuide на ПК оператора."""
    try:
        return json.loads(_PC_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def pick_pc_file(names: list[str], guide: dict[str, list[list[str]]]) -> tuple[str, int]:
    """Какой файл ПК относится к набору: лучшее совпадение названий (F-мера). Возвращает (ключ, число совпавших)."""
    mine = {norm(n, True) for n in names if norm(n, True)}
    best, best_score, best_hit = "", 0.0, 0
    for key, chans in guide.items():
        theirs = {norm(c[1], True) for c in chans} - {""}
        hit = len(mine & theirs)
        if not hit:
            continue
        precision, recall = hit / len(theirs), hit / len(mine)
        score = 2 * precision * recall / (precision + recall)
        if score > best_score:
            best, best_score, best_hit = key, score, hit
    return best, best_hit


def detect_prefix_by_pc(pc_ids: set[str], rows: list[dict], prefixes: list[str]) -> str:
    """Префикс Stalker по числам ПК. Чисел мало (12, 13, 14 есть у многих стран), поэтому считаем F-меру:
    точность (какая доля каналов префикса есть в файле ПК) × полнота (какая доля id из файла нашлась у префикса)."""
    best, best_score = "", 0.0
    for prefix in prefixes:
        if not prefix:
            continue
        mine = [r["xmltv_id"][len(prefix):] for r in rows if (r.get("xmltv_id") or "").startswith(prefix)]
        hit = len({x for x in mine if x in pc_ids})
        if not hit or not mine or not pc_ids:
            continue
        precision, recall = hit / len(mine), hit / len(pc_ids)
        score = 2 * precision * recall / (precision + recall)
        if score > best_score:
            best, best_score = prefix, score
    return best


def file_prefixes(guide: dict[str, list[list[str]]], rows: list[dict], prefixes: list[str]) -> dict[str, str]:
    """{ключ файла ПК: префикс Stalker} — для каждого файла префикс по числам (F-мера), по всему порталу сразу."""
    ids: dict[str, set[str]] = {}
    for r in rows:
        xid = r.get("xmltv_id") or ""
        for prefix in prefixes:
            if prefix and xid.startswith(prefix):
                ids.setdefault(prefix, set()).add(xid[len(prefix):])
    out: dict[str, str] = {}
    for key, chans in guide.items():
        pc_ids = {c[0] for c in chans}
        best, best_score = "", 0.0
        for prefix, mine in ids.items():
            hit = len(mine & pc_ids)
            if not hit:
                continue
            precision, recall = hit / len(mine), hit / len(pc_ids)
            score = 2 * precision * recall / (precision + recall)
            if score > best_score:
                best, best_score = prefix, score
        if best_score >= 0.3:
            out[key] = best
    return out


def _tag(name: str) -> str:
    m = _BRACKETS.search(_TAG.sub(" ", name or ""))
    return m.group(0).strip("[] ").lower() if m else ""


def match_pc(channels: list[dict], pc_channels: list[list[str]], rows: list[dict], prefix: str,
             own_key: str = "", guide: dict | None = None, prefixes_by_file: dict[str, str] | None = None) -> list[dict]:
    """По каждому каналу набора: id и название в файле ПК, ID для Stalker (prefix+id) и найденный канал портала.
    Строки: {channel_id, pc_key, pc_id, pc_name, xmltv_id, stalker: row|None}; канал без пары в файле ПК даёт pc_id=''.
    Если в своём файле канала нет, ищем по названию в файлах остальных наборов (pc_key другого файла, префикс — того файла)."""
    def index(chans):
        ex: dict[str, list] = {}
        lo: dict[str, list] = {}
        for c in chans:
            ex.setdefault(norm(c[1]), []).append(c)
            lo.setdefault(norm(c[1], True), []).append(c)
        return ex, lo
    own_ex, own_lo = index(pc_channels)
    other_ex: dict[str, list] = {}
    for key, chans in (guide or {}).items():
        if key == own_key or key not in (prefixes_by_file or {}):
            continue
        for c in chans:
            other_ex.setdefault(norm(c[1]), []).append((key, c))
    by_xml: dict[str, list[dict]] = {}
    for r in rows:
        by_xml.setdefault(r.get("xmltv_id") or "", []).append(r)  # на один ID ЭПГ в Stalker бывает несколько каналов (2x2 и 2x2 HD)
    out: list[dict] = []
    for ch in channels:
        key, lkey = norm(ch["name"]), norm(ch["name"], True)
        hits = own_ex.get(key) or (own_lo.get(lkey) if lkey else None) or []
        tag = _tag(ch["name"])
        if tag:  # «Euronews [EN]» не то же самое, что «Euronews» русского файла: метка страны должна совпасть
            hits = [h for h in hits if _tag(h[1]) == tag]
        if hits:
            for pc_id, pc_name in ((h[0], h[1]) for h in hits):
                xid = f"{prefix}{pc_id}" if prefix else ""
                for st in by_xml.get(xid) or [None]:
                    out.append({"channel_id": ch["id"], "pc_key": own_key, "pc_id": pc_id, "pc_name": pc_name, "xmltv_id": xid, "stalker": st})
            continue
        found = False
        cands = []
        for fkey, c in (other_ex.get(key) or []) if key and not weak_name(ch["name"]) else []:
            xid = f"{prefixes_by_file[fkey]}{c[0]}"
            if xid in by_xml:  # чужой файл берём, только если такой ID правда есть в Stalker
                cands.append((fkey, c, xid))
        # History / Nickelodeon / Cartoon Network есть почти в каждой стране: если вариантов несколько, угадывать нельзя
        if len({x[2] for x in cands}) == 1:
            fkey, c, xid = cands[0]
            for st in by_xml[xid]:
                out.append({"channel_id": ch["id"], "pc_key": fkey, "pc_id": c[0], "pc_name": c[1], "xmltv_id": xid, "stalker": st})
            found = True
        if not found:
            out.append({"channel_id": ch["id"], "pc_key": "", "pc_id": "", "pc_name": "", "xmltv_id": "", "stalker": None})
    return out
