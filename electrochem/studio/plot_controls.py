"""Compact property dialogs and undo for comparison plot editing."""
from PySide6.QtGui import QColor, QUndoCommand
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QColorDialog, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QLineEdit, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)


def edit_fields(parent, title, fields, values, validate):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    body = QWidget()
    form = QFormLayout(body)
    if len(fields) > 10:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        dialog.resize(min(600, parent.screen().availableGeometry().width() - 50),
                      min(560, parent.screen().availableGeometry().height() - 70))
    else:
        layout.addWidget(body)
    readers = {}
    for name, label, kind in fields:
        value = values.get(name)
        if kind is bool:
            widget = QCheckBox()
            widget.setChecked(bool(value))
            readers[name] = widget.isChecked
        elif isinstance(kind, dict):
            widget = QComboBox()
            for key, text in kind.items():
                widget.addItem(text, key)
            widget.setCurrentIndex(list(kind).index(value))
            readers[name] = widget.currentData
        else:
            entry = QLineEdit("" if value is None else str(value))
            readers[name] = lambda w=entry, t=kind: w.text() if t in (str, "color") else (
                t(w.text()) if w.text().strip() else None)
            widget = entry
            if kind == "color":
                widget = QWidget()
                row = QHBoxLayout(widget)
                row.setContentsMargins(0, 0, 0, 0)
                pick = QPushButton("Choose…")
                pick.clicked.connect(lambda _=False, field=entry: choose_color(dialog, field))
                entry.setPlaceholderText("#rrggbb or blank")
                row.addWidget(entry)
                row.addWidget(pick)
        form.addRow(label, widget)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    layout.addWidget(buttons)
    result = []

    def accept():
        try:
            result.append(validate({key: read() for key, read in readers.items()}))
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check the plot properties", str(exc))
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    return result[0] if dialog.exec() else None


def choose_color(parent, field):
    color = QColorDialog.getColor(QColor(field.text()), parent)
    if color.isValid():
        field.setText(color.name())


AXIS_FIELDS = (
    ("label", "Display label", str), ("low", "Minimum (blank for auto)", float),
    ("high", "Maximum (blank for auto)", float), ("interval", "Major tick interval", float),
    ("minor", "Minor ticks", bool), ("minor_interval", "Minor tick interval", float),
    ("direction", "Tick direction", {"in": "Inward", "out": "Outward"}),
    ("length", "Tick length", int), ("width", "Axis thickness", float), ("precision", "Decimal places", int),
    ("logarithmic", "Logarithmic scale", bool),
)
CURVE_FIELDS = (
    ("label", "Legend label", str), ("color", "Color", "color"), ("width", "Line width", float),
    ("line", "Line style", {"default": "Default", "-": "Solid", "--": "Dashed", ":": "Dotted",
                            "-.": "Dash-dot", "none": "No line"}),
    ("visible", "Show curve", bool),
    ("symbol", "Symbol", {key: key.capitalize() for key in
                           ("default", "none", "circle", "square", "triangle", "diamond", "cross", "plus")}),
    ("filled", "Fill", {None: "Default", True: "Filled", False: "Open"}),
    ("edge_color", "Symbol edge color", "color"), ("edge_width", "Symbol edge width", float),
    ("legend_order", "Legend sort order", int), ("size", "Symbol size", float), ("every", "One symbol every N points", int), ("opacity", "Opacity (0 to 1)", float),
)
GENERAL_FIELDS = (
    ("title", "Plot title", str), ("font", "Font family", str), ("font_size", "Font size (pt)", int),
    ("background", "Plot background", "color"),
    ("legend", "Legend", {v: v.capitalize() for v in
                          ("default", "upper left", "upper right", "lower left", "lower right", "hidden")}),
    ("legend_font_size", "Legend font size (pt)", int),
    ("frame", "Axis frame", {"full": "Rectangular", "left-bottom": "Left and bottom"}),
    ("grid", "Grid", {None: "Default", True: "Shown", False: "Hidden"}),
)
ANNOTATION_FIELDS = (
    ("kind", "Type", {"text": "Text", "vertical": "Vertical line", "horizontal": "Horizontal line",
                      "x-range": "Shaded X range"}),
    ("x", "X / range start", float), ("y", "Y", float), ("end", "Range end", float), ("text", "Text", str),
)


class MaskCommand(QUndoCommand):
    def __init__(self, view, updates, text):
        super().__init__(text)
        self.view = view
        self.updates = {key: (frozenset(old), frozenset(new)) for key, (old, new) in updates.items()}

    def _apply(self, side):
        changed = False
        for rec in self.view.records():
            if rec.dataset_id in self.updates:
                rec.plot_masks = set(self.updates[rec.dataset_id][side])
                changed = True
        if changed:
            self.view.refresh(True)
        else:
            self.setObsolete(True)

    def redo(self):
        self._apply(1)

    def undo(self):
        self._apply(0)
