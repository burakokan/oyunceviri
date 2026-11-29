"""GTA 6's map: the card a place shows when the cursor is on its blip (a shop's, a garage's, a bank's, a mission's
description) in Turkish, painted over the English the card's own way (its colour, its white letters, about its size).

The map is told by its button hints in the bottom right corner ("RECENTER", "SET DESTINATION": there with the tab bar
and with the mission list open), or by the pause menu's pink MAP tab. While the map is open, the picture is read when
it has stopped changing (the cursor stopped): the whole picture is searched for text and the card is found among it:
a title in capitals with lines of sentences under it, lined up on the same left edge. The title (the place's name)
stays; the description, a line like "$ No collectibles to sell" or "Jason only", and the labels in capitals inside the
card ("FEATURES", "SECURITY  LOW", "TAKE VALUE", "INVITE JASON") are translated. Map labels ("Key Lento", "Sunbelt
Hwy"), the button hints, the money and the mission list on the left are left alone.
"""
import re

import cv2
import numpy as np

from . import paint

BAR = 0.09              # the tab bar's height (share of the picture)
MIN_SCORE = 0.8
TAB_BAND = 0.12         # the tab bar's words stand in this top share of the picture
HINTS = (0.80, 0.64, 0.99, 0.995)     # x0, y0, x1, y1: where the map's button hints stand
# The map's button hints, read a little wrong at times ("REGENTER", "ADD MAR"): only the map has the first ones;
# "SET DESTINATION" is also under the phone's chat with a place in it, so it counts only next to one of them
_MAP_ONLY = (re.compile(r"R.C.NTER|ECENTER|CENTER"), re.compile(r"ADDMAR|MARKER"), re.compile(r"[23]DVIEW"))
_MAP_TOO = (re.compile(r"DESTIN"), re.compile(r"CLOSEMENU|CLOSE"))
_LOWER = re.compile(r"[a-z]")
_TOKENS = re.compile(r"⟦\d+(?:\|[^⟧]*)?⟧")
_DIGIT = re.compile(r"\d")
_VALUE = re.compile(r"^[\d.,\s$-]+[A-Z ]*$")
_DISTANCE = re.compile(r"^\d+(?:[.,]\d+)?\s*(?:km|m|ft|mi|yd)$", re.I)
_LETTERS = re.compile(r"[A-Za-z]")
# The card's labels, as the game's Turkish edition would print them (a word alone is often mistranslated: "TAKE VALUE")
LABELS = {
    "FEATURES": "ÖZELLİKLER", "SECURITY": "GÜVENLİK", "LOW": "DÜŞÜK", "MEDIUM": "ORTA", "HIGH": "YÜKSEK",
    "VERY HIGH": "ÇOK YÜKSEK", "NONE": "YOK", "TAKE VALUE": "GANİMET", "CASH DRAWER": "KASA ÇEKMECESİ",
    "SAFE": "KASA", "VAULT": "KASA DAİRESİ", "MEMBERSHIP": "ÜYELİK", "STYLE": "TARZ", "SOUVENIR": "HEDİYELİK",
    "INVITE JASON": "JASON'I DAVET ET", "INVITE LUCIA": "LUCIA'YI DAVET ET", "JASON ONLY": "Sadece Jason",
    "LUCIA ONLY": "Sadece Lucia", "FOOD": "YEMEK", "DRINKS": "İÇECEK", "CLOTHING": "GİYİM", "NEW SCHOOL": "YENİ AKIM",
    "OLD SCHOOL": "ESKİ OKUL", "OPEN": "AÇIK", "CLOSED": "KAPALI", "OWNED": "SENİN", "FOR SALE": "SATILIK",
}


def label(text):
    """A card label the game uses often -> its Turkish, or None."""
    return LABELS.get(" ".join(text.upper().split()))


def _pink(bgr):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return (hsv[..., 0] >= 150) & (hsv[..., 0] <= 175) & (hsv[..., 1] > 70) & (hsv[..., 2] > 150)


def pink_tab(frame):
    """Where a pink word stands in the top band (the pause menu's chosen tab) -> (x0, y0, x1, y1) or None (~1 ms)."""
    h, w = frame.shape[:2]
    x0 = int(0.2 * w)
    pink = _pink(frame[:int(TAB_BAND * h), x0:int(0.85 * w)]).astype(np.uint8)
    if int(pink.sum()) < 40:
        return None
    # the letters of one word joined into one patch
    joined = cv2.dilate(pink, np.ones((5, 15), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(joined)
    if n < 2:
        return None
    k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    bx, by, bw, bh = stats[k, :4]
    if bh < 0.015 * h or bw < bh or bw > 8 * bh:
        return None
    m = int(0.25 * bh)
    return max(0, x0 + bx - m), max(0, by - m), min(w, x0 + bx + bw + m), min(h, by + bh + m)


def hints_crop(frame):
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = HINTS
    return frame[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def hints_maybe(frame):
    """Light letters in the bottom right corner, like the map's button hints (~1 ms): worth reading."""
    crop = hints_crop(frame)[::2, ::2]
    light = (crop.min(axis=2) > 200).mean()
    return 0.01 < float(light) < 0.25


class MapReader:
    """Text search + reading for the map (the subtitle and area readers' models, a smaller search picture)."""

    def __init__(self):
        from rapidocr import ModelType, RapidOCR
        base = {"Global.log_level": "error", "EngineConfig.onnxruntime.intra_op_num_threads": 2}
        self.det = RapidOCR(params={**base, "Det.limit_side_len": 960, "Det.limit_type": "max"})
        self.rec = RapidOCR(params={**base, "Rec.model_type": ModelType.SMALL})

    def lines(self, img, offset=(0, 0), skip=lambda rect: False, min_h=10, merge=True):
        """-> [{"rect": (x0, y0, x1, y1), "text"}] of the text lines found. skip(rect) and min_h leave pieces unread
        (reading is the slow part: ~30 ms a piece). merge: the pieces of one line (words parted by an icon: "cards 🃏
        doubloons 🪙 and") joined; far apart on the same row ("SECURITY ... LOW") they stay apart."""
        r = self.det(img, use_det=True, use_cls=False, use_rec=False)
        h, w = img.shape[:2]
        out, icons = [], []
        for q in (r.boxes if r.boxes is not None else []):
            x0, y0 = np.floor(q.min(0)).astype(int)
            x1, y1 = np.ceil(q.max(0)).astype(int)
            x0, y0, x1, y1 = max(0, x0 - 2), max(0, y0 - 2), min(w, x1 + 2), min(h, y1 + 2)
            if y1 - y0 >= min_h and x1 - x0 < 1.2 * (y1 - y0):
                # square: an icon ("🃏" after "cards"), kept to be put back in the Turkish
                icons.append((int(x0 + offset[0]), int(y0 + offset[1]), int(x1 + offset[0]), int(y1 + offset[1])))
                continue
            if y1 - y0 < min_h:
                continue                    # too small
            if skip((x0 + offset[0], y0 + offset[1], x1 + offset[0], y1 + offset[1])):
                continue
            pieces = _icon_split(img, (x0, y0, x1, y1))
            if pieces:
                # coloured icons inside white text ("cards 🃏 doubloons 🪙 and"): the words read on their own
                bg = paint.background(img, (x0, y0, x1, y1))
                for kind, (a0, a1) in pieces:
                    rect = (int(a0 + offset[0]), int(y0 + offset[1]), int(a1 + offset[0]), int(y1 + offset[1]))
                    if kind == "icon":
                        icons.append(rect)
                        continue
                    rr = self.rec(img[y0:y1, a0:a1], use_det=False, use_cls=False)
                    t = rr.txts[0].strip() if rr.txts and rr.scores[0] >= MIN_SCORE else ""
                    if len(_LETTERS.findall(t)) >= 2 and not _DISTANCE.match(t):     # words, not "$15,000"
                        out.append({"rect": rect, "text": t, "bg": bg})
                continue
            rr = self.rec(img[y0:y1, x0:x1], use_det=False, use_cls=False)
            if not rr.txts or rr.scores[0] < MIN_SCORE:
                continue
            text = rr.txts[0].strip()
            if len(_LETTERS.findall(text)) < 2 or _DISTANCE.match(text):
                continue                    # no words, or a blip's distance ("3.30 km")
            out.append({"rect": (int(x0 + offset[0]), int(y0 + offset[1]), int(x1 + offset[0]), int(y1 + offset[1])),
                        "text": text, "bg": paint.background(img, (x0, y0, x1, y1))})
        if not merge:
            return out
        out.sort(key=lambda ln: ln["rect"][0])
        merged = []
        for ln in out:
            x0, y0, x1, y1 = ln["rect"]
            for m in merged:
                a0, b0, a1, b1 = m["rect"]
                lh = min(y1 - y0, b1 - b0)
                # on the same background too: a map label next to the card is not a part of its line
                if (abs((y0 + y1) / 2 - (b0 + b1) / 2) < 0.4 * lh and -0.2 * lh <= x0 - a1 <= 2.6 * lh
                        and float(np.abs(ln["bg"] - m["bg"]).max()) < 30 and _caps(ln["text"]) == _caps(m["text"])
                        and bool(_DIGIT.search(ln["text"])) == bool(_DIGIT.search(m["text"]))
                        and _plain_between(img, offset, (a1, max(b0, y0), x0, min(b1, y1)), m["bg"], icons)):
                    m["rect"] = (a0, min(b0, y0), x1, max(b1, y1))
                    m["parts"].append((x0, ln["text"]))
                    break
            else:
                merged.append(dict(ln, parts=[(x0, ln["text"])]))
        # the icons on a line (between its words, or right after its end): "⟦n|•⟧" where they stand
        n = 0
        for m in merged:
            a0, b0, a1, b1 = m["rect"]
            lh = b1 - b0
            m["icons"] = {}
            for ic in icons:
                cx, cy = (ic[0] + ic[2]) / 2, (ic[1] + ic[3]) / 2
                if abs(cy - (b0 + b1) / 2) < 0.4 * lh and a0 - 1.6 * lh <= cx <= a1 + 1.6 * lh and \
                        ic[3] - ic[1] <= 1.6 * lh:
                    n += 1
                    m["icons"][str(n)] = ic
                    m["parts"].append((ic[0], f"⟦{n}|•⟧"))
                    m["rect"] = (min(m["rect"][0], ic[0]), m["rect"][1], max(m["rect"][2], ic[2]), m["rect"][3])
            m["text"] = " ".join(t for _, t in sorted(m["parts"]))
        return merged


def _plain_between(img, offset, gap, bg, icons):
    """The space between two pieces of a line is the card's plain colour (or holds an icon): they are one line, not a
    label on the map next to the card ("3.30 km" beside "Help Dre'Quan...")."""
    x0, y0, x1, y1 = (int(v) for v in gap)
    if x1 - x0 < 4 or any(min(x1, i[2]) > max(x0, i[0]) for i in icons):
        return True
    crop = img[max(0, y0 - offset[1]):max(0, y1 - offset[1]), max(0, x0 - offset[0]):max(0, x1 - offset[0])]
    if crop.size == 0:
        return True
    far = np.abs(crop.astype(np.float32) - np.asarray(bg, np.float32)).max(axis=2) > 40
    return float(far.mean()) < 0.15


def _icon_split(img, box):
    """A box of text with pictures in it ("cards 🃏 doubloons 🪙 and") -> [("text" | "icon", (x0, x1))] left to right,
    or None when it has none. A picture is what is off the card's colour and the letters' colour (a coloured word
    alone, "LOW", is text; a see-through card's own tint over the map is not a picture)."""
    x0, y0, x1, y1 = box
    bh = y1 - y0
    bg = paint.background(img, box)
    ink = paint.ink(img, paint.tight(img, box, bg), bg)
    pics = paint.graphics(img, box, bg, ink, bh)
    if not pics:
        return None
    out, at = [], x0
    for g in pics:
        a, b = max(x0, g[0] - 3), min(x1, g[2] + 3)
        if a - at >= 0.6 * bh:
            out.append(("text", (at, a)))
        out.append(("icon", (a, b)))
        at = b
    if x1 - at >= 0.6 * bh:
        out.append(("text", (at, x1)))
    return out


def is_map(reader, frame, cache=None):
    """GTA 6's map is open: its button hints read RECENTER / SET DESTINATION, or the pink (chosen) tab of the pause
    menu reads MAP. cache: a dict kept by the caller, so an unchanged corner is not read again."""
    box = pink_tab(frame)
    if box is not None:
        x0, y0, x1, y1 = box
        r = reader.rec(frame[y0:y1, x0:x1], use_det=False, use_cls=False)
        if r.txts and re.sub(r"[^A-Z]", "", r.txts[0].upper()) == "MAP":
            return True
    if not hints_maybe(frame):
        return False
    crop = hints_crop(frame)
    sig = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    if cache is not None and cache.get("sig") is not None and float(np.abs(sig - cache["sig"]).mean()) < 3:
        return cache["map"]
    words = re.sub(r"[^A-Z0-9]", "", " ".join(ln["text"] for ln in reader.lines(crop, merge=False)).upper())
    only = sum(bool(p.search(words)) for p in _MAP_ONLY)
    found = only >= 2 or (only == 1 and any(p.search(words) for p in _MAP_TOO))
    if cache is not None:
        cache.update(sig=sig, map=found)
    return found


def _caps(text):
    letters = _LETTERS.findall(_TOKENS.sub("", text))
    return len(letters) >= 2 and not _LOWER.search(text)


def _sentence(text):
    """A line of a description: a word in lower case after the first ("Nautical-themed souvenir"), or an end mark
    (not a map label like "Key Lento" or "Sunbelt Hwy": names, every word capitalised)."""
    words = text.split()
    return bool(_LOWER.search(text)) and (any(w[:1].islower() for w in words[1:])
                                          or text.rstrip().endswith((".", "!", "?", ",")))


def clean(text):
    """An icon read as a letter or a mark in front of the words ("J Jason only", "$ No collectibles") left out."""
    words = text.split()
    while len(words) > 1 and len(words[0]) == 1 and words[0] not in ("A", "I", "a") and words[1][:1].isalpha():
        words = words[1:]
    return " ".join(words)


def _tab_bar(reader, frame):
    """The pause menu's tab bar is on top ("JASON & LUCIA  MAP  BRIEF  PROGRESS"): the map without its mission list."""
    if pink_tab(frame) is not None:
        return True
    h, w = frame.shape[:2]
    x0 = int(0.3 * w)
    words = " ".join(ln["text"] for ln in reader.lines(frame[:int(BAR * h), x0:int(0.75 * w)], (x0, 0), merge=False))
    words = re.sub(r"[^A-Z]", "", words.upper())
    return any(t in words for t in ("BRIEF", "PROGRESS", "JASON", "LUCIA"))


def find_card(reader, frame):
    """The place card on the map -> {"title": rect, "blocks": [{"kind": "body" | "sub" | "tag", "text", "rows"}]} or
    None. body: the description (its lines as one text); sub: another sentence line in the card ("$ No collectibles
    to sell", "Jason only"); tag: a label in capitals ("FEATURES", "LOW", "INVITE JASON")."""
    h, w = frame.shape[:2]
    top = int(BAR * h)

    # The map with its mission list open (no tab bar on top): the list on the left ("STORY", "Heist Planning",
    # "Prepping the Explosives") is not a card; the card stands right of it
    listing = not _tab_bar(reader, frame)
    left = (0.3 if listing else 0.07) * w

    def ignored(r):
        # the button hints (bottom right), the money (top right), the icon column and the mission list (left)
        x0, y0, x1, y1 = r
        return (x0 > 0.8 * w and y0 > 0.6 * h) or (x0 > 0.85 * w and y1 < 0.25 * h) or x1 < 0.07 * w or \
            (listing and x0 < left)

    lines = reader.lines(frame[top:], (0, top), ignored, min_h=int(0.024 * h))
    lines.sort(key=lambda ln: (ln["rect"][1], ln["rect"][0]))
    # paragraphs: sentence lines on the same left edge, one under the other; a line follows another only when that
    # one is full (a short "Jason only" over the description is a line of its own)
    paras = []
    for ln in lines:
        text = ln["text"].lstrip()
        price = text.startswith(("$", "⟦"))   # "$ No collectibles to sell" (icon first): a line of its own
        go_on = text[:1].islower()          # "cards doubloons and": the rest of the line above
        if not (_sentence(text) or price or (go_on and len(_LETTERS.findall(text)) >= 3)):
            continue
        x0, y0, x1, y1 = ln["rect"]
        lh = y1 - y0
        for p in paras:
            px0, py0, px1, py1 = p["rows"][-1]
            full = px1 - px0 >= 0.6 * max(px1 - px0, x1 - x0)
            # the lines of one text follow each other closely (a list's rows stand further apart)
            close = y0 - py0 <= 1.4 * max(lh, py1 - py0)
            if (abs(px0 - x0) <= 0.6 * lh and -0.4 * lh <= y0 - py1 <= 0.8 * lh and close and (full or go_on)
                    and not price and not p["price"]):
                p["rows"].append(ln["rect"])
                p["texts"].append(ln["text"])
                p["bgs"].append(ln["bg"])
                break
        else:
            if go_on and not _sentence(text):
                continue                    # the rest of a line that is not here
            paras.append({"rows": [ln["rect"]], "texts": [ln["text"]], "price": price, "bgs": [ln["bg"]]})
    for p in paras:
        x0, y0, x1, y1 = p["rows"][0]
        lh = y1 - y0
        # the title: capitals over it (a line or two up), its left edge near
        p["title"] = None
        for ln in lines:
            a0, b0, a1, b1 = ln["rect"]
            if _caps(ln["text"]) and 0 <= y0 - b1 <= 3.2 * lh and abs(a0 - x0) <= 3.5 * lh and a1 > x0:
                p["title"], p["title_text"] = ln["rect"], ln["text"]
    # a card always has its title in capitals over the description ("LEROY'S", "MEET DRE'QUAN"): sentences without
    # one are something else on the screen (a list's description, a help box), not translated as a card
    bodies = [p for p in paras if not p["price"] and p["title"] is not None]
    if not bodies:
        return None
    body = max(bodies, key=lambda p: sum(r[2] - r[0] for r in p["rows"]))
    lh = float(np.median([r[3] - r[1] for r in body["rows"]]))
    title = body["title"]
    # the card: from the title (or the description) down while the lines keep coming, within its width
    cx0 = min([r[0] for r in body["rows"]] + ([title[0]] if title else [])) - 2.5 * lh
    cx1 = max(r[2] for r in body["rows"]) + 8 * lh
    cy0 = title[3] if title else body["rows"][0][1] - 0.5 * lh
    blocks = [{"kind": "body", "text": clean(" ".join(t.strip() for t in body["texts"])), "rows": body["rows"]}]
    used = set(body["rows"])
    card_bg = np.median(body["bgs"], axis=0)
    last = cy0
    for ln in lines:
        a0, b0, a1, b1 = ln["rect"]
        if b0 < cy0 - 0.2 * lh or a0 < cx0 or a1 > cx1 or ln["rect"] == title:
            continue
        if float(np.abs(ln["bg"] - card_bg).max()) > 40:
            continue                    # on the map, not on the card ("INVITE JASON" under it, a place's name)
        if b0 - last > 2.6 * lh:
            break                       # below the card
        last = max(last, b1)
        if ln["rect"] in used:
            continue
        text = clean(ln["text"])
        # an icon in front ("$", "J"): it stays, the Turkish comes after it
        icon = text != ln["text"].strip() or text.startswith("$")
        if _VALUE.match(text.lstrip("$ ")):
            continue                    # a value with its level ("$234,000 HIGH"): left as it is
        if _caps(text) and len(text.split()) <= 4 and not _DIGIT.search(text):
            blocks.append({"kind": "tag", "text": text, "rows": [ln["rect"]], "icon": icon})
        elif len(_LETTERS.findall(_TOKENS.sub("", text))) >= 4 and (_sentence(text) or label(text)
                                                                     or text.startswith("$")):
            # "$ No collectibles to sell", "Jason only" (not a map label over the card: "Rialto Island")
            blocks.append({"kind": "sub", "text": text.lstrip("$ "), "rows": [ln["rect"]], "icon": icon})
    # the icons in the card's texts, cut out of the picture (see-through around them)
    icons = {}
    for ln in lines:
        for n, rect in (ln.get("icons") or {}).items():
            if any(f"⟦{n}|" in b["text"] for b in blocks):
                icons[n] = paint.icon_cut(frame, rect, ln["bg"])
    return {"title": title, "title_text": body.get("title_text", ""), "blocks": blocks, "icons": icons}


def _after_icon(frame, rect, bg, lh):
    """The text's box without the icon in front of it (the first mark, then a gap)."""
    x0, y0, x1, y1 = rect
    marks = np.abs(frame[y0:y1, x0:x1].astype(np.float32).mean(axis=2) - float(bg.mean())) > 45
    cols = np.flatnonzero(marks.any(axis=0))
    if len(cols) < 2:
        return rect
    gaps = np.flatnonzero(np.diff(cols) > 0.25 * lh)
    if len(gaps) == 0 or cols[gaps[0]] > 1.6 * lh:
        return rect
    return x0 + int(cols[gaps[0] + 1]) - 2, y0, x1, y1

def paint_card(frame, card, turkish, style=None, where="cover", bounds=None, avoid=None):
    """The card's texts in Turkish over the English -> (x, y, BGRA) in frame pixels, or None. The English letters are
    taken out of the picture (filled in from the card around them: the card is see-through, the map shows through
    it) and the Turkish is written there, in the card's letters' colour; the rest of the card stays the game's own.
    Icons in the text ("⟦n⟧", card["icons"]) are drawn back where the Turkish has them. style: paint.Style (size,
    font, colours, outline, icons). where: "cover" (over the English) or "below" / "above": a Turkish copy of the
    whole card under / over it, the English card left as it is. bounds: (top, bottom) of the screen in this
    picture's pixels when it is a cut-out of the frame (the copy may go outside the cut-out)."""
    style = style or paint.Style()
    icons = card.get("icons") or {}
    # A Turkish copy of the card keeps the English letters' size: a longer text takes more lines and the copy grows
    # taller (written over the card itself it has to fit the card: smaller letters there)
    grow = where in ("below", "above")
    h, w = frame.shape[:2]
    rects = [r for b in card["blocks"] for r in b["rows"]]
    lh = float(np.median([r[3] - r[1] for r in rects]))
    # the picture covers the card and a margin (a longer Turkish text may grow down a little)
    cx0, cy0 = max(0, int(min(r[0] for r in rects) - 2 * lh)), max(0, int(min(r[1] for r in rects) - lh))
    cx1, cy1 = min(w, int(max(r[2] for r in rects) + 4 * lh)), min(h, int(max(r[3] for r in rects) + 3 * lh))
    base = np.zeros((cy1 - cy0, cx1 - cx0, 4), np.uint8)
    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB).astype(np.float32)
    blocks = sorted(card["blocks"], key=lambda b: b["rows"][0][1])
    body_pitch = None
    for b in blocks:
        if b["kind"] == "body" and len(b["rows"]) >= 2:
            centres = [(r[1] + r[3]) / 2 for r in b["rows"]]
            body_pitch = (centres[-1] - centres[0]) / (len(b["rows"]) - 1)
    # the card's inner right edge: where its lines reach (a label on the right: "LOW"); the map under the
    # see-through card stops a walk along its colour too early. A card of a known size: its edge less a margin.
    inner = max(r[2] for r in rects)
    if card.get("edges"):
        inner = max(inner, card["edges"][1] - 0.9 * lh)
    texts = []
    ends = []                   # where the painted parts reach (the card's copy must hold them)
    erased = []                 # where the English that is translated stood
    for k, b in enumerate(blocks):
        tr = (turkish.get(b["text"]) or "").strip()
        if not tr or _key(tr) == _key(b["text"]):
            continue
        if not style.icons:
            tr = re.sub(r"\s*⟦\d+⟧\s*", " ", tr).strip()
        rows = b["rows"]
        rect = (min(r[0] for r in rows), min(r[1] for r in rows), max(r[2] for r in rows), max(r[3] for r in rows))
        bg = paint.background(frame, rect, pad=max(3, int(0.15 * lh)))
        if b.get("icon"):
            rect = _after_icon(frame, rect, bg, lh)
        tight = paint.tight(frame, rect, bg)
        fg = style.ink(paint.ink(frame, tight, bg))
        room = paint.room(frame, tight, bg, (cx0, cy0, cx1, cy1), lab=lab)
        pad = int(max(3, min(0.25 * lh, tight[0] - room[0], tight[1] - room[1])))
        tx0, ty0, tx1, ty1 = tight
        right_edge = False
        if b["kind"] == "tag":
            # capitals like the game's ("STİL"), as high as its; a tag on the card's right edge stays right-aligned
            tr = tr.replace("i", "İ").upper()
            right_edge = tx0 > (rect[0] + cx1) / 2 and tx0 > min(r[0] for r in rects) + 3 * lh
            width = (tx1 - room[0] - pad) if right_edge else (room[2] - pad - tx0)
            cap = (ty1 - ty0) * style.scale
            fnt = style.font(cap / paint.CAP_EM, "condensed")
            while fnt.getlength(tr) > max(width, tx1 - tx0) and fnt.size > 0.6 * cap / paint.CAP_EM:
                fnt = style.font(fnt.size * 0.94, "condensed")
            lines, p = [tr], cap / paint.CAP_EM * 1.2
            asc = fnt.getbbox("H")[1]
            top = ty0 - asc - (p - sum(fnt.getmetrics())) / 2       # the capitals' tops where the English ones were
            weight = "condensed"
        else:
            # the English small letters' height, line by line: the Turkish ones never bigger
            heights = [v for v in (paint.x_height(frame, paint.tight(frame, r, bg), bg) for r in rows) if v]
            xh = float(np.median(heights)) if heights else None
            if len(rows) >= 2:
                centres = [(r[1] + r[3]) / 2 for r in rows]
                pitch = (centres[-1] - centres[0]) / (len(rows) - 1)
            elif b["kind"] == "sub" and body_pitch:
                pitch = body_pitch      # a line like the description's lines: their size
            elif xh:
                pitch = xh / paint.X_EM * paint.LINE_EM     # the Turkish small letters as high as the English
            else:
                pitch = 1.45 * (ty1 - ty0)
            if xh:
                pitch = min(pitch, xh / paint.X_EM * paint.LINE_EM * 1.12)
            nxt = blocks[k + 1]["rows"][0][1] - 0.3 * lh if k + 1 < len(blocks) else cy1
            width = max(tx1 - tx0, room[2] - pad - tx0, inner - tx0)
            height = max(ty1 - ty0, min(room[3], nxt) - pad - ty0, 0.85 * len(rows) * pitch)
            if grow and card.get("plain") and (card.get("size") or xh):
                # a message's copy: the Turkish letters as big as the English ones - the size at which the English
                # lines come out as wide as the game wrote them (else their small letters' height); the lines as far
                # apart as the English ones or as the letters need
                size = (card.get("size") or xh / paint.X_EM) * style.scale
                fnt = style.font(size, "regular")
                p = max(pitch * style.scale, 1.18 * size) if len(rows) >= 2 else 1.25 * size
                lines, fits = paint.wrap(tr, fnt, max(tx1 - tx0, inner - tx0), icons), True
            elif grow:
                # as wide as the English lines go (the copy keeps the card's width and grows taller)
                fnt, lines, p, fits = paint.layout(tr, max(tx1 - tx0, inner - tx0), 10 ** 6, pitch * style.scale,
                                                  "regular", 1.0, style, icons)
            else:
                fnt, lines, p, fits = paint.layout(tr, width, height, pitch * style.scale, "regular",
                                                  style.min_share, style, icons)
            if not fits:
                keep = max(1, int((height + 0.35 * p) // p))
                if keep < len(lines):
                    lines = lines[:keep]
                    lines[-1] = lines[-1].rstrip(" ,.") + "…"
            # from where the English starts (its first line's letters where the Turkish first line's are)
            top = ty0 - (p - (ty1 - ty0) / len(rows)) / 2
            weight = "regular"
        text_w = max(paint.text_len(fnt, line, icons) for line in lines)
        text_x = tx1 - text_w if right_edge else tx0
        ends.append((text_x, top, text_x + text_w, top + len(lines) * p))
        # the English letters out (a little around them, so a slightly shifted TV picture shows none of them)
        e0, e1 = (tx0 - 1 if b.get("icon") else max(cx0, tx0 - pad)), min(cx1, tx1 + pad)
        f0, f1 = max(cy0, ty0 - pad), min(cy1, ty1 + pad)
        erased.append((e0, f0, e1, f1))
        past = int(min(cy1, top + len(lines) * p + pad))
        if not grow and past > f1:
            # written in place and longer than the English: the card goes on under it in its own colour
            region = base[f1 - cy0:past - cy0, e0 - cx0:e1 - cx0]
            ext = paint.fill_rect(frame, (e0, f1, e1, past), style.fill(bg)[0], 235)
            region[...] = np.where(region[..., 3:4] > 0, region, ext)
        chosen, alpha = style.fill(bg)
        # the English letters always out; the chosen colour laid over that at its opacity
        patch = paint.erase(frame, (e0, f0, e1, f1), bg)
        if style.bg is not None:
            k = alpha / 255
            patch[..., :3] = np.clip(patch[..., :3] * (1 - k) + np.asarray(chosen) * k, 0, 255).astype(np.uint8)
        region = base[f0 - cy0:f1 - cy0, e0 - cx0:e1 - cx0]
        # laid over what is there already ("over", with straight colours: no dark seams at the faded borders)
        a = patch[..., 3:4].astype(np.float32) / 255
        r = region[..., 3:4].astype(np.float32) / 255
        out_a = a + r * (1 - a)
        colour = (patch[..., :3] * a + region[..., :3] * r * (1 - a)) / np.maximum(out_a, 1e-3)
        region[..., :3] = np.clip(colour, 0, 255).astype(np.uint8)
        region[..., 3] = (out_a[..., 0] * 255).astype(np.uint8)
        ink_ = tuple(int(v) for v in np.clip(fg[::-1], 0, 255)) + (255,)
        # (and where the English of this text ended: a copy that grows makes room under it)
        texts.append((text_x - cx0, top - cy0, lines, fnt.size, weight, p, ink_, fg, rect[3]))
    if not texts:
        return None
    s = paint.SUPER
    rgba = cv2.cvtColor(base, cv2.COLOR_BGRA2RGBA)
    img = paint.Image.fromarray(cv2.resize(rgba, (rgba.shape[1] * s, rgba.shape[0] * s),
                                           interpolation=cv2.INTER_LINEAR))
    draw = paint.ImageDraw.Draw(img)
    if grow:
        got = _card_copy(frame, card, texts, erased, (cx0, cy0), ends, lh, where, bounds, style, icons, avoid)
        if got is not None:
            return got
        # no room for the copy on either side: the Turkish over the card itself, fitted to it
        return paint_card(frame, card, turkish, style, "cover", bounds, avoid)
    for x, y, lines, size, weight, p, ink_, fg, _ in texts:
        big = style.font(size * s, weight)
        paint.draw_text(draw, x * s, y * s, lines, big, p * s, ink_, icons=icons, img=img,
                        stroke=style.stroke(fg, big.size))
    return paint.cut(cx0, cy0, paint.shrink(img))


def _card_copy(frame, card, texts, erased, origin, ends, lh, where, bounds=None, style=None, icons=None,
               avoid=None):
    """A Turkish copy of the card, under or over the English card -> (x, y, BGRA). Not a cut-out of the picture (the
    map under a see-through card would show twice): a clean card in the card's colour, a little see-through like the
    game's, with only the card's own drawings taken over (its title, numbers, icons, a sender's picture: whatever stands
    out clearly from the card's colour) and the Turkish written where the English is. Rounded corners; where there is
    no room, it goes to the other side."""
    style = style or paint.Style()
    h, w = frame.shape[:2]
    cx0, cy0 = origin
    rows = [r for b in card["blocks"] for r in b["rows"]]
    rects = rows + ([card["title"]] if card.get("title") else [])
    # The card is a rectangle a little bigger than its texts. Its left and right edges: walked out from the texts
    # along the card's colour until it changes (the card's edge); a notification's card reaches further left, where
    # its sender's picture stands (card["left_room"]). Over and under the texts: the card's margins.
    card_bg = np.median([paint.background(frame, r, pad=3) for r in rows], axis=0).astype(np.float32)
    ux0, uy0 = min(r[0] for r in rects), min(r[1] for r in rects)
    ux1, uy1 = max([r[2] for r in rects] + [e[2] for e in ends]), max(r[3] for r in rects)
    body = max((b for b in card["blocks"] if b["kind"] != "tag"), key=lambda b: len(b["rows"]),
               default=card["blocks"][0])
    brect = (min(r[0] for r in body["rows"]), min(r[1] for r in body["rows"]), max(r[2] for r in body["rows"]),
             max(r[3] for r in body["rows"]))
    reach = paint.room(frame, paint.tight(frame, brect, card_bg), card_bg,
                       (max(0, int(ux0 - 2.6 * lh)), 0, min(w, int(ux1 + 3 * lh)), h))
    if card.get("left_room"):
        x0 = ux0 - card["left_room"] * lh
    else:
        x0 = min(ux0 - 0.2 * lh, reach[0])
    x1 = max(ux1 + 0.2 * lh, reach[2])
    if card.get("edges"):
        x0, x1 = card["edges"]          # a card of a known size (a dark card on a dark scene: no edge to walk to)
    y0, y1 = uy0 - 0.7 * lh, uy1 + 0.5 * lh
    x0, y0, x1, y1 = (int(round(v)) for v in (x0, y0, x1, y1))
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
    ch, cw = y1 - y0, x1 - x0
    # the card's own drawings: what stands out clearly from its colour (its title, an icon, a sender's picture)
    region = frame[y0:y1, x0:x1].astype(np.float32)
    own = np.clip((np.abs(region - card_bg).max(axis=2) - 55) * 8, 0, 255)
    if card.get("plain"):
        own = _plain_own(frame, card, card_bg, region, (x0, y0, x1, y1))
    for e0, f0, e1, f1 in erased:       # the English that is translated: left out
        own[max(0, f0 - y0):max(0, f1 - y0), max(0, e0 - x0):max(0, e1 - x0)] = 0
    k = own[..., None] / 255
    copy = np.zeros((ch, cw, 4), np.uint8)
    copy[..., :3] = np.clip(region * k + card_bg * (1 - k), 0, 255).astype(np.uint8)
    copy[..., 3] = 255          # a box of its own: nothing of the map or scene behind shows through
    # A Turkish text longer than its English: rows of the card's colour put in under that text (whatever is under
    # it on the card moves down with them), so the letters keep their size
    moved, shifts = 0, []
    plain_row = np.zeros((1, cw, 4), np.uint8)
    plain_row[..., :3] = np.clip(card_bg, 0, 255).astype(np.uint8)
    plain_row[..., 3] = 255
    order = sorted(texts, key=lambda t: t[8])
    for i, t in enumerate(order):
        x, y, lines, size, weight, p, ink_, fg, bottom = t
        need = int(np.ceil((y + cy0 + len(lines) * p + 0.15 * lh) - bottom))
        shifts.append((t, moved))
        if need > 0:
            last = i == len(order) - 1
            at = ch + moved - int(0.45 * lh) if last else int(bottom + moved - y0)
            at = min(copy.shape[0], max(0, at))
            copy = np.concatenate([copy[:at], np.repeat(plain_row, need, axis=0), copy[at:]], axis=0)
            moved += need
    ch = copy.shape[0]
    # rounded corners
    r = max(2, int(0.3 * lh))
    mask = np.zeros((ch, cw), np.uint8)
    cv2.rectangle(mask, (r, 0), (cw - 1 - r, ch - 1), 255, -1)
    cv2.rectangle(mask, (0, r), (cw - 1, ch - 1 - r), 255, -1)
    for cx, cy in ((r, r), (cw - 1 - r, r), (r, ch - 1 - r), (cw - 1 - r, ch - 1 - r)):
        cv2.circle(mask, (cx, cy), r, 255, -1, cv2.LINE_AA)
    copy[..., 3] = (copy[..., 3].astype(np.float32) * mask / 255).astype(np.uint8)
    # the Turkish written on it
    s = paint.SUPER
    img = paint.Image.fromarray(cv2.resize(cv2.cvtColor(copy, cv2.COLOR_BGRA2RGBA), (cw * s, ch * s),
                                           interpolation=cv2.INTER_LINEAR))
    draw = paint.ImageDraw.Draw(img)
    for (x, y, lines, size, weight, p, ink_, fg, _), before in shifts:
        big = style.font(size * s, weight)
        paint.draw_text(draw, (x + cx0 - x0) * s, (y + cy0 - y0 + before) * s, lines, big, p * s, ink_, icons=icons,
                        img=img, stroke=style.stroke(fg, big.size))
    copy = paint.shrink(img)
    gap = int(0.25 * lh)
    top, bottom = bounds if bounds is not None else (0, h)
    below, above = y1 + gap, y0 - gap - ch

    def fits(y):
        # on the screen, and not over what must stay readable (avoid: the subtitles, for an objective under them)
        if y < top or y + ch > bottom:
            return False
        if avoid is not None:
            a0, b0, a1, b1 = avoid
            if min(x1, a1) > max(x0, a0) and min(y + ch, b1) > max(y, b0):
                return False
        return True

    first, second = (below, above) if where == "below" else (above, below)
    for y in (first, second):           # the chosen side, then the other one
        if fits(y):
            return x0, int(y), copy
    return None                         # no room on either side: the Turkish goes over the English instead

def _plain_own(frame, card, card_bg, region, rect):
    """A see-through card over the scene (a message notification): of the picture only the card's own things are
    taken over, not whatever of the scene shows through it - the kept line's letters (the sender's name, in the
    letters' colour on the card's colour) and its pictures (the sender's photo, round). -> how much of each pixel
    (0..255) comes from `region` (which gets the letters' clean colour where they are)."""
    x0, y0, x1, y1 = rect
    own = np.zeros(region.shape[:2], np.float32)
    seen = region.copy()            # the pictures as they are (the title's line may run through an app's icon)
    title = card.get("title")
    if title is not None:
        ink_ = paint.ink(frame, paint.tight(frame, title, card_bg), card_bg).astype(np.float32)
        a0, b0 = max(int(title[0]) - 2, x0), max(int(title[1]) - 2, y0)
        a1, b1 = min(max(int(title[2]), int(card.get("title_to") or 0)) + 2, x1), min(int(title[3]) + 2, y1)
        d = ink_ - card_bg
        if a1 > a0 and b1 > b0 and float(d @ d) > 900:
            px = frame[b0:b1, a0:a1].astype(np.float32) - card_bg
            t = np.clip((px @ d) / float(d @ d), 0, 1)                    # from the card's colour to the letters'
            off = np.linalg.norm(px - t[..., None] * d, axis=2)        # the scene behind: off that line
            t[(off > 40) | (t < 0.15)] = 0
            own[b0 - y0:b1 - y0, a0 - x0:a1 - x0] = t * 255
            region[b0 - y0:b1 - y0, a0 - x0:a1 - x0] = ink_
    for bx, by, bw, bh in card.get("pictures") or []:
        ring = np.zeros(own.shape, np.uint8)
        cv2.ellipse(ring, (int(bx + bw / 2 - x0), int(by + bh / 2 - y0)), (int(bw / 2), int(bh / 2)), 0, 0, 360, 255,
                    -1, cv2.LINE_AA)
        own = np.maximum(own, ring.astype(np.float32))
        region[ring > 0] = seen[ring > 0]
    return own


def _key(text):
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def signature(frame):
    """A small grey picture of everything under the tab bar: the map moved or a card came / went when it changes."""
    h = frame.shape[0]
    small = cv2.resize(frame[int(BAR * h):], (96, 48), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)


def changed(a, b, limit=3.0):
    return a is None or b is None or float(np.abs(a - b).mean()) > limit
