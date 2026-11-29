"""Area page: pick the subtitle area (and tune the white-text threshold) and the extra areas - hint box, phone,
mission objective - on the live PS5 picture; every extra area has its own reading filter and its own look on the TV."""
import os
import re
import subprocess
import threading
import time

import cv2
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSlider,
                               QVBoxLayout, QWidget)

from gt import config
from gt.capture import WindowGrabber
from gt.engine import Engine, calibrate
from gt.ocr import box_mask, letter_finder_model, make_ocr, text_mask
from gt.regions import FILTERS, area_cfg
from gt.remoteplay import RemotePlaySource, needs_link, uses_builtin
from gt.winutil import find_window

from .. import theme
from ..widgets import Card, Divider, ImageView, RegionSelector, SettingRow, Toggle, draw_lines_preview, icon_button
from ..game_look import GameLookPanel
from .tv_look import ColorButton

PREVIEW_WIDTH = 1280
# The areas that can be chosen here: subtitles (read line by line) and the extra areas (translated as one box).
AREAS = [("subtitle", "Altyazı"), ("objective", "Görev hedefi"), ("hint", "Görev / ipucu kutusu"),
         ("phone", "Mesaj bildirimi"), ("gta_phone", "GTA 6 telefon ve harita")]
LABELS = {"subtitle": "Altyazı alanı", "objective": "Görev hedefi", "hint": "Görev kutusu", "phone": "Mesaj bildirimi",
          "gta_phone": "GTA 6 telefon ve harita"}
PICK_HINTS = {
    "subtitle": "Oyunda bir altyazı ekrandayken görüntünün üstünde fareyle sürükle. İki satırlık altyazılara yer "
                "bırak, mermi sayısı gibi HUD yazılarını mümkünse dışarıda bırak. Seçim anında kaydedilir.",
    "objective": "Oyunda altyazının altında kısa görev yazısı (\"Go to the bank.\", \"Press □ to threaten the "
                 "teller\") çıkınca o satırı fareyle sürükle; uzayabileceği için biraz geniş seç. Altyazı okuyucu "
                 "bu alanı atlar: görev yazısı ayrı okunur, çevrilir ve TV'de kendi ayarlarıyla gösterilir.",
    "hint": "Oyunda bir görev / ipucu kutusu (\"Press L3 to swim faster…\") ekrandayken kutunun çıktığı yeri "
            "fareyle sürükle; kutu uzayabileceği için biraz geniş seç. Kutudaki bütün satırlar tek cümle gibi "
            "çevrilir ve TV'de tek kutuda, tuş simgeleriyle birlikte gösterilir.",
    "phone": "Oyunda mesaj gelince ekranın köşesinde (GTA 6'da sağ altta) çıkan bildirim kartının yerini fareyle "
             "sürükle. Gelen her mesaj çevrilir; TV'de nerede ve nasıl görüneceğini aşağıdan seç (oyundaki gibi: "
             "resim ve ad kalır, mesaj Türkçe olur; ya da kutuda, yanında, ekranın altında, altyazı gibi).",
    "gta_phone": "Burada alan seçilmez: oyunda telefonu eline alınca program telefonu kendisi bulur (eğik tutulsa, "
                 "elde oynasa da); haritayı açınca da yer kartlarını kendisi bulur. Bulduğu telefon görüntüde yeşil "
                 "çerçeveyle gösterilir. Türkçenin nerede görüneceğini aşağıdan seç.",
}
# The choices of where the Turkish goes, and one plain sentence each (shown under the list for the chosen one)
AREA_PLACES = (
    ("game:above", "Oyundaki gibi, İngilizcenin üstünde (önerilen)",
     "İngilizce kart olduğu gibi kalır; hemen üstünde onun Türkçe bir kopyası çıkar: aynı renk, aynı yazı, "
     "gönderenin resmi ve adı, emojiler. Üstte yer yoksa altında çıkar."),
    ("game:below", "Oyundaki gibi, İngilizcenin altında",
     "İngilizce kalır; hemen altında Türkçe kopyası çıkar (altta yer yoksa üstünde)."),
    ("game:cover", "Oyundaki gibi, İngilizcenin yerine",
     "İngilizce yazı silinir, aynı yere Türkçesi kartın kendi yazısıyla yazılır; kart, resim ve ad aynen kalır."),
    ("cover", "Kutu, İngilizcenin üstüne (örter)",
     "Koyu bir kutu İngilizcenin üstüne gelir, Türkçe kutunun içinde."),
    ("below", "Kutu, İngilizcenin altında", "İngilizce görünür kalır, Türkçe kutu hemen altında."),
    ("above", "Kutu, İngilizcenin üstünde", "İngilizce görünür kalır, Türkçe kutu hemen üstünde."),
    ("bottom", "Kutu, ekranın altında ortada", "Alan nerede olursa olsun Türkçe ekranın altında, ortada."),
    ("top", "Kutu, ekranın üstünde ortada", "Alan nerede olursa olsun Türkçe ekranın üstünde, ortada."),
    ("subtitle", "Altyazı gibi",
     "Türkçe, konuşma altyazısının yerinde ve TV Görünümü'ndeki altyazı ayarlarıyla çıkar (gönderenin adı renkli, "
     "başta)."),
)
PHONE_PLACES = (
    ("bubbles", "Telefonun yanında, baloncuklarda (önerilen)",
     "Telefonun boş tarafında her mesaj kendi hizasında bir baloncukta: gönderenin resmi ve adı, emojiler; senin "
     "mesajların mavi. Telefon elde sallansa da kıpırdamaz."),
    ("panel", "Telefonun yanında, tek panelde",
     "Bütün mesajlar telefonun yanında tek bir panelde alt alta (» ile başlayanlar senin mesajların)."),
    ("on", "Telefonun üstünde, oyundaki gibi",
     "Her mesajın Türkçesi telefonun kendi ekranında, kendi balonunda, telefonun eğikliğinde; telefon oyunun "
     "telefonu gibi Türkçe olur. Kaydırırken kalkar, durunca gelir; telefon elde çok sallanırsa biraz geriden gelir."),
    ("subtitle", "Altyazı gibi",
     "Yeni gelen mesajlar konuşma altyazısının yerinde, gönderenin adıyla (bir sohbet açılınca en çok son 3 mesaj)."),
)
MAP_PLACES = (
    ("card:above", "Kartın üstünde, Türkçe kopyası (önerilen)",
     "Haritadaki İngilizce kart kalır; hemen üstünde onun Türkçe kopyası çıkar (başlık, açıklama, etiketler, "
     "simgeler). Üstte yer yoksa altında, iki yanda da yer yoksa kartın kendi yerinde."),
    ("card:below", "Kartın altında, Türkçe kopyası", "İngilizce kart kalır, Türkçe kopyası hemen altında."),
    ("card:cover", "Kartın kendi yerinde",
     "Kartın açıklaması ve etiketleri silinir, aynı yere Türkçesi yazılır; yerin adı (başlık) aynen kalır."),
    ("subtitle", "Altyazı gibi", "Kartın Türkçesi yerin adıyla birlikte konuşma altyazısının yerinde çıkar."),
    ("off", "Kapalı", "Harita kartları çevrilmez."),
)


def _explain(choices, value):
    return next((text for v, _, text in choices if v == value), "")


_TOKEN_EN = re.compile(r"⟦\d+\|([^⟧]*)⟧")
_TOKEN_TR = re.compile(r"⟦\d+⟧")


class RegionPage(QWidget):
    title = "Altyazı Alanı"
    hint = ("Altyazının, görev yazısının, görev kutusunun ve telefon mesajlarının çıktığı yerleri seç; program "
            "yalnızca bu alanları okur.")

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.cfg = win.cfg
        self._grab = None
        self._seq = 0
        self._ocr = None
        self._last_ocr = 0.0
        self._last_find = 0.0
        self._crops = []          # the subtitle area's last pictures (for "Otomatik ayarla")
        self._syncing = False
        self._builtin = self._unlinked = False
        self.area = "subtitle"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        self.pick = pick = Card("1 · Alanı seç", PICK_HINTS["subtitle"])
        seg = QHBoxLayout()
        seg.setSpacing(8)
        seg.addWidget(QLabel("Hangi alan:"))
        self.area_group = QButtonGroup(self)
        self.area_buttons = {}
        for kind, text in AREAS:
            b = QPushButton(text)
            b.setObjectName("segButton")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=kind: self.select_area(k))
            self.area_group.addButton(b)
            self.area_buttons[kind] = b
            seg.addWidget(b)
        seg.addStretch(1)
        self.area_buttons["subtitle"].setChecked(True)
        pick.add_layout(seg)
        top = QHBoxLayout()
        self.window_label = QLabel()
        self.window_label.setObjectName("muted")
        self.open_chiaki_button = open_chiaki = icon_button(theme.Icon.OPEN, "chiaki-ng'yi aç")
        open_chiaki.clicked.connect(self.open_chiaki)
        reset = icon_button(theme.Icon.DELETE, "Seçimi temizle")
        reset.clicked.connect(self.clear_roi)
        top.addWidget(self.window_label, 1)
        top.addWidget(open_chiaki)
        top.addWidget(reset)
        pick.add_layout(top)
        self.selector = pick.add(RegionSelector(), 1)
        self.selector.set_roi(self.cfg.get("roi"))
        self.selector.roi_selected.connect(self.on_roi)
        lay.addWidget(pick, 3)

        self.tune = tune = Card("2 · Okumayı ayarla",
                                "Alttaki görüntüde harfler siyah, geri kalan her yer beyaz olmalı ve her satır yeşil "
                                "kutuya alınmalı. Değilse kaydırıcılarla ayarla.")
        self.preview = tune.add(ImageView("Önce bir alan seç", min_height=170))
        self.read_label = QLabel("Okunan: —")
        self.read_label.setWordWrap(True)
        self.read_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        tune.add(self.read_label)
        self.ai_toggle = Toggle(self.cfg.get("text_detect", "ai") == "ai")
        self.ai_toggle.toggled.connect(self._set_ai)
        self.ai_row = SettingRow("Altyazıyı yapay zekâ bulsun (önerilen)",
                                 "GTA 6 kayıtlarında ve binlerce farklı sahnede eğitilmiş bir model altyazı harflerini "
                                 "kendisi bulur: parlaklık ya da renk ayarı gerekmez; oyunda altyazı arka planı açık da "
                                 "olsa kapalı da olsa, açık renkli ve kalabalık sahnelerde de çalışır. Kapatırsan "
                                 "aşağıdaki eşiklerle okunur.", self.ai_toggle)
        tune.add(self.ai_row)
        self.v_slider, v_row = self._slider(
            "Parlaklık eşiği", "Altyazı harfleri bu değerden parlak olmalı. Arka plan da okunuyorsa yükselt, "
            "harfler kopuk görünüyorsa düşür.", 100, 255, "text_v_min")
        self.s_slider, s_row = self._slider(
            "Renk toleransı", "Beyaz yazı için düşük tut. Renkli (sarı vb.) altyazılı oyunlarda yükselt.",
            0, 255, "text_s_max")
        tune.add(v_row)
        tune.add(s_row)
        self.text_box = Toggle(bool(self.cfg.get("text_box")))
        self.text_box.toggled.connect(self._set_text_box)
        tune.add(box_row := SettingRow("Oyunda altyazı arka planı açık",
                            "Oyunun altyazı ayarlarında arka planı (yarı saydam ya da koyu kutu) açtıysan bunu da aç. "
                            "Harfler arkalarındaki kutuya göre okunur: görüntü soluk ya da renk tonu kaymış olsa da "
                            "eşik gerekmez, renkli konuşmacı adları kaçmaz. Oyunda kutu kapalıysa kapalı tut.",
                            self.text_box))
        buttons = QHBoxLayout()
        auto = icon_button(theme.Icon.SYNC, "Otomatik ayarla")
        auto.setToolTip("Ekranda bir altyazı varken bas: parlaklık ve renk eşiklerinin hepsini ve oyunun altyazı arka "
                        "planına göre okumayı dener, en iyi okuyanı seçer")
        auto.clicked.connect(self.auto_thresholds)
        self.auto_button = auto
        defaults = icon_button(theme.Icon.REFRESH, "Varsayılan ayarlar")
        defaults.clicked.connect(self.reset_thresholds)
        look = icon_button(theme.Icon.TV, "TV'de görünümü (boyut, renk, konum, tek satır)…")
        look.clicked.connect(lambda: self.win.go("TvLookPage"))
        buttons.addWidget(auto)
        buttons.addWidget(defaults)
        buttons.addWidget(look)
        buttons.addStretch(1)
        tune.add_layout(buttons)
        self._threshold_controls = [v_row, s_row, box_row, auto, defaults]
        self._show_ai()
        lay.addWidget(tune, 2)

        self.area_card = self._build_area_card()
        self.area_card.hide()
        lay.addWidget(self.area_card, 2)
        self.look_card = self._build_look_card()
        self.look_card.hide()
        lay.addWidget(self.look_card)
        self.phone_card = self._build_phone_card()
        self.phone_card.hide()
        lay.addWidget(self.phone_card)
        win.bridge.region_status.connect(self.on_region_status)

        self.timer = QTimer(self)
        self.timer.setInterval(66)
        self.timer.timeout.connect(self.tick)

    def _build_area_card(self):
        card = Card("2 · Bu alanın okunması",
                    "Alanda yazı çıkınca okunur, çevrilir ve TV'de tek kutuda gösterilir; yazı kaybolunca kutu da "
                    "kalkar. Tuş simgeleri (L3, R2, □ …) çeviride aynı yerde, aynı resimle durur.")
        self.area_toggle = Toggle(False)
        self.area_toggle.toggled.connect(self._set_enabled)
        card.add(SettingRow("Bu alanı çevir", "Kapalıyken bu alan hiç okunmaz.", self.area_toggle))
        card.add(Divider())
        self.filter = QComboBox()
        for value, label in FILTERS.items():
            self.filter.addItem(label, value)
        self.filter.currentIndexChanged.connect(lambda _: self._set_area("filter", self.filter.currentData()))
        card.add(SettingRow("Hangi yazılar okunsun",
                            "Alana giren tabela, afiş ya da sahne yazısı çevrilmesin diye. Koyu kutudaki beyaz yazı: "
                            "görev kutusu gibi siyah zeminde beyaz yazı. Kenarlıklı beyaz yazı: altyazı ve görev "
                            "hedefi gibi koyu kenarlı yazı. Alttaki görüntüde okunan yazılar yeşil, atlananlar "
                            "kırmızı çerçeveli.", self.filter))
        self.text_min, text_row = self._area_slider("Yazı parlaklığı",
                                                    "Harfler en az bu kadar parlak olmalı. Soluk tabelalar da "
                                                    "okunuyorsa yükselt, asıl yazı atlanıyorsa düşür.",
                                                    100, 255, "text_min")
        card.add(text_row)
        self.bg_max, self.bg_row = self._area_slider("Zemin koyuluğu",
                                                     "Kutunun zemini en fazla bu kadar açık olabilir. Kutu "
                                                     "atlanıyorsa yükselt, açık renkli tabelalar okunuyorsa düşür.",
                                                     20, 160, "bg_max")
        card.add(self.bg_row)
        card.add(Divider())
        self.skip_menus = Toggle(True)
        self.skip_menus.toggled.connect(lambda v: self._set_area("skip_menus", v))
        card.add(SettingRow("Menü yazılarını atla",
                            "Oyunun duraklatma menüsü, mağaza listeleri ve tuş çubukları (\"Game Store Help Photo "
                            "Studio\", \"SELECT EXIT\") kutuyla aynı görünse de çevrilmez: bütün kelimeleri büyük "
                            "harfle başlayan, noktalaması olmayan yazılar atlanır. Görev ipuçları cümle olduğu için "
                            "okunmaya devam eder.", self.skip_menus))
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        self.ignore = QLineEdit()
        self.ignore.setPlaceholderText("örnek: Photo Studio, Saved Outfits")
        self.ignore.setMinimumWidth(260)
        self.ignore.editingFinished.connect(self._set_ignore)
        add = icon_button(theme.Icon.ADD, "Ekrandakini ekle")
        add.setToolTip("Alanda şu an okunan yazıyı istisnalara ekler")
        add.clicked.connect(self._ignore_current)
        row.addWidget(self.ignore, 1)
        row.addWidget(add)
        card.add(SettingRow("İstisnalar", "Bu yazılardan birini içeren okuma hiç çevrilmez (virgülle ayır). "
                            "Atlanmasını istediğin şey ekrandayken \"Ekrandakini ekle\"ye bas.", box))
        self.builtin_note = QLabel("Bu alanlar yalnızca dahili Remote Play ile çalışır (PS5 Bağlantısı sayfası).")
        self.builtin_note.setObjectName("muted")
        self.builtin_note.setWordWrap(True)
        card.add(self.builtin_note)
        self.area_preview = card.add(ImageView("Önce alanı seç", min_height=150))
        self.area_status = QLabel("Durum: —")
        self.area_status.setObjectName("muted")
        card.add(self.area_status)
        self.area_read = QLabel("Okunan: —")
        self.area_read.setWordWrap(True)
        self.area_read.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.add(self.area_read)
        return card

    def _build_look_card(self):
        card = Card("3 · TV'de görünüm",
                    "Her alanın kendi ayarı var; değişiklik TV'de hemen görünür. Oyun yoksa \"TV'de örnek göster\" "
                    "ile dene.")
        self.place = QComboBox()
        for value, label, _ in AREA_PLACES:
            self.place.addItem(label, value)
        self.place.currentIndexChanged.connect(lambda _: self._set_place(self.place.currentData()))
        self.place_row = SettingRow("Türkçe nerede", _explain(AREA_PLACES, "game:above"), self.place)
        card.add(self.place_row)
        self.offset, self.offset_row = self._area_slider("Kenardan uzaklık", None, 0, 45, "offset", unit="%",
                                                         restyle=True)
        card.add(self.offset_row)
        self.align = QComboBox()
        self.align.addItem("Sola", "left")
        self.align.addItem("Ortaya", "center")
        self.align.currentIndexChanged.connect(lambda _: self._set_area("align", self.align.currentData(), True))
        self.align_row = SettingRow("Hizalama", "Ortaya: Türkçe, İngilizce yazının ortasına göre iki yana uzar "
                                    "(altyazının altındaki görev yazısı gibi).", self.align)
        card.add(self.align_row)
        card.add(Divider())
        self.size, size_row = self._area_slider("Yazı boyutu", "İngilizce yazının boyutuna göre. Sığmazsa "
                                                "kendiliğinden küçülür.", 50, 200, "size", unit="%", restyle=True)
        card.add(size_row)
        self.keep_lines = Toggle(True)
        self.keep_lines.toggled.connect(lambda v: self._set_area("keep_lines", v, True))
        keep_row = SettingRow("Satır sayısı İngilizceyle aynı",
                              "Türkçe, İngilizce kaç satırsa o kadar satırda gösterilir (\"Paradise Taxi / "
                              "Dialing...\" iki satır kalır); sığmazsa yazı biraz küçülür. Kapalıyken kutu aşağı "
                              "doğru uzar.", self.keep_lines)
        card.add(keep_row)
        self.fg = ColorButton(lambda v: self._set_area("fg", v, True))
        fg_row = SettingRow("Yazı rengi", None, self.fg)
        card.add(fg_row)
        self.bg = ColorButton(lambda v: self._set_area("bg", v, True))
        bg_row = SettingRow("Kutu rengi", None, self.bg)
        card.add(bg_row)
        self.opacity, opacity_row = self._area_slider("Kutunun opaklığı", "0: kutu yok, yazı gölgeli. 100: "
                                                      "İngilizceyi tamamen kapatır.", 0, 100, "opacity", unit="%",
                                                      restyle=True)
        card.add(opacity_row)
        self.box_rows = [size_row, keep_row, fg_row, bg_row, opacity_row]
        # "Oyundaki gibi": its own look settings, one set per area
        self.game_looks = {}
        for kind in ("objective", "hint", "phone"):
            panel = GameLookPanel(self.win, kind, positions=False)
            panel.setVisible(False)
            card.add(panel)
            self.game_looks[kind] = panel
        row = QHBoxLayout()
        sample = icon_button(theme.Icon.TV, "TV'de örnek göster")
        sample.clicked.connect(lambda: self.win.regions.preview(self.area))
        row.addWidget(sample)
        row.addStretch(1)
        card.add_layout(row)
        return card

    def _build_phone_card(self):
        card = Card("2 · GTA 6 telefonu ve haritası",
                    "Burada alan seçmen gerekmez: oyunda telefonu eline alınca ya da haritayı açınca program onları "
                    "kendisi bulur, okur ve çevirir. Aşağıda ikisi için ayrı ayrı Türkçenin nerede çıkacağını seç; "
                    "seçtiğin şeyin ne yaptığı listenin altında yazar, görünüm ayarları (boyut, yazı tipi, renk) da "
                    "hemen altında açılır. Yalnız GTA 6'da (ya da oyun henüz tanınmadan) çalışır. Sağ altta çıkan "
                    "mesaj bildirimi için üstteki \"Mesaj bildirimi\" düğmesine bas.")
        card.add(QLabel("<b>Telefon</b>"))
        self.phone_toggle = Toggle(True)
        self.phone_toggle.toggled.connect(lambda v: self._set_phone("enabled", v))
        card.add(SettingRow("Telefonu çevir", "Kapalıyken telefon aranmaz.", self.phone_toggle))
        self.phone_place = QComboBox()
        for value, label, _ in PHONE_PLACES:
            self.phone_place.addItem(label, value)
        self.phone_place.currentIndexChanged.connect(
            lambda _: self._set_phone("place", self.phone_place.currentData()))
        self.phone_place_row = SettingRow("Telefon mesajları nerede", _explain(PHONE_PLACES, "bubbles"),
                                          self.phone_place)
        card.add(self.phone_place_row)
        self.phone_game_title = QLabel("<b>Telefonun üstündeki Türkçe</b>")
        card.add(self.phone_game_title)
        self.phone_game = GameLookPanel(self.win, "gta_phone", positions=False)
        card.add(self.phone_game)
        self.phone_beside_title = QLabel("<b>Telefonun yanındaki Türkçe</b>")
        card.add(self.phone_beside_title)
        self.phone_size, size_row = self._phone_slider("Yazı boyutu", "Sığmazsa kendiliğinden küçülür.", 60, 160,
                                                       "size", "%")
        card.add(size_row)
        self.phone_fg = ColorButton(lambda v: self._set_phone("fg", v))
        fg_row = SettingRow("Yazı rengi", None, self.phone_fg)
        card.add(fg_row)
        self.phone_bg = ColorButton(lambda v: self._set_phone("bg", v))
        bg_row = SettingRow("Panel / etiket rengi", "Baloncuklarda sohbetin adı ve kısa yazıların etiketi.",
                            self.phone_bg)
        card.add(bg_row)
        self.phone_opacity, opacity_row = self._phone_slider("Panelin opaklığı",
                                                             "0: panel yok, yazı gölgeli. Baloncuklar en az %85.", 0,
                                                             100, "opacity", "%")
        card.add(opacity_row)
        self.phone_beside = [self.phone_beside_title, size_row, fg_row, bg_row, opacity_row]
        card.add(Divider())
        card.add(QLabel("<b>Harita</b> — imleci haritada bir dükkânın, bankanın ya da görevin üstüne getirince "
                        "çıkan kart (harita kımıldarken kalkar, durunca ~1 sn'de gelir)"))
        self.map_place = QComboBox()
        for value, label, _ in MAP_PLACES:
            self.map_place.addItem(label, value)
        self.map_place.currentIndexChanged.connect(lambda _: self._set_map(self.map_place.currentData()))
        self.map_place_row = SettingRow("Harita kartları nerede", _explain(MAP_PLACES, "card:above"), self.map_place)
        card.add(self.map_place_row)
        self.map_game_title = QLabel("<b>Harita kartındaki Türkçe</b>")
        card.add(self.map_game_title)
        self.map_game = GameLookPanel(self.win, "gta_map", positions=False)
        card.add(self.map_game)
        card.add(Divider())
        self.phone_status = QLabel("Durum: —")
        self.phone_status.setObjectName("muted")
        card.add(self.phone_status)
        self.phone_read = QLabel("Okunan: —")
        self.phone_read.setWordWrap(True)
        self.phone_read.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.add(self.phone_read)
        return card

    def _phone_slider(self, title, desc, lo, hi, key, unit=""):
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(lo, hi)
        slider.setMinimumWidth(220)
        value = QLabel()
        value.setMinimumWidth(44)

        def changed(v):
            value.setText(f"{v}{unit}")
            self._set_phone(key, v)

        slider.valueChanged.connect(changed)
        slider.value_label = value
        slider.unit = unit
        h.addWidget(slider)
        h.addWidget(value)
        return slider, SettingRow(title, desc, box)

    def _set_phone(self, key, value):
        """A GTA 6 phone setting changed: kept at once, the TV panel gets the new look right away."""
        if self._syncing:
            return
        self.cfg.setdefault("regions", {}).setdefault("gta_phone", {})[key] = value
        self.win.persist_config(("regions", "gta_phone", key))
        self.win.regions.restyle()
        if key == "place":
            self._explain_row(self.phone_place_row, PHONE_PLACES, value)
            self._show_phone_looks()
        if key == "enabled":
            self._show_phone_status()

    def _set_map(self, value):
        """GTA 6's map cards: a Turkish copy over / under the card, on the card, as a subtitle, off; kept at once."""
        if self._syncing:
            return
        look = self.cfg.setdefault("regions", {}).setdefault("gta_map", {})
        look["enabled"] = value != "off"
        if value.startswith("card:"):
            look["place"] = "card"
            look.setdefault("game", {})["position"] = value.split(":", 1)[1]
            self.win.persist_config(("regions", "gta_map", "game"))
        elif value != "off":
            look["place"] = value
        self.win.persist_config(("regions", "gta_map", "enabled"))
        self.win.persist_config(("regions", "gta_map", "place"))
        self._explain_row(self.map_place_row, MAP_PLACES, value)
        self.win.regions.restyle()
        self._show_phone_looks()

    def _map_value(self):
        look = self.win.regions.map_look()
        if not look.get("enabled", True):
            return "off"
        if look.get("place", "card") == "card":
            return "card:" + ((look.get("game") or {}).get("position") or "cover")
        return look.get("place")

    def _sync_phone_card(self):
        look = self.win.regions.phone_look()
        self._syncing = True            # showing the saved values, not changing them
        self.map_place.setCurrentIndex(max(0, self.map_place.findData(self._map_value())))
        self._explain_row(self.map_place_row, MAP_PLACES, self._map_value())
        self.phone_toggle.setChecked(bool(look.get("enabled")))
        self.phone_place.setCurrentIndex(max(0, self.phone_place.findData(look.get("place", "bubbles"))))
        self._explain_row(self.phone_place_row, PHONE_PLACES, look.get("place", "bubbles"))
        for slider, key in ((self.phone_size, "size"), (self.phone_opacity, "opacity")):
            slider.setValue(int(look[key]))
            slider.value_label.setText(f"{int(look[key])}{slider.unit}")
        self.phone_fg.set_value(look["fg"])
        self.phone_bg.set_value(look["bg"])
        self.phone_game.sync()
        self.map_game.sync()
        self._syncing = False
        self._show_phone_looks()
        self._show_phone_status()

    def _show_phone_looks(self):
        """Only the look settings of the chosen places are shown."""
        place = self.win.regions.phone_look().get("place", "bubbles")
        self.phone_game_title.setVisible(place == "on")
        self.phone_game.setVisible(place == "on")
        for w in self.phone_beside:
            w.setVisible(place in ("bubbles", "panel"))
        map_look = self.win.regions.map_look()
        on_card = map_look.get("enabled", True) and map_look.get("place", "card") == "card"
        self.map_game_title.setVisible(on_card)
        self.map_game.setVisible(on_card)

    def _show_phone_status(self, text=None):
        if text is None:
            text = ("kapalı" if not self.win.regions.phone_look().get("enabled") else
                    "telefon açık" if self.win.regions._phone.get("open") else "telefon bekleniyor")
        self.phone_status.setText(f"Durum: {text}")
        last = self.win.regions.last.get("gta_phone")
        if last:
            en, tr = last["en"].replace("\n", " / "), last["tr"].replace("\n", " / ")
            self.phone_read.setText(f"Okunan: {en}\nÇeviri ({last['via']}): {tr}")

    def _area_slider(self, title, desc, lo, hi, key, unit="", restyle=False):
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(lo, hi)
        slider.setMinimumWidth(220)
        value = QLabel()
        value.setMinimumWidth(44)

        def changed(v):
            value.setText(f"{v}{unit}")
            self._set_area(key, v, restyle)

        slider.valueChanged.connect(changed)
        slider.value_label = value
        slider.unit = unit
        h.addWidget(slider)
        h.addWidget(value)
        return slider, SettingRow(title, desc, box)

    # ---- areas ----

    def _area_cfg(self, kind):
        """The area's settings in cfg (missing keys filled in from the defaults)."""
        a = self.cfg.setdefault("regions", {}).setdefault(kind, {})
        for key, value in area_cfg(self.cfg, kind).items():
            a.setdefault(key, value)
        return a

    def current_roi(self, kind=None):
        kind = kind or self.area
        if kind == "gta_phone":
            return None                     # found by itself, no area
        if kind == "subtitle":
            return self.cfg.get(self.roi_key)
        return self._area_cfg(kind).get("roi")

    def select_area(self, kind):
        self.area = kind
        self.area_buttons[kind].setChecked(True)
        if self.pick.hint_label is not None:
            self.pick.hint_label.setText(PICK_HINTS[kind])
        self.selector.set_roi(self.current_roi(), LABELS[kind])
        self.selector.set_others([(LABELS[k], self.current_roi(k)) for k, _ in AREAS
                                  if k not in (kind, "gta_phone")])
        boxed = kind not in ("subtitle", "gta_phone")
        self.tune.setVisible(kind == "subtitle")
        self.area_card.setVisible(boxed)
        self.look_card.setVisible(boxed)
        self.phone_card.setVisible(kind == "gta_phone")
        self.win.regions.watching = {kind} if boxed and self.isVisible() else set()
        if kind == "gta_phone":
            self._sync_phone_card()
        elif kind != "subtitle":
            a = self._area_cfg(kind)
            self._syncing = True            # showing the saved values, not changing them
            self.area_toggle.setChecked(bool(a.get("enabled")))
            self.filter.setCurrentIndex(max(0, self.filter.findData(a["filter"])))
            self.place.setCurrentIndex(max(0, self.place.findData(self._place_value(a))))
            self._explain_row(self.place_row, AREA_PLACES, self._place_value(a))
            self.align.setCurrentIndex(max(0, self.align.findData(a["align"])))
            for slider, key in ((self.text_min, "text_min"), (self.bg_max, "bg_max"), (self.offset, "offset"),
                                (self.size, "size"), (self.opacity, "opacity")):
                slider.setValue(int(a[key]))
                slider.value_label.setText(f"{int(a[key])}{slider.unit}")
            self.fg.set_value(a["fg"])
            self.skip_menus.setChecked(bool(a.get("skip_menus")))
            self.keep_lines.setChecked(bool(a.get("keep_lines", True)))
            self.ignore.setText(", ".join(a.get("ignore") or []))
            self.bg.set_value(a["bg"])
            self._syncing = False
            self._show_rows_for_settings(a)
            self.builtin_note.setVisible(not self._builtin)
            self.area_status.setText("Durum: " + ("açık" if a.get("enabled") and a.get("roi") else "kapalı"))
            self._show_last()

    def _set_enabled(self, on):
        if self._syncing:
            return
        self._area_cfg(self.area)["enabled"] = on
        self.win.persist_config(("regions", self.area, "enabled"))
        self.area_status.setText("Durum: " + ("açık" if on and self.current_roi() else "kapalı"))

    @staticmethod
    def _place_value(a):
        """An area's place as the list has it ("game:above": the game's way, over the English)."""
        if a.get("place") == "game":
            return "game:" + ((a.get("game") or {}).get("position") or "cover")
        return a.get("place", "cover")

    @staticmethod
    def _explain_row(row, choices, value):
        """The sentence under a list: what the chosen place does."""
        label = getattr(row, "desc_label", None)
        if label is None:
            label = next((w for w in row.findChildren(QLabel) if w.objectName() == "muted"), None)
            row.desc_label = label
        if label is not None:
            label.setText(_explain(choices, value))

    def _set_place(self, value):
        """An area's place chosen: the game's way (with over / under / instead of the English) or a box / subtitle."""
        if self._syncing or self.area == "subtitle":
            return
        a = self._area_cfg(self.area)
        if value.startswith("game:"):
            a["place"] = "game"
            a.setdefault("game", {})["position"] = value.split(":", 1)[1]
            self.win.persist_config(("regions", self.area, "game"))
        else:
            a["place"] = value
        self.win.persist_config(("regions", self.area, "place"))
        self._explain_row(self.place_row, AREA_PLACES, value)
        self._show_rows_for_settings(a)
        self.win.regions.restyle()

    def _set_area(self, key, value, restyle=False):
        """An area setting changed: kept at once (like the area itself), the TV gets the new look right away."""
        if self._syncing or self.area == "subtitle":
            return
        a = self._area_cfg(self.area)
        a[key] = value
        self.win.persist_config(("regions", self.area, key))
        self._show_rows_for_settings(a)
        if restyle:
            self.win.regions.restyle()

    def _set_ignore(self):
        if self._syncing or self.area == "subtitle":
            return
        phrases = [p.strip() for p in self.ignore.text().split(",") if p.strip()]
        if phrases != (self._area_cfg(self.area).get("ignore") or []):
            self._set_area("ignore", phrases)

    def _ignore_current(self):
        """The text the area reads now becomes an exception (the menu that is on screen)."""
        info = self.win.regions.debug.get(self.area) or {}
        texts = [r["text"].strip() for r in info.get("rows", []) if r.get("text", "").strip()]
        if not texts:
            self.win.show_message("Alanda şu an okunan bir yazı yok.", error=True)
            return
        current = [p.strip() for p in self.ignore.text().split(",") if p.strip()]
        for t in texts:
            t = t.replace(",", " ")
            if t not in current:
                current.append(t)
        self.ignore.setText(", ".join(current))
        self._set_ignore()
        self.win.show_message(f"İstisnalara eklendi: {', '.join(texts)[:120]}")

    def _show_rows_for_settings(self, a):
        """Only the controls that matter for the chosen filter / place are shown."""
        self.bg_row.setVisible(a["filter"] == "dark_box")
        fixed = a["place"] in ("top", "bottom")
        boxed = a["place"] not in ("game", "subtitle")
        self.offset_row.setVisible(fixed)
        self.align_row.setVisible(boxed and not fixed)
        for w in self.box_rows:
            w.setVisible(boxed)
        for kind, panel in self.game_looks.items():
            panel.setVisible(a["place"] == "game" and kind == self.area)
            if kind == self.area:
                panel.sync()

    def on_region_status(self, kind, text):
        if kind == "gta_phone":
            if self.area == "gta_phone":
                self._show_phone_status(text)
            return
        if kind == self.area:
            self.area_status.setText(f"Durum: {text}")
            self._show_last()

    def _draw_area_rows(self, crop):
        """The area's picture with the text pieces of its last reading: green = read, red = left out by the
        filter (the reason next to it)."""
        info = self.win.regions.debug.get(self.area)
        if not info or tuple(info["size"]) != (crop.shape[1], crop.shape[0]) or time.monotonic() - info["time"] > 5:
            return crop
        out = crop.copy()
        for r in info["rows"]:
            x0, y0, x1, y1 = (int(v) for v in r["rect"])
            color = (80, 200, 80) if r["ok"] else (60, 60, 230)
            cv2.rectangle(out, (x0, y0), (x1, y1), color, 2)
            if not r["ok"] and r.get("why"):
                label = r["why"].translate(str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU"))
                cv2.putText(out, label, (x0 + 2, max(12, y0 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1,
                            cv2.LINE_AA)
        return out

    def _show_last(self):
        last = self.win.regions.last.get(self.area)
        if not last:
            self.area_read.setText("Okunan: —")
            return
        en = _TOKEN_EN.sub(lambda m: f"[{m.group(1)}]", last["en"]).replace("\n", " / ")
        tr = _TOKEN_TR.sub("[tuş]", last["tr"]).replace("\n", " / ")
        self.area_read.setText(f"Okunan: {en}\nÇeviri ({last['via']}): {tr}")

    # ---- controls ----

    def reverted(self):
        """Settings went back to the saved ones: show the saved thresholds."""
        self.ai_toggle.blockSignals(True)
        self.ai_toggle.setChecked(self.cfg.get("text_detect", "ai") == "ai")
        self.ai_toggle.blockSignals(False)
        self._show_ai()
        self.text_box.blockSignals(True)
        self.text_box.setChecked(bool(self.cfg.get("text_box")))
        self.text_box.blockSignals(False)
        for slider, value, key in getattr(self, "_sliders", []):
            slider.blockSignals(True)
            slider.setValue(self.cfg[key])
            slider.blockSignals(False)
            value.setText(str(self.cfg[key]))
        self.select_area(self.area)

    def _slider(self, title, desc, lo, hi, key):
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(lo, hi)
        slider.setValue(self.cfg[key])
        slider.setMinimumWidth(260)
        value = QLabel(str(self.cfg[key]))
        value.setMinimumWidth(32)

        def changed(v):
            value.setText(str(v))
            self.cfg[key] = v
            self.win.save_config()

        slider.valueChanged.connect(changed)
        self._sliders = getattr(self, "_sliders", []) + [(slider, value, key)]
        h.addWidget(slider)
        h.addWidget(value)
        return slider, SettingRow(title, desc, box)

    def _set_text_box(self, on):
        self.cfg["text_box"] = bool(on)
        self.win.save_config()

    def _ai(self):
        """The trained finder is on and its file is there."""
        engine = getattr(self.win, "engine", None)
        return engine.finder(self.cfg) if engine is not None else None

    def _set_ai(self, on):
        self.cfg["text_detect"] = "ai" if on else "threshold"
        self.win.save_config()
        self._show_ai()

    def _show_ai(self):
        """With the trained finder on, the threshold controls are not needed (hidden); without its file there is
        nothing to choose."""
        has_model = letter_finder_model() is not None
        self.ai_row.setVisible(has_model)
        ai = has_model and self.cfg.get("text_detect", "ai") == "ai"
        for w in self._threshold_controls:
            w.setVisible(not ai)
        self.tune.hint_label.setText(
            "Alttaki görüntüde yapay zekânın bulduğu harfler siyah görünür ve her altyazı satırı yeşil kutuya alınır."
            if ai else "Alttaki görüntüde harfler siyah, geri kalan her yer beyaz olmalı ve her satır yeşil kutuya "
                       "alınmalı. Değilse kaydırıcılarla ayarla.")

    def auto_thresholds(self):
        """Tries every brightness / colour pair on the last moments of the subtitle area and keeps the best."""
        crops = self._crops[::3][-4:]
        if not crops or self.area != "subtitle":
            self.win.show_message("Önce altyazı alanını seç; ekranda bir altyazı varken bas.", error=True)
            return
        self.auto_button.setEnabled(False)
        self.auto_button.setText("  Ayarlanıyor…")
        cfg, roi = dict(self.cfg), self.current_roi()

        def work():
            try:
                if self._ocr is None:
                    self._ocr = make_ocr(cfg["ocr_engine"], accurate=False)
                result = calibrate(cfg, crops, roi, self._ocr)
            except Exception as e:  # noqa: BLE001 - shown to the user
                result = e
            QTimer.singleShot(0, self, lambda: self._auto_done(result))

        threading.Thread(target=work, daemon=True).start()

    def _auto_done(self, result):
        self.auto_button.setEnabled(True)
        self.auto_button.setText(f"{theme.Icon.SYNC}  Otomatik ayarla")
        if isinstance(result, Exception):
            self.win.show_message(f"Otomatik ayar yapılamadı: {result}", error=True)
            return
        v_min, s_max, text, score, on_box = result
        if score < 8 or not text:
            self.win.show_message("Ekranda okunacak bir altyazı bulunamadı. Oyunda bir altyazı çıkınca tekrar bas.",
                                  error=True)
            return
        self.v_slider.setValue(v_min)
        self.s_slider.setValue(s_max)
        self.text_box.setChecked(on_box)
        how = "oyunun altyazı arka planına göre okunuyor" if on_box else f"parlaklık {v_min}, renk {s_max}"
        self.win.show_message(f"Ayarlandı: {how}. Okunan: {text.splitlines()[0][:80]} "
                              f"(beğendiysen üstteki çubuktan Kaydet).")

    def reset_thresholds(self):
        self.v_slider.setValue(config.DEFAULTS["text_v_min"])
        self.s_slider.setValue(config.DEFAULTS["text_s_max"])
        self.text_box.setChecked(config.DEFAULTS["text_box"])

    @property
    def roi_key(self):
        """The built-in Remote Play picture has no window frame around it, so it has its own area."""
        return "roi_builtin" if self._builtin else "roi"

    def on_roi(self, roi):
        if self.area == "gta_phone":
            self.selector.set_roi(None)     # no area to choose: the phone is found by itself
            return
        if self.area == "subtitle":
            self.cfg[self.roi_key] = roi
            self.win.persist_config(self.roi_key)
        else:
            a = self._area_cfg(self.area)
            a["roi"] = roi
            a["enabled"] = True             # chosen: meant to be used
            self.win.persist_config(("regions", self.area, "roi"), ("regions", self.area, "enabled"))
            self.select_area(self.area)
        self.win.refresh_banner()

    def clear_roi(self):
        if self.area == "gta_phone":
            return
        if self.area == "subtitle":
            self.cfg[self.roi_key] = None
            self.preview.clear_image("Önce bir alan seç")
            self.win.persist_config(self.roi_key)
        else:
            self._area_cfg(self.area)["roi"] = None
            self.area_preview.clear_image("Önce alanı seç")
            self.win.persist_config(("regions", self.area, "roi"))
        self.selector.set_roi(None)
        self.win.refresh_banner()

    def open_chiaki(self):
        path = self.cfg["chiaki_path"]
        if os.path.exists(path):
            subprocess.Popen([path], cwd=os.path.dirname(path))
        else:
            self.win.show_message("chiaki-ng bulunamadı. PS5 Bağlantısı sayfasında (Gelişmiş) yerini seç.", error=True)

    # ---- live picture ----

    def showEvent(self, e):
        super().showEvent(e)
        self._builtin = uses_builtin(self.cfg)
        self._unlinked = not self._builtin and needs_link(self.cfg)
        self.open_chiaki_button.setVisible(not self._builtin and not self._unlinked)
        self.select_area(self.area)
        self.timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.win.regions.watching = set()
        self.timer.stop()
        self._close_grab()

    def _close_grab(self):
        if self._grab:
            self._grab.stop()
            self._grab = None

    def tick(self):
        if self._builtin:
            if self._grab is None:
                self._grab = RemotePlaySource(self.win.rp)
                self._seq = 0
            rp = self.win.rp
            self.window_label.setText(f"Dahili Remote Play: {rp.text or 'başlatılıyor…'}  (chiaki-ng kapalı olmalı)")
            if not rp.seq:
                self.selector.clear_frame("PS5 görüntüsü bekleniyor…")
        elif self._unlinked:
            self.window_label.setText("PS5 henüz bağlanmadı. Önce PS5 Bağlantısı sayfasından PS5'i bağla.")
            self.selector.clear_frame("PS5 bağlanınca görüntü burada çıkar")
            return
        elif self._grab is None or self._grab.closed:
            self._close_grab()
            now = time.monotonic()
            if now - self._last_find < 1.0:
                return
            self._last_find = now
            hwnd, title = find_window(self.cfg["window_process"])
            if not hwnd:
                self.window_label.setText("chiaki-ng penceresi bulunamadı. Aç, PS5'e bağlan ve pencereyi küçültme.")
                self.selector.clear_frame("chiaki-ng penceresi bekleniyor…")
                return
            self.window_label.setText(f"Pencere: {title}")
            self._grab = WindowGrabber(hwnd)
            self._seq = 0
        self._seq, item = self._grab.next(self._seq, timeout=0)
        if item is None:
            return
        frame = item[1]
        h, w = frame.shape[:2]
        corners = self.win.regions._phone.get("corners") if self.area == "gta_phone" else None
        if corners is not None and self.win.regions._phone.get("open"):
            frame = frame.copy()
            cv2.polylines(frame, [corners.astype("int32")], True, (80, 200, 80), 4)
        scale = min(1.0, PREVIEW_WIDTH / w)
        self.selector.set_frame(cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                                if scale < 1 else frame)
        roi = self.current_roi()
        if not roi:
            return
        x, y, rw, rh = roi
        crop = frame[int(y * h):int((y + rh) * h), int(x * w):int((x + rw) * w)]
        if crop.size == 0:
            return
        if self.area != "subtitle":
            self.area_preview.set_image(self._draw_area_rows(crop))
            return
        self._crops = (self._crops + [crop.copy()])[-12:]       # the last moments, for "Otomatik ayarla"
        boxes = None
        finder = self._ai()
        if finder is not None:
            mask, boxes = Engine.find_letters(finder, self.cfg, crop, roi)
        elif self.cfg.get("text_box"):
            mask = box_mask(crop)
            boxes = Engine.lines(self.cfg, crop, mask, roi)
        if not boxes and finder is None:
            mask = text_mask(crop, self.cfg["text_v_min"], self.cfg["text_s_max"])
            boxes = Engine.lines(self.cfg, crop, mask, roi)
        self.preview.set_image(draw_lines_preview(crop, mask, boxes))
        if time.monotonic() - self._last_ocr > 0.5:
            self._last_ocr = time.monotonic()
            if self._ocr is None:
                self._ocr = make_ocr(self.cfg["ocr_engine"], accurate=False)
            text = self._ocr.read(crop, mask, boxes=boxes)
            self.read_label.setText(f"Okunan: {text or '—'}")
