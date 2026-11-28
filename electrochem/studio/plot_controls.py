"""Compact property dialogs and undo for comparison plot editing."""
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QUndoCommand
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QColorDialog, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QLineEdit, QMessageBox, QPushButton, QScrollArea, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)


from .plot_edit import AxisOptions, CurveOptions, SYMBOLS


def plot_button(icon, label, handler=None, button=None):
    from . import theme

    button = QToolButton() if button is None else button
    button.setToolButtonStyle(Qt.ToolButtonIconOnly)
    button.setIcon(theme.icon(icon, size=16))
    button.setIconSize(QSize(16, 16))
    button.setAccessibleName(label)
    button.setToolTip(label)
    if handler is not None:
        button.clicked.connect(handler)
    return button


def style_icon(field, value):
    import pyqtgraph as pg
    from pyqtgraph.graphicsItems.ScatterPlotItem import drawSymbol

    tile = QPixmap(80, 36)
    tile.setDevicePixelRatio(2)
    tile.fill(Qt.transparent)
    painter = QPainter(tile)
    painter.setRenderHint(QPainter.Antialiasing)
    color = QColor("#527fba")
    if field == "line" and value in ("-", "--", ":", "-."):
        modes = {"-": Qt.SolidLine, "--": Qt.DashLine, ":": Qt.DotLine, "-.": Qt.DashDotLine}
        painter.setPen(QPen(color, 1.7, modes[value]))
        painter.drawLine(3, 9, 37, 9)
    elif field == "symbol" and value in SYMBOLS and SYMBOLS[value][0]:
        painter.translate(20, 9)
        drawSymbol(painter, SYMBOLS[value][0], 11, pg.mkPen(color), pg.mkBrush(color))
    elif field == "filled" and value is not None:
        painter.translate(20, 9)
        drawSymbol(painter, "o", 11, pg.mkPen(color), pg.mkBrush(color if value else None))
    painter.end()
    return QIcon(tile)


def edit_fields(parent, title, fields, values, validate, *, effective=None, mixed=(), changed_only=False, tabs=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    def form_page():
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        scroll.setWidget(body)
        return scroll, QFormLayout(body)

    if tabs:
        tab_widget = QTabWidget()
        layout.addWidget(tab_widget)
        forms = {}
        for label, group in tabs.items():
            page, form = form_page()
            tab_widget.addTab(page, label)
            forms.update({field: form for field in group})
    elif len(fields) > 10:
        scroll, form = form_page()
        layout.addWidget(scroll)
    else:
        form = QFormLayout()
        layout.addLayout(form)
    if tabs or len(fields) > 10:
        room = dialog.screen().availableGeometry()
        dialog.resize(min(600, room.width() - 50), min(560, room.height() - 70))
    readers, baselines = {}, {}
    effective = effective or {}
    for name, label, kind in fields:
        original = values.get(name)
        value = effective.get(name, original)
        inherited = value != original and name not in mixed
        if kind is bool:
            widget = QCheckBox()
            if name in mixed:
                widget.setTristate(True)
                widget.setCheckState(Qt.PartiallyChecked)
            else:
                widget.setChecked(bool(value))
            read = widget.checkState
            readers[name] = widget.isChecked
        elif isinstance(kind, dict):
            widget = QComboBox()
            if name in ("symbol", "line", "filled"):
                widget.setIconSize(QSize(40, 18))
            for key, text in kind.items():
                if name in ("symbol", "line", "filled"):
                    widget.addItem(style_icon(name, key), text, key)
                else:
                    widget.addItem(text, key)
            widget.setPlaceholderText("Mixed" if name in mixed else "Automatic")
            widget.setCurrentIndex(list(kind).index(value) if name not in mixed and value in kind else -1)
            read = widget.currentIndex
            readers[name] = widget.currentData
        else:
            entry = QLineEdit("" if value is None or name in mixed else str(value))
            if name in mixed:
                entry.setPlaceholderText("Mixed")
            def read_entry(w=entry, t=kind):
                return w.text() if t in (str, "color", "scientific") else (
                    t(w.text()) if w.text().strip() else None)
            read = entry.text
            readers[name] = read_entry
            widget = entry
            if kind in ("color", "scientific") or inherited:
                widget = QWidget()
                row = QHBoxLayout(widget)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(3)
                row.addWidget(entry)
                if kind == "color":
                    pick = QPushButton("Choose…")
                    pick.clicked.connect(lambda _=False, field=entry: choose_color(dialog, field))
                    row.addWidget(pick)
                if kind == "scientific":
                    for tag, icon in (("sub", "x₂"), ("sup", "x²")):
                        button = QToolButton()
                        button.setText(icon)
                        button.setToolTip("Format selection as subscript" if tag == "sub" else "Format selection as superscript")
                        button.clicked.connect(lambda _=False, field=entry, tag=tag: format_selection(field, tag))
                        row.addWidget(button)
        if inherited:
            label += " (inherited)"
        baselines[name] = read, read()
        (forms[name] if tabs else form).addRow(label, widget)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    layout.addWidget(buttons)
    result = []

    def accept():
        try:
            changed = {key: read() for key, read in readers.items()
                       if baselines[key][0]() != baselines[key][1]}
            if changed_only and not changed:
                dialog.accept()
                return
            result.append(validate(changed if changed_only else {
                key: changed.get(key, values.get(key)) for key in readers}))
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check the plot properties", str(exc))
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    return result[0] if dialog.exec() else None


def format_selection(field, tag):
    selection = field.selectedText()
    if selection:
        field.insert(f"<{tag}>{selection}</{tag}>")
        field.setFocus()


def edit_curves(parent, title, options, effective):
    initial = options[0].model_dump()
    fields = [row for row in CURVE_FIELDS if len(options) == 1 or row[0] != "label"]
    mixed = {key for key in initial if any(row[key] != effective[0][key] for row in effective[1:])}
    return edit_fields(parent, title, fields, initial,
                       lambda changes: [CurveOptions.model_validate(style.model_dump() | changes) for style in options],
                       effective=effective[0], mixed=mixed, changed_only=True)


def edit_axis_options(parent, title, settings, effective, extra=()):
    def validate(changes):
        if {"low", "high"} & changes.keys():
            for key in ("low", "high"):
                changes.setdefault(key, effective.get(key, getattr(settings, key)))
            if changes["low"] is None or changes["high"] is None:
                changes.update(low=None, high=None)
        return AxisOptions.model_validate(settings.model_dump() | changes)
    return edit_fields(parent, title, (*AXIS_FIELDS, *extra), settings.model_dump(), validate,
                       effective=effective, changed_only=True)


def pg_axis_values(widget, direction, current):
    name = "bottom" if direction == "x" else "left"
    axis = widget.getAxis(name)
    low, high = widget.viewRange()[0 if direction == "x" else 1]
    major = axis.tickSpacing(low, high, max(1, axis.width() if direction == "x" else axis.height()))
    if current.logarithmic:
        low, high = 10 ** low, 10 ** high
    tick_font = axis.style.get("tickFont") or axis.font()
    label_size = str(axis.labelStyle.get("font-size", "11pt")).removesuffix("pt")
    try:
        title_size = round(float(label_size))
    except ValueError:
        title_size = 11
    return {"family": axis.labelStyle.get("font-family", tick_font.family()),
            "title_size": title_size, "tick_size": max(6, round(tick_font.pointSizeF())),
            "label": current.label or axis.labelText, "low": current.low if current.low is not None else low,
            "high": current.high if current.high is not None else high,
            "interval": current.interval or (major[0][0] if major and not current.logarithmic else None)}



AXIS_VISIBILITY = (
    ("show_title", "Axis title", {None: "Inherit", True: "Show", False: "Hide"}),
    ("show_major", "Major ticks", {None: "Inherit", True: "Show", False: "Hide"}),
    ("show_minor", "Minor ticks", {None: "Inherit", True: "Show", False: "Hide"}),
    ("show_labels", "Tick labels", {None: "Inherit", True: "Show", False: "Hide"}),
    ("show_spine", "Axis line", {None: "Inherit", True: "Show", False: "Hide"}),
)


def edit_interactive_axis(parent, plot, direction, current):
    effective = pg_axis_values(plot, direction, current)
    values = current.model_dump() | {"family": current.text_style.family, "title_size": current.text_style.size,
                                    "tick_size": current.tick_style.size}
    fonts = (("family", "Axis title font family", str), ("title_size", "Axis title size (pt)", int),
             ("tick_size", "Tick label size (pt)", int))
    def validate(changes):
        if {"low", "high"} & changes.keys():
            for key in ("low", "high"):
                changes.setdefault(key, effective[key])
            if changes["low"] is None or changes["high"] is None:
                changes.update(low=None, high=None)
        title = current.text_style.model_dump()
        ticks = current.tick_style.model_dump()
        if "family" in changes:
            title["family"] = changes.pop("family")
        if "title_size" in changes:
            title["size"] = changes.pop("title_size")
        if "tick_size" in changes:
            ticks["size"] = changes.pop("tick_size")
        return AxisOptions.model_validate(current.model_dump() | changes | {"text_style": title, "tick_style": ticks})
    return edit_fields(parent, f"{direction.upper()} axis properties", (*AXIS_FIELDS, *fonts), values,
                       validate, effective=effective, changed_only=True)


def clicked_axis(plot, position):
    if plot.getViewBox().sceneBoundingRect().contains(position):
        return None
    for side, key in (("bottom", "x"), ("left", "y"), ("top", "x"), ("right", "y")):
        axis = plot.getAxis(side)
        if axis.isVisible() and axis.sceneBoundingRect().contains(position):
            return key
    return None


def plot_mouse_mode(plot, mode=None):
    import pyqtgraph as pg

    box = plot.getViewBox()
    box.setMouseMode(pg.ViewBox.RectMode if mode == "zoom" else pg.ViewBox.PanMode)
    plot.viewport().setCursor({"zoom": Qt.SizeAllCursor, "pan": Qt.OpenHandCursor}.get(mode, Qt.CrossCursor))


def apply_axis_fonts(plot, side, options, appearance):
    from . import theme

    axis = plot.getAxis(side)
    title, ticks = options.text_style, options.tick_style
    family = title.family or appearance.font or theme.FAMILY
    size = title.size or options.font_size or appearance.font_size or theme.TITLE_PT
    axis.setLabel(text=axis.labelText, **(axis.labelStyle | {"font-family": family, "font-size": f"{size}pt"}))
    font = theme.font(ticks.size or options.font_size or appearance.font_size or theme.TICK_PT)
    if ticks.family:
        font.setFamily(ticks.family)
    axis.setTickFont(font)


def choose_color(parent, field):
    color = QColorDialog.getColor(QColor(field.text()), parent)
    if color.isValid():
        field.setText(color.name())


AXIS_FIELDS = (
    ("label", "Display label", "scientific"), ("low", "Minimum (blank for auto)", float),
    ("high", "Maximum (blank for auto)", float), ("interval", "Major tick interval", float),
    ("minor", "Minor ticks", bool), ("minor_interval", "Minor tick interval", float),
    ("direction", "Tick direction", {"in": "Inward", "out": "Outward"}),
    ("length", "Tick length", int), ("width", "Axis thickness", float), ("precision", "Decimal places", int),
    ("logarithmic", "Logarithmic scale", bool),
)
CURVE_FIELDS = (
    ("label", "Legend label", "scientific"), ("color", "Color", "color"), ("width", "Line width", float),
    ("line", "Line style", {"default": "Default", "-": "Solid", "--": "Dashed", ":": "Dotted",
                            "-.": "Dash-dot", "none": "No line"}),
    ("visible", "Show curve", bool),
    ("symbol", "Symbol", {key: key.capitalize() for key in
                           ("default", *SYMBOLS)}),
    ("filled", "Fill", {None: "Default", True: "Filled", False: "Open"}),
    ("edge_color", "Symbol edge color", "color"), ("edge_width", "Symbol edge width", float),
    ("legend_order", "Legend sort order", int), ("size", "Symbol size", float), ("every", "One symbol every N points", int), ("opacity", "Opacity (0 to 1)", float),
)
GENERAL_FIELDS = (
    ("title", "Plot title", "scientific"), ("font", "Font family", str), ("font_size", "Font size (pt)", int),
    ("background", "Plot background", "color"),
    ("legend", "Legend", {v: v.capitalize() for v in
                          ("default", "upper left", "upper right", "lower left", "lower right", "hidden")}),
    ("legend_font_size", "Legend font size (pt)", int),
    ("legend_title", "Legend title", "scientific"),
    ("frame", "Axis frame", {"full": "Rectangular", "left-bottom": "Left and bottom"}),
    ("grid", "Grid", {None: "Default", True: "Shown", False: "Hidden"}),
)
TEXT_FIELDS = (
    ("family", "Font family", str), ("size", "Font size (pt)", int), ("color", "Text color", "color"),
    ("bold", "Bold", {None: "Inherited", True: "Bold", False: "Normal"}),
    ("italic", "Italic", {None: "Inherited", True: "Italic", False: "Upright"}),
)
ANNOTATION_FIELDS = (
    ("kind", "Type", {"text": "Text", "vertical": "Vertical line", "horizontal": "Horizontal line",
                      "x-range": "Shaded X range"}),
    ("x", "X / range start", float), ("y", "Y", float), ("end", "Range end", float), ("text", "Text", "scientific"), ("visible", "Show annotation", bool),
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
