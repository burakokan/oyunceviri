"""The look of the Turkish painted the game's way (the GTA 6 phone, map cards, an area's "Oyundaki gibi" place): where
it goes, its size, the smallest size, font, bold, the letters' and the background's colour (the game's own or a chosen
one), the background's opacity, an outline, the icons. Kept at once in cfg regions.<kind>.game; the TV shows the
change right away (RegionTranslator.restyle paints again)."""
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget
from PySide6.QtCore import Qt

from gt.paint import FAMILIES, STYLE

from .pages.tv_look import ColorButton
from .widgets import SettingRow, Toggle

POSITIONS = (("cover", "İngilizcenin yerine"), ("below", "İngilizcenin altına (Türkçe kopyası)"),
             ("above", "İngilizcenin üstüne (Türkçe kopyası)"))


class GameLookPanel(QWidget):
    """Settings rows for one feature. positions: offer "where" (a map card / an area; the phone has its own)."""

    def __init__(self, win, kind, positions=True):
        super().__init__()
        self.win = win
        self.cfg = win.cfg
        self.kind = kind
        self._syncing = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.position = None
        if positions:
            self.position = QComboBox()
            for value, label in POSITIONS:
                self.position.addItem(label, value)
            self.position.currentIndexChanged.connect(lambda _: self._set("position", self.position.currentData()))
            lay.addWidget(SettingRow("Türkçenin yeri",
                                     "İngilizcenin yerine: İngilizce silinir, Türkçesi aynı yere yazılır. Altına / "
                                     "üstüne: İngilizce kalır, kartın Türkçe bir kopyası hemen altında / üstünde "
                                     "çıkar (sığmazsa öbür tarafta).", self.position))
        self.size, row = self._slider("Yazı boyutu", "Oyundaki yazıya göre; 100: oyunla aynı boy.", 60, 170, "size")
        lay.addWidget(row)
        self.min_size, row = self._slider("En küçük yazı", "Türkçe sığmazsa yazı bu kadar küçülebilir (oyundaki "
                                          "yazıya göre); daha da uzunsa satır biter, sonuna … konur.", 40, 100,
                                          "min_size")
        lay.addWidget(row)
        self.font = QComboBox()
        for value, label in FAMILIES.items():
            self.font.addItem(label, value)
        self.font.currentIndexChanged.connect(lambda _: self._set("font", self.font.currentData()))
        lay.addWidget(SettingRow("Yazı tipi", "Oyundaki gibi: oyunun yazısına en yakın olanı.", self.font))
        self.bold = Toggle(False)
        self.bold.toggled.connect(lambda v: self._set("bold", bool(v)))
        lay.addWidget(SettingRow("Kalın yazı", None, self.bold))

        self.fg_auto = Toggle(True)
        self.fg = ColorButton(lambda v: self._set("fg", v))
        self.fg_auto.toggled.connect(lambda v: self._set("fg", "" if v else self.fg._value))
        lay.addWidget(SettingRow("Yazı rengi", "Açık: oyundaki yazının rengi. Kapalı: seçtiğin renk.",
                                 self._pair(self.fg_auto, self.fg)))
        self.bg_auto = Toggle(True)
        self.bg = ColorButton(lambda v: self._set("bg", v))
        self.bg_auto.toggled.connect(lambda v: self._set("bg", "" if v else self.bg._value))
        lay.addWidget(SettingRow("Arka plan", "Açık: oyundaki balonun / kartın rengi (İngilizcenin altındaki "
                                 "görüntüyle). Kapalı: seçtiğin renk.", self._pair(self.bg_auto, self.bg)))
        self.bg_opacity, row = self._slider("Arka planın opaklığı", "Seçtiğin arka plan rengi ne kadar örtsün "
                                            "(oyundaki renkte de: azaltınca İngilizce hafifçe görünür).", 0, 100,
                                            "bg_opacity")
        lay.addWidget(row)
        self.shadow = Toggle(False)
        self.shadow.toggled.connect(lambda v: self._set("shadow", bool(v)))
        lay.addWidget(SettingRow("Yazının çevresine kenar", "Açık renk yazıya koyu, koyu yazıya açık ince bir kenar: "
                                 "karışık zeminde daha kolay okunur.", self.shadow))
        self.icons = Toggle(True)
        self.icons.toggled.connect(lambda v: self._set("icons", bool(v)))
        lay.addWidget(SettingRow("Simgeler yazının içinde kalsın", "Kartlardaki küçük resimler ve tuş simgeleri "
                                 "Türkçede de aynı kelimelerin yanında çizilir.", self.icons))
        reset = QPushButton("Varsayılana dön")
        reset.clicked.connect(self._reset)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 6, 0, 0)
        bar.addWidget(reset)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.sync()

    # ---- building ----

    @staticmethod
    def _pair(toggle, button):
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(QLabel("Oyundaki"))
        h.addWidget(toggle)
        h.addWidget(button)
        return box

    def _slider(self, title, desc, lo, hi, key):
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(lo, hi)
        slider.setMinimumWidth(200)
        value = QLabel()
        value.setMinimumWidth(44)

        def changed(v):
            value.setText(f"{v}%")
            self._set(key, int(v))

        slider.valueChanged.connect(changed)
        slider.value_label = value
        h.addWidget(slider)
        h.addWidget(value)
        return slider, SettingRow(title, desc, box)

    # ---- values ----

    def look(self):
        return {**STYLE, "position": "cover", **((self.cfg.get("regions", {}).get(self.kind) or {}).get("game") or {})}

    def _set(self, key, value):
        if self._syncing:
            return
        game = self.cfg.setdefault("regions", {}).setdefault(self.kind, {}).setdefault("game", {})
        game[key] = value
        self.win.persist_config(("regions", self.kind, "game"))
        self.fg.setEnabled(not self.fg_auto.isChecked())
        self.bg.setEnabled(not self.bg_auto.isChecked())
        self.win.regions.restyle()

    def _reset(self):
        self.cfg.setdefault("regions", {}).setdefault(self.kind, {})["game"] = {}
        self.win.persist_config(("regions", self.kind, "game"))
        self.sync()
        self.win.regions.restyle()

    def sync(self):
        """Show the saved values (not changing them)."""
        look = self.look()
        self._syncing = True
        if self.position is not None:
            self.position.setCurrentIndex(max(0, self.position.findData(look["position"])))
        for slider, key in ((self.size, "size"), (self.min_size, "min_size"), (self.bg_opacity, "bg_opacity")):
            slider.setValue(int(look[key]))
            slider.value_label.setText(f"{int(look[key])}%")
        self.font.setCurrentIndex(max(0, self.font.findData(look["font"])))
        self.bold.setChecked(bool(look["bold"]))
        self.fg_auto.setChecked(not look["fg"])
        self.fg.set_value(look["fg"] or "#FFFFFF")
        self.fg.setEnabled(bool(look["fg"]))
        self.bg_auto.setChecked(not look["bg"])
        self.bg.set_value(look["bg"] or "#1D1F23")
        self.bg.setEnabled(bool(look["bg"]))
        self.shadow.setChecked(bool(look["shadow"]))
        self.icons.setChecked(bool(look["icons"]))
        self._syncing = False
