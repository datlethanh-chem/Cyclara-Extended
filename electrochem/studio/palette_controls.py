"""Visual selection and editing of reusable publication palettes."""
import json

from matplotlib.colors import to_hex
from PySide6.QtCore import QSize, Qt, QSettings, QSignalBlocker
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
                               QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QSpinBox, QVBoxLayout)

from ..palettes import (CATEGORICAL, CUSTOM, DIVERGING, PRESETS, SEQUENTIAL, categorical_size, category,
                        custom_colors, valid_palette)
from ..plotting import cycle_colors
from .plot_controls import ReadableCombo


def swatches(colors, width=96):
    icon = QPixmap(width, 16)
    icon.fill(Qt.transparent)
    painter = QPainter(icon)
    for i, color in enumerate(colors):
        start = i * width // len(colors)
        painter.fillRect(start, 2, (i + 1) * width // len(colors) - start, 12, QColor(to_hex(color)))
    painter.end()
    return QIcon(icon)


class PaletteCombo(ReadableCombo):
    def __init__(self, parent=None, *, inherited=False, settings=None, sample_count=None,

                 categories=(CATEGORICAL, SEQUENTIAL, DIVERGING, CUSTOM), inherit_label="Keep each curve’s color",
                 suggested="mpl:viridis"):
        super().__init__(parent)
        self.inherited = inherited
        self.inherit_label = inherit_label
        self.suggested = suggested
        self.categories = categories
        self.sample_count = sample_count or (lambda _: 7)
        self.setIconSize(QSize(75, 16))
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(14)
        self.setMaxVisibleItems(16)
        window = parent.window() if parent is not None else None
        self.settings = settings or QSettings("Cyclara", "palettes")
        self.legacy_settings = getattr(window, "settings", None)
        self.reload()

    @staticmethod
    def _definitions(settings):
        try:
            values = json.loads(settings.value("custom_plot_palettes", "{}"))
            return {name: key for name, key in values.items() if custom_colors(key) and valid_palette(key)}
        except (AttributeError, ValueError, TypeError):
            return {}

    def definitions(self):
        return self._definitions(self.legacy_settings) | self._definitions(self.settings)

    def showPopup(self):
        with QSignalBlocker(self):
            self.reload(self.filter_by)
        super().showPopup()

    def reload(self, filter_by="All", *, retain=True):
        self.filter_by = filter_by
        current = self.currentData() if retain else None
        self.clear()
        if self.inherited:
            self.addItem(self.inherit_label, "")
        for key, preset in PRESETS.items():
            if preset.category in self.categories and filter_by in ("All", preset.category):
                self._add(key, preset.name)
        if CUSTOM in self.categories and filter_by in ("All", CUSTOM):
            for name, key in self.definitions().items():
                self._add(key, name)
        if current is not None:
            self.select(current)

    def _add(self, key, name):
        count = categorical_size(key) or 10
        self.addItem(swatches(cycle_colors(count, key)), name, key)
        base, *flags = key.split("|")
        note = PRESETS[base].note if base in PRESETS else ""
        if flags:
            note = " · ".join(part for part in (note, *flags) if part)
        if note:
            self.setItemData(self.count() - 1, note, Qt.ToolTipRole)

    def select(self, key):
        if key is None:
            return
        if self.findData(key) < 0 and valid_palette(key):
            base, *flags = key.split("|")
            name = PRESETS[base].name if base in PRESETS else "Custom (from project)"
            if flags:
                name += " · " + " · ".join(flags)
            self._add(key, name)
        if (index := self.findData(key)) >= 0:
            self.setCurrentIndex(index)

    def customize(self):
        base, *flags = (self.currentData() or self.suggested).split("|")
        dialog = QDialog(self)
        dialog.setWindowTitle("Color palette")
        dialog.resize(460, 400)
        layout = QVBoxLayout(dialog)
        top = QHBoxLayout()
        filter_by = QComboBox()
        filter_by.addItems(("All", *self.categories))
        picker = PaletteCombo(dialog, settings=self.settings, categories=self.categories)
        picker.select(base)
        top.addWidget(filter_by)
        top.addWidget(picker, 1)
        layout.addLayout(top)

        options = QHBoxLayout()
        count_label = QLabel("Preview colors")
        count = QSpinBox()
        count.setRange(1, 64)
        count_label.setBuddy(count)
        reverse = QCheckBox("Reverse")
        reverse.setChecked("reverse" in flags)
        contrast = QCheckBox("White-background contrast")
        contrast.setChecked("contrast" in flags)
        contrast.setToolTip("Darken swatches below 3:1 contrast against white.")
        for widget in (count_label, count, reverse, contrast):
            options.addWidget(widget)
        layout.addLayout(options)

        preview = QLabel()
        layout.addWidget(preview)
        colors = QListWidget()
        colors.setDragDropMode(QListWidget.InternalMove)
        colors.setToolTip("Double-click to edit a color. Drag colors to reorder them.")
        layout.addWidget(colors, 1)
        edited = False

        def values():
            return [colors.item(i).text() for i in range(colors.count())]

        def resolved_values():
            if not edited or not contrast.isChecked():
                return values()
            key = "custom:" + ",".join(values()) + "|contrast"
            return cycle_colors(colors.count(), key)

        def descriptor():
            return (picker.currentData() or base) + ("|reverse" if reverse.isChecked() else "") + (
                "|contrast" if contrast.isChecked() else "")

        def insert(color):
            colors.addItem(QListWidgetItem(swatches([color], 38), color))

        def changed():
            nonlocal edited
            edited = True
            preview.setPixmap(swatches(resolved_values(), 400).pixmap(400, 16))

        def regenerate():
            nonlocal edited
            edited = False
            colors.clear()
            key = descriptor()
            resolved_count = count.value()
            if resolved_count:
                for color in cycle_colors(resolved_count, key):
                    insert(to_hex(color))
            preview.setPixmap(swatches(resolved_values(), 400).pixmap(400, 16))

        def choose_palette():
            key = picker.currentData() or base
            with QSignalBlocker(count):
                count.setValue(min(64, max(1, len(custom_colors(key)) or self.sample_count(key))))
            regenerate()

        def filter_palettes(name):
            previous = picker.currentData()
            with QSignalBlocker(picker):
                picker.reload(name, retain=False)
                if picker.findData(previous) >= 0:
                    picker.select(previous)
            if picker.currentData() != previous:
                choose_palette()

        def choose_color(item=None):
            initial = item.text() if item else "#527fba"
            color = QColorDialog.getColor(QColor(initial), dialog)
            if color.isValid():
                if item is not None:
                    item.setText(color.name())
                    item.setIcon(swatches([color.name()], 38))
                elif colors.count() < 64:
                    insert(color.name())
                changed()

        def remove():
            if colors.count() > 1 and colors.currentRow() >= 0:
                colors.takeItem(colors.currentRow())
                changed()

        def save_custom():
            name, ok = QInputDialog.getText(dialog, "Save palette", "Palette name")
            if not ok or not name.strip():
                return
            key = "custom:" + ",".join(resolved_values())
            self.settings.setValue("custom_plot_palettes", json.dumps(self.definitions() | {name.strip(): key}))
            apply(key)

        def apply(key):
            dialog.accept()
            with QSignalBlocker(self):
                self.reload()
            self.select(key)

        def use():
            apply("custom:" + ",".join(resolved_values()) if edited else descriptor())

        def reverse_order():
            if edited:
                old = values()
                colors.clear()
                for color in reversed(old):
                    insert(color)
                changed()
            else:
                regenerate()

        def contrast_changed():
            if edited:
                changed()
            else:
                regenerate()

        filter_by.currentTextChanged.connect(filter_palettes)
        picker.currentIndexChanged.connect(choose_palette)
        count.valueChanged.connect(regenerate)
        reverse.toggled.connect(reverse_order)
        contrast.toggled.connect(contrast_changed)
        colors.itemDoubleClicked.connect(choose_color)
        colors.model().rowsMoved.connect(changed)
        controls = QHBoxLayout()
        for name, action in (("Add…", choose_color), ("Remove", remove), ("Copy HEX", lambda: QApplication.clipboard().setText(
                "\n".join(resolved_values()))), ("Save custom…", save_custom)):
            button = QPushButton(name)
            button.clicked.connect(lambda _=False, fn=action: fn())
            controls.addWidget(button)
        layout.addLayout(controls)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Use palette")
        buttons.accepted.connect(use)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        choose_palette()
        dialog.exec()
