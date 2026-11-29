"""Turkish painted the game's way: on the PC, into a picture that looks like the game's own text (the colour of the
bubble or card behind it, its letters' colour, about its size), sent to the TV as a picture that covers the English.

The colours are measured on the Remote Play picture, so the patch blends with what the TV shows. A patch stays inside
the plain background around the English text (a message bubble, a map card): it is found by walking out from the text
until the colour changes (the bubble's edge, an icon, a picture). A longer Turkish text gets smaller letters first
(down to MIN_SHARE of the English size), then the patch grows down over the gap below it.
"""
import base64
import os
import re
from functools import lru_cache

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

SUPER = 2               # drawn this many times larger, then shrunk: smooth letters
MIN_SHARE = 0.78        # the smallest Turkish letters, as a share of the English letters' size
LINE_EM = 1.5           # a game's line of text is this many font sizes high (GTA 6's phone: like Segoe UI at 1/1.5)
_FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
CAP_EM = 0.7            # Bahnschrift: a capital letter is this many font sizes high
# The fonts one can choose (all in Windows): files for regular / semibold / bold, or a variable font and its weights
FAMILIES = {"auto": "Oyundaki gibi (Segoe UI)", "arial": "Arial", "tahoma": "Tahoma", "verdana": "Verdana",
            "calibri": "Calibri", "bahnschrift": "Bahnschrift", "georgia": "Georgia"}
_FILES = {"auto": ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf"), "arial": ("arial.ttf", "arialbd.ttf", "arialbd.ttf"),
          "tahoma": ("tahoma.ttf", "tahomabd.ttf", "tahomabd.ttf"),
          "verdana": ("verdana.ttf", "verdanab.ttf", "verdanab.ttf"),
          "calibri": ("calibri.ttf", "calibrib.ttf", "calibrib.ttf"),
          "georgia": ("georgia.ttf", "georgiab.ttf", "georgiab.ttf")}
_VARIABLE = {"auto": ("SegUIVar.ttf", {"regular": 480, "semibold": 640, "bold": 760}, [10]),
             "bahnschrift": ("bahnschrift.ttf", {"regular": 400, "semibold": 600, "bold": 700}, [100])}
_STEP = {"regular": 0, "semibold": 1, "bold": 2}


@lru_cache(maxsize=128)
def font(px, weight="regular", family="auto"):
    """weight: regular / semibold / bold, or condensed (Bahnschrift Bold Condensed, like GTA's capitals: "STYLE",
    "SET DESTINATION"; with another family chosen, its bold). family: a FAMILIES key (Segoe UI: Variable on
    Windows 11)."""
    size = max(6, int(round(px)))
    family = family if family in FAMILIES else "auto"
    if weight == "condensed":
        if family in ("auto", "bahnschrift"):
            path = os.path.join(_FONT_DIR, "bahnschrift.ttf")
            if os.path.exists(path):
                fnt = ImageFont.truetype(path, size)
                try:
                    fnt.set_variation_by_axes([700, 75])
                except (OSError, ValueError):
                    pass
                return fnt
        weight = "bold"
    weight = weight if weight in _STEP else "regular"
    if family in _VARIABLE:
        name, weights, rest = _VARIABLE[family]
        path = os.path.join(_FONT_DIR, name)
        if os.path.exists(path):
            try:
                fnt = ImageFont.truetype(path, size)
                fnt.set_variation_by_axes([weights[weight]] + rest)
                return fnt
            except (OSError, ValueError):
                pass
    files = _FILES.get(family, _FILES["auto"])
    for name in (files[_STEP[weight]],) + files + _FILES["arial"]:
        path = os.path.join(_FONT_DIR, name)
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


# The look of the Turkish painted the game's way, chosen per feature (GTA 6 phone, map cards, an area's "game" place):
# size and the smallest size (% of the game's letters), font, bold, letters' colour and the background's ("" = the
# game's own, measured), the background's opacity, an outline around the letters, the icons kept in the text.
STYLE = {"size": 100, "min_size": 78, "font": "auto", "bold": False, "fg": "", "bg": "", "bg_opacity": 100,
         "shadow": False, "icons": True}


def _bgr(hex_):
    hex_ = (hex_ or "").lstrip("#")
    if len(hex_) != 6:
        return None
    try:
        return np.array([int(hex_[4:6], 16), int(hex_[2:4], 16), int(hex_[0:2], 16)], np.float32)
    except ValueError:
        return None


class Style:
    """A feature's painting settings (STYLE keys) with what the painters need from them."""

    def __init__(self, cfg=None):
        d = {**STYLE, **(cfg or {})}
        self.scale = max(0.5, min(2.0, float(d["size"]) / 100))
        self.min_share = max(0.3, min(1.0, float(d["min_size"]) / 100 / self.scale))
        self.family = d["font"] if d["font"] in FAMILIES else "auto"
        self.bold = bool(d["bold"])
        self.fg = _bgr(d["fg"])
        self.bg = _bgr(d["bg"])
        self.alpha = max(0, min(255, int(round(float(d["bg_opacity"]) * 2.55))))
        self.shadow = bool(d["shadow"])
        self.icons = bool(d["icons"])

    def font(self, px, weight="regular"):
        if self.bold and weight != "condensed":
            weight = "bold" if weight == "semibold" else "semibold"
        return font(px, weight, self.family)

    def ink(self, measured):
        return self.fg if self.fg is not None else measured

    def fill(self, measured):
        """-> (BGR, alpha 0-255) of the background painted under the Turkish."""
        return (self.bg if self.bg is not None else measured), self.alpha

    def stroke(self, ink_bgr, px):
        """The outline around the letters (None: off): dark around light letters, light around dark ones."""
        if not self.shadow:
            return None
        dark = float(np.mean(ink_bgr)) > 128
        return max(1, int(round(px * 0.07))), ((0, 0, 0, 255) if dark else (255, 255, 255, 255))


def hex_colour(bgr):
    b, g, r = (int(max(0, min(255, round(float(v))))) for v in bgr)
    return f"#{r:02X}{g:02X}{b:02X}"


def ring(img, rect, pad):
    """The pixels in a band `pad` px wide just outside rect (x0, y0, x1, y1), inside the picture."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    a0, b0, a1, b1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
    if a1 <= a0 or b1 <= b0:
        return np.zeros((0, 3), np.uint8)
    mask = np.ones((b1 - b0, a1 - a0), bool)
    mask[max(0, y0 - b0):max(0, y1 - b0), max(0, x0 - a0):max(0, x1 - a0)] = False
    return img[b0:b1, a0:a1][mask]


def background(img, rect, pad=4):
    """The plain colour around a text (BGR floats): the median of the band around it, the letters' outliers left out."""
    px = ring(img, rect, pad).astype(np.float32)
    if len(px) < 8:
        x0, y0, x1, y1 = (int(round(v)) for v in rect)
        px = img[max(0, y0):y1, max(0, x0):x1].reshape(-1, 3).astype(np.float32)
    if len(px) == 0:
        return np.array([255.0, 255.0, 255.0])
    lum = px.mean(axis=1)
    mid = np.median(lum)
    keep = px[np.abs(lum - mid) <= 25]
    return np.median(keep if len(keep) else px, axis=0)


def ink(img, rect, bg):
    """The letters' colour (BGR floats): the pixels in the text furthest from the background's brightness."""
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    px = img[max(0, y0):max(0, y1), max(0, x0):max(0, x1)].reshape(-1, 3).astype(np.float32)
    if len(px) < 10:
        return np.array([30.0, 30.0, 30.0]) if bg.mean() > 128 else np.array([250.0, 250.0, 250.0])
    lum = px.mean(axis=1)
    # the letters are the few pixels far from the background: darker or lighter, whichever reaches further (a dim
    # screen in a dark room has darker letters on a background darker than mid grey)
    lo, hi = np.percentile(lum, (5, 95))
    dark = float(bg.mean()) - lo >= hi - float(bg.mean())
    cut = np.percentile(lum, 8 if dark else 92)
    pick = px[lum <= cut] if dark else px[lum >= cut]
    return np.median(pick, axis=0)


X_EM = 0.5              # Segoe UI: a small letter ("x") is this many font sizes high


def x_height(img, rect, bg):
    """How high the small letters of one line of text are (px): the band of rows where most of the ink is (capitals,
    ascenders and descenders reach out of it). None when it cannot be told."""
    x0, y0, x1, y1 = rect
    ink_ = np.abs(img[y0:y1, x0:x1].astype(np.float32).mean(axis=2) - float(bg.mean())) > 45
    rows = ink_.sum(axis=1).astype(np.float32)
    if rows.max() <= 0:
        return None
    band = np.flatnonzero(rows >= 0.45 * rows.max())
    if len(band) < 3:
        return None
    return float(band[-1] - band[0] + 1)


def tight(img, rect, bg):
    """The letters' own box inside a text's box (a reader's boxes reach a little past the letters)."""
    x0, y0, x1, y1 = rect
    diff = np.abs(img[y0:y1, x0:x1].astype(np.float32).mean(axis=2) - float(bg.mean()))
    ys, xs = np.nonzero(diff > 45)
    if len(xs) < 10:
        return rect
    return x0 + int(xs.min()), y0 + int(ys.min()), x0 + int(xs.max()) + 1, y0 + int(ys.max()) + 1


def room(img, rect, bg, limit=None, tol=16.0, stop=2, lab=None):
    """How far the plain background around a text reaches (x0, y0, x1, y1): walked out from the text's middle in each
    direction until the colour differs from bg by more than tol (LAB) for `stop` px in a row, or `limit` is reached.
    lab: the picture in LAB (float32), when the caller has it already."""
    h, w = img.shape[:2]
    lx0, ly0, lx1, ly1 = limit if limit is not None else (0, 0, w, h)
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    if lab is None:
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    ref = cv2.cvtColor(np.uint8([[np.clip(bg, 0, 255)]]), cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)
    # a strip through the middle half of the text, so a rounded corner or a letter's tail does not stop the walk
    ym0, ym1 = y0 + (y1 - y0) // 4, max(y0 + (y1 - y0) // 4 + 1, y1 - (y1 - y0) // 4)
    xm0, xm1 = x0 + (x1 - x0) // 4, max(x0 + (x1 - x0) // 4 + 1, x1 - (x1 - x0) // 4)

    def far(strip):
        # an edge, an icon or a row of letters: enough of the strip is not the background (letters are thin, a
        # median would walk through them)
        d = np.linalg.norm(strip.reshape(-1, 3) - ref, axis=1)
        return float(np.mean(d > tol)) > 0.12

    def walk(start, end, step, strip_of):
        last, run = start, 0
        for p in range(start, end, step):
            if far(strip_of(p)):
                run += 1
                if run >= stop:
                    return last
            else:
                run, last = 0, p
        return last

    right = walk(x1, min(w, lx1), 1, lambda x: lab[ym0:ym1, x])
    left = walk(x0 - 1, max(-1, lx0 - 1), -1, lambda x: lab[ym0:ym1, x])
    down = walk(y1, min(h, ly1), 1, lambda y: lab[y, xm0:xm1])
    up = walk(y0 - 1, max(-1, ly0 - 1), -1, lambda y: lab[y, xm0:xm1])
    return min(left, x0), min(up, y0), max(right + 1, x1), max(down + 1, y1)


def fill_rect(img, rect, colour, alpha, feather=3):
    """rect filled with one colour (the chosen background instead of the game's own) -> BGRA of rect, its border
    fading out over `feather` px."""
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    out = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
    out[..., :3] = np.clip(colour, 0, 255).astype(np.uint8)
    a = np.full((y1 - y0, x1 - x0), alpha / 255.0, np.float32)
    for i in range(min(feather, (y1 - y0) // 2, (x1 - x0) // 2)):
        f = (i + 1) / (feather + 1)
        a[i, :] = np.minimum(a[i, :], f * alpha / 255)
        a[-1 - i, :] = np.minimum(a[-1 - i, :], f * alpha / 255)
        a[:, i] = np.minimum(a[:, i], f * alpha / 255)
        a[:, -1 - i] = np.minimum(a[:, -1 - i], f * alpha / 255)
    out[..., 3] = (a * 255).astype(np.uint8)
    return out


def graphics(img, rect, bg, ink_bgr, row_h=None):
    """Pictures in a line of text: emoji, icons, a small photo -> [(x0, y0, x1, y1)] left to right, in img pixels.
    The letters and their soft edges are mixes of the background and the letters' colour (on the line between the
    two colours); a picture's colours are off that line (yellow, red, a face), or it is much taller than the letters."""
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    crop = img[y0:y1, x0:x1].astype(np.float32)
    if crop.size == 0:
        return []
    row_h = row_h or (y1 - y0)
    a = np.asarray(bg, np.float32)
    d = np.asarray(ink_bgr, np.float32) - a
    t = np.clip(((crop - a) @ d) / max(float(d @ d), 1.0), 0, 1)
    off = np.linalg.norm(crop - (a + t[..., None] * d), axis=2)       # how far from the background-letters line
    mask = (off > 45).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    boxes = []
    for i in range(1, n):
        bx, by, bw, bh, area = stats[i]
        if bh >= 0.55 * row_h and area >= 25 and bw <= 1.8 * row_h:     # about square: not a coloured word
            boxes.append([bx, by, bx + bw, by + bh])
    boxes.sort()
    merged = []
    for b in boxes:                     # the parts of one picture (an emoji's eyes and mouth) as one
        if merged and b[0] - merged[-1][2] <= 0.25 * row_h:
            m = merged[-1]
            m[1], m[2], m[3] = min(m[1], b[1]), max(m[2], b[2]), max(m[3], b[3])
        else:
            merged.append(b)
    return [(x0 + b[0], y0 + b[1], x0 + b[2], y0 + b[3]) for b in merged
            if 0.55 * row_h <= b[2] - b[0] <= 1.9 * row_h]


def insert_token(text, token, frac):
    """A picture's token put into a line's text at the share `frac` of its width (at the nearest gap between
    words; at the start / end when it stands there)."""
    words = text.split()
    if not words or frac >= 0.92:
        return (text + " " + token).strip()
    if frac <= 0.06:
        return token + " " + text
    at, best = 0, 9.9
    total = max(1, len(text))
    pos = 0
    for i in range(len(words) + 1):
        f = pos / total
        if abs(f - frac) < best:
            best, at = abs(f - frac), i
        if i < len(words):
            pos += len(words[i]) + 1
    return " ".join(words[:at] + [token] + words[at:])


def icon_cut(img, rect, bg):
    """An icon cut out of the picture with its background made see-through (a card's "🃏") -> BGRA."""
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    pic = img[y0:y1, x0:x1]
    dist = np.abs(pic.astype(np.float32) - np.asarray(bg, np.float32)).max(axis=2)
    alpha = np.clip((dist - 18) * 6, 0, 255).astype(np.uint8)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0)
    return np.dstack([pic, alpha])


def erase(img, rect, bg, feather=3):
    """The text in rect taken out of the picture: its letters filled in from around them (the card's colour and
    whatever shows through it stay) -> BGRA of rect, opaque, its border fading out over `feather` px."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    m = feather + 6
    a0, b0, a1, b1 = max(0, x0 - m), max(0, y0 - m), min(w, x1 + m), min(h, y1 + m)
    crop = img[b0:b1, a0:a1]
    letters = (np.abs(crop.astype(np.float32).mean(axis=2) - float(bg.mean())) > 35).astype(np.uint8)
    letters[:max(0, y0 - b0), :] = 0
    letters[y1 - b0:, :] = 0
    letters[:, :max(0, x0 - a0)] = 0
    letters[:, x1 - a0:] = 0
    letters = cv2.dilate(letters, np.ones((5, 5), np.uint8))
    clean = cv2.inpaint(crop, letters * 255, 5, cv2.INPAINT_TELEA)
    out = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
    out[..., :3] = clean[y0 - b0:y1 - b0, x0 - a0:x1 - a0]
    alpha = np.ones((y1 - y0, x1 - x0), np.float32)
    for i in range(min(feather, (y1 - y0) // 2, (x1 - x0) // 2)):
        f = (i + 1) / (feather + 1)
        alpha[i, :] = np.minimum(alpha[i, :], f)
        alpha[-1 - i, :] = np.minimum(alpha[-1 - i, :], f)
        alpha[:, i] = np.minimum(alpha[:, i], f)
        alpha[:, -1 - i] = np.minimum(alpha[:, -1 - i], f)
    out[..., 3] = (alpha * 255).astype(np.uint8)
    return out


_TOKEN = re.compile(r"(⟦\d+⟧)")


def _icon_size(fnt, icon):
    """An icon in the text: a little higher than the capitals (like the game's), its own width to height."""
    h = 1.2 * fnt.size
    ih, iw = icon.shape[:2]
    return h * iw / max(1, ih), h


def text_len(fnt, text, icons=None):
    """How wide a piece of text is, its icons ("⟦1⟧") as wide as they are drawn."""
    if not icons or "⟦" not in text:
        return fnt.getlength(text)
    total = 0.0
    for part in _TOKEN.split(text):
        n = part[1:-1] if _TOKEN.fullmatch(part) else None
        if n is not None:
            total += _icon_size(fnt, icons[n])[0] if n in icons else 0.0
        elif part:
            total += fnt.getlength(part)
    return total


def wrap(text, fnt, width, icons=None):
    """Greedy word wrap to `width` px -> lines (a word longer than a line is cut). Icons ("⟦1⟧") count as words."""
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}" if cur else word
        if text_len(fnt, trial, icons) <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = ""
        if _TOKEN.fullmatch(word):
            cur = word
            continue
        # on a new line; a word longer than a line (a link, "@thiccmeditator") is cut where it reaches the edge
        for ch in word:
            if cur and fnt.getlength(cur + ch) > width:
                lines.append(cur)
                cur = ""
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def layout(text, width, height, pitch, weight="regular", min_share=MIN_SHARE, style=None, icons=None):
    """The Turkish in a box `width` x `height` px with lines `pitch` px apart (the English text's) -> (font, lines,
    line pitch, fits). The English size first, smaller down to min_share of it; at the smallest size it may not fit.
    style: the chosen look (font, bold); icons: {n: BGRA} for the "⟦n⟧" in the text."""
    share = 1.0
    while True:
        p = pitch * share
        fnt = style.font(p / LINE_EM, weight) if style else font(p / LINE_EM, weight)
        lines = wrap(text, fnt, width, icons)
        fits = len(lines) * p <= height + 0.35 * p
        if fits or share * 0.94 < min_share:
            return fnt, lines, p, fits
        share *= 0.94


def draw_text(draw, x, y, lines, fnt, pitch, fill, align="left", width=0, icons=None, img=None, stroke=None):
    """Lines of text from (x, y) (the top of the first line), `pitch` px apart, each line's letters centred in it.
    icons: {n: BGRA} drawn where "⟦n⟧" stands (img: the picture drawn on); stroke: (width, colour) outline."""
    asc, desc = fnt.getmetrics()
    extra = {"stroke_width": stroke[0], "stroke_fill": stroke[1]} if stroke else {}
    for i, line in enumerate(lines):
        top = y + i * pitch + (pitch - (asc + desc)) / 2
        lx = x + (width - text_len(fnt, line, icons)) / 2 if align == "center" else x
        if not icons or "⟦" not in line or img is None:
            draw.text((lx, top), _TOKEN.sub("", line) if "⟦" in line else line, font=fnt, fill=fill, **extra)
            continue
        cx = lx
        mid = y + i * pitch + pitch / 2
        for part in _TOKEN.split(line):
            n = part[1:-1] if _TOKEN.fullmatch(part) else None
            if n is not None:
                if n in icons:
                    iw, ih = _icon_size(fnt, icons[n])
                    pic = cv2.resize(icons[n], (max(1, int(round(iw))), max(1, int(round(ih)))),
                                     interpolation=cv2.INTER_AREA)
                    img.alpha_composite(Image.fromarray(cv2.cvtColor(pic, cv2.COLOR_BGRA2RGBA)),
                                        (int(round(cx)), int(round(mid - ih / 2))))
                    cx += iw
            elif part:
                draw.text((cx, top), part, font=fnt, fill=fill, **extra)
                cx += fnt.getlength(part)


def canvas(w, h):
    """A transparent picture SUPER times the size, and its drawing pen."""
    img = Image.new("RGBA", (int(w * SUPER), int(h * SUPER)), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def shrink(img):
    """The SUPER-sized picture -> BGRA uint8 at the real size (premultiplied while shrinking: no dark fringes)."""
    rgba = np.asarray(img, dtype=np.float32)
    a = rgba[..., 3:4] / 255.0
    pm = np.concatenate([rgba[..., :3] * a, a * 255.0], axis=2)
    w, h = img.size[0] // SUPER, img.size[1] // SUPER
    small = cv2.resize(pm, (w, h), interpolation=cv2.INTER_AREA)
    return _unpremultiply(small, rgb_order=True)


def _unpremultiply(pm, rgb_order=False):
    a = pm[..., 3:4]
    rgb = np.where(a > 0.5, pm[..., :3] * 255.0 / np.maximum(a, 1e-3), 0)
    if rgb_order:
        rgb = rgb[..., ::-1]            # RGB -> BGR
    return np.concatenate([np.clip(rgb, 0, 255), np.clip(a, 0, 255)], axis=2).astype(np.uint8)


def warp(bgra, corners, frame_w, frame_h):
    """A picture of the upright phone screen, bent onto the screen's corners in the frame (tl, tr, br, bl) -> (x, y,
    BGRA cut to its painted part) in frame pixels, or None when nothing is painted."""
    sh, sw = bgra.shape[:2]
    c = np.float32(corners)
    x0, y0 = max(0, int(np.floor(c[:, 0].min()))), max(0, int(np.floor(c[:, 1].min())))
    x1, y1 = min(frame_w, int(np.ceil(c[:, 0].max()))), min(frame_h, int(np.ceil(c[:, 1].max())))
    if x1 <= x0 or y1 <= y0:
        return None
    m = cv2.getPerspectiveTransform(np.float32([[0, 0], [sw, 0], [sw, sh], [0, sh]]), c - np.float32([x0, y0]))
    a = bgra[..., 3:4].astype(np.float32)
    pm = np.concatenate([bgra[..., :3].astype(np.float32) * a / 255.0, a], axis=2)
    out = cv2.warpPerspective(pm, m, (x1 - x0, y1 - y0), flags=cv2.INTER_LINEAR, borderValue=0)
    return cut(x0, y0, _unpremultiply(out))


def cut(x, y, bgra):
    """A picture cut to its painted part -> (x, y, picture) or None when it is all transparent."""
    ys, xs = np.nonzero(bgra[..., 3] > 0)
    if len(xs) == 0:
        return None
    a0, a1, b0, b1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    return x + int(a0), y + int(b0), bgra[b0:b1, a0:a1]


def tv_box(box_id, x, y, bgra, frame_w, frame_h):
    """A TV "regions" box that is a picture (older TV apps draw nothing for it: no text, no background)."""
    ok, png = cv2.imencode(".png", bgra, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    h, w = bgra.shape[:2]
    return {"id": box_id, "x": x / frame_w, "y": y / frame_h, "w": w / frame_w, "h": h / frame_h,
            "mw": w / frame_w, "mh": h / frame_h, "lines": 1, "tr": "", "icons": {}, "fg": "#FFFFFF",
            "bg": "#000000", "alpha": 0.0, "scale": 1.0, "shadow": False, "align": "left",
            "img": base64.b64encode(png.tobytes()).decode("ascii") if ok else ""}
