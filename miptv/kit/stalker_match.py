"""Сверка каналов набора EPG KIT с каналами портала Stalker (только чтение).

В Stalker у канала есть поле xmltv_id вида «<префикс источника>_<число>» (Ital_680). Здесь для набора находится
префикс (по совпадению названий) и для каждого канала набора — каналы Stalker с тем же названием."""
from __future__ import annotations

import re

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
