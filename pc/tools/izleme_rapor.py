"""The watcher's session (logs/izleme/<session>) as a page and a short text:
for every time the TV's picture of the phone / message notification / hint box changed: the PS5's own picture and the
same picture with what the TV drew over it (drawn the way the TV app draws it), side by side; and per text how many
times and how many different ways it was sent, and which readings were left out and why.

  .venv\\Scripts\\python.exe pc\\tools\\izleme_rapor.py [session folder]        (default: the newest session)
  -> <session>\\rapor.html, <session>\\ozet.txt, <session>\\olay-*.jpg
"""
import base64
import html
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
from gt import paint  # noqa: E402
from gt.config import ROOT  # noqa: E402

NAMES = {"gta_phone": "GTA telefonu", "phone": "SMS bildirimi (sağ alt)", "hint": "İpucu kutusu",
         "objective": "Görev hedefi"}
W, H = 1920, 1080
TOKEN = re.compile(r"⟦(\d+)(?:\|[^⟧]*)?⟧")


def _rgba(hex_, alpha):
    hex_ = (hex_ or "#000000").lstrip("#")
    return tuple(int(hex_[i:i + 2], 16) for i in (0, 2, 4)) + (int(round(255 * alpha)),)


def _icons(b):
    out = {}
    for k, v in (b.get("icons") or {}).items():
        if v:
            pic = cv2.imdecode(np.frombuffer(base64.b64decode(v), np.uint8), cv2.IMREAD_UNCHANGED)
            if pic is not None and pic.ndim == 3 and pic.shape[2] == 4:
                out[k] = pic
    return out


def draw_box(img, b, folder):
    """One box the way the TV app draws it (tv-web app.js setBoxes): a picture at x, y, w, h; or the Turkish text,
    as big as the English line x scale, smaller until it fits its room, on a box of bg at alpha. -> its rect (px)."""
    x, y, w, h = b["x"] * W, b["y"] * H, b["w"] * W, b["h"] * H
    if b.get("img"):
        path = folder / b["img"]
        if path.exists():
            pic = Image.open(path).convert("RGBA").resize((max(1, int(round(w))), max(1, int(round(h)))))
            img.alpha_composite(pic, (int(round(x)), int(round(y))))
        return x, y, x + w, y + h
    lines_n = max(1, b.get("lines") or 1)
    line_h = h / lines_n
    pad = min(line_h * 0.12, 6)
    room_w = max(w, (b.get("mw") or b["w"] * 1.8) * W)
    room_h = max(h, (b.get("mh") or b["h"]) * H)
    icons = _icons(b)
    text = b.get("tr") or ""
    size, low = line_h * 0.72 * (b.get("scale") or 1), line_h * 0.35
    while True:
        fnt = paint.font(size)
        lines = []
        for part in text.split("\n"):
            lines += paint.wrap(part, fnt, room_w, icons) or [""]
        pitch = size * 1.2
        if len(lines) * pitch <= room_h * 1.02 or size <= low:
            break
        size *= 0.92
    text_w = max([paint.text_len(fnt, ln, icons) for ln in lines] + [0])
    box_w = min(max(text_w, w), room_w) + 2 * pad
    box_h = len(lines) * pitch + 2 * pad
    bx = x - pad
    if b.get("align") == "center":
        bx = x + w / 2 - box_w / 2
    alpha = 0.9 if b.get("alpha") is None else b["alpha"]
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    if alpha > 0:
        d.rectangle([bx, y - pad, bx + box_w, y - pad + box_h], fill=_rgba(b.get("bg"), alpha))
    img.alpha_composite(layer)
    d = ImageDraw.Draw(img)
    fg = _rgba(b.get("fg") or "#FFFFFF", 1.0)
    stroke = (max(1, int(size * 0.08)), (0, 0, 0, 255)) if b.get("shadow") else None
    paint.draw_text(d, bx + pad, y, lines, fnt, pitch, fg, align="center" if b.get("align") == "center" else "left",
                    width=box_w - 2 * pad, icons=icons, img=img, stroke=stroke)
    return bx, y - pad, bx + box_w, y - pad + box_h


def _area(kind, cfg):
    roi = (cfg.get("regions", {}).get(kind) or {}).get("roi")
    if not roi:
        from gt.config import DEFAULTS
        roi = (DEFAULTS.get("regions", {}).get(kind) or {}).get("roi")
    if not roi:
        return None
    return roi[0] * W, roi[1] * H, (roi[0] + roi[2]) * W, (roi[1] + roi[3]) * H


def _union(rects):
    rects = [r for r in rects if r]
    if not rects:
        return None
    return min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)


def picture(folder, ev, region):
    """PS5 | TV side by side, cut to the region (+ a margin) -> file name or None."""
    if not ev.get("frame") or not (folder / ev["frame"]).exists():
        return None
    frame = cv2.imread(str(folder / ev["frame"]))
    if frame is None:
        return None
    tv = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).convert("RGBA")
    for b in ev.get("others", []) + ev.get("boxes", []):
        try:
            draw_box(tv, b, folder)
        except Exception:  # noqa: BLE001 - a box that cannot be drawn: the rest still are
            pass
    tv = cv2.cvtColor(np.asarray(tv.convert("RGB")), cv2.COLOR_RGB2BGR)
    x0, y0, x1, y1 = region
    m = 60
    x0, y0, x1, y1 = max(0, int(x0 - m)), max(0, int(y0 - m)), min(W, int(x1 + m)), min(H, int(y1 + m))
    a, b = frame[y0:y1, x0:x1], tv[y0:y1, x0:x1]
    scale = min(1.0, 900 / max(1, a.shape[1]))
    if scale < 1:
        a = cv2.resize(a, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        b = cv2.resize(b, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gap = np.full((a.shape[0], 8, 3), 255, np.uint8)
    name = f"olay-{ev.get('n', 0):05d}-{ev['kind']}.jpg"
    cv2.imwrite(str(folder / name), np.hstack([a, gap, b]), [cv2.IMWRITE_JPEG_QUALITY, 88])
    return name


def short(text, n=90):
    text = TOKEN.sub(lambda m: f"[{m.group(1)}]", text or "").replace("\n", " / ")
    return text if len(text) <= n else text[:n - 1] + "…"


def main():
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else max((ROOT / "logs" / "izleme").iterdir())
    if not folder.exists():
        folder = ROOT / "logs" / "izleme" / folder.name          # a session's name only
    events = [json.loads(ln) for ln in open(folder / "olaylar.jsonl", encoding="utf-8") if ln.strip()]
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    # per kind and text: how often, how many different pictures / translations, how long on the TV
    stats = OrderedDict()
    shown = {}              # kind -> (text, since)
    last_region = {}
    rows = []
    for ev in events:
        kind = ev["kind"]
        t = ev["time"]
        if ev["type"] == "tv":
            prev = shown.pop(kind, None)
            if prev:
                stats[(kind, prev[0])]["seconds"] += t - prev[1]
            boxes = ev.get("boxes") or []
            if boxes:
                key = (kind, ev.get("en") or "?")
                st = stats.setdefault(key, {"times": 0, "sigs": set(), "pics": set(), "trs": set(), "seconds": 0.0,
                                            "first": ev["clock"], "skips": 0})
                st["times"] += 1
                st["sigs"].add(ev["sig"])
                st["pics"].update(b["img"] for b in boxes if b.get("img"))
                st["trs"].add(ev.get("tr") or "")
                shown[kind] = (ev.get("en") or "?", t)
                rects = []
                for b in boxes:
                    x, y, w, h = b["x"] * W, b["y"] * H, b["w"] * W, b["h"] * H
                    if not b.get("img"):
                        w = max(w, (b.get("mw") or 0) * W)
                        h = max(h, (b.get("mh") or 0) * H)
                    rects.append((x, y, x + w, y + h))
                if kind == "gta_phone" and ev.get("corners"):
                    cs = np.asarray(ev["corners"], float)
                    rects.append((cs[:, 0].min(), cs[:, 1].min(), cs[:, 0].max(), cs[:, 1].max()))
                region = _union(rects + ([_area(kind, cfg)] if kind != "gta_phone" else []))
                last_region[kind] = region
            else:
                region = last_region.get(kind) or _area(kind, cfg)
        elif ev["type"] == "skip":
            region = _area(kind, cfg) or (0, 0, W, H)
            key = (kind, ev.get("en") or "?")
            st = stats.setdefault(key, {"times": 0, "sigs": set(), "pics": set(), "trs": set(), "seconds": 0.0,
                                        "first": ev["clock"], "skips": 0})
            st["skips"] += 1
        else:
            region = None
        pic = picture(folder, ev, region) if region and ev["type"] in ("tv", "skip") else None
        rows.append((ev, pic))
    # ---- ozet.txt
    out = [f"İzleme: {folder.name}  ({len(events)} olay)", ""]
    for kind in NAMES:
        items = [(k[1], v) for k, v in stats.items() if k[0] == kind]
        if not items:
            continue
        out.append(f"== {NAMES[kind]}")
        for en, st in items:
            out.append(f"  {st['first']}  {short(en, 70)!r}")
            out.append(f"      TV'ye {st['times']} kez basıldı, {len(st['sigs'])} farklı görünüm, "
                       f"{len(st['trs'])} farklı çeviri, ekranda ~{st['seconds']:.0f} sn"
                       + (f", {st['skips']} kez atlandı" if st["skips"] else ""))
        out.append("")
    out.append("== Olaylar")
    for ev, pic in rows:
        name = NAMES.get(ev["kind"], ev["kind"])
        if ev["type"] == "tv":
            what = "kaldırıldı" if not ev.get("boxes") else f"basıldı ({ev.get('via') or '?'})"
            out.append(f"{ev['clock']}  {name}: {what}  EN={short(ev.get('en'))!r}  TR={short(ev.get('tr'))!r}"
                       + (f"  [{pic}]" if pic else ""))
        elif ev["type"] == "skip":
            out.append(f"{ev['clock']}  {name}: ATLANDI ({ev.get('why')})  EN={short(ev.get('en'))!r}"
                       + (f"  [{pic}]" if pic else ""))
        else:
            out.append(f"{ev['clock']}  {name}: altyazı satırı  {ev.get('speaker') or ''}: {short(ev.get('tr'))!r}")
    (folder / "ozet.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
    # ---- rapor.html
    e = html.escape
    parts = [f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><title>İzleme {e(folder.name)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font:14px/1.45 "Segoe UI",sans-serif;background:#111418;color:#e8eaed;margin:0;padding:16px}}
h1{{font-size:20px;margin:0 0 12px}} h2{{font-size:16px;margin:24px 0 8px}}
table{{border-collapse:collapse;width:100%}} td,th{{border-bottom:1px solid #2a2f36;padding:6px 8px;text-align:left;
vertical-align:top}} th{{color:#9aa0a6;font-weight:600}}
.ev{{border-bottom:1px solid #2a2f36;padding:10px 0}} .t{{color:#9aa0a6}} .skip{{color:#f6ad55}}
.gone{{color:#9aa0a6}} img{{max-width:100%;border-radius:4px;margin-top:6px}} .en{{color:#b0b6bd}}
.lbl{{display:inline-block;background:#2a2f36;border-radius:4px;padding:0 6px;margin-right:6px}}
</style></head><body><h1>İzleme · {e(folder.name)}</h1>
<p class="t">Her olayda solda PS5'in kendi görüntüsü, sağda TV'nin üstüne çizdiği hâli.</p>"""]
    parts.append("<h2>Özet</h2><table><tr><th>Ne</th><th>İngilizce</th><th>Basılma</th><th>Farklı görünüm</th>"
                 "<th>Farklı çeviri</th><th>Ekranda</th><th>Atlandı</th></tr>")
    for (kind, en), st in stats.items():
        parts.append(f"<tr><td>{e(NAMES.get(kind, kind))}</td><td>{e(short(en, 120))}</td><td>{st['times']}</td>"
                     f"<td>{len(st['sigs'])}</td><td>{len(st['trs'])}</td><td>{st['seconds']:.0f} sn</td>"
                     f"<td>{st['skips'] or ''}</td></tr>")
    parts.append("</table><h2>Olaylar</h2>")
    for ev, pic in rows:
        name = NAMES.get(ev["kind"], ev["kind"])
        if ev["type"] == "tv":
            gone = not ev.get("boxes")
            head = ('<span class="gone">kaldırıldı</span>' if gone else
                    f"basıldı · {e(ev.get('via') or '?')}")
        elif ev["type"] == "skip":
            head = f'<span class="skip">atlandı: {e(ev.get("why") or "")}</span>'
        else:
            head = f"altyazı satırı · {e(ev.get('speaker') or '')}"
        parts.append(f'<div class="ev"><span class="t">{e(ev["clock"])}</span> <span class="lbl">{e(name)}</span>'
                     f"{head}<div class=\"en\">{e(short(ev.get('en'), 300))}</div>"
                     f"<div>{e(short(ev.get('tr'), 300))}</div>"
                     + (f'<img src="{e(pic)}" loading="lazy">' if pic else "") + "</div>")
    parts.append("</body></html>")
    (folder / "rapor.html").write_text("\n".join(parts), encoding="utf-8")
    print(folder / "rapor.html")
    print(folder / "ozet.txt")


if __name__ == "__main__":
    main()
