"""Compact property dialogs and undo for comparison plot editing."""
from PySide6.QtCore import Qt, QSize, QSettings
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QUndoCommand
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QColorDialog, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)


from .line_styles import LINE_LABELS, custom_dash, qt_pen, style_name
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

    tile = QPixmap(180 if field == "line" else 80, 36)
    tile.setDevicePixelRatio(2)
    tile.fill(Qt.transparent)
    painter = QPainter(tile)
    painter.setRenderHint(QPainter.Antialiasing)
    color = QColor("#527fba")
    if field == "line" and value not in (None, "default", "none"):
        painter.setPen(qt_pen(color, 1.15, value))
        painter.drawLine(3, 9, 87, 9)
    elif field == "symbol" and value in SYMBOLS and SYMBOLS[value][0]:
        painter.translate(20, 9)
        drawSymbol(painter, SYMBOLS[value][0], 11, pg.mkPen(color), pg.mkBrush(color))
    elif field == "filled" and value is not None:
        painter.translate(20, 9)
        drawSymbol(painter, "o", 11, pg.mkPen(color), pg.mkBrush(color if value else None))
    painter.end()
    return QIcon(tile)


class ReadableCombo(QComboBox):
    def showPopup(self):
        super().showPopup()
        popup = self.view().window()
        available = self.screen().availableGeometry()
        width = max(self.width(), self.view().sizeHintForColumn(0) + 32)
        height = sum(max(20, self.view().sizeHintForRow(row)) for row in range(min(self.count(), 12))) + 8
        popup.resize(min(max(width, popup.width()), available.width()), min(max(height, popup.height()), available.height() - 25))
        popup.move(min(max(popup.x(), available.left()), available.right() - popup.width() + 1),
                   min(max(popup.y(), available.top()), available.bottom() - popup.height() + 1))



class LineStylePicker(QWidget):
    """A swatch dropdown and reusable numeric dash editor."""
    def __init__(self, parent, *, inherit_label=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.combo = ReadableCombo()
        self.combo.setIconSize(QSize(90, 18))
        self.combo.setMinimumContentsLength(9)
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setAccessibleName("Line style")
        layout.addWidget(self.combo, 1)
        button = QPushButton("Custom…")
        button.setToolTip("Create or edit a reusable dash pattern")
        button.clicked.connect(self.edit_pattern)
        layout.addWidget(button)
        self.settings = QSettings("Cyclara", "plot-properties")
        if inherit_label:
            self.combo.addItem(inherit_label, "default")
        for key in (*LINE_LABELS, *self.settings.value("custom_dash_patterns", [], type=list)):
            if key in LINE_LABELS or self._stored_pattern(key):
                self.add_style(key)

    @staticmethod
    def _stored_pattern(key):
        try:
            return key.startswith("custom:") and custom_dash(key[7:]) == key
        except (AttributeError, ValueError):
            return False

    def add_style(self, key):
        if self.combo.findData(key) < 0:
            self.combo.addItem(style_icon("line", key), style_name(key), key)

    def select(self, key):
        if key and key != "default":
            self.add_style(key)
        self.combo.setCurrentIndex(self.combo.findData(key) if key else -1)

    def value(self):
        return self.combo.currentData()

    def edit_pattern(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Custom dash pattern")
        form = QFormLayout(dialog)
        initial = self.value() or ""
        text = QLineEdit(initial[7:] if initial.startswith("custom:") else "8, 2, 2, 3")
        text.setToolTip("Alternating dash and gap lengths in units of the line width")
        form.addRow("Dash and gap lengths", text)
        preview = QLabel()
        form.addRow("Preview", preview)
        message = QLabel()
        message.setWordWrap(True)
        form.addRow(message)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        form.addRow(buttons)

        def update():
            try:
                key = custom_dash(text.text())
            except ValueError as exc:
                message.setText(str(exc))
                preview.clear()
                buttons.button(QDialogButtonBox.Ok).setEnabled(False)
                return
            message.clear()
            preview.setPixmap(style_icon("line", key).pixmap(90, 18))
            buttons.button(QDialogButtonBox.Ok).setEnabled(True)

        text.textChanged.connect(update)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        update()
        if dialog.exec():
            key = custom_dash(text.text())
            remembered = self.settings.value("custom_dash_patterns", [], type=list)
            self.settings.setValue("custom_dash_patterns", [key, *(v for v in remembered if v != key)][:40])
            self.select(key)


def field_panel(dialog, fields, values, *, effective=None, mixed=(), tabs=None, extras=None):
    body = QWidget(dialog)
    layout = QVBoxLayout(body)
    layout.setContentsMargins(0, 0, 0, 0)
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
            for widget in (extras or {}).get(label, ()):
                form.addRow(widget)
        settings = QSettings("Cyclara", "plot-properties")
        key = f"{dialog.windowTitle()}/tab"
        selected = settings.value(key, 0, type=int)
        tab_widget.setCurrentIndex(max(0, min(len(tabs) - 1, selected)))
        tab_widget.currentChanged.connect(lambda index, tab_key=key: settings.setValue(tab_key, index))
    elif len(fields) > 10:
        scroll, form = form_page()
        layout.addWidget(scroll)
    else:
        form = QFormLayout()
        layout.addLayout(form)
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
        elif name == "line":
            widget = LineStylePicker(dialog, inherit_label=kind.get("default"))
            widget.combo.setPlaceholderText("Mixed" if name in mixed else "Automatic")
            widget.select(value if name not in mixed else None)
            read = widget.value
            readers[name] = widget.value
        elif isinstance(kind, dict):
            widget = ReadableCombo()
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
    def changes():
        return {key: read() for key, read in readers.items() if baselines[key][0]() != baselines[key][1]}

    return body, changes


def edit_fields(parent, title, fields, values, validate, *, effective=None, mixed=(), changed_only=False, tabs=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    panel, read = field_panel(dialog, fields, values, effective=effective, mixed=mixed, tabs=tabs)
    layout.addWidget(panel)
    if tabs or len(fields) > 10:
        room = dialog.screen().availableGeometry()
        dialog.resize(min(600, room.width() - 50), min(560, room.height() - 70))
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    layout.addWidget(buttons)
    result = []

    def accept():
        try:
            changed = read()
            if changed_only and not changed:
                dialog.accept()
                return
            result.append(validate(changed if changed_only else {key: changed.get(key, values.get(key)) for key, *_ in fields}))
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
    name = {"x": "bottom", "y": "left", "top": "top", "right": "right"}[direction]
    axis = widget.getAxis(name)
    box = axis.linkedView() or widget.getViewBox()
    horizontal = direction in {"x", "top"}
    low, high = box.viewRange()[not horizontal]
    if direction == "top" and getattr(axis, "mapping", None):
        low, high = sorted(map(float, axis.mapping[1]([low, high])))
    intervals = axis.tickSpacing(low, high, max(1, axis.width() if horizontal else axis.height()))
    if current.logarithmic:
        low, high = 10 ** low, 10 ** high
    tick_font = axis.style.get("tickFont") or axis.font()
    size = str(axis.labelStyle.get("font-size", "11pt")).removesuffix("pt")
    try:
        title_size = round(float(size))
    except ValueError:
        title_size = 11
    tick_size = max(6, round(tick_font.pointSizeF()))
    return {"family": axis.labelStyle.get("font-family", tick_font.family()),
            "title_size": title_size, "tick_size": tick_size,
            "text_style": {"family": axis.labelStyle.get("font-family", tick_font.family()), "size": title_size,
                           "bold": axis.labelStyle.get("font-weight") == "bold"},
            "tick_style": {"family": tick_font.family(), "size": tick_size, "bold": tick_font.bold(),
                           "color": axis.textPen().color().name()},
            "label": current.label or axis.labelText, "low": current.low if current.low is not None else float(low),
            "high": current.high if current.high is not None else float(high),
            "width": axis.pen().widthF(), "line_color": axis.pen().color().name(),
            "interval": current.interval or (intervals[0][0] if intervals and not current.logarithmic else None),
            "minor_interval": current.minor_interval or (intervals[1][0] if len(intervals) > 1 and not current.logarithmic else None),
            "reversed": box.state["xInverted" if horizontal else "yInverted"],
            "show_title": axis.label.isVisible(), "show_labels": axis.style["showValues"],
            "show_spine": current.show_spine if current.show_spine is not None else True,
            "show_major": current.show_major if current.show_major is not None else True,
            "show_minor": current.show_minor if current.show_minor is not None else axis.style["maxTickLevel"] > 0}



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
    for side, key in (("bottom", "x"), ("left", "y"), ("top", "top"), ("right", "right")):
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
    import pyqtgraph as pg
    from . import theme

    axis = plot.getAxis(side)
    title, ticks = options.text_style, options.tick_style
    family = title.family or appearance.font or theme.FAMILY
    size = title.size or options.font_size or appearance.font_size or theme.TITLE_PT
    style = axis.labelStyle | {"font-family": family, "font-size": f"{size}pt"}
    if title.color:
        style["color"] = title.color
    if title.bold is not None:
        style["font-weight"] = "bold" if title.bold else "normal"
    if title.italic is not None:
        style["font-style"] = "italic" if title.italic else "normal"
    axis.setLabel(text=axis.labelText, **style)
    axis.__dict__["_cyclara_style"] = style
    font = theme.font(ticks.size or options.font_size or appearance.font_size or theme.TICK_PT)
    if ticks.family:
        font.setFamily(ticks.family)
    if ticks.bold is not None:
        font.setBold(ticks.bold)
    if ticks.italic is not None:
        font.setItalic(ticks.italic)
    axis.setTickFont(font)
    if ticks.color:
        axis.setTextPen(pg.mkPen(ticks.color))


def apply_pg_axis(plot, side, options, appearance):
    import pyqtgraph as pg
    from . import theme
    from .plot_edit import safe_spacing
    from ..scientific_text import qt_text

    name = {"x": "bottom", "y": "left", "top": "top", "right": "right"}[side]
    axis = plot.getAxis(name)
    box = axis.linkedView() or plot.getViewBox()
    horizontal = side in {"x", "top"}
    if options.label:
        plot.setLabel(name, qt_text(options.label))
    apply_axis_fonts(plot, name, options, appearance)
    color = options.line_color or theme.tokens().muted
    axis.setPen(pg.mkPen(color if options.show_spine is not False else "transparent", width=options.width))
    axis.setTickPen(pg.mkPen(color, width=options.width))
    axis._cyclara_axis_options = options
    axis.tick_precision = options.precision
    axis.tick_labels = options.tick_labels
    axis.scientific_notation = options.scientific
    axis.setStyle(tickLength=options.length * (-1 if options.direction == "in" else 1))
    if options.show_title is not None:
        axis.showLabel(options.show_title)
    if options.show_labels is not None:
        axis.setStyle(showValues=options.show_labels)
    if options.show_minor is not None or options.minor:
        axis.setStyle(maxTickLevel=0 if options.show_minor is False else 2)
    bounds = box.viewRange()[not horizontal]
    if spacing := safe_spacing(options, *sorted(bounds)):
        levels = [(spacing, 0)]
        minor = options.minor_interval or spacing / 2
        if options.minor and options.show_minor is not False and abs(bounds[1] - bounds[0]) <= 500 * minor:
            levels.append((minor, 0))
        axis.setTickSpacing(levels=levels)
    if side == "top" and getattr(axis, "mapping", None):
        previous = axis.intervals or (None, None)
        if options.interval is not None or options.minor_interval is not None:
            axis.intervals = (options.interval or previous[0], options.minor_interval or previous[1])
        if options.low is not None:
            mapped = axis.mapping[2]([options.low, options.high])
            box.setXRange(*sorted(mapped), padding=0)
        if options.reversed:
            box.invertX(True)
    elif side != "top":
        if options.reversed or getattr(axis, "_cyclara_reverse", False):
            (box.invertX if horizontal else box.invertY)(options.reversed)
            axis._cyclara_reverse = options.reversed
        if options.low is not None:
            import numpy as np
            limits = np.log10([options.low, options.high]) if options.logarithmic else (options.low, options.high)
            (box.setXRange if horizontal else box.setYRange)(*limits, padding=0)
    axis.picture = None
    axis.update()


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
    ("line", "Line style", {"default": "Default", **LINE_LABELS}),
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
