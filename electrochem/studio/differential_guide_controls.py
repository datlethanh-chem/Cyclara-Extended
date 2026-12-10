"""Live branch-guide properties and interactive plot overlays."""
from math import atan2, cos, degrees, hypot, radians, sin

from PySide6.QtCore import QPointF, QTimer, Qt
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGraphicsItem,
                               QGraphicsPathItem, QGraphicsTextItem, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QTabWidget, QVBoxLayout, QWidget)

from ..scientific_text import qt_text
from . import theme
from .differential_guides import ARROW_STYLES, GUIDE_NAMES, defaults, guide_coordinates, translate, transpose
from .plot_controls import TEXT_FIELDS, field_panel
from .plot_edit import Annotation


POSITION = (("visible", "Show", bool), ("x", "X position (axes fraction)", float),
            ("y", "Y position (axes fraction)", float))
LABEL = (("text", "Text", "scientific"), *TEXT_FIELDS)
ARROW = (("length", "Length (axes fraction)", float), ("angle", "Direction (degrees from +X)", float),
         ("width", "Arrow width (pt)", float), ("arrow_style", "Arrow style", ARROW_STYLES), ("color", "Arrow color", "color"))


def _values(note):
    values = note.model_dump(exclude={"style"})
    if note.kind == "text":
        return values | note.style.model_dump()
    dx, dy = note.end - note.x, note.end_y - note.y
    return values | {"length": hypot(dx, dy), "angle": degrees(atan2(dy, dx))}


def _edit(note, changes):
    if note.kind == "text":
        style = note.style.model_dump()
        edits = {key: changes[key] for key in changes if key not in style}
        return Annotation.model_validate(note.model_dump() | edits | {"style": style | {
            key: changes[key] for key in changes if key in style}})
    values = _values(note) | changes
    length, angle = values.pop("length"), radians(values.pop("angle"))
    if length <= 0:
        raise ValueError("Arrow length must be positive.")
    if {"x", "y", "length", "angle"} & changes.keys():
        values.update(end=values["x"] + length * cos(angle), end_y=values["y"] + length * sin(angle))
    return Annotation.model_validate(values)


class GuideDialog(QDialog):
    """One modeless editor, with live preview and a shared set of guide overrides."""

    def __init__(self, parent, state, apply, changed, selected=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Charge/Discharge annotations")
        self.state, self.apply = state, apply
        self.current = None
        self.saving = False
        self.tabs = QTabWidget(self)
        self.keys = ("general", *GUIDE_NAMES)
        self.forms = {}
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        self.timer = QTimer(self, singleShot=True, interval=150)
        self.timer.timeout.connect(self.submit)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setAutoDefault(False)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        changed.connect(self.refresh)
        self.refresh()
        if selected in GUIDE_NAMES:
            self.tabs.setCurrentIndex(self.keys.index(selected))
        self.tabs.currentChanged.connect(self.change_tab)
        room = self.screen().availableGeometry()
        self.resize(min(535, room.width() - 50), min(485, room.height() - 70))

    def change_tab(self, index):
        if self.timer.isActive():
            self.timer.stop()
            self.submit()
        if index >= 0:
            self.current = self.state()
            if self.current is not None:
                self.build()

    def refresh(self):
        if self.saving:
            return
        current = self.state()
        if current is None:
            self.close()
            return
        if current != self.current:
            self.current = current
            self.build()

    def build(self):
        self.timer.stop()
        self.error.hide()
        appearance, labels = self.current
        notes = guide_coordinates(labels, appearance.potential_axis, appearance.differential_guides)
        self.notes = notes
        active = max(0, self.tabs.currentIndex())
        self.tabs.blockSignals(True)
        while self.tabs.count():
            page = self.tabs.widget(0)
            self.tabs.removeTab(0)
            page.deleteLater()
        for key in self.keys:
            if key == "general":
                fields, values, mixed = self.general_fields(notes)
            else:
                note = notes[key]
                fields = (*POSITION, *(LABEL if note.kind == "text" else ARROW))
                values, mixed = _values(note), ()
            page, reader = field_panel(self, fields, values, mixed=mixed)
            self.forms[key] = reader
            self.tabs.addTab(page, GUIDE_NAMES.get(key, "General"))
            if key == "general":
                controls = QWidget()
                form = QFormLayout(controls)
                for group, label in (("all", "All annotations"), ("label", "Both labels"), ("arrow", "Both arrows")):
                    row = QHBoxLayout()
                    for visible, caption in ((True, "Show"), (False, "Hide")):
                        button = QPushButton(caption)
                        button.setObjectName(f"{caption.lower()}_{group}")
                        button.clicked.connect(lambda _=False, g=group, v=visible: self.set_visibility(g, v))
                        row.addWidget(button)
                    form.addRow(label, row)
                page.layout().insertWidget(0, controls)
                reset = QPushButton("Reset all to defaults")
                reset.clicked.connect(self.reset)
                page.layout().addWidget(reset)
            for entry in page.findChildren(QLineEdit):
                entry.textChanged.connect(lambda _=None, key=key: self.schedule(key))
            for entry in page.findChildren(QComboBox):
                entry.currentIndexChanged.connect(lambda _=None, key=key: self.schedule(key))
            for entry in page.findChildren(QCheckBox):
                entry.clicked.connect(lambda _=None, key=key: self.schedule(key))
        self.tabs.setCurrentIndex(active)
        self.tabs.blockSignals(False)

    @staticmethod
    def general_fields(notes):
        groups = {"label": [note for note in notes.values() if note.kind == "text"],
                  "arrow": [note for note in notes.values() if note.kind == "arrow"]}
        fields = [(f"label_{key}", f"Label {label.lower()}", kind) for key, label, kind in TEXT_FIELDS]
        fields += [(f"arrow_{key}", label, kind) for key, label, kind in ARROW if key != "angle"]
        values, mixed = {}, []
        for field, _, _ in fields:
            group, key = field.split("_", 1)
            options = [_values(note)[key] for note in groups[group]]
            values[field] = options[0]
            if not all(value == options[0] for value in options):
                mixed.append(field)
        return fields, values, mixed

    def schedule(self, key):
        self.pending = key
        self.timer.start()

    def submit(self):
        key = self.pending
        if self.state() is None:
            self.close()
            return
        appearance, _ = self.current
        updates = dict(appearance.differential_guides)
        try:
            delta = self.forms[key]()
            for name in self.notes if key == "general" else (key,):
                before = self.notes[name]
                group = "label" if before.kind == "text" else "arrow"
                edits = delta if key != "general" else {
                    field.removeprefix(group + "_"): value for field, value in delta.items()
                    if field.startswith(group + "_")}
                if edits:
                    after = _edit(before, edits)
                    updates[name] = transpose(after) if appearance.potential_axis == "horizontal" else after
            self.save(updates)
            self.error.hide()
        except (ValueError, TypeError) as exc:
            self.error.setText(str(exc))
            self.error.show()

    def save(self, overrides):
        self.saving = True
        try:
            if (current := self.state()) is not None and current[0].differential_guides != overrides:
                self.apply(overrides)
        finally:
            self.saving = False

    def reset(self):
        self.timer.stop()
        self.save({})
        self.refresh()

    def set_visibility(self, group, visible):
        if self.timer.isActive():
            self.timer.stop()
            self.submit()
        if (current := self.state()) is None:
            return
        appearance, labels = current
        notes = defaults(labels) | appearance.differential_guides
        updates = {key: note.model_copy(update={"visible": visible}) for key, note in notes.items()
                   if (group == "all" or key.endswith(group)) and note.visible != visible}
        self.save(appearance.differential_guides | updates)
        self.refresh()

    def closeEvent(self, event):
        if self.timer.isActive():
            self.timer.stop()
            self.submit()
        super().closeEvent(event)


class _Movable:
    def mousePressEvent(self, event):
        self.start = self.pos()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        delta = self.pos() - self.start
        if not delta.isNull():
            QTimer.singleShot(0, lambda: self.moved(delta))


class _Label(_Movable, QGraphicsTextItem):
    pass


class _Arrow(_Movable, QGraphicsPathItem):
    def boundingRect(self):
        return super().boundingRect().adjusted(-5, -5, 5, 5)

    def shape(self):
        stroke = QPainterPathStroker()
        stroke.setWidth(9.)
        return stroke.createStroke(self.path())


class PlotGuides:
    def __init__(self, plot):
        self.view = plot.getViewBox()
        self.items = {}
        self.view.sigResized.connect(self.layout)

    def update(self, labels, appearance, moved):
        for item, _ in self.items.values():
            item.setParentItem(None)
            self.view.scene().removeItem(item)
        self.items.clear()
        if not labels:
            return
        self.horizontal = appearance.potential_axis == "horizontal"
        for key, note in guide_coordinates(labels, appearance.potential_axis, appearance.differential_guides).items():
            if not note.visible:
                continue
            color = QColor(note.color or theme.tokens().ink)
            if note.kind == "arrow":
                item = _Arrow()
                item.setPen(QPen(color, note.width))
                if note.arrow_style == "filled":
                    item.setBrush(QBrush(color))
            else:
                item = _Label()
                item.setHtml(qt_text(note.text))
                font = theme.font(note.style.size or theme.TICK_PT)
                if note.style.family:
                    font.setFamily(note.style.family)
                font.setBold(bool(note.style.bold))
                font.setItalic(bool(note.style.italic))
                item.setFont(font)
                item.setDefaultTextColor(QColor(note.style.color or theme.tokens().ink))
            item.setParentItem(self.view)
            item.setFlags(QGraphicsItem.ItemIsMovable)
            item.setAcceptedMouseButtons(Qt.LeftButton)
            item.setZValue(100)
            item.moved = lambda delta, key=key, note=note: self.moved(moved, key, note, delta)
            self.items[key] = item, note
        self.layout()

    def layout(self):
        rect = self.view.boundingRect()
        for item, note in self.items.values():
            x, y = rect.width() * note.x, rect.height() * (1 - note.y)
            if note.kind == "arrow":
                dx, dy = rect.width() * (note.end - note.x), rect.height() * (note.y - note.end_y)
                path = QPainterPath(QPointF())
                path.lineTo(dx, dy)
                if (length := hypot(dx, dy)) and note.arrow_style != "line":
                    ux, uy = dx / length, dy / length
                    wings = [QPointF(dx - 7 * ux + sign * 3 * uy, dy - 7 * uy - sign * 3 * ux)
                             for sign in (-1, 1)]
                    path.moveTo(wings[0])
                    path.lineTo(dx, dy)
                    path.lineTo(wings[1])
                    if note.arrow_style == "filled":
                        path.closeSubpath()
                item.setPath(path)
            else:
                box = item.boundingRect()
                x -= box.width() if self.horizontal else box.width() / 2
                y -= box.height() / 2 if self.horizontal else box.height()
            item.setPos(x, y)

    def moved(self, save, key, note, delta):
        rect = self.view.boundingRect()
        if rect.width() and rect.height():
            save(key, translate(note, delta.x() / rect.width(), -delta.y() / rect.height()))
