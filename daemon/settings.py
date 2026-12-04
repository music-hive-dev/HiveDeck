#!/usr/bin/python3
"""HiveDeck settings: every change is saved at once, and the daemon applies it live."""
import copy
import subprocess
import sys

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QImage, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QFontComboBox, QFormLayout,
    QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPushButton, QSlider, QSpinBox, QTabWidget, QVBoxLayout,
    QWidget,
)

import config
from textimage import render, render_pause, text_height

ZOOM = 3
HANDLE = 10  # size of the resize handle in window pixels
NAMES = {"cover": "Cover art", "bar": "Progress bar", "title": "Title",
         "artist": "Artist", "album": "Album", "pos": "Elapsed time",
         "state": "Paused text", "len": "Track length", "player": "Player name",
         "pause": "Pause symbol", "volume": "Volume"}
SAMPLE = {"title": "夜に駆ける – A long sample title that scrolls", "artist": "YOASOBI · 아이유",
          "album": "Sample album", "pos": "1:23", "state": "paused", "len": "4:56",
          "player": "musichive", "volume": "45%"}


class Preview(QWidget):
    """The screen, enlarged. Drag to move, drag the corner to resize, arrows nudge."""

    selected = Signal(str)
    edited = Signal()

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.current = "title"
        self.drag = None  # (mode, mouse position, element at the start)
        self.cache = {}
        self.setFixedSize(config.WIDTH * ZOOM, config.HEIGHT * ZOOM)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

    def item(self, name=None):
        return self.settings["elements"][name or self.current]

    def area(self, name):
        """The element's rectangle in screen pixels."""
        item = self.item(name)
        if name == "cover":
            height = item["w"]
        elif "h" in item:
            height = item["h"]
        else:
            height = text_height(item["size"])
        return QRect(item["x"], item["y"], item["w"], height)

    def zoomed(self, name):
        r = self.area(name)
        return QRect(r.x() * ZOOM, r.y() * ZOOM, r.width() * ZOOM, r.height() * ZOOM)

    def handle(self, name):
        corner = self.zoomed(name).bottomRight()
        half = QPoint(HANDLE // 2, HANDLE // 2)
        # Kept inside the preview, so it can always be grabbed
        corner = QPoint(min(corner.x(), self.width() - HANDLE // 2),
                        min(corner.y(), self.height() - HANDLE // 2))
        return QRect(corner - half, corner + half)

    def text_image(self, name):
        item = self.item(name)
        back = QColor(self.settings["background"])
        if name == "volume":
            item = config.volume_style(item)
            back = QColor(item["box"])
        cjk = self.settings["cjk_font"]
        key = (name, *(v for k, v in item.items() if k not in ("show", "x", "y")), back.name(),
               cjk)
        if key not in self.cache:
            if name == "pause":
                width, height, pixels = render_pause(item, True)
            elif name == "volume":
                width, height, pixels = render(item, SAMPLE[name], False, cjk)
            else:
                width, height, pixels = render(item, SAMPLE[name], name in config.SCROLLING, cjk)
            width, row = min(width, item["w"]), (width + 3) // 4
            color = QColor(item["color"])
            image = QImage(width, height, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            # Same four levels as on the board
            shades = [QColor(*(b + (c - b) * level // 3 for b, c in
                               zip(back.getRgb()[:3], color.getRgb()[:3])))
                      for level in range(4)]
            for y in range(height):
                for x in range(width):
                    level = pixels[y * row + x // 4] >> (6 - 2 * (x % 4)) & 3
                    if level:
                        image.setPixelColor(x, y, shades[level])
            if len(self.cache) > 200:
                self.cache.clear()
            self.cache[key] = image
        return self.cache[key]

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.settings["background"]))
        for name in self.visible():
            item = self.item(name)
            r = self.zoomed(name)
            if name == "cover":
                gradient = QLinearGradient(r.topLeft(), r.bottomRight())
                gradient.setColorAt(0, QColor("#4060a0"))
                gradient.setColorAt(1, QColor("#a04070"))
                painter.fillRect(r, gradient)
                painter.setPen(Qt.GlobalColor.white)
                painter.drawText(r, Qt.AlignmentFlag.AlignCenter, "Cover")
            elif name == "volume":
                self.paint_volume(painter, item, r)
            elif name == "bar":
                painter.fillRect(r, QColor(item["back"]))
                painter.fillRect(QRect(r.x(), r.y(), r.width() // 3, r.height()),
                                 QColor(item["color"]))
            else:
                painter.drawImage(r, self.text_image(name))
        if self.item()["show"]:
            painter.setPen(QPen(QColor("#3daee9"), 1, Qt.PenStyle.DashLine))
            painter.drawRect(self.zoomed(self.current).adjusted(0, 0, -1, -1))
            painter.fillRect(self.handle(self.current), QColor("#3daee9"))

    def visible(self):
        """Elements to draw, bottom first. The volume only pops up on the board,
        so it is drawn (and can be grabbed) only while it is selected."""
        return [name for name, item in self.settings["elements"].items()
                if item["show"] and (name != "volume" or self.current == "volume")]

    def paint_volume(self, painter, item, r):
        """Like Volume in firmware/code.py: border, text, and a bar if there is room."""
        text = self.text_image("volume")
        height = max(item["h"], text.height() + 2)
        r.setHeight(height * ZOOM)
        painter.fillRect(r, QColor(item["back"]))
        painter.fillRect(r.adjusted(ZOOM, ZOOM, -ZOOM, -ZOOM), QColor(item["box"]))
        pad, bar_h = 4, 4
        bar = height >= text.height() + bar_h + 2 * pad
        bar_y = height - pad - bar_h
        room = bar_y if bar else height
        top = max(1, (room - text.height()) // 2)
        painter.drawImage(QRect(r.x() + 2 * ZOOM, r.y() + top * ZOOM,
                                text.width() * ZOOM, text.height() * ZOOM), text)
        if bar:
            x = pad + 2
            width = item["w"] - 2 * x
            y = r.y() + bar_y * ZOOM
            painter.fillRect(QRect(r.x() + x * ZOOM, y, width * ZOOM, bar_h * ZOOM),
                             QColor(item["back"]))
            painter.fillRect(QRect(r.x() + x * ZOOM, y, width * 45 // 100 * ZOOM, bar_h * ZOOM),
                             QColor(item["color"]))

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position().toPoint()
        if self.item()["show"] and self.handle(self.current).contains(pos):
            self.drag = ("resize", pos, dict(self.item()))
            return
        # Topmost first, but keep the selected one if it is under the mouse
        names = list(reversed(self.visible()))
        if self.current in names:
            names.insert(0, self.current)
        for name in names:
            if self.zoomed(name).contains(pos):
                self.select(name)
                self.drag = ("move", pos, dict(self.item()))
                return

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if not self.drag:
            over = self.item()["show"] and self.handle(self.current).contains(pos)
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if over else Qt.CursorShape.ArrowCursor)
            return
        mode, start, before = self.drag
        dx = round((pos.x() - start.x()) / ZOOM)
        dy = round((pos.y() - start.y()) / ZOOM)
        if mode == "move":
            self.move_to(before["x"] + dx, before["y"] + dy)
        else:
            item = self.item()
            item["w"] = self.limit_width(before["w"] + dx)
            if "h" in item:
                item["h"] = max(1, min(config.HEIGHT - item["y"], before["h"] + dy))
            self.changed()

    def mouseReleaseEvent(self, _event):
        self.drag = None

    def mouseDoubleClickEvent(self, event):
        """Select what lies underneath."""
        pos = event.position().toPoint()
        names = [n for n in self.visible() if self.zoomed(n).contains(pos)]
        if names:
            index = names.index(self.current) if self.current in names else 0
            self.select(names[index - 1])

    def keyPressEvent(self, event):
        steps = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                 Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if event.key() in steps:
            dx, dy = steps[event.key()]
            self.move_to(self.item()["x"] + dx, self.item()["y"] + dy)
        else:
            super().keyPressEvent(event)

    def move_to(self, x, y):
        r = self.area(self.current)
        self.item()["x"] = max(0, min(config.WIDTH - r.width(), x))
        self.item()["y"] = max(0, min(config.HEIGHT - min(r.height(), config.HEIGHT), y))
        self.changed()

    def limit_width(self, width):
        item = self.item()
        if self.current == "cover":
            room = min(76, config.WIDTH - item["x"], config.HEIGHT - item["y"])
            return max(16, min(room, width))
        return max(8, min(config.WIDTH - item["x"], width))

    def select(self, name):
        self.current = name
        self.selected.emit(name)
        self.update()

    def changed(self):
        self.update()
        self.edited.emit()


class ColorButton(QPushButton):
    picked = Signal(str)

    def set_color(self, color):
        self.color = color
        self.setText(color)
        dark = QColor(color).lightness() < 128
        self.setStyleSheet(f"background:{color};color:{'white' if dark else 'black'}")

    def __init__(self):
        super().__init__()
        self.set_color("#000000")
        self.clicked.connect(self.pick)

    def pick(self):
        color = QColorDialog.getColor(QColor(self.color), self.window())
        if color.isValid():
            self.set_color(color.name())
            self.picked.emit(color.name())


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("HiveDeck Settings")
        self.settings = config.load()
        self.loading = False  # True while code fills in the widgets
        self.save_timer = QTimer(self, singleShot=True, interval=300)
        self.save_timer.timeout.connect(self.save)

        self.preview = Preview(self.settings)
        self.preview.selected.connect(self.on_selected)
        self.preview.edited.connect(self.on_preview_edited)
        tabs = QTabWidget()
        tabs.addTab(self.layout_tab(), "Layout")
        tabs.addTab(self.screen_tab(), "Screen")
        tabs.addTab(self.players_tab(), "Players")
        hint = QLabel("Drag to move · drag the blue corner to resize · arrow keys nudge · "
                      "double-click selects what lies underneath")
        hint.setEnabled(False)
        reset = QPushButton("Reset everything")
        reset.clicked.connect(self.reset)
        bottom = QHBoxLayout()
        bottom.addWidget(hint, 1)
        bottom.addWidget(reset)
        body = QWidget()
        box = QVBoxLayout(body)
        box.addLayout(self.preset_row())
        box.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addWidget(tabs, 1)
        box.addLayout(bottom)
        self.setCentralWidget(body)
        self.styles = config.load_styles()
        self.fill()
        self.fill_presets()

    # --- Presets ---
    def preset_row(self):
        row = QHBoxLayout()
        row.addWidget(QLabel("Preset"))
        self.preset_box = QComboBox()
        self.preset_box.currentIndexChanged.connect(self.update_preset_buttons)
        row.addWidget(self.preset_box, 1)
        self.preset_buttons = []
        for label, action in (("Load", self.load_preset), ("Delete", self.delete_preset),
                              ("Save as …", self.save_preset)):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, action=action: action())
            row.addWidget(button)
            self.preset_buttons.append(button)
        return row

    def read_presets(self):
        """The presets, or None (after a message) if the file can't be read."""
        try:
            return config.load_presets()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "HiveDeck", f"Could not read {config.PRESETS}:\n{error}")
            return None

    def write_presets(self, presets, select=None):
        try:
            config.save_presets(presets)
        except OSError as error:
            QMessageBox.warning(self, "HiveDeck", f"Could not save: {error}")
        self.fill_presets(select)

    def fill_presets(self, select=None):
        """Your presets, then the built-in ones. Each entry's data: (built in?, name)."""
        presets = self.read_presets() or {}
        select = select or self.preset_box.currentText()
        self.preset_box.blockSignals(True)
        self.preset_box.clear()
        for name in sorted(presets, key=str.casefold):
            self.preset_box.addItem(name, (False, name))
        for name in sorted(self.styles, key=str.casefold):
            self.preset_box.addItem(f"{name} (built-in)", (True, name))
        self.preset_box.setCurrentIndex(max(0, self.preset_box.findText(select)))
        self.preset_box.blockSignals(False)
        self.update_preset_buttons()

    def update_preset_buttons(self):
        entry = self.preset_box.currentData()
        load, delete = self.preset_buttons[:2]
        load.setEnabled(entry is not None)
        delete.setEnabled(entry is not None and not entry[0])  # built-in ones stay

    def style(self, name):
        """A built-in preset, keeping your own choice of players."""
        settings = copy.deepcopy(self.styles[name])
        settings["players"] = copy.deepcopy(self.settings["players"])
        return settings

    def ask(self, question):
        answer = QMessageBox.question(self, "HiveDeck", question)
        return answer == QMessageBox.StandardButton.Yes

    def load_preset(self):
        entry = self.preset_box.currentData()
        presets = self.read_presets()
        if entry is None or presets is None:
            return
        built_in, name = entry
        if built_in:
            chosen = self.style(name)
        elif name in presets:
            chosen = presets[name]
        else:
            return
        # Don't silently throw away settings that aren't saved anywhere
        styles = [self.style(n) for n in self.styles]
        unsaved = self.settings not in [*presets.values(), *styles, config.clean({})]
        if unsaved and not self.ask(
                f"Load “{name}”? Your current settings aren't saved as a preset "
                "and will be lost."):
            return
        self.use(chosen)

    def save_preset(self):
        entry = self.preset_box.currentData()
        name, ok = QInputDialog.getText(self, "Save preset", "Name:",
                                        text=entry[1] if entry else "")
        name = name.strip()
        presets = self.read_presets()
        if not ok or not name or presets is None:
            return
        if name in presets and not self.ask(f"Replace the preset “{name}”?"):
            return
        presets[name] = copy.deepcopy(self.settings)
        self.write_presets(presets, name)

    def delete_preset(self):
        entry = self.preset_box.currentData()
        if entry is None or entry[0]:
            return  # built-in presets can't be deleted
        name = entry[1]
        presets = self.read_presets()
        if presets and name in presets and self.ask(f"Delete the preset “{name}”?"):
            del presets[name]
            self.write_presets(presets)

    def use(self, settings):
        """Replace all current settings."""
        self.settings = copy.deepcopy(settings)
        self.preview.settings = self.settings
        self.fill()
        self.on_edit()

    # --- Tabs ---
    def layout_tab(self):
        page = QWidget()
        row = QHBoxLayout(page)
        self.list = QListWidget()
        for name in self.settings["elements"]:
            entry = QListWidgetItem(NAMES[name])
            entry.setData(Qt.ItemDataRole.UserRole, name)
            self.list.addItem(entry)
        self.list.currentItemChanged.connect(self.on_list)
        self.list.itemChanged.connect(self.on_show)
        row.addWidget(self.list, 1)

        group = QGroupBox("Selected element")
        self.form = QFormLayout(group)
        self.fields = {}

        def add(key, label, widget, signal):
            self.form.addRow(label, widget)
            self.fields[key] = widget
            signal.connect(lambda *_: self.on_field(key))

        for key, label, low, high in (
            ("x", "Left", 0, config.WIDTH - 1), ("y", "Top", 0, config.HEIGHT - 1),
            ("w", "Width", 4, config.WIDTH), ("h", "Height", 1, config.HEIGHT),
            ("size", "Text size", *config.LIMITS["size"]),
        ):
            box = QSpinBox()
            box.setRange(low, high)
            add(key, label, box, box.valueChanged)
        font = QFontComboBox()
        add("font", "Font", font, font.currentFontChanged)
        bold = QCheckBox("Bold")
        add("bold", "", bold, bold.toggled)
        smooth = QCheckBox("Anti-aliasing (turn off for pixel fonts)")
        add("smooth", "", smooth, smooth.toggled)
        align = QComboBox()
        align.addItems(config.CHOICES["align"])
        add("align", "Alignment", align, align.currentTextChanged)
        color = ColorButton()
        add("color", "Color", color, color.picked)
        back = ColorButton()
        add("back", "Empty part", back, back.picked)
        box_color = ColorButton()
        add("box", "Box", box_color, box_color.picked)
        shown = QSpinBox(suffix=" ms", singleStep=100)
        shown.setRange(*config.LIMITS["ms"])
        add("ms", "Shown for", shown, shown.valueChanged)
        row.addWidget(group, 2)
        return page

    def screen_tab(self):
        page = QWidget()
        form = QFormLayout(page)
        self.background = ColorButton()
        self.background.picked.connect(lambda c: self.set_global("background", c))
        form.addRow("Background", self.background)
        # Used for what the element's own font lacks, e.g. Japanese or Korean
        self.cjk_font = QComboBox()
        self.cjk_font.addItem("Automatic", "")
        for family in QFontDatabase.families():
            self.cjk_font.addItem(family, family)
        self.cjk_font.currentIndexChanged.connect(
            lambda _: self.set_global("cjk_font", self.cjk_font.currentData()))
        form.addRow("CJK font", self.cjk_font)
        self.sliders = {}
        for key, label in (("brightness", "Brightness"), ("scroll_speed", "Scroll speed")):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(*config.LIMITS[key])
            slider.valueChanged.connect(lambda value, key=key: self.set_global(key, value))
            form.addRow(label, slider)
            self.sliders[key] = slider
        return page

    def players_tab(self):
        page = QWidget()
        box = QVBoxLayout(page)
        self.mode = QComboBox()
        for text, value in (("Listen to every player", "all"),
                            ("Listen only to the checked players", "only"),
                            ("Ignore the checked players", "ignore")):
            self.mode.addItem(text, value)
        self.mode.currentIndexChanged.connect(self.on_players)
        box.addWidget(self.mode)
        self.players = QListWidget()
        self.players.itemChanged.connect(self.on_players)
        box.addWidget(self.players)
        row = QHBoxLayout()
        self.new_player = QLineEdit(placeholderText="Another player's name, e.g. firefox")
        add = QPushButton("Add")
        add.clicked.connect(self.add_player)
        self.new_player.returnPressed.connect(self.add_player)
        refresh = QPushButton("Find running players")
        refresh.clicked.connect(lambda: self.fill_players())
        for widget in (self.new_player, add, refresh):
            row.addWidget(widget)
        box.addLayout(row)
        return page

    # --- Settings -> widgets ---
    def fill(self):
        self.loading = True
        for i in range(self.list.count()):
            entry = self.list.item(i)
            show = self.settings["elements"][entry.data(Qt.ItemDataRole.UserRole)]["show"]
            entry.setCheckState(Qt.CheckState.Checked if show else Qt.CheckState.Unchecked)
        self.background.set_color(self.settings["background"])
        cjk = self.settings["cjk_font"]
        if cjk and self.cjk_font.findData(cjk) < 0:
            self.cjk_font.addItem(f"{cjk} (not installed)", cjk)
        self.cjk_font.setCurrentIndex(max(0, self.cjk_font.findData(cjk)))
        for key, slider in self.sliders.items():
            slider.setValue(self.settings[key])
        self.mode.setCurrentIndex(self.mode.findData(self.settings["players"]["mode"]))
        self.loading = False
        self.fill_players()
        self.on_selected(self.preview.current)
        self.preview.update()

    def fill_fields(self):
        self.loading = True
        item = self.preview.item()
        for key, widget in self.fields.items():
            self.form.setRowVisible(widget, key in item)
            if key not in item:
                continue
            value = item[key]
            if isinstance(widget, QSpinBox):
                widget.setValue(value)
            elif isinstance(widget, QFontComboBox):
                widget.setCurrentFont(QFont(value))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(value)
            elif isinstance(widget, QComboBox):
                widget.setCurrentText(value)
            else:
                widget.set_color(value)
        self.loading = False

    def fill_players(self):
        names = set(self.settings["players"]["names"])
        checked = set(names)
        try:
            output = subprocess.run(["playerctl", "-l"], capture_output=True, text=True,
                                    timeout=3).stdout
            # "firefox.instance_1_2" is called "firefox"
            names |= {line.split(".instance")[0] for line in output.split("\n") if line}
        except (OSError, subprocess.TimeoutExpired):
            pass
        self.loading = True
        self.players.clear()
        for name in sorted(names):
            entry = QListWidgetItem(name)
            entry.setCheckState(
                Qt.CheckState.Checked if name in checked else Qt.CheckState.Unchecked)
            self.players.addItem(entry)
        self.loading = False

    # --- Widgets -> settings ---
    def on_selected(self, name):
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.ItemDataRole.UserRole) == name:
                self.list.blockSignals(True)
                self.list.setCurrentRow(i)
                self.list.blockSignals(False)
        self.fill_fields()

    def on_list(self, entry, _old):
        if entry and not self.loading:
            self.preview.select(entry.data(Qt.ItemDataRole.UserRole))

    def on_show(self, entry):
        if self.loading:
            return
        name = entry.data(Qt.ItemDataRole.UserRole)
        self.settings["elements"][name]["show"] = entry.checkState() == Qt.CheckState.Checked
        self.preview.select(name)
        self.on_edit()

    def on_field(self, key):
        item = self.preview.item()
        if self.loading or key not in item:
            return
        widget = self.fields[key]
        if isinstance(widget, QSpinBox):
            value = widget.value()
        elif isinstance(widget, QFontComboBox):
            value = widget.currentFont().family()
        elif isinstance(widget, QCheckBox):
            value = widget.isChecked()
        elif isinstance(widget, QComboBox):
            value = widget.currentText()
        else:
            value = widget.color
        item[key] = value
        if key in ("x", "w"):
            item["w"] = self.preview.limit_width(item["w"])
        if "h" in item:
            item["h"] = min(item["h"], config.HEIGHT - item["y"])
        self.on_edit()

    def on_preview_edited(self):
        self.fill_fields()
        self.on_edit()

    def set_global(self, key, value):
        if not self.loading:
            self.settings[key] = value
            self.on_edit()

    def on_players(self, *_):
        if self.loading:
            return
        entries = [self.players.item(i) for i in range(self.players.count())]
        self.settings["players"]["mode"] = self.mode.currentData()
        self.settings["players"]["names"] = [
            e.text() for e in entries if e.checkState() == Qt.CheckState.Checked]
        self.on_edit()

    def add_player(self):
        name = self.new_player.text().strip()
        if name and name not in self.settings["players"]["names"]:
            self.settings["players"]["names"].append(name)
            self.new_player.clear()
            self.fill_players()
            self.on_edit()

    def reset(self):
        answer = QMessageBox.question(self, "Reset", "Reset all HiveDeck settings?")
        if answer == QMessageBox.StandardButton.Yes:
            self.use(config.clean({}))

    def on_edit(self):
        self.preview.update()
        if not self.save_timer.isActive():  # live, at most every 300 ms
            self.save_timer.start()

    def save(self):
        try:
            config.save(self.settings)
        except OSError as error:
            QMessageBox.warning(self, "HiveDeck", f"Could not save: {error}")

    def closeEvent(self, event):
        if self.save_timer.isActive():
            self.save_timer.stop()
            self.save()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setDesktopFileName("hivedeck-settings")
    app.setWindowIcon(QIcon.fromTheme("preferences-desktop-multimedia"))
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
