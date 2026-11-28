"""Visual palette selection and small named palette editor."""
import json

from PySide6.QtCore import QSize, Qt, QSettings, QSignalBlocker
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QColorDialog, QDialog, QDialogButtonBox, QHBoxLayout, QInputDialog,
                               QListWidget, QListWidgetItem, QPushButton, QVBoxLayout)

from ..palettes import PRESETS, custom_colors
from ..plotting import cycle_colors
from .plot_controls import ReadableCombo


def swatches(colors, width=96):
    from matplotlib.colors import to_hex

    icon = QPixmap(width, 16)
    icon.fill(Qt.transparent)
    painter = QPainter(icon)
    for i, color in enumerate(colors):
        start = i * width // len(colors)
        painter.fillRect(start, 2, (i + 1) * width // len(colors) - start, 12, QColor(to_hex(color)))
    painter.end()
    return QIcon(icon)


class PaletteCombo(ReadableCombo):
    def __init__(self, parent=None, *, inherited=False):
        super().__init__(parent)
        self.inherited = inherited
        self.setIconSize(QSize(85, 16))
        window = parent.window() if parent is not None else None
        self.settings = getattr(window, "settings", None) or QSettings("Cyclara", "palettes")
        self.reload()

    def definitions(self):
        try:
            values = json.loads(self.settings.value("custom_plot_palettes", "{}"))
            return {name: key for name, key in values.items() if custom_colors(key)}
        except (AttributeError, ValueError, TypeError):
            return {}

    def reload(self):
        current = self.currentData()
        self.clear()
        if self.inherited:
            self.addItem("Keep each curve’s color", "")
        for key, name in PRESETS.items():
            self.addItem(swatches(cycle_colors(7, key)), name, key)
        for name, key in self.definitions().items():
            self.addItem(swatches(custom_colors(key)), name, key)
        self.select(current)

    def select(self, key):
        if custom_colors(key) and self.findData(key) < 0:
            self.addItem(swatches(custom_colors(key)), "Custom (from project)", key)
        if (index := self.findData(key)) >= 0:
            self.setCurrentIndex(index)

    def customize(self):
        from matplotlib.colors import to_hex

        start = self.currentData() or "blues"
        dialog = QDialog(self)
        dialog.setWindowTitle("Edit color palette")
        layout = QVBoxLayout(dialog)
        colors = QListWidget()
        colors.setDragDropMode(QListWidget.InternalMove)
        layout.addWidget(colors)
        def insert(color, row=None):
            item = QListWidgetItem(swatches([color], 36), color)
            colors.insertItem(colors.count() if row is None else row, item)
        for color in custom_colors(start) or cycle_colors(7, start):
            insert(to_hex(color))
        def choose(item=None):
            color = QColorDialog.getColor(QColor(item.text() if item else "#527fba"), dialog)
            if color.isValid():
                if item:
                    item.setText(color.name())
                    item.setIcon(swatches([color.name()], 36))
                elif colors.count() < 64:
                    insert(color.name())
        def reverse():
            values = [colors.item(i).text() for i in range(colors.count() - 1, -1, -1)]
            colors.clear()
            for value in values:
                insert(value)
        def remove():
            if colors.count() > 1 and colors.currentRow() >= 0:
                colors.takeItem(colors.currentRow())
        colors.itemDoubleClicked.connect(choose)
        controls = QHBoxLayout()
        for name, action in (("Add color…", choose), ("Remove", remove), ("Reverse", reverse)):
            btn = QPushButton(name)
            btn.clicked.connect(lambda _=False, fn=action: fn())
            controls.addWidget(btn)
        layout.addLayout(controls)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        layout.addWidget(buttons)
        def save():
            name, ok = QInputDialog.getText(dialog, "Save palette", "Palette name")
            if ok and name.strip():
                key = "custom:" + ",".join(colors.item(i).text() for i in range(colors.count()))
                self.settings.setValue("custom_plot_palettes", json.dumps(self.definitions() | {name.strip(): key}))
                dialog.accept()
                with QSignalBlocker(self):
                    self.reload()
                self.select(key)
        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        dialog.exec()
