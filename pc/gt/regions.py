"""Extra screen areas translated as a whole and shown in ONE box on the TV, button icons included.

- "hint":  the tutorial / objective box ("Press (L3) to swim faster, and press again…"): all its rows are one
           paragraph, translated together.
- "phone": the in-game phone's messages: every message (paragraph) is translated on its own, one under the other.
- "objective": the short mission objective under the subtitles ("Go to the bank."), translated as one line.

Every area has its own reading filter (cfg regions.<kind>.filter: only white text in a dark box - the hint box -, only
outlined white text like subtitles, only bright text, or everything), so a sign or a poster that drifts into the area
is not translated, and its own look on the TV (place, size, colours, box).

The user picks each area on the "Altyazı Alanı" page (fractions of the PS5 picture, built-in Remote Play only).
A few times a second the area is compared with how it looked; when it changed, its text is searched (RapidOCR
detection + the small recognizer, ~0.1 s for a box) and read row by row. A new text must read the same twice before
it is translated, so a box that is still fading in is not translated half.

Button icons (GTA: a white disc / rounded square with a dark "L3", "R2", ✕ …) are found in every text row: a
solid, convex shape clearly taller than the letters (see find_icons). The icon's picture is cut out (transparent
around it) and its place in the sentence becomes a tag for DeepL (<x id="1">L3</x>), which moves it to the right
word of the Turkish sentence ("L3'e bas" -> "⟦1⟧ tuşuna bas"). The TV draws the same picture there.
"""
import base64
import json
import queue
import re
import statistics
import threading
import time
from collections import deque

import cv2
import numpy as np
from rapidfuzz import fuzz

from . import gamemap, paint, phone
from .config import ROOT
from .screen import group
from .tracker import normalize
from .version import parse as version_of

KINDS = {
    "hint": {"label": "Görev / ipucu kutusu",
             "context": "Tutorial, hint or objective text in a video game: how to play, what to do next. Natural, "
                        "short Turkish instructions to one player (\"sen\" form: \"bas\", \"tut\"). Keep button and "
                        "place names.",
             "what": "A tutorial or hint box: how to play, what to do next. Short instructions to the player; keep "
                     "the buttons' names.",
             "paragraph": True},
    "phone": {"label": "Mesaj bildirimi",
              "context": "Text messages on a character's phone in a video game, written informally between friends. "
                         "Natural spoken Turkish (\"sen\"), slang and swearing as strong as the English. Keep names.",
              "what": "A message notification on the character's phone: who wrote it, and the message, casual and "
                      "short.",
              "paragraph": False},
    "objective": {"label": "Görev hedefi",
                  "context": "A short mission objective shown under the subtitles of a video game (\"Go to the bank.\", "
                             "\"Follow Jason.\"). A short Turkish imperative to one player (\"sen\" form: "
                             "\"Bankaya git.\"). Keep the names of people and places.",
                  "what": "A short mission objective: a short command to the player (\"Bankaya git.\").",
                  "paragraph": True},
}
# Which text an area reads (the rest - signs, posters, the scene - is left out):
FILTERS = {
    "dark_box": "Koyu kutudaki beyaz yazı",        # the hint box: white letters on a dark, plain background
    "outlined": "Kenarlıklı beyaz yazı",           # like subtitles: white letters with a dark outline / shadow
    "bright": "Parlak (beyaz) yazı",
    # the phone: dark text on a light message bubble AND white text on a black call / notification card; text on
    # a busy or colourful background (the street, a sign) is left out
    "plain": "Düz zemindeki yazı (açık ya da koyu)",
    "any": "Alandaki her yazı",
}
PLACES = ("cover", "below", "above", "top", "bottom")
WATCH_EVERY = 0.7           # s between readings of an area that is only being looked at on the area page
CHECK_EVERY = 0.15          # s between looks at the areas
MIN_READ_GAP = 0.35         # s between two readings of the same area
REREAD_SECONDS = 2.5        # read again at least this often while a translation is shown
EMPTY_READS_TO_HIDE = 2
# A text that keeps changing is not a notification / hint box: a live stream's comments scrolling by, shop signs going
# past while driving. BUSY_COUNT new texts within BUSY_WINDOW s: the area shows nothing until its text has stood still
# for BUSY_HOLD s.
BUSY_WINDOW, BUSY_COUNT, BUSY_HOLD = 6.0, 3, 10.0
MIN_SCORE = 0.6
SMALL_ROW = 28              # px: rows lower than this are enlarged x2 before reading
CACHE_FILE = ROOT / "region_cache.json"
TOKEN = re.compile(r"⟦(\d+)(?:\|([^⟧]*))?⟧")   # an icon: ⟦1|L3⟧ in English, ⟦1⟧ in Turkish
_LETTER = re.compile(r"[A-Za-z]")
# The look of an area on the TV when nothing is set (config.DEFAULTS has the same per area).
LOOK = {"place": "cover", "offset": 8, "align": "left", "size": 100, "fg": "#FFFFFF", "bg": "#10151C",
        "opacity": 92}
# GTA 6's phone, found by itself (gt/phone.py): looked for this often; closed when not seen for PHONE_CLOSE s (a
# blurred picture while scrolling, the hand shaking); read when its screen has not changed for PHONE_SETTLE s (right
# after a scroll the stream's picture is still soft: misread letters).
PHONE_EVERY = 0.3
PHONE_EVERY_ON = 0.15   # s: while the Turkish is painted on the phone, it follows the phone this often
PHONE_FOLLOW = 0.01     # share of the picture's height: the painted phone is moved when the phone moved this much
PHONE_SCROLL = 12.0     # the screen's picture changed this much (a scroll, another chat): the painted phone goes off
PHONE_CLOSE = 1.8
PHONE_SETTLE = 0.6
PHONE_SAME = 88         # % alike: a new reading of what is shown (letters read a little differently) changes nothing
# place: "on" - every message's Turkish painted over its English on the phone itself (gt/paint.py), like the game's
# own phone; "bubbles" - beside the phone, every message at its own height in the phone's colours; "panel" - one panel
# of text beside the phone. size / fg / bg / opacity: the look beside the phone.
PHONE_LOOK = {"enabled": True, "place": "bubbles", "size": 100, "fg": "#FFFFFF", "bg": "#10151C", "opacity": 61,
              "bubbles": True}
# GTA 6's map (gt/gamemap.py): a colour check this often while GTA 6 runs; while the map is open, looked at more often
# and read when the picture has not changed for MAP_SETTLE s (the cursor stopped on a place)
MAP_EVERY = 0.4
MAP_EVERY_OPEN = 0.2
MAP_SETTLE = 0.35
MAP_CONTEXT = ("A place's card on the map of a video game: a shop, a garage, a club or a mission, what it is and offers. "
               "Natural, short Turkish, like the game's own Turkish edition would write it. Keep names as they are.")
TAG_CONTEXT = "A category label on a map card in a video game, one or two words (like STYLE, FOOD, SOUVENIR)."
# a message notification's sender: one to four capitalised words ("Lucia", "Scooter Bros", "Moses Watkins, Jason")
_NAME_LINE = re.compile(r"^(?:[A-Z][\w'.,&$-]*|&)(?: (?:[A-Z0-9][\w'.,&$-]*|&)){0,3}$")
# A phone message, a map card, a hint box: DeepL first (told it is GTA 6); no answer within DEEPL_WAIT s: Gemma 4 on
# this PC (told the same), then the pack / local model
DEEPL_WAIT = 2.5
GTA6 = "Grand Theft Auto VI (GTA 6)"
_GTA6 = re.compile(r"grand theft auto vi\b|\bgta\s*(6|vi)\b", re.I)


_MENU_SMALL = {"of", "and", "&", "the", "a", "an", "to", "in", "on", "for", "with", "or", "by"}


def menu_like(english):
    """Menu items / tab names, not a hint: every word starts with a capital ("Game Store Help Photo Studio",
    "Hair Color Facial Hair Style", "Load Game New Game") and there is no sentence punctuation. The game's pause
    menu sits where the hint box appears and looks the same (white text on a dark background)."""
    text = TOKEN.sub(" ", english)
    words = [w for w in re.findall(r"[^\W\d_][\w'’]*", text) if len(w) > 1]   # stray letters ("w Map …")
    letters = [c for c in text if c.isupper() or c.islower()]      # cased letters ("白" is neither)
    if letters and all(c.isupper() for c in letters) and len(words) <= 12:
        # all capitals: button bars and interaction menus, with or without punctuation ("CASH? / SHUT UP /
        # PARROT", "MIN/MAX R1 / AMOUNT / WITHDRAW ($2,480) / BACK"); hints and messages are mixed case
        return True
    if re.search(r"[.!?,:;]", text):
        return False
    return all(w[0].isupper() or w.lower() in _MENU_SMALL for w in words)


def skip_reason(a, english):
    """Why the area's reading is not translated ("" = it is): a menu, or one of the user's exceptions."""
    plain = " ".join(TOKEN.sub(" ", english).split()).casefold()
    for phrase in a.get("ignore") or []:
        if phrase.strip() and phrase.strip().casefold() in plain:
            return f"istisna: {phrase.strip()}"
    if a.get("skip_menus") and menu_like(english):
        return "menü"
    return ""


def keep_reading(a, english, paragraph):
    """-> (what is translated, why the rest was left out). A paragraph area (hint box) is kept or left out as a whole.
    In the phone area a reading of only menu text goes as a whole; next to a message, only a button bar in capitals
    ("RESTORE DEFAULT BACK") and the user's exceptions go - the sender's name ("Jason W") stays with the message."""
    if not english:
        return "", ""
    why = skip_reason(a, english.replace("\n", " "))
    if paragraph or why:
        return ("", why) if why else (english, "")
    kept = []
    for block in english.split("\n"):
        reason = skip_reason(a, block)
        letters = [c for c in TOKEN.sub(" ", block) if c.isalpha()]
        if reason and (reason != "menü" or (letters and all(c.isupper() for c in letters))):
            why = why or reason
        else:
            kept.append(block)
    return "\n".join(kept), why


def box_shape(kind, english):
    """Why a reading is not what the area is for, or "": a message notification has its sender (or app) on a short
    first line and the message under it; a hint box is a sentence or more (a sign: "Dakins Deli", "cospace")."""
    blocks = [b for b in english.split("\n") if TOKEN.sub(" ", b).strip()]
    words = len(re.findall(r"[^\W\d_]{2,}", TOKEN.sub(" ", english)))
    if kind == "phone":
        if len(blocks) < 2 or len(TOKEN.sub(" ", blocks[0]).split()) > 4:
            return "bildirim değil"
        if any(re.match(r"\s*⟦\d+\|•⟧\s*[a-zçğıöşü]", b) for b in blocks[1:]):
            return "yarım okundu"
        if not re.search(r"[^\W\d_]{2,}", TOKEN.sub(" ", " ".join(blocks[1:]))):
            return "bildirim değil"         # a call's timer ("00:12")
    elif kind == "hint" and words < 3:
        return "kısa yazı"
    elif kind == "objective" and words < 2:
        return "kısa yazı"
    return ""


# TV apps that draw pictures ("img" boxes: the game-style copies, the phone painted on, map cards): the Android TV app
# from 1.5, the Samsung / LG web app from 1.7. An older one (a Samsung TV whose app was not installed again) draws
# nothing for them: it gets text boxes and subtitle lines instead.
PICTURES_FROM = {"app": "1.5", "web": "1.7"}


def is_bubble(rects, img=None):
    """A small picture by the sender's name, the message under both (its start well left of the name's): GTA 6's
    message bubble (a text from a contact, light) and an app's notification (RydeMe's "Surge pricing", dark). A
    contact's notification has its big photo left of both, name and message one under the other - a badge on that
    photo (BuckMe's "b") read into the message's line moves the line's start left by less. img: unused."""
    if len(rects) < 2:
        return False
    first = min(rects, key=lambda r: r[1])
    lh = statistics.median(r[3] - r[1] for r in rects)
    return first[0] - min(r[0] for r in rects if r is not first) > 1.15 * lh


def light_card(rects, img):
    """The message stands on a light card (a bubble, as wide as its text) - not on a dark notification card of a fixed
    width."""
    first = min(rects, key=lambda r: r[1])
    line = max((r for r in rects if r is not first), key=lambda r: r[2] - r[0], default=first)
    return float(np.mean(paint.background(img, tuple(int(v) for v in line)))) > 110


def photo_area(rects, img=None):
    """Where a message card's sender photo is looked for (x0, y0, x1, y1) and the rows' height: left of its first line
    (the sender's name); a notification's photo reaches down beside the message too."""
    first = min(rects, key=lambda r: r[1])
    lh = statistics.median(r[3] - r[1] for r in rects)
    x0, y0, _, y1 = first
    if is_bubble(rects, img):
        return (x0 - 2.4 * lh, y0 - 0.8 * lh, x0 - 2, y1 + 0.8 * lh), lh
    return (x0 - 3.2 * lh, y0 - 0.8 * lh, x0 - 2, y0 + 2.6 * lh), lh


def list_like(rects):
    """A menu's list (a garage's cars, a weapon wheel's "Melee Weapons / Explosives"): lines far apart, not a hint
    box's wrapped sentences (their lines close under each other)."""
    if len(rects) < 2:
        return False
    rects = sorted(rects, key=lambda r: r[1])
    lh = statistics.median(r[3] - r[1] for r in rects)
    return statistics.median(b[1] - a[1] for a, b in zip(rects, rects[1:])) > 1.45 * lh


def main_block(rows):
    """A hint box's own lines: the biggest group of lines close under each other. A sign further down ("FIRST AID")
    is not part of it: its row comes back with "ok": False (it was translated with the hint and its Turkish box was
    put under the sign)."""
    ok = [r for r in rows if r.get("ok", True)]
    if len(ok) < 2:
        return rows
    lh = statistics.median(r["rect"][3] - r["rect"][1] for r in ok)
    groups = [[ok[0]]]
    for prev, r in zip(ok, ok[1:]):
        if r["rect"][1] - prev["rect"][1] > 1.45 * lh:
            groups.append([])
        groups[-1].append(r)
    best = max(groups, key=len)             # the top one of the biggest
    keep = {id(r) for r in best}
    return [r if not r.get("ok", True) or id(r) in keep else dict(r, ok=False, why="ayrı yazı") for r in rows]


def shown_rows(kind, rows, english):
    """The rows of what is shown: read, part of the kept text (a button under a message - "EXIT" - is left out of the
    text, and now of the rows: it stretched the lines' distance), a message's rows starting where its lines start (the
    controller's sign left of a bubble read into its last row made the copy wider)."""
    ok = [r for r in rows if r.get("ok", True)]
    flat = " ".join(TOKEN.sub(" ", english).split())
    kept = [r for r in ok if " ".join(p for p in r["pieces"] if isinstance(p, str)).strip() == ""
            or " ".join(" ".join(p for p in r["pieces"] if isinstance(p, str)).split()) in flat]
    ok = kept or ok
    return message_lines(ok) if kind == "phone" else ok


def message_lines(rows):
    """A message card's rows with the message's lines starting where most of them start: the controller's sign left
    of a bubble read into its last row made the copy wider (and split the message)."""
    def text(r):
        return " ".join(p for p in r["pieces"] if isinstance(p, str)).strip()

    ok = [r for r in rows if r.get("ok", True)]
    if ok and ok[0]["pieces"] and isinstance(ok[0]["pieces"][0], dict):
        # the sender's small picture read into the name's row (a bubble, an app's notification): the row starts at
        # the name, the picture is found by the name like when it is read apart
        first = ok[0]
        x0, y0, x1, y1 = first["rect"]
        if first.get("text_x0", x0) > x0 + 0.5 * (y1 - y0):
            moved = dict(first, rect=(first["text_x0"] - 2, y0, x1, y1))
            rows = [moved if r is first else r for r in rows]
            ok = [moved if r is first else r for r in ok]
    # the message's lines (not the name, not a sent message's "→ Lucia" under the bubble)
    lines = [r for r in ok[1:] if not text(r).startswith(("→", "->"))]
    if len(lines) < 2:
        return rows
    lh = statistics.median(r["rect"][3] - r["rect"][1] for r in ok)
    left = sorted(r["rect"][0] for r in lines)[1]
    ids = {id(r) for r in lines}
    return [dict(r, rect=(left, *r["rect"][1:])) if id(r) in ids and r["rect"][0] < left - 0.8 * lh else r
            for r in rows]


def area_cfg(cfg, kind):
    """The settings of an area with every key present (older config files lack the newer ones)."""
    from .config import DEFAULTS
    base = dict(LOOK, enabled=False, roi=None, filter="any", text_min=170, bg_max=80, skip_menus=False, ignore=[],
                keep_lines=True)
    base.update(DEFAULTS.get("regions", {}).get(kind, {}))
    base.update(cfg.get("regions", {}).get(kind, {}))
    return base


# ---------------------------------------------------------------- which text is read

def row_look(crop, rect, text_min=170):
    """How a piece of text looks -> dict: "bright" (light letters at all; dark text on a light message bubble has
    none), the letters' brightness and colourfulness (0-255), the background's brightness and how plain it is, and
    how much of the letters has a dark outline next to it (GTA's subtitles and objectives: ~0.9; a sign: ~0)."""
    x0, y0, x1, y1 = rect
    rh = max(1, y1 - y0)
    pad = max(2, int(0.25 * rh))
    region = crop[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]
    if region.size == 0:
        return None
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    v, s = hsv[..., 2], hsv[..., 1]
    light = (((v >= max(120, text_min - 30)) & (s <= 90)) * 255).astype(np.uint8)
    # Letter-sized pieces only: a sunlit wall or the sky behind the text is not "the letters".
    n, labels, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=8)
    keep = np.zeros(n, bool)
    keep[1:] = ((stats[1:, cv2.CC_STAT_HEIGHT] <= 1.6 * rh) & (stats[1:, cv2.CC_STAT_WIDTH] <= 3 * rh)
                & (stats[1:, cv2.CC_STAT_AREA] >= 4))
    letters = keep[labels]
    count = int(letters.sum())
    if count < 20:
        return {"bright": False}
    around = cv2.dilate(letters.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    bg = ~around
    # The outline is judged on the letters' edge pixels (thick bold letters have a bright middle far from it).
    edge = letters & ~(cv2.erode(letters.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)
    near_dark = cv2.erode(v, np.ones((5, 5), np.uint8)) < 70
    return {"bright": True, "text_v": float(np.median(v[letters])), "text_s": float(np.median(s[letters])),
            "bg_v": float(np.median(v[bg])) if bg.any() else 0.0,
            "bg_hi": float(np.percentile(v[bg], 85)) if bg.any() else 0.0,
            "outline": float((edge & near_dark).sum() / max(1, int(edge.sum())))}


def plain_look(crop, rect):
    """A piece of text on a plain card, whichever is lighter (dark text on a white message bubble, white text on a
    black call card) -> {"plain": True, "contrast", "bg_spread", "bg_s"}: the letters / background difference, how much
    the background's brightness varies, how colourful it is."""
    x0, y0, x1, y1 = rect
    pad = max(2, int(0.25 * max(1, y1 - y0)))
    region = crop[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]
    if region.size == 0:
        return None
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    high = bw > 0
    text = high if high.mean() < 0.5 else ~high       # the smaller part is the text
    # the background without the letters' soft edges
    bg = cv2.erode((~text).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    if text.sum() < 15 or bg.sum() < 15:
        return None
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    return {"plain": True, "contrast": float(abs(np.median(gray[text]) - np.median(gray[bg]))),
            "bg_spread": float(np.percentile(gray[bg], 90) - np.percentile(gray[bg], 10)),
            "bg_s": float(np.median(hsv[..., 1][bg])), "bg_v": float(np.median(hsv[..., 2][bg]))}


def accepts(look, a):
    """-> (row is read, why not) for an area's filter settings `a`."""
    kind = a.get("filter", "any")
    if kind == "any":
        return True, ""
    if kind == "plain":
        if look is None:
            return False, "yazı ayrılamadı"
        if look["contrast"] < 60:
            return False, "yazı zemine karışıyor"
        if look["bg_spread"] > 70:
            return False, "zemin düz değil"
        # A green road sign, a coloured poster: colourful AND light. A dark, see-through card (the phone's
        # notification) over a red wall is "colourful" by saturation too, but dark: it is read.
        if look["bg_s"] > 70 and look.get("bg_v", 255) > 75:
            return False, "zemin renkli"
        return True, ""
    if look is None or not look["bright"]:
        return False, "açık renk yazı yok"
    if look["text_v"] < a.get("text_min", 170):
        return False, "yazı soluk"
    if kind == "dark_box":
        dark = a.get("bg_max", 80)
        if look["bg_v"] > dark:
            return False, "zemin açık"
        if look["bg_hi"] > dark + 60:
            return False, "zemin düz değil"     # a dark sign in a bright, busy scene
        if look["text_s"] > 70:
            return False, "yazı renkli"
    elif kind == "outlined":
        if look["outline"] < 0.6:
            return False, "kenarlık yok"
    elif kind == "bright" and look["text_s"] > 70:
        return False, "yazı renkli"
    return True, ""


# ---------------------------------------------------------------- icons

def bright_text(bgr):
    """Is the text brighter than its background? (the smaller Otsu class is the text)"""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return bw.mean() / 255 < 0.5


def find_icons(row_bgr):
    """Button icons in a bright-text row -> [(x0, y0, x1, y1, filled mask)] in its pixels, left to right.

    An icon (GTA: a white disc / rounded square with a dark "L3") is a bright shape clearly taller than the letters
    (~1.4x the capitals), about as wide as high, solid once its label is filled in, and with a convex outline. A "b"
    or "d" is as tall as the capitals and not convex; letters melted together in a blurry picture are not solid.
    Rows of dark text on a light background (a message bubble) are not searched (see bright_text)."""
    gray = cv2.cvtColor(row_bgr, cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(bw, 8)
    rh = bw.shape[0]
    # The letters' height: pieces of the rows above / below cut by the edges do not count.
    heights = [stats[i, 3] for i in range(1, n)
               if stats[i, 4] >= 12 and stats[i, 1] > 0 and stats[i, 1] + stats[i, 3] < rh]
    if len(heights) < 2:
        return []
    cap = float(np.percentile(heights, 90))     # capitals / ascenders
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if h < 1.22 * cap or h < 12 or not 0.7 <= w / h <= 2.4:
            continue
        comp = (lab[y:y + h, x:x + w] == i).astype(np.uint8)
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        filled = np.zeros_like(comp)
        cv2.drawContours(filled, contours, -1, 1, -1)
        hull = cv2.contourArea(cv2.convexHull(np.vstack(contours)))
        if filled.sum() / (w * h) >= 0.7 and hull > 0 and filled.sum() / hull >= 0.9:
            out.append((x, y, x + w, y + h, filled))
    return sorted(out, key=lambda c: c[0])


def _colourful(row_bgr, icon):
    """An icon in strong colours (an emoji), not a button's white / grey disc."""
    x0, y0, x1, y1, filled = icon
    hsv = cv2.cvtColor(row_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    inside = filled > 0
    return bool(inside.any()) and float(np.median(hsv[..., 1][inside])) > 90


def icon_png(row_bgr, icon):
    """The icon's picture, transparent around the shape -> base64 PNG."""
    x0, y0, x1, y1, filled = icon
    pic = row_bgr[y0:y1, x0:x1]
    alpha = cv2.dilate(filled * 255, np.ones((3, 3), np.uint8))
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0)
    bgra = np.dstack([pic, alpha])
    pad = 1
    bgra = cv2.copyMakeBorder(bgra, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(0, 0, 0, 0))
    ok, data = cv2.imencode(".png", bgra)
    return base64.b64encode(data.tobytes()).decode("ascii") if ok else ""


# ---------------------------------------------------------------- reading

class AreaReader:
    """Detection + recognition of the text in an area, row by row, icons as tokens."""

    def __init__(self):
        from rapidocr import ModelType, RapidOCR
        base = {"Global.log_level": "error", "EngineConfig.onnxruntime.intra_op_num_threads": 2}
        self.det = RapidOCR(params={**base, "Det.limit_side_len": 1280, "Det.limit_type": "max"})
        self.rec = RapidOCR(params={**base, "Rec.model_type": ModelType.SMALL})

    def _rec(self, img):
        if img.shape[0] < SMALL_ROW:
            img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        r = self.rec(img, use_det=False, use_cls=False)
        if not r.txts or r.scores[0] < MIN_SCORE:
            return ""
        return r.txts[0].strip()

    def read(self, crop, area=None):
        """-> rows [{"rect": (x0, y0, x1, y1), "pieces": ["text" | {"icon": png}], "ok": True}], top to bottom.
        area: the area's settings; rows its filter leaves out come with "ok": False and "why" (not read)."""
        r = self.det(crop, use_det=True, use_cls=False, use_rec=False)
        h, w = crop.shape[:2]
        boxes = []
        for quad in (r.boxes if r.boxes is not None else []):
            x0, y0 = np.floor(quad.min(0)).astype(int)
            x1, y1 = np.ceil(quad.max(0)).astype(int)
            x0, y0, x1, y1 = max(0, x0 - 2), max(0, y0 - 2), min(w, x1 + 2), min(h, y1 + 2)
            if y1 - y0 >= 8 and x1 - x0 >= 8:
                boxes.append((x0, y0, x1, y1))
        out = []
        if area is not None and area.get("filter", "any") != "any":
            # Every piece of text on its own: a sign next to the objective on the same row is left out, the
            # objective is still read.
            kept = []
            for b in boxes:
                look = (plain_look(crop, b) if area.get("filter") == "plain"
                        else row_look(crop, b, area.get("text_min", 170)))
                ok, why = accepts(look, area)
                if ok:
                    kept.append(b)
                else:
                    out.append({"rect": b, "pieces": [], "ok": False, "why": why})
            boxes = kept
        rows = []
        for b in sorted(boxes, key=lambda b: (b[1] + b[3]) / 2):
            cy, bh = (b[1] + b[3]) / 2, b[3] - b[1]
            for row in rows:
                if abs(row["cy"] - cy) < 0.5 * min(bh, row["h"]):
                    row["boxes"].append(b)
                    break
            else:
                rows.append({"cy": cy, "h": bh, "boxes": [b]})
        for row in rows:
            bx = row["boxes"]
            rect = (min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx))
            items = self._read_row(crop, rect, bx)
            if not items:
                continue
            pieces = [p for _, p in sorted(items, key=lambda i: i[0])]
            letters = sum(len(_LETTER.findall(p)) for p in pieces if isinstance(p, str))
            if letters < 2 and not any(isinstance(p, dict) for p in pieces):
                continue
            # where the row's words start (a picture in front of them - a sender's photo - is in the rect too)
            text_x0 = min([x for x, p in items if isinstance(p, str)] or [rect[0]])
            out.append({"rect": rect, "pieces": pieces, "ok": True, "text_x0": int(text_x0)})
        return out

    def _read_row(self, crop, rect, boxes):
        """One text row -> [(x, "text" | {"icon": png})]. Icons are searched in the whole row, a bit taller than
        the found boxes (an icon is often higher than the letters, and the detector may cut it or box it alone);
        the text boxes are read around them."""
        x0, y0, x1, y1 = rect
        pad = int(0.3 * (y1 - y0))
        ry0, ry1 = max(0, y0 - pad), min(crop.shape[0], y1 + pad)
        row = crop[ry0:ry1, x0:x1]
        icons = []
        if bright_text(row):        # icons only in bright text (the hint box), not in light message bubbles
            for icon in find_icons(row):
                cy = ry0 + (icon[1] + icon[3]) / 2
                if y0 <= cy <= y1:
                    icons.append(icon)
        spans = [(x0 + i[0], x0 + i[2]) for i in icons]
        # a button (GTA: a white disc with a dark "L3") gets its name; a colourful one is a picture (an emoji): "•"
        items = [(s0, {"icon": icon_png(row, i), "label": "•" if _colourful(row, i) else self._label(row, i)})
                 for (s0, _), i in zip(spans, icons)]
        # pictures in the text (emoji in a message, an icon): colours off the text's own two colours
        bg = paint.background(crop, rect)
        ink_ = paint.ink(crop, paint.tight(crop, rect, bg), bg)
        for g in paint.graphics(crop, rect, bg, ink_, y1 - y0):
            if any(min(g[2], b) - max(g[0], a) > 0 for a, b in spans):
                continue                    # a button icon found above
            pic = paint.icon_cut(crop, g, bg)
            ok, data = cv2.imencode(".png", pic)
            if ok:
                spans.append((g[0], g[2]))
                items.append((g[0], {"icon": base64.b64encode(data.tobytes()).decode("ascii"), "label": "•"}))
        for bx0, by0, bx1, by1 in boxes:
            bh = by1 - by0
            parts = [(bx0, bx1)]
            for s0, s1 in spans:            # the box without the icons in it
                parts = [p for a, b in parts for p in ((a, min(b, s0)), (max(a, s1), b)) if p[1] - p[0] > 0]
            for a, b in parts:
                if b - a >= 0.6 * bh:
                    text = self._rec(crop[by0:by1, a:b])
                    if text:
                        items.append((a, text))
        return [i for i in items if not (isinstance(i[1], dict) and not i[1]["icon"])]

    def _label(self, row, icon):
        """The button's name printed on the icon ("L3", "R2", "X"), read from the inverted icon. It only helps
        the translator see a button there (DeepL picks the right Turkish ending for it)."""
        x0, y0, x1, y1, _ = icon
        pic = cv2.bitwise_not(row[y0:y1, x0:x1])
        text = re.sub(r"[^A-Za-z0-9]", "", self._rec(pic)).upper()
        return text if 1 <= len(text) <= 4 else "X"


def card_blocks(lines):
    """A message card's lines -> its blocks: the sender's line, the message (its lines close under each other, whatever
    their words: "...approved for our BLACK / CHECKING ACCOUNT. Your new..." is one sentence, it was cut in two and
    translated as two), and apart what stands further off or is a sent message's "→ Lucia"."""
    lines = sorted(lines, key=lambda l: (l["rect"][1], l["rect"][0]))
    blocks = []
    for line in lines:
        last = blocks[-1][-1] if blocks else None
        if last is not None and len(blocks) > 1 and not line["text"].lstrip().startswith(("→", "->"))                 and not last["text"].lstrip().startswith(("→", "->")):
            lh = last["rect"][3] - last["rect"][1]
            gap = line["rect"][1] - last["rect"][3]
            if abs(line["rect"][0] - last["rect"][0]) < 1.2 * lh and -0.6 * lh <= gap <= 0.8 * lh:
                blocks[-1].append(line)
                continue
        blocks.append([line])
    return [" ".join(l["text"] for l in b) for b in blocks]


def compose(rows, paragraph, card=False):
    """Rows -> (english with ⟦n|label⟧ for every icon, {n: png}, blocks [(english, rows)]). card: a message card's
    rows (card_blocks)."""
    icons, lines = {}, []
    for row in rows:
        if not row.get("ok", True):
            continue
        words = []
        for p in row["pieces"]:
            if isinstance(p, dict):
                n = len(icons) + 1
                icons[str(n)] = p["icon"]
                words.append(f"⟦{n}|{p.get('label') or 'X'}⟧")
            else:
                words.append(p)
        lines.append({"rect": row["rect"], "text": " ".join(words)})
    if paragraph:
        blocks = [" ".join(l["text"] for l in lines)] if lines else []
    elif card:
        blocks = card_blocks(lines)
    else:
        blocks = [g["text"] for g in group(lines)]
    return "\n".join(blocks), icons, blocks


def same_text(a, b):
    """Two readings of the same box (small OCR differences allowed; a picture read once and missed once is the same
    box)."""
    if a == b:
        return True
    if not a or not b:
        return False
    na, nb = normalize(TOKEN.sub(" ", a)), normalize(TOKEN.sub(" ", b))
    return fuzz.ratio(na, nb) >= 92


def to_xml(english):
    """⟦1|L3⟧ -> <x id="1">L3</x> (sent with ignore_tags=x: DeepL keeps "L3" and treats it as a button's name;
    a bare <x id="1"/> often landed next to the wrong word)."""
    text = english.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return TOKEN.sub(lambda m: f'<x id="{m.group(1)}">{m.group(2) or "X"}</x>', text)


# DeepL writes the Turkish case ending after the button's name ("L3'e bas"); after a picture the ending would look
# odd, so the button gets the word "tuş" with that case: "⟦1⟧ tuşuna bas".
_ENDINGS = [(re.compile(r"^y?[ae]$"), "tuşuna"), (re.compile(r"^y?[ıiuü]$"), "tuşunu"),
            (re.compile(r"^[dt][ae]n$"), "tuşundan"), (re.compile(r"^[dt][ae]$"), "tuşunda"),
            (re.compile(r"^y?l[ae]$"), "tuşuyla"), (re.compile(r"^n?[ıiuü]n$"), "tuşunun")]
_TAG_OUT = re.compile(r"<x\s+id=\"(\d+)\"\s*>[^<]*</x>(?:['’]([a-zçğıöşü]+))?|<x\s+id=\"(\d+)\"\s*/>")
_TUS = re.compile(r"^\s*tuş", re.I)


def from_xml(turkish):
    def tag(m):
        n = m.group(1) or m.group(3)
        ending = m.group(2)
        if ending is None:
            return f"⟦{n}⟧"
        rest = turkish[m.end():]
        word = next((w for p, w in _ENDINGS if p.match(ending)), "")
        return f"⟦{n}⟧" + (f" {word}" if word and not _TUS.match(rest) else "")
    text = _TAG_OUT.sub(tag, turkish)
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    # One space around every icon (the tags sometimes come glued to the next word or with two spaces).
    text = re.sub(r"\s*(⟦\d+⟧)\s*", r" \1 ", text)
    text = re.sub(r" ([.,!?;:])", r"\1", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _icon_endings(turkish):
    """A case ending written after an icon ("⟦1⟧'e bas") -> "⟦1⟧ tuşuna bas", like from_xml does for DeepL."""
    def fix(m):
        word = next((w for p, w in _ENDINGS if p.match(m.group(2))), "")
        rest = turkish[m.end():]
        return m.group(1) + (f" {word}" if word and not _TUS.match(rest) else "")
    return re.sub(r"(⟦\d+⟧)['’]([a-zçğıöşü]+)", fix, turkish)


def restore_tokens(english, turkish):
    """Icons the translator lost go to the end of the sentence they were in (better than no icon)."""
    missing = [m.group(1) for m in TOKEN.finditer(english) if f"⟦{m.group(1)}⟧" not in turkish]
    if missing:
        turkish = turkish.rstrip() + " " + " ".join(f"⟦{t}⟧" for t in missing)
    return turkish


# ---------------------------------------------------------------- the watcher

class Area:
    def __init__(self, kind):
        self.kind = kind
        self.sig = None
        self.changed_at = 0.0
        self.read_at = 0.0
        self.english = ""       # what is shown (translated or being translated)
        self.candidate = ""     # a new reading waiting for a second, matching one
        self.icons = {}
        self.rect = None        # the English text in frame pixels (x0, y0, x1, y1)
        self.rows = 0
        self.tr = None
        self.empty = 0
        # The distance between its text rows (px) in recent readings: the Turkish text's size is taken from their
        # median, so it no longer jumps when one reading boxed the text a little bigger or smaller.
        self.pitches = deque(maxlen=15)
        self.skipped = ""
        # place "game": the picture around the text when it was read, its rows (frame pixels) and their texts, and
        # the Turkish painted the game's way over it (x, y, BGRA) once translated
        self.snap = None
        self.row_rects = []
        self.row_texts = []
        self.row_icons = []     # which rows have a picture in them
        self.patch = None
        self.moved_by = (0, 0)  # how far the text moved since its snapshot (a card sliding in, pushed up)
        self.xh = None          # how high the English small letters are (px): the Turkish ones as high on the TV
        self.news = deque()     # when new texts were read (BUSY_*)
        self.busy_until = 0.0
        self.busy_text = ""


class RegionTranslator:
    """Runs on its own threads next to the subtitle engine. engine: for packs, translators and fixes."""

    def __init__(self, server, rp, cfg, engine, on_status=lambda kind, text: None):
        self.server = server
        self.rp = rp
        self.cfg = cfg
        self.engine = engine
        self.on_status = on_status
        self._areas = {k: Area(k) for k in KINDS}
        self._reader = None
        self._deepl = None
        self._deepl_key = None
        self._cache = self._load_cache()
        self._todo = queue.Queue()
        self._lock = threading.Lock()
        self._sent = None
        self._size = (1920, 1080)
        self.last = {}          # kind -> {"en", "tr", "via"} for the UI
        # The area page shows what an area reads (also while it is off): kinds it looks at, and per kind the last
        # reading {"time", "size": (w, h) of the crop, "rows": [{"rect", "ok", "why", "text"}]}.
        self.watching = set()
        self.debug = {}
        self._phone = self._phone_state()
        self._phone_box = None
        self._phone_reader = None
        self._lined = deque(maxlen=300)     # phone messages already shown as subtitle lines
        # the watcher: what the TV got for the phone / notification / hint boxes, with the PS5's picture (logs/izleme)
        from .watch import Watcher
        self.watch = Watcher(cfg, rp)
        threading.Thread(target=self._loop, daemon=True).start()
        threading.Thread(target=self._translate_loop, daemon=True).start()
        threading.Thread(target=self._phone_loop, daemon=True).start()
        self._map = self._map_state()
        self._map_box = None
        self._map_reader = None
        threading.Thread(target=self._map_loop, daemon=True).start()

    # ---- control ----

    def enabled(self, kind):
        a = self.cfg.get("regions", {}).get(kind, {})
        return bool(a.get("enabled") and a.get("roi"))

    def area(self, kind):
        return area_cfg(self.cfg, kind)

    def pictures_ok(self):
        """Every connected TV app draws pictures (PICTURES_FROM); no TV connected: yes."""
        try:
            clients = self.server.snapshot()
        except Exception:  # noqa: BLE001 - no server (tests)
            return True
        for c in clients:
            v = str(c.get("version") or "")
            if v and v != "?" and version_of(v) < version_of(PICTURES_FROM["web" if "-web" in v else "app"]):
                return False
        return True

    def preview(self, kind, seconds=8):
        """A sample box on the TV at the chosen place (no game needed)."""
        roi = self.cfg.get("regions", {}).get(kind, {}).get("roi") or [0.03, 0.05, 0.3, 0.2]
        w, h = self._size
        rect = (int(roi[0] * w), int(roi[1] * h), int((roi[0] + roi[2] * 0.9) * w),
                int((roi[1] + roi[3] * 0.6) * h))
        if kind == "objective":
            # one row as high as a subtitle's
            rect = (int(roi[0] * w), int(roi[1] * h), int((roi[0] + roi[2]) * w), int(roi[1] * h + 0.035 * h))
        sample = {"hint": "Daha hızlı yüzmek için ⟦1⟧ tuşuna bas, daha da hızlanmak için tekrar bas. Suda yana "
                          "kaymak ya da geri yüzmek için ⟦2⟧ tuşunu basılı tut.",
                  "phone": "Lucia: Neredesin? Herkes seni bekliyor.\nJason: Geliyorum, 5 dakika.",
                  "objective": "Bankaya git."}[kind]
        icons = {"1": _sample_icon("L3", True), "2": _sample_icon("L2", False)} if kind == "hint" else {}
        if self.area(kind).get("place") == "subtitle":
            if self.engine is not None:
                if kind == "phone":
                    speaker, text = "Lucia", "Neredesin? Herkes seni bekliyor."
                else:
                    speaker, text = "", sample
                self.engine.show_extra(speaker, "", text.replace("⟦1⟧", "L3").replace("⟦2⟧", "L2"), "Örnek")
            return
        box = self._box(kind, rect, {"hint": 3, "phone": 2}.get(kind, 1), sample, icons, w, h)
        self.server.send({"type": "regions", "boxes": [box]})

        def back():
            time.sleep(seconds)
            self._sent = None
            self._send()
        threading.Thread(target=back, daemon=True).start()

    def game_style(self, kind):
        """The chosen look of the Turkish painted the game's way for a feature (cfg regions.<kind>.game)."""
        return paint.Style((self.cfg.get("regions", {}).get(kind) or {}).get("game"))

    def game_position(self, kind):
        """cover (over the English) | below | above (a Turkish copy of the card, the English one left)."""
        return ((self.cfg.get("regions", {}).get(kind) or {}).get("game") or {}).get("position", "cover")

    def restyle(self):
        """A place or look setting changed: the Turkish painted again with it, the boxes sent again."""
        # the phone, the map card and the areas painted the game's way: again, from what they were painted from
        st = self._phone
        if self.phone_on() and st.get("screen") is not None and st["messages"] and self._phone_box is not None:
            try:
                st["layer"], st["patches"] = phone.cover_layer(st["screen"], st["messages"],
                                                               self._phone_box.get("turkish") or {},
                                                               style=self.game_style("gta_phone"))
                self._phone_box = dict(self._phone_box, layer=st["layer"])
            except Exception:  # noqa: BLE001 - painted again at the next reading
                pass
        last = self._map.get("painted")
        if last is not None and self._map_box is not None:
            try:
                frame, card, turkish = last
                got = gamemap.paint_card(frame, card, turkish, self.game_style("gta_map"),
                                         self.game_position("gta_map"))
                w, h = frame.shape[1], frame.shape[0]
                with self._lock:
                    self._map_box = dict(self._map_box, boxes=[paint.tv_box("gta_map", *got, w, h)] if got else [])
            except Exception:  # noqa: BLE001
                pass
        for a in self._areas.values():
            a.patch = None
        with self._lock:
            st = self._phone
            corners = st["drawn"] if self.phone_on() and st["drawn"] is not None else st["corners"]
            if self._phone_box is not None and corners is not None:
                if self.phone_on() and self._phone_box.get("layer") is None and st["layer"] is None:
                    st["read_sig"] = None       # switched to "on the phone": painted at the next steady look
                if self.phone_on() and self._phone_box.get("layer") is None and st["layer"] is not None:
                    self._phone_box = dict(self._phone_box, layer=st["layer"])
                self._phone_box = self._phone_panel(corners, self._phone_box)
        self._sent = None
        self._send()

    # ---- watching ----

    def _loop(self):
        seq = 0
        while True:
            time.sleep(CHECK_EVERY)
            kinds = [k for k in KINDS if self.enabled(k)]
            watched = [k for k in KINDS if k in self.watching and k not in kinds and self.area(k).get("roi")]
            if watched and self.rp is not None and self.rp.seq:
                self._watch_only(watched)
            if not kinds or self.rp is None or not self.rp.seq:
                self._hide_all()
                continue
            if self._reader is None:
                try:
                    self._reader = AreaReader()     # ~1 s: before the first box appears, not when it does
                except Exception as e:  # noqa: BLE001 - shown in the UI; tried again on the next look
                    for kind in kinds:
                        self.on_status(kind, f"OCR açılamadı: {e}")
                    time.sleep(5)
                    continue
            if self.rp.seq == seq:
                continue
            seq = self.rp.seq
            _, frame = self.rp.frame()
            if frame is None:
                continue
            self._size = (frame.shape[1], frame.shape[0])
            # the map or another page of the pause menu open: the areas are for the game, not for the menu (a map
            # card reaching into the hint box's area was read there: "done." -> "Tamamdır.")
            paused = bool(self._map.get("open")) or gamemap.pink_tab(frame) is not None
            for kind in KINDS:
                # the phone in the hand: its screen goes to the chat bubbles; the corner where a message pops up is
                # not read meanwhile (the held phone often reaches into it)
                if kind not in kinds or paused or (kind == "phone" and self._phone.get("read")):
                    self._hide(kind)
                    continue
                try:
                    self._look(kind, frame)
                except Exception as e:  # noqa: BLE001 - shown in the UI, the loop goes on
                    self.on_status(kind, f"Hata: {e}")

    def _watch_only(self, kinds):
        """An area that is off but open on the area page: read now and then so the page shows what it would read
        (nothing is translated or sent)."""
        now = time.monotonic()
        due = [k for k in kinds if now - self.debug.get(k, {}).get("time", 0) >= WATCH_EVERY]
        if not due:
            return
        _, frame = self.rp.frame()
        if frame is None:
            return
        if self._reader is None:
            try:
                self._reader = AreaReader()
            except Exception:  # noqa: BLE001 - tried again on the next look
                return
        for kind in due:
            crop, _ = self._crop(kind, frame)
            if crop.size:
                rows = self._reader.read(crop, self.area(kind))
                english, _, _ = compose(rows, KINDS[kind]["paragraph"])
                kept, why = keep_reading(self.area(kind), english, KINDS[kind]["paragraph"])
                self._note(kind, crop, rows, "" if kept else why)

    def _note(self, kind, crop, rows, skipped=""):
        """What the area read, for the area page (skipped: the whole reading was left out, and why)."""
        out = []
        for r in rows:
            text = " ".join(p if isinstance(p, str) else f"[{p.get('label') or 'tuş'}]" for p in r["pieces"])
            ok = r.get("ok", True) and not skipped
            out.append({"rect": r["rect"], "ok": ok, "why": r.get("why", "") or (skipped if r.get("ok", True) else ""),
                        "text": text})
        self.debug[kind] = {"time": time.monotonic(), "size": (crop.shape[1], crop.shape[0]), "rows": out}

    def _crop(self, kind, frame):
        h, w = frame.shape[:2]
        x, y, rw, rh = self.cfg["regions"][kind]["roi"]
        x0, y0 = int(x * w), int(y * h)
        return frame[y0:int((y + rh) * h), x0:int((x + rw) * w)], (x0, y0)

    def _look(self, kind, frame):
        a = self._areas[kind]
        crop, origin = self._crop(kind, frame)
        if crop.size == 0:
            return
        small = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (64, max(8, int(64 * crop.shape[0] / crop.shape[1]))),
                           interpolation=cv2.INTER_AREA).astype(np.int16)
        now = time.monotonic()
        moved = a.sig is None or a.sig.shape != small.shape or (np.abs(small - a.sig) > 24).mean() > 0.015
        a.sig = small
        if moved:
            a.changed_at = now
        # A new reading waiting for confirmation, or a shown box that read empty once: read again right away.
        due = (moved or a.candidate or (a.english and a.empty)
               or (a.english and now - a.read_at >= REREAD_SECONDS)
               or (not a.english and now - a.read_at >= REREAD_SECONDS * 2))
        if not due or now - a.read_at < MIN_READ_GAP:
            return
        a.read_at = now
        if self._reader is None:
            self._reader = AreaReader()
        rows = self._reader.read(crop, self.area(kind))
        if kind == "phone":
            rows = message_lines(rows)
        listed = KINDS[kind]["paragraph"] and list_like([r["rect"] for r in rows if r.get("ok", True)])
        if KINDS[kind]["paragraph"] and not listed:
            rows = main_block(rows)
        english, icons, _ = compose(rows, KINDS[kind]["paragraph"], card=kind == "phone")
        if kind == "phone" and english:
            # a message notification: the sender's picture left of its texts, in front of the first line (the sender)
            ok_rows = [r for r in rows if r.get("ok", True)]
            if ok_rows:
                where, lh = photo_area([r["rect"] for r in ok_rows], crop)
                pic = phone._blob(crop, where, 0.9 * lh, 3.4 * lh)
                if ok_rows[0]["pieces"] and isinstance(ok_rows[0]["pieces"][0], dict):
                    pic = None              # already in the name's row as its first picture
                if pic is not None:
                    n = str(max([int(k) for k in icons] + [0]) + 1)
                    icons[n] = phone.png_b64(pic)
                    english = f"⟦{n}|•⟧ " + english
        kept, skipped = keep_reading(self.area(kind), english, KINDS[kind]["paragraph"])
        if kept and box_shape(kind, kept):
            kept, skipped = "", box_shape(kind, kept)
        elif kept and listed:
            kept, skipped = "", "liste"
        self._note(kind, crop, rows, "" if kept else skipped)
        if skipped and english != a.skipped:
            a.skipped = english
            self._log(kind, skip=skipped, en=english)
        english = kept              # the pause menu / an exception is not shown
        if not english:
            a.candidate = ""
            a.empty += 1
            if a.english and a.empty >= EMPTY_READS_TO_HIDE:
                self._hide(kind)
            return
        a.empty = 0
        if a.english and same_text(english, a.english):
            a.candidate = ""
            self._follow(a, shown_rows(kind, rows, english), origin)
            return
        if not same_text(english, a.candidate):
            a.candidate = english       # read it once more before translating (a box still fading in)
            return
        a.candidate = ""
        if self._busy(kind, a, english, now):
            return
        x0, y0 = origin
        rows = shown_rows(kind, rows, english)
        rect = (x0 + min(r["rect"][0] for r in rows), y0 + min(r["rect"][1] for r in rows),
                x0 + max(r["rect"][2] for r in rows), y0 + max(r["rect"][3] for r in rows))
        # From the rows' own height, not the whole box / rows: the gaps between the phone's message bubbles made
        # that "row distance" up to twice too big (63 px letters on the TV).
        a.pitches.append(1.3 * statistics.median(r["rect"][3] - r["rect"][1] for r in rows))
        # kept for painting the Turkish the game's way (place "game"): the card around the text as it was read
        fh, fw = frame.shape[:2]
        m = int(3 * max(r["rect"][3] - r["rect"][1] for r in rows))
        sx, sy = max(0, rect[0] - m), max(0, rect[1] - m)
        ex = min(fw, rect[2] + m)
        if kind == "phone":
            sx, ex = min(sx, int(0.75 * fw)), fw        # GTA 6's message card reaches further than its text
        snap = (frame[sy:min(fh, rect[3] + m), sx:ex].copy(), (sx, sy))
        row_rects = [(x0 + r["rect"][0], y0 + r["rect"][1], x0 + r["rect"][2], y0 + r["rect"][3]) for r in rows]
        row_texts = [" ".join(p for p in r["pieces"] if isinstance(p, str)).strip() for r in rows]
        row_icons = [any(not isinstance(p, str) for p in r["pieces"]) for r in rows]
        heights = []
        for r in rows:
            rbg = paint.background(crop, r["rect"])
            xh = paint.x_height(crop, paint.tight(crop, r["rect"], rbg), rbg)
            if xh:
                heights.append(xh)
        xh = float(statistics.median(heights)) if heights else None
        with self._lock:
            a.english, a.icons, a.rect, a.rows, a.tr = english, icons, rect, len(rows), self._cache.get(english)
            a.snap, a.row_rects, a.row_texts, a.patch, a.xh = snap, row_rects, row_texts, None, xh
            a.row_icons = row_icons
            a.moved_by = (0, 0)
        if a.tr is None:
            self._send()                # the old translation is gone at once
            self._todo.put((kind, english))
        else:
            self.last[kind] = {"en": english, "tr": a.tr, "via": "önbellek"}
            self.on_status(kind, "Okundu (önbellekten)")
            if self.area(kind).get("place") == "subtitle":
                self._area_line(kind, english, a.tr)
            self._send()

    def _follow(self, a, rows, origin):
        """The shown text read again where it stands now: GTA 6's message bubble slides up as it comes, a card is
        pushed up by a new one - the Turkish moves with it (a copy over the card's old place covered its name)."""
        ok = rows
        if not ok or len(ok) != len(a.row_rects):
            return              # a line more or less this time: not a sure measure
        x0, y0 = origin
        mx, my = a.moved_by
        dx = statistics.median(x0 + r["rect"][0] - (o[0] + mx) for r, o in zip(ok, a.row_rects))
        dy = statistics.median(y0 + r["rect"][1] - (o[1] + my) for r, o in zip(ok, a.row_rects))
        lh = statistics.median(r["rect"][3] - r["rect"][1] for r in ok)
        if abs(dx) < 0.25 * lh and abs(dy) < 0.25 * lh:
            return
        with self._lock:
            a.moved_by = (int(round(mx + dx)), int(round(my + dy)))
        self._send()

    def _busy(self, kind, a, english, now):
        """A new text read twice: is the area's text changing all the time (BUSY_*)? Then nothing is shown."""
        if now < a.busy_until and same_text(english, a.busy_text):
            return True                 # the same text as when it last changed: wait for it to stand still
        a.news.append(now)
        while a.news and now - a.news[0] > BUSY_WINDOW:
            a.news.popleft()
        if len(a.news) >= BUSY_COUNT or now < a.busy_until:
            if now >= a.busy_until:
                self._log(kind, skip="sürekli değişiyor", en=english)
            a.busy_until, a.busy_text = now + BUSY_HOLD, english
            self._hide(kind)
            return True
        return False

    def _hide(self, kind):
        a = self._areas[kind]
        if a.english:
            with self._lock:
                a.english, a.tr, a.icons, a.rect, a.candidate = "", None, {}, None, ""
                a.snap, a.patch, a.moved_by = None, None, (0, 0)
            self._send()

    def _hide_all(self):
        for kind in KINDS:
            self._hide(kind)

    # ---- GTA 6's phone ----

    @staticmethod
    def _phone_state():
        return {"hits": 0, "open": False, "seen_at": 0.0, "corners": None, "sig": None, "changed_at": 0.0,
                "read_sig": None, "english": "", "title": None, "messages": [], "known": [], "moved": None,
                "read": False,      # read: text was read off it (only then is it left out of the other readers)
                "layer": None, "drawn": None}   # the Turkish painted on the upright screen; the corners it was put on

    def phone_look(self):
        """The phone panel's settings (cfg regions.gta_phone, missing keys from PHONE_LOOK)."""
        return {**PHONE_LOOK, **(self.cfg.get("regions", {}).get("gta_phone") or {})}

    def phone_on(self):
        """The Turkish is painted on the phone itself (not beside it)."""
        return self.phone_look().get("place", "bubbles") == "on"

    def phone_active(self):
        """On, and the game is GTA 6 (or not known yet): another game's light, upright panel full of text is not
        taken for the phone."""
        if not self.phone_look().get("enabled"):
            return False
        title = self.engine.game_title(self.cfg) if self.engine else ""
        return not title or bool(_GTA6.search(title))

    def _phone_loop(self):
        while True:
            time.sleep(PHONE_EVERY_ON if self._phone["open"] and self.phone_on() else PHONE_EVERY)
            try:
                if not self.phone_active() or self.rp is None or not self.rp.seq:
                    self._phone_close()
                    continue
                _, frame = self.rp.frame()
                if frame is None:
                    continue
                self._size = (frame.shape[1], frame.shape[0])
                self._phone_look_once(frame)
            except Exception as e:  # noqa: BLE001 - shown in the UI, the loop goes on
                self.on_status("gta_phone", f"Hata: {e}")
                time.sleep(2)

    def _phone_look_once(self, frame, reader=None):
        st = self._phone
        now = time.monotonic()
        on = self.phone_on()
        found = phone.find_phone(frame)
        if not found:
            st["hits"] = 0
            if on and self._phone_box is not None and self._phone_box.get("boxes"):
                # The Turkish painted on the phone must not stay in the air when the phone goes down: off at once,
                # back from the kept picture when the phone is seen again (a blurred look).
                self._phone_show(dict(self._phone_box, boxes=[]))
            if st["open"] and now - st["seen_at"] > PHONE_CLOSE:
                self._phone_close()
            return
        corners = found[0]
        st["hits"] += 1
        st["seen_at"] = now
        far = 0.04 * frame.shape[0]
        if st["corners"] is None:
            st["corners"] = corners
        elif float(np.abs(corners - st["corners"]).max()) > far:
            # The panel follows a phone that moved (seen there twice in a row), not the hand shaking or one look
            # that found only a part of the screen.
            moved = st.get("moved")
            st["moved"] = corners
            if moved is not None and float(np.abs(corners - moved).max()) <= far:
                st["corners"], st["moved"] = corners, None
                if st["read"]:
                    self._phone_hole(corners)
                if self._phone_box is not None and not on:
                    with self._lock:
                        self._phone_box = self._phone_panel(corners, self._phone_box)
                    self._send()
        else:
            st["moved"] = None
        if not st["open"]:
            if st["hits"] < 2:
                return
            st["open"] = True
            self.on_status("gta_phone", "Telefon açık")
        screen = phone.upright(frame, corners, phone.SCREEN)
        sig = phone.signature(screen)
        if phone.changed(sig, st["sig"]):
            st["changed_at"] = now          # scrolling / a new message: read when it stops
            if (on and self._phone_box is not None and self._phone_box.get("boxes")
                    and phone.changed(sig, st["sig"], PHONE_SCROLL)):
                # a scroll: the painted messages would stand in the wrong places, off until the screen is read again
                # (the hand moving it or the light changing a little leaves them)
                self._phone_show(dict(self._phone_box, boxes=[]))
        st["sig"] = sig
        settled = now - st["changed_at"] >= PHONE_SETTLE
        fresh = phone.changed(sig, st["read_sig"], 3.0)
        if on and settled and not fresh and st["layer"] is not None:
            self._phone_follow(corners, frame.shape[0])
        if not settled or not fresh:
            return
        st["read_sig"] = sig
        if reader is None:
            if self._phone_reader is None:
                self._phone_reader = AreaReader()   # ~1 s, the first time the phone is up
            reader = self._phone_reader
        pictures = {}                       # the chat's picture (the contact's, in the title bar)
        title, messages = phone.read_screen(reader, screen, pictures)
        english = "\n".join(m["text"] for m in messages)
        if not english:
            if on and self._phone_box is not None:
                st["layer"] = None          # the home screen, a picture: nothing painted over it
                self._phone_show(dict(self._phone_box, boxes=[], layer=None))
            return                          # beside the phone: the last panel stays until it closes
        if not st["read"]:
            # text on it: a phone for sure (not a dark shutter or a door) - now the subtitle reader leaves it out
            st["read"] = True
            self._phone_hole(st["corners"])
        # The same screen read again (the hand moved it a little): a letter or a line break read differently must not
        # change the TV, so a reading this much like the shown one is left alone.
        # (On the phone itself the same messages may stand elsewhere now: painted again, with the kept translations.)
        if not on and st["english"] and fuzz.ratio(normalize(english.replace("\n", " ")),
                                                   normalize(st["english"].replace("\n", " "))) >= PHONE_SAME:
            return
        # A message seen before in this phone session keeps its first reading and its translation (after a scroll
        # the old messages are read again, a little differently).
        for m in messages:
            seen = max(st["known"], key=lambda k: fuzz.ratio(normalize(k), normalize(m["text"])), default=None)
            if seen is not None and fuzz.ratio(normalize(seen), normalize(m["text"])) >= PHONE_SAME:
                m["text"] = seen
        english = "\n".join(m["text"] for m in messages)
        self.debug["gta_phone"] = {"time": now, "title": title, "messages": messages}
        missing = [m["text"] for m in messages if "phone:" + m["text"] not in self._cache]
        if missing:
            self.on_status("gta_phone", "Çevriliyor…")
        via = set()
        for text in missing:
            tr, used = self._translate_phone(text, title)
            self._cache["phone:" + text] = tr
            via.add(used)
        if missing:
            self._save_cache()
        turkish = {m["text"]: self._cache.get("phone:" + m["text"], m["text"]) for m in messages}
        st["known"] = (st["known"] + [m["text"] for m in messages if m["text"] not in st["known"]])[-200:]
        st.update(english=english, title=title, messages=messages)
        # What reads the same in Turkish (a caller's name on the call screen, "Raul"; a contact in the list) is not
        # shown again beside the phone: nothing left -> nothing on the TV
        messages = [m for m in messages if normalize(TOKEN.sub(" ", m["text"]))
                    != normalize(TOKEN.sub(" ", turkish[m["text"]]))]
        if not messages:
            st["layer"] = None
            self.last["gta_phone"] = {"en": english, "tr": "", "via": "çeviri yok (aynı)"}
            self._phone_show({"tr": "", "title": title, "messages": [], "turkish": turkish, "pictures": pictures,
                              "boxes": [], "layer": None})
            return
        text = phone.panel_text(title, messages, turkish)
        self.last["gta_phone"] = {"en": english, "tr": text, "via": " + ".join(sorted(via)) or "önbellek"}
        view = {"tr": text, "title": title, "messages": messages, "turkish": turkish, "pictures": pictures}
        if on:
            st["layer"], st["patches"] = phone.cover_layer(screen, messages, turkish,
                                                           style=self.game_style("gta_phone"))
            st["screen"] = screen
            st["drawn"] = corners
            view["layer"] = st["layer"]
        elif self.phone_look().get("place") == "subtitle":
            self._phone_lines(title, messages, turkish)
        self.on_status("gta_phone", f"Çevrildi · {self.last['gta_phone']['via']}")
        self._phone_show(self._phone_panel(corners if on else st["corners"], view))

    def _phone_lines(self, title, messages, turkish):
        """The phone's messages as subtitle lines (place "subtitle"): the new ones, the last three at most (a chat
        opened shows its newest messages, not all of it)."""
        new = []
        for m in messages:
            if not any(fuzz.ratio(normalize(m["text"]), normalize(old)) >= PHONE_SAME for old in self._lined):
                new.append(m)
            self._lined.append(m["text"])
        if self.engine is None:
            return
        for m in new[-3:]:
            if m.get("note"):
                speaker = ""
            elif m.get("sender"):
                speaker = m["sender"]
            else:
                speaker = "Sen" if m["mine"] else (title or "")
            # (a subtitle line has no pictures: emoji / icons left out)
            self.engine.show_extra(speaker, phone.plain(m["text"]), phone.plain(turkish.get(m["text"]) or m["text"]),
                                   "Telefon")
            if getattr(self, "watch", None) is not None:
                self.watch.line("gta_phone", speaker, m["text"], turkish.get(m["text"]) or m["text"])

    def _phone_show(self, view):
        """What the TV shows for the phone now (None: nothing)."""
        with self._lock:
            self._phone_box = view
        self._send()

    def _phone_follow(self, corners, frame_h):
        """The Turkish painted on the phone follows the phone (the hand moves it) and comes back after a lost look.
        The phone's corners as the middle of the last three looks: one look a few pixels off does not shake it."""
        st = self._phone
        view = self._phone_box
        recent = st.setdefault("recent", [])
        recent.append(corners)
        del recent[:-3]
        corners = np.median(np.stack(recent), axis=0).astype(np.float32)
        if view is None or view.get("layer") is None:
            return
        moved = st["drawn"] is None or float(np.abs(corners - st["drawn"]).max()) > PHONE_FOLLOW * frame_h
        if moved or not view.get("boxes"):
            st["drawn"] = corners
            self._phone_show(self._phone_panel(corners, view))

    def _translate_phone(self, english, title=None):
        """A phone message: the game pack, then DeepL, then Gemma 4 (both told it is a text message in GTA 6), then the
        local model."""
        packed = self._pack(english)
        if packed:
            return packed
        context = self._context("phone") + (f" Chat: {title}." if title else "")
        turkish, used = self._online_or_ai(english, context, "These are text messages on a character's phone, "
                                           "written informally between friends: keep them casual and short.")
        if turkish is not None:
            if self.engine is not None:
                turkish = self.engine.polish(TOKEN.sub(" ", english).strip(), turkish, self.cfg)
            return restore_tokens(english, turkish), used
        return self._translate_block("phone", english, online=False)

    def _game(self):
        title = self.engine.game_title(self.cfg) if self.engine else ""
        return title if title and not _GTA6.search(title) else GTA6

    def _pool(self):
        if self.__dict__.get("_executor") is None:
            from concurrent.futures import ThreadPoolExecutor
            self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="metin")
        return self._executor

    def _online_or_ai(self, english, context, what):
        """DeepL, told the game (GTA 6) and what kind of text it is; no answer within DEEPL_WAIT s or no DeepL:
        Gemma 4 on this PC, told the same (started for the next ones when it is not running yet) -> (turkish with
        ⟦n⟧ for the pictures, which) or (None, "")."""
        game = self._game()
        deepl = self._client()
        if deepl is not None and deepl.up:
            job = self._pool().submit(deepl.translate_xml, to_xml(english), f"{context} Video game: {game}.")
            try:
                return from_xml(job.result(timeout=DEEPL_WAIT)), "DeepL"
            except Exception:  # noqa: BLE001 - slow or failed: the AI on this PC
                pass
        gemma = getattr(getattr(self.engine, "conductor", None), "gemma", None)
        if gemma is not None and gemma.available():
            if gemma.proc is None or gemma.proc.poll() is not None:
                self._pool().submit(gemma.start)        # loading takes a while: for the next ones
            else:
                try:
                    from .conductor import gemma_text
                    marked = TOKEN.sub(lambda m: f"[{m.group(1)}]", english)
                    raw = gemma_text(gemma, marked, game, what)
                    return _icon_endings(re.sub(r"\[(\d+)\]", lambda m: f"⟦{m.group(1)}⟧", raw)), "Gemma 4"
                except Exception:  # noqa: BLE001 - the pack / local model
                    pass
        return None, ""

    def _phone_panel(self, corners, view):
        """What the TV shows next to the phone -> view with its "boxes": chat bubbles at the height of their messages
        (phone.bubble_boxes), or one panel of text the full width of that side (letters sized for the TV, the box
        grows down with the text, smaller letters when it does not fit the phone's height)."""
        w, h = self._size
        look = self.phone_look()
        place = look.get("place", "bubbles")
        if place == "on" and not self.pictures_ok():
            place = "bubbles"               # a TV app that draws no pictures: the messages beside the phone
        if place == "subtitle" or not (view.get("messages") or view.get("tr") or view.get("layer") is not None):
            return dict(view, boxes=[])     # the messages went to the subtitles / nothing to show
        if place == "on":
            got = paint.warp(view["layer"], corners, w, h) if view.get("layer") is not None else None
            return dict(view, boxes=[paint.tv_box("gta_phone", *got, w, h)] if got else [])
        if place == "bubbles" and view.get("messages"):
            return dict(view, boxes=phone.bubble_boxes(view.get("title"), view["messages"], view.get("turkish") or {},
                                                       corners, w, h, look, view.get("pictures") or {}))
        x0, y0, pw, ph = phone.panel_place(corners, w, h)
        line = 0.034 * h * max(0.5, min(2.0, float(look.get("size", 100)) / 100))
        opacity = max(0, min(100, int(look.get("opacity", 90))))
        # the panel's text with the pictures (the chat's and the senders' pictures, emoji) where they stand
        if view.get("messages"):
            text, icons = phone.panel_text(view.get("title"), view["messages"], view.get("turkish") or {},
                                           view.get("pictures") or {})
        else:
            text, icons = view["tr"], {}
        return dict(view, boxes=[{"id": "gta_phone", "x": x0 / w, "y": y0 / h, "w": pw / w, "h": line / h,
                                  "mw": pw / w, "mh": ph / h, "lines": 1, "tr": text, "icons": icons,
                                  "fg": look.get("fg", "#FFFFFF"), "bg": look.get("bg", "#10151C"),
                                  "alpha": opacity / 100, "scale": 1.0, "shadow": opacity == 0, "align": "left"}])

    def _phone_hole(self, corners):
        """The phone's screen, left out of the subtitle reading while it is up: its text goes to the chat bubbles. A
        little inside the screen's edges, so a subtitle line just under or beside the phone is not cut."""
        if self.engine is None:
            return
        if corners is None:
            self.engine.phone_hole = None
            return
        w, h = self._size
        xs, ys = corners[:, 0], corners[:, 1]
        inset_x, inset_y = 0.04 * (xs.max() - xs.min()), 0.02 * (ys.max() - ys.min())
        x0, x1 = (float(xs.min()) + inset_x) / w, (float(xs.max()) - inset_x) / w
        y0, y1 = (float(ys.min()) + inset_y) / h, (float(ys.max()) - inset_y) / h
        self.engine.phone_hole = [x0, y0, x1 - x0, y1 - y0] if x1 > x0 and y1 > y0 else None

    def _phone_close(self):
        self._phone_hole(None)
        if self._phone["open"] or self._phone_box is not None:
            self._phone = self._phone_state()
            with self._lock:
                self._phone_box = None
            self.on_status("gta_phone", "Telefon kapalı")
            self._send()

    # ---- GTA 6's map ----

    @staticmethod
    def _map_state():
        return {"open": False, "misses": 0, "sig": None, "changed_at": 0.0, "read_sig": None, "hints": {}}

    def map_look(self):
        """The map cards' settings: enabled, place "card" (on the card) | "subtitle" (as a subtitle line)."""
        return {"enabled": True, "place": "card", **(self.cfg.get("regions", {}).get("gta_map") or {})}

    def map_active(self):
        """On (cfg regions.gta_map), and the game is GTA 6 (or not known yet)."""
        if not self.map_look().get("enabled", True):
            return False
        title = self.engine.game_title(self.cfg) if self.engine else ""
        return not title or bool(_GTA6.search(title))

    def _map_loop(self):
        while True:
            time.sleep(MAP_EVERY_OPEN if self._map["open"] else MAP_EVERY)
            try:
                if not self.map_active() or self.rp is None or not self.rp.seq:
                    self._map_close()
                    continue
                _, frame = self.rp.frame()
                if frame is None:
                    continue
                self._map_look_once(frame)
            except Exception as e:  # noqa: BLE001 - shown in the UI, the loop goes on
                self.on_status("gta_map", f"Hata: {e}")
                time.sleep(2)

    def _map_look_once(self, frame, reader=None):
        st = self._map
        now = time.monotonic()
        opened = False
        if self._phone.get("open"):
            opened = False                  # the phone in the hand: not the map (its chats have map buttons too)
        elif gamemap.pink_tab(frame) is not None or gamemap.hints_maybe(frame):
            if reader is None:
                if self._map_reader is None:
                    self._map_reader = gamemap.MapReader()     # ~1 s, the first time a pink tab is seen
                reader = self._map_reader
            opened = gamemap.is_map(reader, frame, st.setdefault("hints", {}))
        if not opened:
            st["misses"] += 1
            if st["open"] and st["misses"] >= 2:
                self._map_close()
            return
        st["misses"] = 0
        if not st["open"]:
            st["open"] = True
            self.on_status("gta_map", "Harita açık")
        sig = gamemap.signature(frame)
        if gamemap.changed(sig, st["sig"]):
            st["changed_at"] = now          # the map moves / the card comes or goes: read when it stops
            if self._map_box is not None:
                self._map_show(None)        # the Turkish card would stand over another place
        st["sig"] = sig
        if now - st["changed_at"] < MAP_SETTLE or not gamemap.changed(sig, st["read_sig"]):
            return
        st["read_sig"] = sig
        card = gamemap.find_card(reader, frame)
        if card is None:
            return
        turkish, via = {}, set()
        for b in card["blocks"]:
            key = ("map-tag:" if b["kind"] == "tag" else "map:") + b["text"]
            if key not in self._cache:
                self.on_status("gta_map", "Çevriliyor…")
                self._cache[key], used = self._translate_map(b["text"], b["kind"] == "tag")
                via.add(used)
                self._save_cache()
            turkish[b["text"]] = self._cache[key]
        # Read and translated meanwhile (~1 s): the card must still be there.
        if self.rp is not None and self.rp.seq:
            _, now_frame = self.rp.frame()
            if now_frame is not None and gamemap.changed(gamemap.signature(now_frame), sig):
                st["read_sig"] = None
                return
        w, h = frame.shape[1], frame.shape[0]
        english = "\n".join(b["text"] for b in card["blocks"])
        text = "\n".join(turkish[b["text"]] for b in card["blocks"])
        self.last["gta_map"] = {"en": english, "tr": text, "via": " + ".join(sorted(via)) or "önbellek"}
        self.on_status("gta_map", f"Çevrildi · {self.last['gta_map']['via']}")
        if self.map_look().get("place") == "subtitle" or not self.pictures_ok():
            # as a subtitle line: the place's name as the speaker, its description (and the lines over it); also
            # for a TV app that draws no pictures
            if english != st.get("lined") and self.engine is not None:
                st["lined"] = english
                said = sorted((b for b in card["blocks"] if b["kind"] != "tag"), key=lambda b: b["rows"][0][1])
                self.engine.show_extra(card.get("title_text") or "", " ".join(b["text"] for b in said),
                                       " ".join(turkish[b["text"]] for b in said), "Harita")
            return
        got = gamemap.paint_card(frame, card, turkish, self.game_style("gta_map"), self.game_position("gta_map"))
        if got is None:
            return
        st["painted"] = (frame, card, turkish)
        self._map_show({"en": english, "tr": text, "boxes": [paint.tv_box("gta_map", *got, w, h)]})

    def _translate_map(self, english, tag=False):
        """A map card's text: the game's usual labels, the game pack, then DeepL, then Gemma 4 (both told it is a map
        card in GTA 6), then the local model."""
        known = gamemap.label(english)
        if known:
            return known, "sözlük"
        if not tag:
            packed = self._pack(english)
            if packed:
                return packed
        if tag:
            english = english.capitalize()      # in capitals DeepL takes a word for a name and leaves it ("STYLE")
        turkish, used = self._online_or_ai(
            english, TAG_CONTEXT if tag else MAP_CONTEXT,
            "A category label on a map card, one or two words, in capitals." if tag else
            "A place's or a mission's card on the game's map: what it is, what it offers, what to do there.")
        if turkish is not None:
            if self.engine is not None and not tag:
                turkish = self.engine.polish(TOKEN.sub(" ", english).strip(), turkish, self.cfg)
            return restore_tokens(english, turkish), used
        if self.engine is None:
            return english, "yok"
        # the local model keeps "[1]" better than other marks
        marked = TOKEN.sub(lambda m: f"[{m.group(1)}]", english)
        raw = self.engine.machine_translate(marked, self.cfg)
        return restore_tokens(english, re.sub(r"\[(\d+)\]", lambda m: f"⟦{m.group(1)}⟧", raw)), "yerel model"

    def _map_show(self, view):
        with self._lock:
            self._map_box = view
        self._send()

    def _map_close(self):
        if self._map["open"] or self._map_box is not None:
            self._map = self._map_state()
            with self._lock:
                self._map_box = None
            self.on_status("gta_map", "Harita kapalı")
            self._send()

    # ---- translating ----

    def _client(self):
        from .conductor import DeepL
        key = self.cfg.get("online", {}).get("deepl_key", "").strip()
        if key != self._deepl_key:
            self._deepl_key = key
            self._deepl = DeepL(key) if key else None
        return self._deepl

    def _context(self, kind):
        title = self.engine.game_title(self.cfg) if self.engine else ""
        return KINDS[kind]["context"] + (f" Game: {title}." if title else "")

    def translate(self, kind, english):
        """-> (turkish with ⟦n⟧ tokens, which translator)."""
        blocks = english.split("\n")
        out, via = [], set()
        for i, block in enumerate(blocks):
            # a message notification's sender ("Lucia", "Scooter Bros") and its "→ Jason" line stay as they are
            words = TOKEN.sub(" ", block).strip()
            if kind == "phone" and ((i == 0 and len(blocks) > 1 and _NAME_LINE.match(words))
                                    or words.startswith(("→", "->"))):
                out.append(TOKEN.sub(lambda m: f"⟦{m.group(1)}⟧", block))     # its picture as the Turkish has it
                continue
            tr, used = self._translate_block(kind, block)
            out.append(tr)
            via.add(used)
        return "\n".join(out), " + ".join(sorted(via))

    def _pack(self, english):
        """The game pack's line for a text (pictures only at its start / end are kept there) -> (turkish, which) or
        None."""
        if self.engine is None:
            return None
        m = re.match(r"^((?:\s*⟦\d+(?:\|[^⟧]*)?⟧)*)(.*?)((?:\s*⟦\d+(?:\|[^⟧]*)?⟧)*)\s*$", english, re.S)
        head, mid, tail = m.groups() if m else ("", english, "")
        mid = mid.strip()
        if len(mid) < 2 or TOKEN.search(mid):
            return None
        hit = self.engine.pack_hit(mid, self.cfg)
        if not hit:
            return None
        bare = lambda s: " ".join(f"⟦{n}⟧" for n in re.findall(r"⟦(\d+)", s))
        return " ".join(x for x in (bare(head), hit.turkish.strip(), bare(tail)) if x), f"Paket · {hit.pack.title}"

    def _translate_block(self, kind, english, online=True):
        """An area's text: the game pack, then DeepL, then Gemma 4 (both told it is GTA 6 and what kind of text), then
        the local model."""
        plain = TOKEN.sub(" ", english).strip()
        packed = self._pack(english)
        if packed:
            return packed
        turkish, used = (self._online_or_ai(english, self._context(kind), KINDS[kind].get("what", ""))
                         if online else (None, ""))
        if turkish is None:
            # The local model keeps "[1]" better than other marks.
            marked = TOKEN.sub(lambda m: f"[{m.group(1)}]", english)
            raw = self.engine.machine_translate(marked, self.cfg) if self.engine else marked
            turkish, used = re.sub(r"\[(\d+)\]", lambda m: f"⟦{m.group(1)}⟧", raw), "yerel model"
        if self.engine is not None:
            turkish = self.engine.polish(plain, turkish, self.cfg)
        return restore_tokens(english, turkish), used

    def _translate_loop(self):
        while True:
            kind, english = self._todo.get()
            a = self._areas[kind]
            if a.english != english:
                continue                # the box changed meanwhile
            self.on_status(kind, "Çevriliyor…")
            try:
                tr, via = self.translate(kind, english)
            except Exception as e:  # noqa: BLE001
                self.on_status(kind, f"Çeviri hatası: {e}")
                continue
            self._cache[english] = tr
            self._save_cache()
            self.last[kind] = {"en": english, "tr": tr, "via": via}
            with self._lock:
                if a.english == english:
                    a.tr = tr
            self.on_status(kind, f"Çevrildi · {via}")
            if self.area(kind).get("place") == "subtitle":
                self._area_line(kind, english, tr)
            self._send()

    def _area_line(self, kind, english, tr):
        """An area's text shown as a subtitle line (place "subtitle"): a message notification's first line (the
        sender: "Lucia") as the speaker's name; button icons as their names ("L3")."""
        if self.engine is None:
            return
        # button icons as their names ("L3"); pictures (emoji, a sender's photo: "•") left out
        labels = {m.group(1): ("" if m.group(2) == "•" else m.group(2))
                  for m in re.finditer(r"⟦(\d+)\|([^⟧]*)⟧", english)}
        en_plain = re.sub(r"⟦\d+\|([^⟧]*)⟧", lambda m: "" if m.group(1) == "•" else m.group(1), english)
        tr_plain = re.sub(r"⟦(\d+)⟧", lambda m: labels.get(m.group(1), ""), tr)
        en_lines = [x for x in en_plain.split("\n") if x.strip() and not x.lstrip().startswith(("→", "->"))]
        tr_lines = [x for x in tr_plain.split("\n") if x.strip() and not x.lstrip().startswith(("→", "->"))]
        speaker = ""
        first = en_lines[0].strip() if en_lines else ""
        if (kind == "phone" and len(en_lines) >= 2 and len(tr_lines) == len(en_lines) and len(first.split()) <= 4
                and first[:1].isupper() and not first.endswith((".", "?", "!", ","))):
            speaker, en_lines, tr_lines = first, en_lines[1:], tr_lines[1:]
        self.engine.show_extra(speaker, " ".join(" ".join(en_lines).split()), " ".join(" ".join(tr_lines).split()),
                               KINDS[kind]["label"])
        if getattr(self, "watch", None) is not None:
            self.watch.line(kind, speaker, english, tr)

    # ---- TV ----

    def _box(self, kind, rect, rows, tr, icons, w, h, pitch=None, xh=None):
        """The Turkish box for the TV with the area's own look: where (over the English, under / above it, or at a
        fixed place at the top / bottom of the screen), how big, which colours, with or without a box."""
        a = self.area(kind)
        x0, y0, x1, y1 = rect
        bw, bh = x1 - x0, y1 - y0
        place = a.get("place", "cover")
        if place == "game":
            # the game's way, for a TV app that draws no pictures: a box where the copy would have gone
            place = (a.get("game") or {}).get("position", "cover")
        gap = int(0.012 * h)
        roi = a.get("roi") or [0, 0, 1, 1]
        center = a.get("align") == "center"
        if place == "cover":
            # a few pixels past the English on every side: its letters' edges must not show beside the Turkish
            m = max(4, int(0.006 * w))
            x0, y0 = max(0, x0 - m), max(0, y0 - m)
            bw, bh = min(w - x0, bw + 2 * m), min(h - y0, bh + 2 * m)
        if place == "below":
            y0 = min(h - bh, y1 + gap)
        elif place == "above":
            y0 = max(0, y0 - bh - gap)
        elif place in ("top", "bottom"):
            edge = int(float(a.get("offset", 8)) / 100 * h)
            y0 = edge if place == "top" else max(0, h - edge - bh)
            x0 = (w - bw) // 2
            center = True
        # Turkish runs ~25% longer: the box may grow (to the right, or both ways when centred, up to the area's
        # edge) and down.
        if center:
            # at the fixed top / bottom place there is room: up to 3x the English width (at most 45% of the screen)
            wide = max(bw * 1.6, min(0.45 * w, bw * 3)) if place in ("top", "bottom") else max(bw * 1.15, roi[2] * w)
            cx = x0 + bw / 2
            half = max(bw / 2, min(wide / 2, cx - 4, w - cx - 4))
            mw = 2 * half
        else:
            right = max(x0 + bw, int((roi[0] + roi[2]) * w))
            mw = min(w - x0 - 4, max(bw * 1.15, right - x0))
        # As many lines as the English ("Paradise Taxi / Dialing..." stays two lines; "Arama yapılıyor..." wrapped
        # onto a third): the TV makes the letters a bit smaller instead of growing the box downwards.
        mh = min(h - y0 - 4, bh * (1.08 if a.get("keep_lines", True) else 1.8))
        opacity = max(0, min(100, int(a.get("opacity", 92))))
        # The TV takes the letters' size from the box height / rows; one reading's box can be a bit taller or
        # shorter (an icon, a cut row), so the size is corrected to the area's usual row distance.
        scale = float(a.get("size", 100)) / 100
        if xh:
            # the Turkish small letters as high as the English ones: the TV's letters (Roboto / Arial) have their
            # small letters 0.53 of the size, and it takes the size as 0.72 x the box height / rows
            scale *= (xh / 0.53) / (0.72 * max(1.0, bh / max(1, rows)))
        elif pitch:
            scale *= pitch / max(1.0, bh / max(1, rows))
        return {"id": kind, "x": x0 / w, "y": y0 / h, "w": bw / w, "h": bh / h, "mw": mw / w, "mh": mh / h,
                "lines": max(1, rows), "tr": tr, "icons": icons, "fg": a.get("fg", "#FFFFFF"),
                "bg": a.get("bg", "#10151C"), "alpha": opacity / 100, "scale": round(max(0.4, min(2.5, scale)), 3),
                "shadow": opacity == 0, "align": "center" if center else "left"}

    def _game_patch(self, kind, a):
        """An area's Turkish painted the game's way over its English (place "game"): a message notification keeps
        its sender's picture and name, only the message's English is taken out and its Turkish written there in the
        card's own letters (gamemap.paint_card) -> (x, y, BGRA) in frame pixels or None."""
        if a.snap is None or not a.tr or not a.row_rects:
            return None
        snap, (sx, sy) = a.snap
        texts = a.row_texts
        keep = {i for i, t in enumerate(texts) if t.lstrip().startswith(("→", "->"))}
        # a sent message's "→ Lucia" stands on a little card of its own under the bubble: not part of the copy
        chip = set(keep) if kind == "phone" else set()
        if kind == "phone" and len(texts) >= 2 and _NAME_LINE.match(texts[0].strip()):
            keep.add(0)
        rects = list(a.row_rects)
        if kind == "phone" and 0 in keep:
            body = [i for i in range(len(rects)) if i not in keep]
            pts = [(r[0] - sx, r[1] - sy, r[2] - sx, r[3] - sy) for i, r in enumerate(rects) if i not in chip]
            if body and not is_bubble(pts, snap):
                # a notification's name and message start at the same place: a badge on its photo (BuckMe's "b")
                # read into the message's line moved the message's start - and the photo placed from it - left
                nx, lh0 = rects[0][0], rects[0][3] - rects[0][1]
                for i in body:
                    if nx - 1.5 * lh0 < rects[i][0] < nx - 2:
                        rects[i] = (nx, *rects[i][1:])
        rows = [(x0 - sx, y0 - sy, x1 - sx, y1 - sy) for i, (x0, y0, x1, y1) in enumerate(rects)
                if i not in keep]
        if not rows:
            return None
        kept = {TOKEN.sub(" ", texts[i]).strip() for i in keep}
        en_blocks, tr_blocks = a.english.split("\n"), a.tr.split("\n")
        if len(en_blocks) == len(tr_blocks):
            pairs = [(e, t) for e, t in zip(en_blocks, tr_blocks)
                     if " ".join(TOKEN.sub(" ", e).split()) not in kept
                     and not TOKEN.sub(" ", e).strip().startswith(("→", "->"))]
        else:
            pairs = [(a.english.replace("\n", " "), a.tr.replace("\n", " "))]
        pairs = [(e, re.sub(r"\s*⟦(\d+)(?:\|[^⟧]*)?⟧", lambda m, e=e: m.group(0) if re.search(rf"⟦{m.group(1)}[|⟧]", e)
                            else "", t)) for e, t in pairs]
        en = " ".join(e for e, _ in pairs)
        tr = " ".join(t for _, t in pairs)
        photo = None
        if kind == "phone":
            # the sender's photo (its token stands first in the English): in the card's copy where it was, not in
            # the text
            first = re.match(r"\s*⟦(\d+)\|•⟧", a.english)
            if first:
                n = first.group(1)
                en = re.sub(rf"⟦{n}(?:\|[^⟧]*)?⟧\s*", "", en).strip()
                tr = re.sub(rf"⟦{n}(?:\|[^⟧]*)?⟧\s*", "", tr).strip()
            allr = [(x0 - sx, y0 - sy, x1 - sx, y1 - sy) for i, (x0, y0, x1, y1) in enumerate(rects)
                    if i not in chip]
            where, lh = photo_area(allr, snap)
            photo = phone.blob_box(snap, where, 0.9 * lh, 3.4 * lh)
            if photo is None and is_bubble(allr):
                # not found by its colours this time (a dark icon on the dark card): the small picture's place is
                # known - by the name, where the message's lines start
                name = min(allr, key=lambda r: r[1])
                left = min(r[0] for r in allr if r is not name)
                d = int(min(1.1 * (name[3] - name[1]), name[0] - left - 4))
                if d > 8:
                    photo = (int(left), int((name[1] + name[3]) / 2 - d / 2), d, d)
            lead = re.match(r"\s*⟦(\d+)\|•⟧", en)
            if lead and not is_bubble(allr, snap):
                # that badge read as a picture in front of the message: it is copied with the photo
                n = lead.group(1)
                en = re.sub(rf"⟦{n}(?:\|[^⟧]*)?⟧\s*", "", en).strip()
                tr = re.sub(rf"⟦{n}(?:\|[^⟧]*)?⟧\s*", "", tr).strip()
        if not en or not tr:
            return None
        size = self._letter_size(kind, a, rects, snap, sx, sy, keep)
        # the button icons ("⟦1⟧") drawn in the Turkish as they were in the English
        icons = {}
        for n, png in (a.icons or {}).items():
            pic = cv2.imdecode(np.frombuffer(base64.b64decode(png), np.uint8), cv2.IMREAD_UNCHANGED) if png else None
            if pic is not None and pic.ndim == 3 and pic.shape[2] == 4:
                icons[n] = pic
        # left_room: a message notification's sender picture stands left of its texts
        # plain: a box of the card's colour; of the picture only the sender's name and photo are taken over (the
        # scene seen through the game's see-through card stays out)
        card = {"blocks": [{"kind": "body", "text": en, "rows": rows}], "icons": icons, "left_room": 2.6,
                "plain": True, "pictures": [photo] if photo else [], "size": size}
        fw = self._size[0]
        if kind == "phone" and 0.775 * fw <= min(r[0] for r in rects) <= 0.95 * fw:
            # GTA 6's cards at the bottom right end at 98.2 % of the width: a notification (a call, a delivery)
            # starts at 77.7 %; a message bubble is as wide as its text (a short message: a narrow bubble) - the
            # copy as wide, the Turkish written as wide as its English could go
            fh = self._size[1]
            if is_bubble(allr, snap) and light_card(allr, snap):
                card["edges"] = (min(r[0] for r in allr) - 0.008 * fw, 0.982 * fw - sx)
                # a bubble's app icon at the right end of the name's line (BuckMe's)
                first = min(allr, key=lambda r: r[1])
                app = phone.blob_box(snap, (card["edges"][1] - 2.6 * lh, first[1] - 0.8 * lh, card["edges"][1],
                                            first[3] + 0.8 * lh), 0.9 * lh, 3.4 * lh)
                if app:
                    card["pictures"].append(app)
            elif is_bubble(allr, snap):
                # an app's notification (RydeMe): its small icon by its name (found by its colours), the card of the
                # notifications' fixed width
                card["edges"] = (0.777 * fw - sx, 0.982 * fw - sx)
            else:
                card["edges"] = (0.777 * fw - sx, 0.982 * fw - sx)
                # the notification's photo (every one has one: a contact, an app, a call's green phone): a
                # circle of a fixed size just left of the texts, in the middle of them (found by its colours it
                # came out too small - a dark photo on the dark card -, not at all, or grown together with a
                # call's badge or the pavement behind the card)
                d = 0.0593 * fh
                x1 = min(r[0] for r in allr) - 0.0093 * fh
                cy = (min(r[1] for r in allr) + max(r[3] for r in allr)) / 2
                photo = (int(round(x1 - d)), int(round(cy - d / 2)), int(round(d)), int(round(d)))
                card["pictures"] = [photo]
                badge = phone.badge_box(snap, photo)
                if badge:
                    card["pictures"].append(badge)
        named = [rects[i] for i in sorted(keep) if i not in chip]
        if named:
            # the sender's name (and its picture beside it) belong to the card: a copy of the card has them too
            card["title"] = (min(r[0] for r in named) - sx, min(r[1] for r in named) - sy,
                             max(r[2] for r in named) - sx, max(r[3] for r in named) - sy)
            if kind == "phone" and card.get("edges") and is_bubble(allr, snap):
                # the name's whole line is copied, to the bubble's edge: the read ticks of a sent message too (the
                # letters' colour still from the name alone: an app's blue icon on that line made the name pale)
                card["title_to"] = int(card["edges"][1] - 0.4 * lh)
        avoid = None
        if kind == "objective":
            # the objective's copy must not cover the subtitles over it
            fw, fh = self._size
            rx, ry, rw, rh = self.cfg.get("roi_builtin") or self.cfg.get("roi") or [0, 0, 0, 0]
            avoid = (rx * fw - sx, ry * fh - sy, (rx + rw) * fw - sx, (ry + rh) * fh - sy)
        got = gamemap.paint_card(snap, card, {en: tr}, self.game_style(kind), self.game_position(kind),
                                 bounds=(-sy, self._size[1] - sy), avoid=avoid)
        if got is None:
            return None
        x, y, pic = got
        return sx + x, sy + y, pic

    def _letter_size(self, kind, a, rects, snap, sx, sy, keep):
        """The font size (px) at which the chosen font writes the English lines as wide as the game wrote them, or
        None: the Turkish letters then look as big as the English ones. Lines with a picture in them only when there
        is no other."""
        fnt = self.game_style(kind).font(100, "regular")
        plain = [i for i in range(len(rects)) if i not in keep and len(a.row_texts[i]) >= 8
                 and not (a.row_icons[i] if i < len(a.row_icons) else True)]
        use = plain or [i for i in range(len(rects)) if i not in keep and len(a.row_texts[i]) >= 8]
        got = []
        for i, (rect, text) in enumerate(zip(rects, a.row_texts)):
            if i not in use:
                continue
            r = (rect[0] - sx, rect[1] - sy, rect[2] - sx, rect[3] - sy)
            tight = paint.tight(snap, r, paint.background(snap, r))
            width = fnt.getlength(text)
            if width > 0 and tight[2] > tight[0]:
                got.append(100 * (tight[2] - tight[0]) / width)
        return float(statistics.median(got)) if got else None

    def _send(self):
        w, h = self._size
        boxes = []
        map_view = None
        pictures = self.pictures_ok()
        # place "game": the Turkish painted the game's way (once per text; ~0.2 s, so not while holding the lock)
        for kind, a in self._areas.items():
            if (pictures and a.english and a.tr and a.patch is None
                    and self.area(kind).get("place") == "game"):
                try:
                    a.patch = self._game_patch(kind, a) or False
                except Exception:  # noqa: BLE001 - shown as a box instead
                    a.patch = False
        with self._lock:
            for kind, a in self._areas.items():
                place = self.area(kind).get("place")
                if not (a.english and a.tr and a.rect) or place == "subtitle":
                    continue
                mx, my = a.moved_by
                if place == "game" and a.patch and pictures:
                    px, py, pic = a.patch
                    boxes.append(paint.tv_box(kind, px + mx, py + my, pic, w, h))
                    continue
                pitch = statistics.median(a.pitches) if a.pitches else None
                rect = (a.rect[0] + mx, a.rect[1] + my, a.rect[2] + mx, a.rect[3] + my)
                boxes.append(self._box(kind, rect, a.rows, a.tr, a.icons, w, h, pitch, a.xh))
            phone_tr = self._phone_box["tr"] if self._phone_box is not None else ""
            if self._phone_box is not None:
                boxes.extend(self._phone_box["boxes"])
            if self._map_box is not None:
                boxes.extend(self._map_box["boxes"])
                map_view = self._map_box
        key = json.dumps(boxes, sort_keys=True)
        if key == self._sent:
            return
        self._sent = key
        self.server.send({"type": "regions", "boxes": boxes})
        self._watch_sent(boxes, phone_tr)
        phone_logged = False
        for b in boxes:
            if b["id"] == "gta_map":
                self._log("gta_map", en=map_view["en"], tr=map_view["tr"],
                          box=[round(b[k], 4) for k in ("x", "y", "w", "h")])
                continue
            if b["id"].startswith("gta_phone"):
                if not phone_logged:
                    phone_logged = True
                    if b.get("img"):
                        self._log("gta_phone", en=self._phone["english"], tr=phone_tr, on_phone=True,
                                  box=[round(b[k], 4) for k in ("x", "y", "w", "h")],
                                  patches=len(self._phone.get("patches") or []))
                    else:
                        self._log("gta_phone", en=self._phone["english"], tr=phone_tr,
                                  bubbles=[[round(x["y"], 4), x["bg"], x["tr"][:40]] for x in boxes
                                           if x["id"].startswith("gta_phone")])
                continue
            a = self._areas[b["id"]]
            self._log(b["id"], en=a.english, tr=a.tr or b["tr"], rows=b["lines"], scale=b["scale"],
                      game=bool(b.get("img")),
                      box=[round(b[k], 4) for k in ("x", "y", "w", "h")],
                      pitch=round(statistics.median(a.pitches), 1) if a.pitches else None)

    def _watch_sent(self, boxes, phone_tr):
        watch = getattr(self, "watch", None)
        if watch is None:
            return
        info, snaps = {}, {}
        for kind, a in self._areas.items():
            if a.english:
                info[kind] = {"en": a.english, "tr": a.tr or "", "via": (self.last.get(kind) or {}).get("via", "")}
                if a.snap is not None:
                    snaps[kind] = a.snap
        if self._phone_box is not None:
            info["gta_phone"] = {"en": self._phone.get("english", ""), "tr": phone_tr,
                                 "via": (self.last.get("gta_phone") or {}).get("via", "")}
            if self._phone.get("corners") is not None:
                info["gta_phone"]["corners"] = np.round(np.asarray(self._phone["corners"], float), 1).tolist()
        try:
            watch.sent(boxes, info, snaps)
        except Exception:  # noqa: BLE001 - the watcher never stops the TV
            pass

    def _log(self, kind, **info):
        """With the debug log on: what the areas showed / skipped, in logs/regions-<day>.jsonl."""
        if info.get("skip") and getattr(self, "watch", None) is not None:
            self.watch.skipped(kind, info["skip"], info.get("en", ""))
        if not self.cfg.get("debug_log", True):
            return
        try:
            path = ROOT / "logs" / f"regions-{time.strftime('%Y%m%d')}.jsonl"
            path.parent.mkdir(exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.strftime("%H:%M:%S"), "kind": kind, **info}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ---- cache ----

    def _load_cache(self):
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_cache(self):
        try:
            if len(self._cache) > 2000:
                self._cache = dict(list(self._cache.items())[-1500:])
            CACHE_FILE.write_text(json.dumps(self._cache, ensure_ascii=False, indent=0), encoding="utf-8")
        except OSError:
            pass


def _sample_icon(label, round_):
    """A drawn button icon for the preview."""
    s = 64
    img = np.zeros((s, s + (0 if round_ else 12), 4), np.uint8)
    if round_:
        cv2.circle(img, (s // 2, s // 2), s // 2 - 2, (245, 245, 245, 255), -1, cv2.LINE_AA)
    else:
        cv2.rectangle(img, (2, 6), (img.shape[1] - 3, s - 7), (245, 245, 245, 255), -1, cv2.LINE_AA)
    size = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.9, 2)[0]
    org = ((img.shape[1] - size[0]) // 2, (s + size[1]) // 2)
    cv2.putText(img, label, org, cv2.FONT_HERSHEY_SIMPLEX, 0.9, (30, 30, 30, 255), 2, cv2.LINE_AA)
    ok, data = cv2.imencode(".png", img)
    return base64.b64encode(data.tobytes()).decode("ascii")
