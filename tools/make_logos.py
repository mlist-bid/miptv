#!/usr/bin/env python3
"""Рисует оригинальные логотипы каналов ShowTime (SVG -> PNG 512x512). Нужен rsvg-convert.
Запуск: python3 tools/make_logos.py  -> assets/logos/<ключ>.png"""
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "assets" / "logos"
W = "#ffffff"


def star(r, inner=0.45, n=5, rot=-90):
    import math
    pts = []
    for i in range(n * 2):
        a = math.radians(rot + i * 180 / n)
        rr = r if i % 2 == 0 else r * inner
        pts.append(f"{rr * math.cos(a):.1f},{rr * math.sin(a):.1f}")
    return " ".join(pts)


def burst(r1, r2, n=12):
    import math
    pts = []
    for i in range(n * 2):
        a = math.radians(-90 + i * 180 / n)
        rr = r1 if i % 2 == 0 else r2
        pts.append(f"{rr * math.cos(a):.1f},{rr * math.sin(a):.1f}")
    return " ".join(pts)


ICONS = {
    "comedy": lambda A: f'''<circle r="82" fill="{W}"/><circle r="82" fill="none" stroke="{A}" stroke-width="6" opacity=".5"/>
      <ellipse cx="-28" cy="-22" rx="10" ry="15" fill="#1b1b2b"/><ellipse cx="28" cy="-22" rx="10" ry="15" fill="#1b1b2b"/>
      <path d="M-50 12 Q0 80 50 12 Z" fill="#1b1b2b"/><path d="M-30 30 Q0 54 30 30 Q0 40 -30 30Z" fill="{A}"/>
      <circle cx="-52" cy="10" r="9" fill="{A}" opacity=".7"/><circle cx="52" cy="10" r="9" fill="{A}" opacity=".7"/>''',
    "stars": lambda A: f'''<polygon points="{star(92)}" fill="{W}"/><polygon points="{star(92)}" fill="none" stroke="{A}" stroke-width="5" stroke-linejoin="round" opacity=".6"/>
      <polygon points="{star(26)}" transform="translate(-92 -58)" fill="{A}"/><polygon points="{star(20)}" transform="translate(96 -66)" fill="{A}"/>
      <polygon points="{star(16)}" transform="translate(104 48)" fill="{W}" opacity=".8"/>''',
    "comics": lambda A: f'''<polygon points="{burst(98, 62, 11)}" fill="{W}" transform="rotate(8)"/><polygon points="{burst(98, 62, 11)}" fill="none" stroke="{A}" stroke-width="6" transform="rotate(8)" opacity=".7"/>
      <text x="0" y="22" text-anchor="middle" font-family="Anton" font-size="66" fill="#1b1b2b" transform="rotate(-8)">POW!</text>''',
    "premier": lambda A: f'''<path d="M-86 52 L-96 -52 L-48 -10 L0 -78 L48 -10 L96 -52 L86 52 Z" fill="{W}"/>
      <rect x="-86" y="62" width="172" height="20" rx="8" fill="{A}"/><circle cx="-96" cy="-56" r="11" fill="{A}"/><circle cx="0" cy="-86" r="12" fill="{A}"/><circle cx="96" cy="-56" r="11" fill="{A}"/>
      <circle cx="0" cy="10" r="14" fill="{A}"/>''',
    "vhs": lambda A: f'''<rect x="-100" y="-62" width="200" height="124" rx="14" fill="{W}"/><rect x="-78" y="-44" width="156" height="50" rx="8" fill="#1b1b2b"/>
      <circle cx="-38" cy="-19" r="17" fill="{A}"/><circle cx="38" cy="-19" r="17" fill="{A}"/><circle cx="-38" cy="-19" r="6" fill="#1b1b2b"/><circle cx="38" cy="-19" r="6" fill="#1b1b2b"/>
      <path d="M-62 62 L-48 30 L48 30 L62 62 Z" fill="{A}" opacity=".85"/><rect x="-26" y="40" width="52" height="8" rx="3" fill="#1b1b2b" opacity=".6"/>''',
    "action": lambda A: f'''<path d="M26 -100 L-52 14 L-8 14 L-30 100 L60 -26 L14 -26 Z" fill="{W}"/><path d="M26 -100 L-52 14 L-8 14 L-30 100 L60 -26 L14 -26 Z" fill="none" stroke="{A}" stroke-width="6" stroke-linejoin="round" opacity=".7"/>''',
    "western": lambda A: f'''<polygon points="{star(98, 0.55, 6)}" fill="{W}"/><circle r="30" fill="{A}"/><circle r="30" fill="none" stroke="#1b1b2b" stroke-width="5" opacity=".5"/>
      <circle cx="0" cy="-98" r="9" fill="{W}"/><circle cx="85" cy="-49" r="9" fill="{W}"/><circle cx="85" cy="49" r="9" fill="{W}"/><circle cx="0" cy="98" r="9" fill="{W}"/><circle cx="-85" cy="49" r="9" fill="{W}"/><circle cx="-85" cy="-49" r="9" fill="{W}"/>''',
    "war": lambda A: f'''<circle r="92" fill="none" stroke="{W}" stroke-width="12"/><polygon points="{star(66)}" fill="{W}"/><circle r="92" fill="none" stroke="{A}" stroke-width="3" transform="scale(.86)" opacity=".7"/>''',
    "detective": lambda A: f'''<circle cx="-14" cy="-14" r="62" fill="none" stroke="{W}" stroke-width="16"/><circle cx="-14" cy="-14" r="50" fill="{A}" opacity=".25"/>
      <path d="M32 32 L88 88" stroke="{W}" stroke-width="22" stroke-linecap="round"/><path d="M-44 -34 A44 44 0 0 1 -6 -58" stroke="{W}" stroke-width="8" fill="none" stroke-linecap="round" opacity=".8"/>''',
    "doc": lambda A: f'''<circle r="86" fill="none" stroke="{W}" stroke-width="12"/><ellipse rx="38" ry="86" fill="none" stroke="{W}" stroke-width="8"/><ellipse rx="0.1" ry="86" fill="none" stroke="{W}" stroke-width="8"/>
      <path d="M-86 0 H86 M-74 -42 H74 M-74 42 H74" stroke="{W}" stroke-width="8"/><circle cx="52" cy="-52" r="14" fill="{A}"/>''',
    "raspberry": lambda A: f'''<g fill="{A}" stroke="#5a0a20" stroke-opacity=".45" stroke-width="4">''' + "".join(f'<circle cx="{x}" cy="{y}" r="25"/>' for x, y in [(-38,-14),(0,-24),(38,-14),(-52,22),(-18,20),(18,20),(52,22),(-34,54),(0,54),(34,54),(0,86)]) + f'''</g>
      <g fill="#fff" opacity=".55">''' + "".join(f'<circle cx="{x}" cy="{y}" r="6"/>' for x, y in [(-44,-22),(-6,-32),(32,-22),(-58,14),(-24,12),(12,12),(46,14)]) + f'''</g>
      <path d="M0 -40 Q-40 -96 -78 -72 Q-44 -40 0 -40 Z M0 -40 Q40 -96 78 -72 Q44 -40 0 -40 Z" fill="{W}"/>''',
    "history": lambda A: f'''<rect x="-92" y="-92" width="184" height="22" rx="6" fill="{W}"/><rect x="-80" y="-66" width="160" height="12" fill="{W}" opacity=".8"/>
      <rect x="-62" y="-50" width="26" height="110" rx="6" fill="{W}"/><rect x="-13" y="-50" width="26" height="110" rx="6" fill="{W}"/><rect x="36" y="-50" width="26" height="110" rx="6" fill="{W}"/>
      <rect x="-92" y="66" width="184" height="26" rx="6" fill="{A}"/>''',
    "disaster": lambda A: f'''<path d="M-100 20 Q-66 -30 -33 20 T33 20 T100 20" fill="none" stroke="{W}" stroke-width="16" stroke-linecap="round"/>
      <path d="M-100 62 Q-66 12 -33 62 T33 62 T100 62" fill="none" stroke="{A}" stroke-width="16" stroke-linecap="round"/>
      <path d="M18 -96 L-26 -30 L0 -30 L-14 4 L40 -48 L12 -48 Z" fill="{W}"/>''',
    "franchise": lambda A: f'''<rect x="-92" y="-60" width="120" height="150" rx="14" fill="{W}" opacity=".45" transform="rotate(-10)"/><rect x="-60" y="-80" width="120" height="150" rx="14" fill="{W}" opacity=".7" transform="rotate(0)"/>
      <rect x="-28" y="-70" width="120" height="150" rx="14" fill="{W}" transform="rotate(10)"/><polygon points="-6,-24 -6,32 40,4" fill="{A}" transform="rotate(10) translate(14 -2)"/>''',
    "rating": lambda A: f'''<polygon points="{star(96)}" fill="{W}"/><rect x="-62" y="62" width="124" height="22" rx="11" fill="{A}"/><rect x="-56" y="67" width="96" height="12" rx="6" fill="{W}"/>''',
    "bio": lambda A: f'''<circle cy="-34" r="40" fill="{W}"/><path d="M-76 88 Q-76 20 0 20 Q76 20 76 88 Z" fill="{W}"/><path d="M-14 24 L0 56 L14 24" fill="{A}"/>''',
    "crime": lambda A: "".join(f'<ellipse rx="{r}" ry="{r*1.2}" fill="none" stroke="{W if i % 2 == 0 else A}" stroke-width="9" stroke-dasharray="{120 - i*8} {22 + i*3}" transform="rotate({i*40})"/>' for i, r in enumerate([88, 70, 52, 34, 16])),
    "love": lambda A: f'''<path d="M0 88 C-112 12 -84 -78 -34 -66 C-12 -60 0 -44 0 -44 C0 -44 12 -60 34 -66 C84 -78 112 12 0 88 Z" fill="{W}"/><path d="M-42 -34 Q-60 -22 -58 -2" stroke="{A}" stroke-width="10" fill="none" stroke-linecap="round"/>''',
    "cartoon": lambda A: f'''<circle cx="-34" cy="14" r="52" fill="{W}"/><circle cx="26" cy="-4" r="62" fill="{W}"/><circle cx="62" cy="36" r="42" fill="{W}"/><rect x="-86" y="22" width="190" height="52" rx="26" fill="{W}"/>
      <circle cx="-16" cy="2" r="9" fill="#1b1b2b"/><circle cx="34" cy="-8" r="9" fill="#1b1b2b"/><path d="M-6 28 Q10 46 30 20" stroke="#1b1b2b" stroke-width="7" fill="none" stroke-linecap="round"/>
      <polygon points="{star(22)}" transform="translate(-78 -58)" fill="{A}"/><polygon points="{star(16)}" transform="translate(94 -70)" fill="{A}"/>''',
    "music": lambda A: f'''<path d="M-30 -80 L78 -102 L78 34 L-30 56 Z" fill="{W}" opacity=".9"/><rect x="-42" y="-80" width="16" height="140" fill="{W}"/><rect x="66" y="-102" width="16" height="136" fill="{W}"/>
      <ellipse cx="-62" cy="62" rx="32" ry="24" fill="{A}"/><ellipse cx="46" cy="40" rx="32" ry="24" fill="{A}"/>''',
    "ussr": lambda A: f'''<polygon points="{star(100)}" fill="{W}"/><polygon points="{star(40)}" fill="{A}"/>''',
    "family": lambda A: f'''<path d="M-96 8 L0 -84 L96 8 L74 8 L74 84 L-74 84 L-74 8 Z" fill="{W}"/><path d="M0 62 C-52 26 -38 -14 -16 -8 C-6 -4 0 6 0 6 C0 6 6 -4 16 -8 C38 -14 52 26 0 62 Z" fill="{A}"/>''',
    "ufo": lambda A: f'''<ellipse cy="14" rx="100" ry="30" fill="{W}"/><path d="M-50 4 Q0 -88 50 4 Z" fill="{W}" opacity=".85"/><circle cx="-58" cy="18" r="7" fill="{A}"/><circle cx="-20" cy="26" r="7" fill="{A}"/><circle cx="20" cy="26" r="7" fill="{A}"/><circle cx="58" cy="18" r="7" fill="{A}"/>
      <path d="M-40 50 L-76 100 H76 L40 50 Z" fill="{A}" opacity=".35"/>''',
    "friends": lambda A: f'''<path d="M-62 -34 H54 V32 Q54 80 4 80 Q-62 80 -62 32 Z" fill="{W}"/><path d="M54 -18 H76 Q96 -18 96 8 Q96 34 70 34 H54" fill="none" stroke="{W}" stroke-width="12"/>
      <path d="M-34 -50 Q-22 -72 -34 -94 M-2 -50 Q10 -72 -2 -94 M30 -50 Q42 -72 30 -94" stroke="{A}" stroke-width="9" fill="none" stroke-linecap="round"/>''',
    "prison": lambda A: f'''<rect x="-70" y="-6" width="140" height="100" rx="16" fill="{W}"/><path d="M-42 -6 V-40 A42 42 0 0 1 42 -40 V-6" fill="none" stroke="{W}" stroke-width="16"/><circle cy="38" r="16" fill="{A}"/><rect x="-6" y="44" width="12" height="32" rx="5" fill="{A}"/>''',
    "atom": lambda A: f'''<circle r="16" fill="{A}"/>''' + "".join(f'<ellipse rx="96" ry="36" fill="none" stroke="{W}" stroke-width="9" transform="rotate({a})"/>' for a in (0, 60, 120)),
    "sport": lambda A: f'''<path d="M-52 -92 H52 V-30 Q52 20 0 34 Q-52 20 -52 -30 Z" fill="{W}"/><path d="M-52 -76 H-90 Q-90 -20 -46 -8 M52 -76 H90 Q90 -20 46 -8" fill="none" stroke="{W}" stroke-width="12"/>
      <rect x="-12" y="30" width="24" height="34" fill="{W}"/><rect x="-46" y="62" width="92" height="22" rx="8" fill="{A}"/>''',
    "eye": lambda A: f'''<path d="M-104 0 Q0 -88 104 0 Q0 88 -104 0 Z" fill="{W}"/><circle r="40" fill="{A}"/><circle r="18" fill="#1b1b2b"/><circle cx="-12" cy="-12" r="8" fill="{W}"/>''',
    "ghost": lambda A: f'''<path d="M-70 90 V-10 Q-70 -92 0 -92 Q70 -92 70 -10 V90 L46 66 L23 90 L0 66 L-23 90 L-46 66 Z" fill="{W}"/><ellipse cx="-24" cy="-22" rx="12" ry="18" fill="#1b1b2b"/><ellipse cx="24" cy="-22" rx="12" ry="18" fill="#1b1b2b"/><ellipse cy="26" rx="14" ry="20" fill="{A}"/>''',
    "scifi": lambda A: f'''<circle r="58" fill="{W}"/><ellipse rx="104" ry="26" fill="none" stroke="{A}" stroke-width="12" transform="rotate(-24)"/><path d="M-58 8 Q0 -14 58 -4" stroke="#1b1b2b" stroke-width="7" fill="none" opacity=".35"/>
      <circle cx="-86" cy="-62" r="7" fill="{W}"/><circle cx="84" cy="62" r="6" fill="{W}"/><circle cx="92" cy="-50" r="4" fill="{A}"/>''',
    "adult": lambda A: f'''<circle r="92" fill="none" stroke="{W}" stroke-width="12"/><text y="30" text-anchor="middle" font-family="Fira Sans" font-weight="800" font-size="86" fill="{W}">18+</text>''',
    "mic": lambda A: f'''<rect x="-34" y="-96" width="68" height="112" rx="34" fill="{W}"/><path d="M-62 -6 Q-62 54 0 54 Q62 54 62 -6" fill="none" stroke="{W}" stroke-width="12" stroke-linecap="round"/><rect x="-8" y="52" width="16" height="30" fill="{W}"/><rect x="-40" y="80" width="80" height="14" rx="7" fill="{A}"/>
      <path d="M-34 -52 H34 M-34 -30 H34" stroke="{A}" stroke-width="6" opacity=".8"/>''',
    "tree": lambda A: f'''<path d="M0 -100 L-58 -30 H-30 L-76 28 H-40 L-88 80 H88 L40 28 H76 L30 -30 H58 Z" fill="{W}"/><rect x="-12" y="80" width="24" height="18" fill="{A}"/><polygon points="{star(18)}" transform="translate(0 -102)" fill="{A}"/>
      <circle cx="-26" cy="40" r="7" fill="{A}"/><circle cx="24" cy="2" r="7" fill="{A}"/><circle cx="-12" cy="-30" r="6" fill="{A}"/>''',
    "play": lambda A: f'''<rect x="-96" y="-72" width="192" height="144" rx="20" fill="{W}"/><polygon points="-26,-40 -26,40 44,0" fill="{A}"/>''',
}

# ключ: (заголовок, мелкая строка, цвет1, цвет2, акцент, значок)
CHANNELS = {
    "top-comedy": ("TOP COMEDY", "лучшие комедии", "#ff8a00", "#b3002d", "#ffd23f", "comedy"),
    "stars": ("STARS", "звёзды кино", "#3a1c71", "#0b0b3a", "#ffd23f", "stars"),
    "comics": ("COMICS", "по мотивам комиксов", "#0072ff", "#6a00ad", "#ffe14d", "comics"),
    "premier": ("PREMIER", "новые фильмы", "#7b1fa2", "#16002e", "#ffcf4a", "premier"),
    "vhs": ("VHS", "видеосалон 90-х", "#1d2b64", "#0a0a1a", "#ff4d6d", "vhs"),
    "vhs-classic": ("VHS CLASSIC", "видеосалон 90-х", "#3a3a4a", "#0e0e18", "#ffc233", "vhs"),
    "vhs-action": ("VHS ACTION", "боевики 90-х", "#a4161a", "#1a0505", "#ffc233", "vhs"),
    "vhs-comedy": ("VHS COMEDY", "комедии 90-х", "#f09819", "#7a1d00", "#fff1a8", "vhs"),
    "vhs-mult": ("VHS МУЛЬТ", "мультики 90-х", "#00b4db", "#003a7a", "#fff1a8", "vhs"),
    "kinorating": ("KINORATING", "высокий рейтинг", "#0f9b8e", "#02253a", "#ffd23f", "rating"),
    "biography": ("БИОГРАФИЯ", "жизнь великих", "#6d4c41", "#1c100b", "#f3d9a4", "bio"),
    "action": ("БОЕВИК", "экшн без пауз", "#e52d27", "#1b0000", "#ffc233", "action"),
    "western": ("ВЕСТЕРН", "дикий запад", "#c26a1b", "#2b1304", "#ffe0a3", "western"),
    "war": ("ВОЕННЫЙ", "война на экране", "#4b5d3a", "#0f1608", "#e8dca8", "war"),
    "detective": ("ДЕТЕКТИВ", "расследования", "#2c3e50", "#06090d", "#ffcf4a", "detective"),
    "documentary": ("ДОКУМЕНТАЛЬНОЕ", "реальные истории", "#1e8a5a", "#03281a", "#d7f542", "doc"),
    "raspberry": ("ЗОЛОТАЯ МАЛИНА", "худшее из лучшего", "#d6275a", "#350013", "#ffd23f", "raspberry"),
    "history": ("ИСТОРИЧЕСКИЙ", "эпохи и империи", "#8a6d1d", "#241a03", "#f6e3a1", "history"),
    "disaster": ("КАТАСТРОФЫ", "стихия и спасение", "#2b5876", "#06131c", "#ffb347", "disaster"),
    "franchise": ("КИНОФРАНШИЗЫ", "все части подряд", "#5b2a86", "#12041f", "#ff9f1c", "franchise"),
    "comedy": ("КОМЕДИЯ", "смех без остановки", "#ffb347", "#c2185b", "#fff3b0", "comedy"),
    "concert": ("КОНЦЕРТЫ", "живая музыка", "#8e2de2", "#2a0a4a", "#ffd23f", "mic"),
    "crime": ("КРИМИНАЛ", "по ту сторону закона", "#37393f", "#050507", "#ff3b3b", "crime"),
    "melodrama": ("МЕЛОДРАМА", "про любовь", "#ee5a7a", "#4a0a24", "#ffe3ea", "love"),
    "cartoons": ("МУЛЬТФИЛЬМЫ", "для всей семьи", "#38b6ff", "#1b4fb8", "#ffe14d", "cartoon"),
    "musical": ("МЮЗИКЛ", "песни и танцы", "#c2185b", "#2a0017", "#ffd23f", "music"),
    "ussr": ("СССР", "советское кино", "#c0171d", "#3a0003", "#ffd23f", "ussr"),
    "family": ("СЕМЕЙНЫЙ", "смотрим вместе", "#2e9e6b", "#04281a", "#ffe08a", "family"),
    "xfiles": ("X-FILES", "секретные материалы", "#0b3d2e", "#020d09", "#7dffb2", "ufo"),
    "friends": ("ДРУЗЬЯ", "сериал", "#ff7a59", "#5b1a00", "#ffe08a", "friends"),
    "prison-break": ("ПОБЕГ", "сериал", "#4a5568", "#0a0d12", "#ffc233", "prison"),
    "bigbang": ("БОЛЬШОЙ ВЗРЫВ", "теория · сериал", "#2563eb", "#07173f", "#fbbf24", "atom"),
    "sport": ("СПОРТ", "про победителей", "#10a35a", "#02261a", "#ffd23f", "sport"),
    "thriller": ("ТРИЛЛЕР", "на нервах", "#252a4a", "#04050e", "#ff4d6d", "eye"),
    "horror": ("УЖАСЫ", "не для слабых", "#5a1a8c", "#07010f", "#9dff6a", "ghost"),
    "scifi": ("ФАНТАСТИКА", "миры будущего", "#0f6fd0", "#050a2e", "#6af0ff", "scifi"),
    "adult": ("18+", "только для взрослых", "#7a0f2a", "#1a0008", "#ff7a99", "adult"),
    "newyear": ("НОВЫЙ ГОД", "праздничное кино", "#0c7a43", "#02200f", "#ff4d4d", "tree"),
    "default": ("SHOWTIME", "кино 24/7", "#243b6b", "#070b18", "#ffd23f", "play"),
}


def svg(key):
    title, sub, c1, c2, accent, icon = CHANNELS[key]
    size = max(34, min(66, int(385 / (len(title) * 0.64))))
    body = ICONS[icon](accent)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
<defs>
<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/></linearGradient>
<radialGradient id="glow" cx=".5" cy=".38" r=".55"><stop offset="0" stop-color="#fff" stop-opacity=".28"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>
<linearGradient id="shade" x1="0" y1="0" x2="0" y2="1"><stop offset=".55" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".55"/></linearGradient>
<linearGradient id="gold" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="{accent}" stop-opacity="0"/><stop offset=".5" stop-color="{accent}"/><stop offset="1" stop-color="{accent}" stop-opacity="0"/></linearGradient>
<filter id="sh" x="-20%" y="-20%" width="140%" height="150%"><feDropShadow dx="0" dy="8" stdDeviation="9" flood-color="#000" flood-opacity=".45"/></filter>
<clipPath id="r"><rect width="512" height="512" rx="104"/></clipPath>
</defs>
<g clip-path="url(#r)">
<rect width="512" height="512" fill="url(#bg)"/>
<rect width="512" height="512" fill="url(#glow)"/>
<g opacity=".07" fill="#fff">{''.join(f'<rect x="{x}" y="0" width="2" height="512" transform="rotate(18 256 256)"/>' for x in range(-200, 720, 28))}</g>
<rect width="512" height="512" fill="url(#shade)"/>
</g>
<rect x="5" y="5" width="502" height="502" rx="100" fill="none" stroke="{accent}" stroke-opacity=".55" stroke-width="3"/>
<rect x="15" y="15" width="482" height="482" rx="92" fill="none" stroke="#fff" stroke-opacity=".12" stroke-width="2"/>
<text x="256" y="66" text-anchor="middle" font-family="Fira Sans" font-weight="700" font-size="22" letter-spacing="9" fill="#fff" fill-opacity=".88">SHOWTIME</text>
<rect x="156" y="80" width="200" height="3" rx="1.5" fill="url(#gold)"/>
<g transform="translate(256 232) scale(1.02)" filter="url(#sh)">{body}</g>
<text x="256" y="404" text-anchor="middle" font-family="Fira Sans" font-weight="800" font-size="{size}" letter-spacing="2" fill="#fff" stroke="#000" stroke-opacity=".25" stroke-width="1">{title}</text>
<rect x="196" y="420" width="120" height="3" rx="1.5" fill="{accent}"/>
<text x="256" y="454" text-anchor="middle" font-family="Fira Sans" font-weight="500" font-size="23" letter-spacing="1.5" fill="#fff" fill-opacity=".8">{sub}</text>
</svg>'''


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for key in CHANNELS:
        source = OUT / f"{key}.svg"
        source.write_text(svg(key), encoding="utf-8")
        subprocess.run(["rsvg-convert", "-w", "512", "-h", "512", str(source), "-o", str(OUT / f"{key}.png")], check=True)
        source.unlink()
    print(len(CHANNELS), "logos ->", OUT)


if __name__ == "__main__":
    sys.exit(main())
