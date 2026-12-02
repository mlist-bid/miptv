"""Модуль EPG KIT: сбор телепрограммы по скриптам KIT и из внешних XMLTV, генерация XMLTV для Stalker."""
from .service import KitService
from .store import KitStore, transliterate_slug

__all__ = ["KitService", "KitStore", "transliterate_slug"]
