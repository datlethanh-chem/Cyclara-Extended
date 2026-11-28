"""Shared axis, plot and grouped data property editors."""
from dataclasses import dataclass
from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QMessageBox, QPushButton,
                               QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .palette_controls import PaletteCombo
from .plot_controls import AXIS_FIELDS, AXIS_VISIBILITY, CURVE_FIELDS, GENERAL_FIELDS, TEXT_FIELDS, edit_fields, field_panel
from .plot_edit import AxisOptions, CurveOptions, PlotAppearance, Typography


def _size(dialog, width=660):
    room = dialog.screen().availableGeometry()
    dialog.resize(min(width, room.width() - 34), min(540, room.height() - 60))


def _finish(dialog, layout, accept):
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)


def _text_fields(prefix, rows=TEXT_FIELDS):
    return tuple((prefix + key, label, kind) for key, label, kind in rows)


def _text_values(prefix, style):
    values = style.model_dump() if isinstance(style, Typography) else style
    return {prefix + key: val for key, val in values.items()}


def _pop_style(changes, prefix, original):
    return Typography.model_validate(original.model_dump() | {
        key.removeprefix(prefix): changes.pop(key) for key in list(changes) if key.startswith(prefix) and key.removeprefix(prefix) in Typography.model_fields
    })


def edit_axes(parent, axes, effective, selected="x"):
    """A single dialog with independent, transactional edits to each axis."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("Axis properties")
    layout = QVBoxLayout(dialog)
    selector = QTabWidget()
    layout.addWidget(selector, 1)
    readers = {}
    axis_fields = {key: (key, label, kind) for key, label, kind in AXIS_FIELDS}
    for index, (side, current) in enumerate(axes.items()):
        actual = effective.get(side, {})
        values = current.model_dump() | {"automatic": current.low is None,
                                          "tick_text": "; ".join(f"{key}={val}" for key, val in current.tick_labels.items())}
        values |= _text_values("title_", current.text_style) | _text_values("tick_", current.tick_style)
        display = actual | _text_values("title_", actual.get("text_style", {})) | _text_values("tick_", actual.get("tick_style", {}))
        tabs = {
            "Range and scale": (("automatic", "Automatic range", bool), axis_fields["low"], axis_fields["high"],
                                axis_fields["logarithmic"], ("reversed", "Reverse direction", bool)),
            "Title": (axis_fields["label"], *_text_fields("title_")),
            "Line and ticks": (axis_fields["width"], ("line_color", "Axis line color", "color"),
                               *(axis_fields[k] for k in ("interval", "minor", "minor_interval", "direction", "length")),
                               ("minor_length", "Minor tick length", int), ("minor_width", "Minor tick width", float)),
            "Tick labels": (*_text_fields("tick_"), axis_fields["precision"], ("scientific", "Scientific notation", bool),
                            ("tick_text", "Custom tick labels (value=label; …)", "scientific")),
            "Visibility": AXIS_VISIBILITY,
        }
        fields = tuple(row for group in tabs.values() for row in group)
        widget, read = field_panel(dialog, fields, values, effective=display,
                                   tabs={name: [row[0] for row in group] for name, group in tabs.items()})
        readers[side] = read
        selector.addTab(widget, {"x": "Bottom X", "y": "Left Y", "top": "Top X", "right": "Right Y"}[side])
        if side == selected:
            selector.setCurrentIndex(index)
    result = {}
    def accept():
        try:
            updates = {side: axis_delta(axes[side], effective.get(side, {}), delta)
                       for side, read in readers.items() if (delta := read())}
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check axis properties", str(exc))
            return
        result.update(updates)
        dialog.accept()
    _finish(dialog, layout, accept)
    _size(dialog)
    return result if dialog.exec() else {}


def axis_delta(current, effective, delta):
    delta = dict(delta)
    auto = delta.pop("automatic", None)
    if auto is True:
        delta.update(low=None, high=None)
    elif auto is False or {"low", "high"} & delta.keys():
        for key in ("low", "high"):
            delta.setdefault(key, effective.get(key, getattr(current, key)))
        if delta["low"] is None or delta["high"] is None:
            delta.update(low=None, high=None)
    if "tick_text" in delta:
        labels = {}
        for entry in delta.pop("tick_text").split(";"):
            if entry.strip():
                key, text = entry.split("=", 1)
                value = float(key)
                if not isfinite(value):
                    raise ValueError("Tick values must be finite.")
                labels[str(value)] = text.strip()
        delta["tick_labels"] = labels
    tick = _pop_style(delta, "tick_", current.tick_style)
    title = _pop_style(delta, "title_", current.text_style)
    return AxisOptions.model_validate(current.model_dump() | delta | {"text_style": title, "tick_style": tick})


def edit_appearance(parent, current, *, effective=None, publication=False):
    effective = effective or {}
    core = {key: (key, label, kind) for key, label, kind in GENERAL_FIELDS}
    plot = tuple(core[k] for k in ("font", "font_size", "background", "frame", "grid"))
    if publication:
        plot += (("publication_guides", "Show exclusion and reconstruction markers", bool),)
    title = (core["title"], *_text_fields("title_"))
    legend = (core["legend"], core["legend_title"], *_text_fields("legend_style_"))
    values = current.model_dump() | _text_values("title_", current.title_style) | _text_values("legend_style_", current.legend_style)
    def validate(changes):
        title_style = _pop_style(changes, "title_", current.title_style)
        legend_style = _pop_style(changes, "legend_style_", current.legend_style)
        return PlotAppearance.model_validate(current.model_dump() | changes |
                                             {"title_style": title_style, "legend_style": legend_style})
    return edit_fields(parent, "Plot appearance", (*plot, *title, *legend), values, validate,
                       effective=effective, changed_only=True, tabs={
                           "Plot": [name for name, *_ in plot], "Title": [name for name, *_ in title],
                           "Legend": [name for name, *_ in legend]})


def interactive_text_options(style, appearance, default_size):
    from . import theme

    return {"family": style.family or appearance.font or theme.FAMILY, "color": style.color or theme.tokens().ink,
            "size": f"{style.size or appearance.font_size or default_size:g}pt",
            "bold": style.bold, "italic": style.italic}


def interactive_appearance(plot, app):
    from . import theme

    defaults = {"font": app.font or theme.FAMILY, "font_size": app.font_size or round(theme.TITLE_PT),
                "background": app.background or theme.tokens().view}
    for key, style, size in (("title_", app.title_style, theme.TITLE_PT),
                             ("legend_style_", app.legend_style, app.legend_font_size or 9)):
        values = interactive_text_options(style, app, size)
        values["size"] = round(float(values["size"].removesuffix("pt")))
        defaults.update({key + name: value for name, value in values.items()})
    defaults["title"] = app.title or plot.getPlotItem().titleLabel.text or ""
    return defaults


def draw_plot_title(plot, appearance):
    from ..scientific_text import qt_text
    from . import theme

    if appearance.title or getattr(plot, "_styled_title", False):
        plot.setTitle(qt_text(appearance.title) or None,
                      **interactive_text_options(appearance.title_style, appearance, theme.TITLE_PT))
        plot._styled_title = bool(appearance.title)


def apply_legend_text(legend, caption, text, appearance):
    from ..scientific_text import qt_text

    caption.setText(qt_text(appearance.legend_labels.get(text, text)),
                    **interactive_text_options(appearance.legend_style, appearance, appearance.legend_font_size or 9))


def draw_legend_title(legend, appearance):
    if appearance.legend_title:
        import pyqtgraph as pg

        legend.addItem(pg.PlotDataItem([], []), appearance.legend_title)
        apply_legend_text(legend, legend.items[-1][1], appearance.legend_title, appearance)


@dataclass(frozen=True)
class DataObject:
    key: str
    dataset: str
    cycle: int | None
    branch: str
    label: str
    style: CurveOptions
    effective: dict
    columns: bool = False


def edit_data(parent, objects, selected=()):
    """Stage edits per selection so changing the tree selection never writes the plot."""
    if not objects:
        return {}
    dialog = QDialog(parent)
    dialog.setWindowTitle("Data properties")
    layout = QVBoxLayout(dialog)
    split = QSplitter(Qt.Horizontal)
    layout.addWidget(split, 1)
    tree = QTreeWidget()
    tree.setHeaderLabel("Datasets, cycles and branches")
    tree.setSelectionMode(QTreeWidget.ExtendedSelection)
    split.addWidget(tree)
    body = QWidget()
    form = QVBoxLayout(body)
    split.addWidget(body)
    split.setSizes([230, 460])
    groups, cycles, leaves = {}, {}, {}
    data = {obj.key: obj for obj in objects}
    for obj in objects:
        dataset = obj.key.split("/", 1)[0]
        if dataset not in groups:
            groups[dataset] = QTreeWidgetItem(tree, [obj.dataset])
        parent_item = groups[dataset]
        if obj.cycle is not None:
            cycle = (dataset, obj.cycle)
            if cycle not in cycles:
                cycles[cycle] = QTreeWidgetItem(parent_item, [f"Cycle {obj.cycle}"])
            parent_item = cycles[cycle]
        leaf = QTreeWidgetItem(parent_item, [(obj.branch.capitalize() if obj.cycle and obj.branch else obj.label)])
        leaf.setData(0, Qt.UserRole, obj.key)
        leaves[obj.key] = leaf
    for group in groups.values():
        group.setExpanded(True)
    linked = QPushButton("Link charge/discharge for selected cycles")
    linked.setCheckable(True)
    linked.setChecked(True)
    form.addWidget(linked)
    palette_row = QHBoxLayout()
    palette = PaletteCombo(parent, inherited=True)
    palette_row.addWidget(palette, 1)
    custom = QPushButton("Edit palette…")
    custom.clicked.connect(palette.customize)
    palette_row.addWidget(custom)
    form.addLayout(palette_row)
    staged = {}
    active = []
    fields_widget = None
    read = lambda: {}
    def keys(item):
        if item.childCount():
            return {key for i in range(item.childCount()) for key in keys(item.child(i))}
        return {item.data(0, Qt.UserRole)}
    def chosen():
        wanted = {key for item in tree.selectedItems() for key in keys(item)}
        if linked.isChecked():
            pairs = {(key.split("/", 1)[0], data[key].cycle) for key in wanted if data[key].cycle is not None}
            wanted |= {obj.key for obj in objects if (obj.key.split("/", 1)[0], obj.cycle) in pairs}
        return [obj for obj in objects if obj.key in wanted]
    def save_fields():
        from matplotlib.colors import to_hex
        from ..plotting import cycle_colors

        delta = read()
        value = palette.currentData()
        cycle_groups = list(dict.fromkeys((obj.key.split("/", 1)[0], obj.cycle) for obj in active))
        shades = {key: to_hex(color) for key, color in zip(cycle_groups, cycle_colors(len(cycle_groups), value))} if value else {}
        changes = {}
        for obj in active:
            color = shades.get((obj.key.split("/", 1)[0], obj.cycle))
            updates = ({"color": color} if color else {}) | delta
            prior = staged.get(obj.key, obj.style)
            if updates:
                style = CurveOptions.model_validate(prior.model_dump() | updates)
                if style != obj.style:
                    changes[obj.key] = style
                else:
                    staged.pop(obj.key, None)
        staged.update(changes)
        palette.select("")
    def refresh():
        nonlocal active, fields_widget, read
        try:
            save_fields()
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check data properties", str(exc))
            return
        if fields_widget is not None:
            form.removeWidget(fields_widget)
            fields_widget.deleteLater()
        active = chosen()
        if not active:
            fields_widget = None
            read = lambda: {}
            return
        baseline = [obj.effective | {key: value for key, value in staged.get(obj.key, obj.style).model_dump().items()
                                    if value != obj.style.model_dump()[key]} for obj in active]
        mixed = {key for key in baseline[0] if any(item[key] != baseline[0][key] for item in baseline[1:])}
        types = {"inherit": "Keep existing", "line": "Line", "symbol": "Symbol", "both": "Line + symbol"}
        if all(obj.columns for obj in active):
            types["column"] = "Column"
        fields = (("draw", "Plot type", types), *(row for row in CURVE_FIELDS if len(active) == 1 or row[0] != "label"))
        fields_widget, read = field_panel(dialog, fields, staged.get(active[0].key, active[0].style).model_dump(),
                                           effective=baseline[0], mixed=mixed)
        form.addWidget(fields_widget, 1)
    for key in selected:
        if key in leaves:
            leaves[key].parent().setExpanded(True)
            leaves[key].setSelected(True)
    if not tree.selectedItems():
        next(iter(groups.values())).setSelected(True)
    tree.itemSelectionChanged.connect(refresh)
    linked.toggled.connect(refresh)
    refresh()
    def accept():
        try:
            save_fields()
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check data properties", str(exc))
            return
        dialog.accept()
    _finish(dialog, layout, accept)
    _size(dialog, 780)
    return staged if dialog.exec() else {}
