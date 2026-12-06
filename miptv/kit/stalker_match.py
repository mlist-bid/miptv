"""Сверка каналов набора EPG KIT с каналами портала Stalker (только чтение).

В Stalker у канала есть поле xmltv_id вида «<префикс источника>_<число>» (Ital_680). Здесь для набора находится
префикс (по совпадению названий) и для каждого канала набора — каналы Stalker с тем же названием."""
from __future__ import annotations

import json
import re
from pathlib import Path

_TAG = re.compile(r"<[^>]+>")
_BRACKETS = re.compile(r"\[[^\]]*\]")
_QUALITY = {"hd", "fhd", "uhd", "sd", "4k", "hq"}


def norm(name: str, loose: bool = False) -> str:
    """Название для сравнения: без HTML, без [it], в нижнем регистре, без знаков. loose — ещё и без HD/SD/4K."""
    text = _BRACKETS.sub(" ", _TAG.sub(" ", name or "")).lower().replace("&", " and ").replace("+", " plus ")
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
    return best


def match_channels(channels: list[dict], rows: list[dict], prefix: str) -> tuple[dict[int, list[dict]], list[dict]]:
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
    for ch in channels:
        hits = [(r, "exact") for r in exact.get(norm(ch["name"]), [])] if norm(ch["name"]) else []
        if not hits and norm(ch["name"], True):
            hits = [(r, "loose") for r in loose.get(norm(ch["name"], True), [])]
        if hits:
            found[ch["id"]] = [{**r, "match": kind} for r, kind in hits]
            used.update(r["id"] for r, _ in hits)
    extra = [r for r in pool if r["id"] not in used]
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


def match_pc(channels: list[dict], pc_channels: list[list[str]], rows: list[dict], prefix: str) -> list[dict]:
    """По каждому каналу набора: id и название в файле ПК, ID для Stalker (prefix+id) и найденный канал портала.
    Строки: {channel_id, pc_id, pc_name, xmltv_id, stalker: row|None}; канал без пары в файле ПК даёт pc_id=''."""
    by_exact: dict[str, list[list[str]]] = {}
    by_loose: dict[str, list[list[str]]] = {}
    for c in pc_channels:
        by_exact.setdefault(norm(c[1]), []).append(c)
        by_loose.setdefault(norm(c[1], True), []).append(c)
    by_xml = {(r.get("xmltv_id") or ""): r for r in rows}
    out: list[dict] = []
    for ch in channels:
        key, lkey = norm(ch["name"]), norm(ch["name"], True)
        hits = by_exact.get(key) or (by_loose.get(lkey) if lkey else None) or []
        if not hits:
            out.append({"channel_id": ch["id"], "pc_id": "", "pc_name": "", "xmltv_id": "", "stalker": None})
            continue
        for pc_id, pc_name in ((h[0], h[1]) for h in hits):
            xid = f"{prefix}{pc_id}" if prefix else ""
            out.append({"channel_id": ch["id"], "pc_id": pc_id, "pc_name": pc_name, "xmltv_id": xid, "stalker": by_xml.get(xid)})
    return out
