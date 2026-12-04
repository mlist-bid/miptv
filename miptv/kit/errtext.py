"""Разбор текста ошибки источника: что это значит и что с этим делать (для «Журнала общих ошибок»)."""


def classify(text: str | None) -> dict:
    """Возвращает {kind, label, advice, fix}: fix — 'script' (правится скриптом), 'remove' (убрать/отключить),
    'wait' (временная — повторить позже), 'none' (нечего чинить)."""
    t = str(text or "").lower()
    if not t.strip():
        return {"kind": "none", "label": "нет описания", "advice": "Запустить источник заново и посмотреть причину.", "fix": "none"}
    if "unsupported: browser" in t:
        return {"kind": "browser", "label": "нужен браузер (Chromium)",
                "advice": "На сервере браузера нет. Отключить источник или найти замену без браузера.", "fix": "remove"}
    if "чёрном списке" in t or "черном списке" in t:
        return {"kind": "blocked", "label": "хост в чёрном списке панели",
                "advice": "Адрес намеренно заблокирован в панели. Отключить источник.", "fix": "remove"}
    if "401" in t or "403" in t or "доступ закрыт" in t:
        return {"kind": "blocked", "label": "сайт закрыл доступ (401/403)",
                "advice": "Сайт не пускает адрес сервера или требует токен. Без смены адреса не решается: отключить источник или взять данные из другого.",
                "fix": "remove"}
    if "404" in t or "страницы нет" in t:
        return {"kind": "gone", "label": "страницы нет (404)",
                "advice": "Канал убран или сменился адрес. Убрать канал из набора или найти новый адрес.", "fix": "remove"}
    if "передач на странице не нашлось" in t:
        return {"kind": "layout", "label": "сайт изменился или канал убран",
                "advice": "Нужен новый скрипт. Если сайт мёртв — отключить или удалить источник.", "fix": "script"}
    if "dslerror" in t or "unsupportedprotocol" in t or "файл провайдера не найден" in t or "неизвестный идентификатор" in t:
        return {"kind": "script", "label": "ошибка в скрипте источника",
                "advice": "Решаемо правкой скрипта. До исправления можно отключить источник.", "fix": "script"}
    if "500" in t or "502" in t or "503" in t or "ошибка на стороне сайта" in t or "таймаут" in t or "timeout" in t or "не ответил вовремя" in t:
        return {"kind": "temp", "label": "временная ошибка сайта",
                "advice": "Обычно проходит само. Повторить сбор позже; если держится неделю — отключить.", "fix": "wait"}
    return {"kind": "other", "label": "другая ошибка", "advice": "Нужно смотреть вручную.", "fix": "none"}


def pack_status(last_run: dict | None, last_build_ok) -> str | None:
    """ok — скачано без ошибок; warn — скачано, но с ошибками; fail — ничего не скачано; None — ещё не собирался."""
    if not last_run:
        return None
    got = (last_run.get("programmes") or 0) > 0
    errors = last_run.get("errors") or 0
    if not got:
        return "fail" if (errors or last_build_ok == 0 or last_run.get("ok") == 0) else "ok"
    return "warn" if errors else "ok"
