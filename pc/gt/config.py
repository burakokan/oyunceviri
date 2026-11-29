import copy
import json
import os
import sys
from pathlib import Path

# Installed app (setup.exe, PyInstaller): everything lives next to OyunCeviri.exe; otherwise the project folder.
ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config.json"
TV_APK = ROOT / "OyunCeviri-TV.apk"
ASSETS = ROOT / "assets"

DEFAULTS = {
    # "auto": built-in Remote Play when a registered PS5 is found, otherwise the chiaki-ng window
    "capture": "auto",
    "window_process": "chiaki.exe",
    "chiaki_path": os.path.expandvars(r"%LOCALAPPDATA%\Programs\chiaki-ng\chiaki-ng-Win\chiaki.exe"),
    # Subtitle area as fractions of the captured chiaki-ng window: [x, y, w, h] (the owner's GTA 6 setup: a new
    # install reads the usual bottom-centre subtitle place at once; "Altyazı Alanı" changes it)
    "roi": [0.1312, 0.7531, 0.7478, 0.2469],
    # ...and of the PS5 picture with built-in Remote Play (no window frame around it)
    "roi_builtin": [0.123, 0.6793, 0.7541, 0.2631],
    # A pixel counts as subtitle text if it is bright and colorless (white text)
    "text_v_min": 120,
    "text_s_max": 149,
    "text_detect": "ai",        # "ai": the trained subtitle letter finder; "threshold": brightness / colour limits
    "text_box": False,          # the game's own subtitle background is on: read the letters against it
    # How many consecutive frames must read the same before a line is shown
    "stable_reads": 2,
    # A line without sentence-ending punctuation must stay unchanged this long (word-by-word subtitles)
    "partial_wait_ms": 200,
    # Hold a sentence that continues on the next screen and show the whole sentence once, translated together
    "hold_unfinished": True,
    # ...but show the part we have if the screen does not change for this long
    "max_hold_ms": 4500,
    # Text reader: "windows" needs the English OCR language installed
    "ocr_engine": "trained",      # trained for game subtitles (assets/ocr); "rapid": standard tiny; "windows"
    # Read a settled line once more with the big (small-size, 4x slower) model. The trained model reads as well on
    # its own (checked on 132 rows by eye and 257 TV lines), so it is off: lines come ~30 ms sooner.
    "ocr_accurate": False,
    # Undo the model's softening of swear words ("Shit!" -> "Siktir!" instead of "Kahretsin!")
    "uncensored": True,
    # Write logs/session-*.jsonl and an image of the subtitle area for every line
    "debug_log": True,
    "watch": True,              # the watcher: TV pictures of the phone / notification / hint boxes with the PS5 frame (logs/izleme)
    "ws_port": 8765,
    "translator": {
        # or "models/quickmt-en-tr": ~2.5x faster (15 vs 38 ms) but more literal
        "model": "models/opus-mt-tc-big-en-tr",
        "device": "cuda",
        "compute_type": "float16",
        "beam_size": 2,
    },
    "filters": {
        # Drop ammo counters, distances, timers and other number-only HUD text
        "hud_numbers": True,
        # Read only the text block over the screen center; HUD at the edges (location names) is ignored
        "centered": True,
        # Skip short ALL-CAPS text without punctuation: location / mission banners ("FORT QUITO")
        "skip_titles": True,
        "min_letters": 1,
        # Keep "Karl:" in front of the line (the name itself is not translated)
        "speaker_names": True,
        "speaker_color_game": True,     # the name's colour on the TV as the game shows it
        # In a game that writes "Name:" in front of every line (GTA 6 with speaker names on), lines without a name
        # are not shown (signs, HUD); objectives / button hints still are
        "names_only": False,
        # Text from these phrases to the end of the line is removed (HUD prompts)
        "cut_phrases": ["Swap "],
        # Lines containing any of these are ignored completely
        "ignore_lines": [],
        # A row on screen for 6 s while newer dialogue comes under it (objective, notice) is left out
        "sticky_rows": True,
        # A line without speaker / punctuation shown 3 times in 5 minutes is not shown for 10 minutes (signs, ads)
        "repeat_block": True,
    },
    # Fixes applied to the Turkish output: [["wrong", "right"], ...]
    "corrections": [],
    # Ready-made game translations (packs/): "auto" detects the game, "off", or a pack id
    "packs": {"game": "auto"},
    # Screen translation (menus, quests, map names) drawn over the English on the TV.
    # translator: "gemini" (accurate, needs the key, a few seconds) or "local" (the subtitle model)
    # look: bg auto (the game's own colour) | dark | none (no box, shadowed text); opacity %; text_scale % of the
    # English text's size; text_color auto | white | yellow. small_text: search at a higher resolution (slower).
    "screen": {"enabled": False, "translator": "gemini", "bg": "auto", "opacity": 90, "text_scale": 100,
               "text_color": "auto", "small_text": False},
    # Extra areas of the PS5 picture translated as a whole into ONE box on the TV (built-in Remote Play only):
    # hint = tutorial / objective box (button icons kept), phone = the in-game phone's messages, objective = the
    # short mission objective under the subtitles ("Go to the bank."; the subtitle reader leaves its area out).
    # roi: [x, y, w, h] fractions of the PS5 picture.
    # Reading: filter dark_box (white text in a dark box) | outlined (white text with a dark outline) | bright |
    # plain (text on a plain light or dark card: phone messages) | any; text_min: the letters' least brightness (0-255); bg_max: a dark box's most brightness; skip_menus: a
    # reading whose every word is capitalised and has no punctuation (the pause menu) is left out; ignore: phrases
    # whose readings are left out (the user's exceptions).
    # Look on the TV: place cover (over the English) | below | above | top | bottom (fixed, centred; offset % from
    # the edge); align left | center; size % of the English text; fg / bg colours; opacity % of the box (0: none,
    # shadowed text); keep_lines: the Turkish has as many lines as the English (smaller letters instead of a taller
    # box).
    "regions": {
        # The owner's GTA 6 setup (areas in the PS5 picture): the hint box top left (Turkish under it), message
        # notifications bottom right (Turkish at the top, faint box), the objective under the subtitles (off).
        "hint": {"enabled": True, "roi": [0.0096, 0.2313, 0.2443, 0.3094], "filter": "dark_box", "text_min": 178,
                 "bg_max": 73, "skip_menus": True, "ignore": [],
                 # a box under the English with the button icons, its letters as big as the English ones (a longer
                 # Turkish text takes more lines)
                 "place": "below", "offset": 8, "align": "left", "size": 100, "fg": "#FFFFFF", "bg": "#10151C",
                 "opacity": 92, "keep_lines": False, "game": {"position": "below"}},
        "phone": {"enabled": True, "roi": [0.7707, 0.745, 0.2293, 0.255], "filter": "plain", "text_min": 219,
                  "bg_max": 80, "skip_menus": True, "ignore": ["STUDIO [0] SELECT [X] BACK"],
                  # the game's way: a Turkish copy of the card (the sender's picture and name too) over the English
                  # one, under it when there is no room over it
                  "place": "game", "offset": 5, "align": "left", "size": 71, "fg": "#FFFFFF", "bg": "#1D1F23",
                  "opacity": 100, "keep_lines": True, "game": {"position": "above"}},
        "objective": {"enabled": False, "roi": [0.1748, 0.9313, 0.5924, 0.0687], "filter": "plain", "text_min": 145,
                      "bg_max": 80, "skip_menus": False,
                      "ignore": ["STOW LONGARMS [0] TAKE AMMO PACK (0)", "STOW LONGARMS", "REMOVE", "REMO", "BD",
                                 "GD"],
                      "place": "game", "offset": 8, "align": "center", "size": 85, "fg": "#FFFFFF",
                      "bg": "#000000", "opacity": 34, "keep_lines": True, "game": {"position": "above"}},
        # GTA 6's phone, found by itself (no area): its messages in Turkish beside the phone, every message in a
        # bubble at its own height, with the senders' pictures (place "bubbles")
        "gta_phone": {"enabled": True, "size": 100, "fg": "#FFFFFF", "bg": "#10151C", "opacity": 61, "bubbles": True,
                      "place": "bubbles"},
        # GTA 6's map: a place's card (description, tags) as a Turkish copy of the card over the English one, under
        # it when there is no room over it (gt/gamemap.py)
        "gta_map": {"enabled": True, "place": "card", "game": {"position": "above"}},
    },
    # Lines that are not in a game pack: smart (DeepL + Qwen + OPUS-MT, best of them) | deepl | groq |
    # gemma (Gemma 4 E2B on this PC) | local (OPUS-MT). deadline_ms: the longest wait for an online answer.
    # fallback: the model used when no online answer comes in time / no internet: nmt (OPUS-MT or quickmt,
    # see "translator") | gemma (Gemma 4 E2B on this PC)
    "mt": {"engine": "smart", "deadline_ms": 500, "fallback": "gemma"},
    "online": {"deepl_key": "", "groq_key": ""},
    # Pack builder: the user's own Gemini API key (stays on this PC) and model
    # building: unfinished packs continue by themselves when the app starts
    "gemini": {"key": "", "model": "gemini-3.5-flash-lite", "building": False},
    "minimize_to_tray": True,
    # The settings' layout revision: when it is older than LOOK_REV, the settings below are put back to their
    # defaults once (every updater gets the new way of showing the phone, the map and the areas), see load()
    "look_rev": 0,
    # In-place updates from GitHub Releases: auto = look for a new version at start and every hour and tell the
    # user (never downloaded or installed without the user's click, so the app never restarts during a game).
    # token: a read-only GitHub token, only needed if the repository is private again (stays on this PC).
    "update": {"auto": True, "token": ""},
    # The first-run guide ("Başlarken") was finished
    "onboarded": False,
    # A sentence that goes on (next screen, or the same row revealed further): the Turkish already on the TV stays
    # and only the rest is added under it on its own line (False: the whole sentence is written over the row)
    "append_rest": True,
    "tv_ip": "",
}


def _merge(base, user):
    for key, value in user.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def _diff(cfg, base):
    out = {}
    for key, value in cfg.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            sub = _diff(value, base[key])
            if sub:
                out[key] = sub
        elif key not in base or base[key] != value:
            out[key] = value
    return out


# 1 (1.2.0): the GTA 6 phone beside the phone in bubbles, map cards and the areas as a Turkish copy over the English
# (under it when there is no room), all of them on.
# 2: the hint box back to a box under the English with its icons, letters as big as the English ones.
# 3 (1.2.0): the owner's own settings for everyone (subtitle area, letter limits, hint / message look, Gemma 4 as the
# backup translator) and the owner's TV look (OWNER_TV_STYLE), sent to the TV when it connects - any TV app, also a
# Samsung / LG one that is not installed again.
LOOK_REV = 3
_RESETS = {
    1: [("regions", "gta_phone", "enabled"), ("regions", "gta_phone", "place"),
        ("regions", "gta_map", "enabled"), ("regions", "gta_map", "place"), ("regions", "gta_map", "game", "position"),
        ("regions", "phone", "enabled"), ("regions", "phone", "place"), ("regions", "phone", "game", "position"),
        ("regions", "hint", "enabled"), ("regions", "hint", "place"), ("regions", "hint", "game", "position"),
        ("regions", "objective", "place"), ("regions", "objective", "game", "position")],
    2: [("regions", "hint", "place"), ("regions", "hint", "keep_lines"), ("regions", "hint", "size")],
    3: [("roi_builtin",), ("text_v_min",), ("text_s_max",), ("regions", "hint", "game", "position"),
        ("regions", "phone", "size"), ("mt", "fallback")],
}
# The owner's TV look (the TV app's Style: text size, font, colours, outline, box, place, timing)
OWNER_TV_STYLE = {
    "textSize": 30, "font": "sans", "bold": True, "textColor": "#FFFFFF", "uppercase": False, "lineSpacing": 115,
    "letterSpacing": 0, "speakerShow": True, "speakerColors": True, "speakerColor": "#FFD54F",
    "speakerOwnLine": False, "outline": 4, "outlineColor": "#000000", "shadow": 4, "bgColor": "#000000",
    "bgOpacity": 0, "bgRadius": 12, "bgPadding": 14, "position": "bottom", "offset": 26, "align": "center",
    "xOffset": 0, "maxWidth": 80, "showEnglish": False, "englishSize": 60, "englishColor": "#B0BEC5",
    "englishAbove": False, "lingerMs": 400, "fadeMs": 120, "stackPrevious": False, "prevHoldMs": 2500,
    "readBaseMs": 1500, "readPerCharMs": 50, "readMaxMs": 5000, "provisional": True, "autoShrink": False,
    "prevSmaller": False, "maxLines": 4,
}
# Given once with a revision: the TV look goes to the TV when it next connects (main_window: tv_style_pending)
_PUSH = {3: lambda: {"tv_style_pending": dict(OWNER_TV_STYLE)} if OWNER_TV_STYLE else {}}


def load():
    cfg = copy.deepcopy(DEFAULTS)
    saved = {}
    if CONFIG_PATH.exists():
        saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    rev = int(saved.get("look_rev", 0))
    if rev < LOOK_REV:
        # once: the user's own choices for these go, the new defaults apply (the rest of the settings stay)
        for path in [p for r, paths in _RESETS.items() if r > rev for p in paths]:
            d = saved
            for k in path[:-1]:
                d = d.get(k) if isinstance(d, dict) else None
                if d is None:
                    break
            if isinstance(d, dict):
                d.pop(path[-1], None)
        for r, give in sorted(_PUSH.items()):
            if r > rev:
                saved.update(give())
        saved["look_rev"] = LOOK_REV
        _merge(cfg, saved)
        try:
            save(cfg)
        except OSError:
            pass
        return cfg
    _merge(cfg, saved)
    return cfg


def save(cfg):
    """Only settings that differ from DEFAULTS are written, so new defaults still apply."""
    CONFIG_PATH.write_text(json.dumps(_diff(cfg, DEFAULTS), indent=2, ensure_ascii=False), encoding="utf-8")
