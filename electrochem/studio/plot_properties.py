"""Shared axis, plot and grouped data property editors."""
from dataclasses import dataclass, replace
from math import isfinite

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QMessageBox, QPushButton,
                               QListWidget, QSplitter, QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..palettes import CATEGORICAL, CUSTOM, category, repeat_style
from .palette_controls import PaletteCombo
from .plot_controls import AXIS_FIELDS, AXIS_VISIBILITY, CURVE_FIELDS, GENERAL_FIELDS, TEXT_FIELDS, edit_fields, field_panel
from .plot_edit import AxisOptions, CurveOptions, PlotAppearance, StatisticsStyle, Typography


def _size(dialog, width=660):
    room = dialog.screen().availableGeometry()
    settings = QSettings("Cyclara", "plot-properties")
    key = f"{dialog.windowTitle()}/size"
    saved = settings.value(key)
    dialog.resize(min(saved.width() if saved else width, room.width() - 34),
                  min(saved.height() if saved else 390, room.height() - 60))
    dialog.finished.connect(lambda: settings.setValue(key, dialog.size()))


def _finish(dialog, layout, accept, preview=None):
    roles = QDialogButtonBox.Ok | QDialogButtonBox.Cancel
    if preview is not None:
        roles |= QDialogButtonBox.Apply
    buttons = QDialogButtonBox(roles)
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    if preview is not None:
        buttons.button(QDialogButtonBox.Apply).setToolTip("Apply changes and keep the editor open")
        buttons.button(QDialogButtonBox.Apply).clicked.connect(preview)
    layout.addWidget(buttons)


def _selector(layout, labels, *, multiple=False):
    split = QSplitter(Qt.Horizontal)
    listing = QListWidget()
    listing.addItems(labels)
    if multiple:
        listing.setSelectionMode(QListWidget.ExtendedSelection)
    split.addWidget(listing)
    stack = QStackedWidget()
    split.addWidget(stack)
    split.setSizes([145, 520])
    listing.currentRowChanged.connect(stack.setCurrentIndex)
    layout.addWidget(split, 1)
    return listing, stack


def _text_fields(prefix, rows=TEXT_FIELDS):
    return tuple((prefix + key, label, kind) for key, label, kind in rows)


def _text_values(prefix, style):
    values = style.model_dump() if isinstance(style, Typography) else style
    return {prefix + key: val for key, val in values.items()}


def _pop_style(changes, prefix, original):
    return Typography.model_validate(original.model_dump() | {
        key.removeprefix(prefix): changes.pop(key) for key in list(changes) if key.startswith(prefix) and key.removeprefix(prefix) in Typography.model_fields
    })


def edit_axes(parent, axes, effective, selected="x", *, preview=None):
    """A single dialog with independent, transactional edits to each axis."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("Axis properties")
    layout = QVBoxLayout(dialog)
    names = tuple(axes)
    labels = {"x": "Bottom X", "y": "Left Y", "top": "Top X", "right": "Right Y"}
    listing, selector = _selector(layout, [labels[side] for side in names], multiple=True)
    listing.setToolTip("Ctrl-click to apply styling to multiple axes. Ranges and axis labels stay independent.")
    readers = {}
    axis_fields = {key: (key, label, kind) for key, label, kind in AXIS_FIELDS}
    for index, (side, current) in enumerate(axes.items()):
        actual = effective.get(side, {})
        values = current.model_dump() | {"automatic": current.low is None,
                                          "tick_text": "; ".join(f"{key}={val}" for key, val in current.tick_labels.items())}
        values |= _text_values("title_", current.text_style) | _text_values("tick_", current.tick_style)
        display = actual | _text_values("title_", actual.get("text_style", {})) | _text_values("tick_", actual.get("tick_style", {}))
        tabs = {
            "Scale": (("automatic", "Automatic range", bool), axis_fields["low"], axis_fields["high"],
                      axis_fields["logarithmic"], ("reversed", "Reverse direction", bool),
                      axis_fields["interval"], axis_fields["minor"], axis_fields["minor_interval"]),
            "Title": (axis_fields["label"], *_text_fields("title_")),
            "Line and ticks": (axis_fields["width"], ("line_color", "Axis line color", "color"),
                               *(axis_fields[k] for k in ("direction", "length")),
                               ("minor_length", "Minor tick length", int), ("minor_width", "Minor tick width", float)),
            "Tick labels": (*_text_fields("tick_"), axis_fields["precision"], ("scientific", "Scientific notation", bool),
                            ("tick_text", "Custom tick labels (value=label; …)", "scientific")),
            "Visibility": AXIS_VISIBILITY,
        }
        fields = tuple(row for group in tabs.values() for row in group)
        widget, read = field_panel(dialog, fields, values, effective=display,
                                   tabs={name: [row[0] for row in group] for name, group in tabs.items()})
        readers[side] = read
        selector.addWidget(widget)
    listing.setCurrentRow(names.index(selected) if selected in names else 0)
    result = {}
    applied = {}

    def submit(close):
        try:
            deltas = {side: reader() for side, reader in readers.items()}
            current = names[max(0, listing.currentRow())]
            local = {"automatic", "low", "high", "label", "tick_text", "interval", "minor_interval",
                     "logarithmic", "reversed"}
            shared = {key: val for key, val in deltas[current].items() if key not in local}
            for item in listing.selectedItems():
                side = names[listing.row(item)]
                if side != current:
                    deltas[side] = shared | deltas[side]
            updates = {side: axis_delta(axes[side], effective.get(side, {}), delta)
                       for side, delta in deltas.items() if delta or side in applied}
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check axis properties", str(exc))
            return
        if preview is not None and updates != applied and updates:
            preview(updates)
            applied.update(updates)
        if close:
            result.update(updates)
            dialog.accept()

    _finish(dialog, layout, lambda: submit(True), (lambda: submit(False)) if preview else None)
    _size(dialog)
    return result if dialog.exec() and preview is None else {}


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


def edit_appearance(parent, current, *, effective=None, publication=False, preview=None):
    result = edit_plot_panels(parent, {0: ("Current plot", current, effective or {})}, 0,
                              publication=publication, preview=(lambda _, app: preview(app)) if preview else None)
    return result.get(0)


def edit_plot_panels(parent, panels, selected, *, publication=False, preview=None, extras=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Plot appearance")
    layout = QVBoxLayout(dialog)
    names = tuple(panels)
    listing, pages = _selector(layout, [panel[0] for panel in panels.values()])
    readers, applied, result = {}, {}, {}
    core = {key: (key, label, kind) for key, label, kind in GENERAL_FIELDS}
    general = tuple(core[k] for k in ("font", "font_size", "background", "frame", "grid"))
    if publication:
        general += (("publication_guides", "Show exclusion and reconstruction markers", bool),)
    groups = {"General": general, "Legend": (core["legend"], core["legend_title"], *_text_fields("legend_style_")),
              "Title": (core["title"], *_text_fields("title_"))}
    for index, (_, current, effective) in panels.items():
        widgets = {}
        for tab, actions in (extras or {}).get(index, {}).items():
            widgets[tab] = []
            for label, handler in actions:
                button = QPushButton(label)
                button.clicked.connect(handler)
                widgets[tab].append(button)
        values = current.model_dump() | _text_values("title_", current.title_style) | _text_values("legend_style_", current.legend_style)
        field_names = {name: [row[0] for row in rows] for name, rows in groups.items()}
        widget, read = field_panel(dialog, tuple(row for rows in groups.values() for row in rows), values,
                                   effective=effective, tabs=field_names | {name: [] for name in widgets}, extras=widgets)
        pages.addWidget(widget)
        readers[index] = read
    listing.setCurrentRow(names.index(selected) if selected in names else 0)
    def submit(close):
        try:
            updates = {}
            for index, read in readers.items():
                delta = read()
                if not delta and index not in applied:
                    continue
                current = panels[index][1]
                title = _pop_style(delta, "title_", current.title_style)
                legend = _pop_style(delta, "legend_style_", current.legend_style)
                updates[index] = PlotAppearance.model_validate(current.model_dump() | delta |
                                                                {"title_style": title, "legend_style": legend})
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check plot appearance", str(exc))
            return
        if preview:
            for index, style in updates.items():
                if applied.get(index) != style:
                    preview(index, style)
                    applied[index] = style
        if close:
            result.update(updates)
            dialog.accept()
    _finish(dialog, layout, lambda: submit(True), (lambda: submit(False)) if preview else None)
    _size(dialog)
    return result if dialog.exec() and preview is None else {}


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


def _palette_groups(objects, key):
    """Group branches by cell and cycle, or by cell for a categorical comparison."""
    cells = list(dict.fromkeys(obj.key.rsplit("/", 3)[0] for obj in objects))
    by_cell = category(key) in {CATEGORICAL, CUSTOM} and len(cells) > 1
    groups = {}
    for obj in objects:
        cell, plot, _, series = obj.key.rsplit("/", 3)
        cycle = 0 if by_cell or obj.cycle is None else obj.cycle
        track = series if plot == "peak_tracking" and not by_cell else ""
        groups.setdefault((cell, cycle, track), []).append(obj)
    positions = {cell: i for i, cell in enumerate(cells)}
    return [groups[k] for k in sorted(groups, key=lambda k: (positions[k[0]], k[1]))]


def palette_assignments(objects, key):
    from matplotlib.colors import to_hex
    from ..plotting import cycle_colors

    groups = _palette_groups(objects, key)
    assigned = {}
    for index, (group, color) in enumerate(zip(groups, cycle_colors(len(groups), key))):
        marker, line = repeat_style(key, index)
        for obj in group:
            updates = {"color": to_hex(color), "palette": key}
            if line and obj.style.line == "default" and (obj.style.draw == "line"
                    or obj.cycle is not None and obj.style.draw == "inherit"):
                updates["line"] = line
            elif marker and obj.style.symbol == "default" and obj.style.draw in {"inherit", "both", "symbol"}:
                updates["symbol"] = marker
            assigned[obj.key] = updates
    return assigned


STATISTICS_FIELDS = (
    ("individuals", "Show individual cells", bool), ("mean", "Show mean", bool),
    ("sd", "Sample SD", {"none": "None", "bars": "Error bars", "band": "Shaded band"}),
    ("color", "SD color (blank uses group color)", "color"), ("opacity", "Band opacity (0–1)", float),
    ("boundaries", "Show band boundary lines", bool),
)


def edit_data(parent, objects, selected=(), *, statistics=None, preview=None):
    """Stage edits per selection so changing the tree selection never writes the plot."""
    if not objects:
        return ({}, statistics) if statistics is not None else {}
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
        dataset = obj.key.rsplit("/", 3)[0]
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
    palette_controls = QWidget()
    palette_row = QHBoxLayout(palette_controls)
    palette_row.setContentsMargins(0, 0, 0, 0)
    palette = PaletteCombo(parent, inherited=True, sample_count=lambda key: len(_palette_groups(active, key)),
                           suggested="okabe-ito" if len(groups) > 1 else "mpl:viridis")
    palette_row.addWidget(palette, 1)
    custom = QPushButton("Edit palette…")
    custom.clicked.connect(palette.customize)
    palette_row.addWidget(custom)
    staged = {}
    stat_style = statistics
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
            pairs = {(key.rsplit("/", 3)[0], data[key].cycle) for key in wanted if data[key].cycle is not None}
            wanted |= {obj.key for obj in objects if (obj.key.rsplit("/", 3)[0], obj.cycle) in pairs}
        return [obj for obj in objects if obj.key in wanted]
    def save_fields():
        nonlocal stat_style
        delta = read()
        stat_edits = {key.removeprefix("stat_"): delta.pop(key) for key in list(delta) if key.startswith("stat_")}
        if stat_edits and stat_style is not None:
            stat_style = StatisticsStyle.model_validate(stat_style.model_dump() | stat_edits)
        value = palette.currentData()
        changes = {}
        staged_objects = [replace(obj, style=staged.get(obj.key, obj.style)) for obj in active]
        authored = palette_assignments(staged_objects, value) if value else {}
        if "color" in delta:
            delta["palette"] = ""
        for obj in active:
            updates = authored.get(obj.key, {}) | delta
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
            palette_controls.setParent(None)
            form.removeWidget(fields_widget)
            fields_widget.deleteLater()
        active = chosen()
        if not active:
            fields_widget = None
            read = lambda: {}
            return
        baseline = [obj.effective | {key: value for key, value in staged.get(obj.key, obj.style).model_dump().items()
                                    if value != obj.style.model_dump()[key]} for obj in active]
        mixed = {key for key in baseline[0] if any(item.get(key) != baseline[0][key] for item in baseline[1:])}
        types = {"inherit": "Keep existing", "line": "Line", "symbol": "Symbol", "both": "Line + symbol"}
        if all(obj.columns for obj in active):
            types["column"] = "Column"
        fields = {"draw": ("draw", "Plot type", types)} | {
            row[0]: row for row in CURVE_FIELDS if len(active) == 1 or row[0] != "label"}
        tabs = {"Line": ["draw", "width", "line", "opacity"],
                "Symbol": ["symbol", "filled", "size", "every", "edge_color", "edge_width"],
                "Color": ["color"], "Legend": [key for key in ("visible", "label", "legend_order") if key in fields]}
        values = staged.get(active[0].key, active[0].style).model_dump()
        if stat_style is not None:
            stats = {f"stat_{key}": (f"stat_{key}", label, kind) for key, label, kind in STATISTICS_FIELDS}
            fields.update(stats)
            tabs["Statistics"] = list(stats)
            values.update({f"stat_{key}": val for key, val in stat_style.model_dump().items()})
        fields_widget, read = field_panel(dialog, fields.values(), values,
                                           effective=baseline[0], mixed=mixed, tabs=tabs,
                                           extras={"Color": (palette_controls,)})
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
    last = ({}, statistics)
    def submit(close):
        nonlocal last
        try:
            save_fields()
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check data properties", str(exc))
            return
        state = (dict(staged), stat_style)
        if preview and state != last:
            preview(*state)
            last = state
        if close:
            dialog.accept()
        else:
            refresh()

    _finish(dialog, layout, lambda: submit(True), (lambda: submit(False)) if preview else None)
    _size(dialog, 780)
    ok = dialog.exec()
    if statistics is not None:
        return (staged, stat_style) if ok and preview is None else ({}, statistics)
    return staged if ok and preview is None else {}
