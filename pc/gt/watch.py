"""İzleyici: what the TV is sent for GTA 6's phone, the message notification (bottom right) and the hint / objective
boxes, with the PS5's own picture at that moment, so it can be looked at afterwards without a photo of the TV.

logs/izleme/<session>/
  olaylar.jsonl   one line per event:
                  "tv"      the TV's picture of a kind changed (or went: "boxes" empty), with what was read and the
                            Turkish, the boxes as sent (their pictures as files) and the PS5 frame of that moment
                  "skip"    a reading of that kind was left out and why ("bildirim değil", "sürekli değişiyor", ...)
                  "line"    shown as a subtitle line instead (place "subtitle")
  kare-<n>.jpg    the PS5 frame
  okunan-<n>.jpg  the part of the picture the text was read from (an area's snapshot), when there is one
  kutu-<hash>.png a picture sent to the TV (one file per different picture)

pc/tools/izleme_rapor.py turns a session into a page: how it looked on the TV, how many times and how many different
ways each text was sent. Old sessions are deleted when the folder grows over LIMIT_MB.
"""
import base64
import hashlib
import json
import queue
import shutil
import threading
import time

import cv2

from .config import ROOT

KINDS = ("gta_phone", "phone", "hint", "objective")
LIMIT_MB = 1500
FOLDER = ROOT / "logs" / "izleme"


def kind_of(box_id):
    return "gta_phone" if box_id.startswith("gta_phone") else box_id


def _folder_mb(path):
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / 1e6


class Watcher:
    def __init__(self, cfg, rp):
        self.cfg, self.rp = cfg, rp
        self.dir = None
        self._last = {}             # kind -> signature of what the TV shows of it (None: nothing)
        self._skips = {}            # (kind, english) -> when it was last noted
        self._n = 0
        self._full = False
        self._lock = threading.Lock()
        self._q = queue.Queue(maxsize=300)
        threading.Thread(target=self._work, daemon=True, name="izleyici").start()

    def on(self):
        return bool(self.cfg.get("watch", True))

    # ---- called by the region translator (fast: the writing is done on the watcher's own thread)

    def sent(self, boxes, info, snaps=None):
        """The regions message the TV got. info: kind -> {"en", "tr", "via"}; snaps: kind -> (BGR, (x, y)) the
        picture the text was read from."""
        if not self.on():
            return
        groups = {}
        for b in boxes:
            k = kind_of(b.get("id", ""))
            if k in KINDS:
                groups.setdefault(k, []).append(b)
        with self._lock:
            changed = []
            for k in KINDS:
                sig = None
                if k in groups:
                    sig = hashlib.sha1(json.dumps(groups[k], sort_keys=True).encode()).hexdigest()[:12]
                if self._last.get(k, None) != sig:
                    self._last[k] = sig
                    changed.append((k, sig))
            if not changed:
                return
            self._n += 1
            n = self._n
        frame = self._frame()
        for k, sig in changed:
            snap = (snaps or {}).get(k) if sig else None
            self._put({"type": "tv", "n": n, "kind": k, "sig": sig, "boxes": groups.get(k, []),
                       "others": [b for kk, bs in groups.items() if kk != k for b in bs],
                       **(info.get(k) or {}), "frame": frame, "snap": snap})
            frame = None            # one frame file per send: the next kinds of the same send point to it
        self._put({"type": "frame_done"})

    def skipped(self, kind, why, english):
        if not self.on() or kind_of(kind) not in KINDS or not english:
            return
        now = time.monotonic()
        key = (kind, english)
        if now - self._skips.get(key, -1e9) < 20:
            return                  # the same text left out again: once in 20 s is enough
        self._skips[key] = now
        if len(self._skips) > 2000:
            self._skips.clear()
        with self._lock:
            self._n += 1
            n = self._n
        self._put({"type": "skip", "n": n, "kind": kind_of(kind), "why": why, "en": english, "frame": self._frame()})

    def line(self, kind, speaker, english, turkish):
        if self.on() and kind_of(kind) in KINDS:
            self._put({"type": "line", "kind": kind_of(kind), "speaker": speaker, "en": english, "tr": turkish})

    # ---- the writing

    def _frame(self):
        if self.rp is None:
            return None
        try:
            _, frame = self.rp.frame()
        except Exception:  # noqa: BLE001 - no picture this time
            return None
        return frame

    def _put(self, item):
        item["time"] = time.time()
        try:
            self._q.put_nowait(item)
        except queue.Full:
            pass                    # the disk is slow: an event less, the game goes on

    def _start(self):
        FOLDER.mkdir(parents=True, exist_ok=True)
        # the oldest sessions go while the folder is too big
        sessions = sorted(p for p in FOLDER.iterdir() if p.is_dir())
        while sessions and _folder_mb(FOLDER) > LIMIT_MB * 0.8:
            shutil.rmtree(sessions.pop(0), ignore_errors=True)
        self.dir = FOLDER / time.strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(exist_ok=True)
        self._size = _folder_mb(FOLDER)

    def _work(self):
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadPriority(ctypes.windll.kernel32.GetCurrentThread(), -15)    # idle
        except Exception:  # noqa: BLE001 - not on Windows
            pass
        last_frame = None
        while True:
            item = self._q.get()
            try:
                if item["type"] == "frame_done":
                    last_frame = None
                    continue
                if self.dir is None:
                    self._start()
                rec = self._write(item, last_frame)
                if item["type"] == "tv" and rec.get("frame"):
                    last_frame = rec["frame"]
                with open(self.dir / "olaylar.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception:  # noqa: BLE001 - the watcher never stops the app
                pass

    def _jpg(self, name, img, quality=85):
        if self._full or img is None:
            return None
        ok, data = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            return None
        (self.dir / name).write_bytes(data.tobytes())
        self._size += len(data) / 1e6
        if self._size > LIMIT_MB:
            self._full = True       # the pictures stop; the events are still written
        return name

    def _write(self, item, last_frame):
        rec = {k: v for k, v in item.items() if k not in ("frame", "snap", "boxes", "others")}
        rec["clock"] = time.strftime("%H:%M:%S", time.localtime(item["time"])) + f".{int(item['time'] % 1 * 1000):03d}"
        n = item.get("n", 0)
        if item.get("frame") is not None:
            rec["frame"] = self._jpg(f"kare-{n:05d}.jpg", item["frame"])
        elif last_frame:
            rec["frame"] = last_frame
        if item.get("snap") is not None:
            pic, (x, y) = item["snap"]
            rec["snap"] = self._jpg(f"okunan-{n:05d}-{item['kind']}.jpg", pic, 92)
            rec["snap_at"] = [int(x), int(y)]
        for part in ("boxes", "others"):
            if part not in item:
                continue
            out = []
            for b in item[part]:
                b = dict(b)
                if b.get("img"):
                    data = base64.b64decode(b["img"])
                    name = f"kutu-{hashlib.sha1(data).hexdigest()[:12]}.png"
                    if not (self.dir / name).exists() and not self._full:
                        (self.dir / name).write_bytes(data)
                        self._size += len(data) / 1e6
                    b["img"] = name
                if b.get("icons"):
                    b["icons"] = {k: v for k, v in b["icons"].items()}      # small PNGs: kept as they were sent
                out.append(b)
            rec[part] = out
        return rec
