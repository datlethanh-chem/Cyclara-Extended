"""Shared axis, plot and grouped data property editors."""
from dataclasses import dataclass, replace
from math import isfinite

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QListWidget, QSplitter, QStackedWidget, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..palettes import CATEGORICAL, CUSTOM, category
from .group_properties import FIELDS as GROUP_FIELDS, GroupProperties
from .palette_controls import PaletteCombo
from .plot_controls import AXIS_FIELDS, AXIS_VISIBILITY, CURVE_FIELDS, GENERAL_FIELDS, TEXT_FIELDS, edit_fields, field_panel
from .plot_edit import AxisOptions, CurveOptions, LegendLayout, PlotAppearance, StatisticsStyle, Typography, legend_visibility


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


def edit_axes(parent, axes, effective, selected="x", *, preview=None, representation=None, linked_top=False):
    """A single dialog with independent, transactional edits to each axis."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("Axis properties")
    layout = QVBoxLayout(dialog)
    names = tuple(axes)
    labels = {"x": "Bottom X", "y": "Left Y", "top": "Top X", "right": "Right Y"}
    listing, selector = _selector(layout, [labels[side] for side in names], multiple=True)
    listing.setToolTip("Ctrl-click to apply styling to multiple axes. Ranges and axis labels stay independent.")
    readers, modes = {}, {}
    axis_fields = {key: (key, label, kind) for key, label, kind in AXIS_FIELDS}
    for side, current in axes.items():
        actual = effective.get(side, {})
        values = current.model_dump() | {"automatic": current.low is None,
                                          "tick_text": "; ".join(f"{key}={val}" for key, val in current.tick_labels.items())}
        values |= _text_values("title_", current.text_style) | _text_values("tick_", current.tick_style)
        display = actual | _text_values("title_", actual.get("text_style", {})) | _text_values("tick_", actual.get("tick_style", {}))
        if current.low is not None:
            display.update(low=current.low, high=current.high)
        tabs = {
            "Scale": (("automatic", "Range", {True: "Auto range", False: "Manual range"}),
                      axis_fields["low"], axis_fields["high"],
                      axis_fields["logarithmic"], ("reversed", "Reverse direction", bool),
                      axis_fields["interval"], axis_fields["minor"], axis_fields["minor_interval"]),
            "Title": (axis_fields["label"], *_text_fields("title_")),
            "Line and ticks": (axis_fields["width"], ("line_color", "Axis line color", "color"),
                               *(axis_fields[k] for k in ("direction", "length")),
                               ("minor_length", "Minor tick length", float), ("minor_width", "Minor tick width", float)),
            "Tick labels": (*_text_fields("tick_"), axis_fields["precision"], ("scientific", "Scientific notation", bool),
                            ("tick_text", "Custom tick labels (value=label; …)", "scientific")),
            "Visibility": AXIS_VISIBILITY,
        }
        if side == "x" and representation is not None:
            from ..composition import CAPACITY_REPRESENTATIONS

            values["capacity_representation"] = representation
            tabs["Scale"] = (("capacity_representation", "Capacity representation", CAPACITY_REPRESENTATIONS),
                             *tabs["Scale"])
        extras = None
        if side == "top" and linked_top:
            tabs["Scale"] = tuple(row for row in tabs["Scale"] if row[0] != "reversed")
            hint = QLabel("The composition axis follows the bottom axis. Its range limits which converted ticks are shown.")
            hint.setWordWrap(True)
            extras = {"Scale": [hint]}
        fields = tuple(row for group in tabs.values() for row in group)
        widget, read = field_panel(dialog, fields, values, effective=display,
                                   tabs={name: [row[0] for row in group] for name, group in tabs.items()}, extras=extras)
        widget.setObjectName(f"axis-properties-{side}")
        readers[side] = read
        mode = modes[side] = widget.findChild(QComboBox, "automatic")
        for bound in ("low", "high"):
            widget.findChild(QLineEdit, bound).textEdited.connect(
                lambda _, mode=mode: mode.setCurrentIndex(mode.findData(False)))
        selector.addWidget(widget)
    listing.setCurrentRow(names.index(selected) if selected in names else 0)
    result = {}
    applied = {}
    current_representation = representation

    def submit(close):
        nonlocal current_representation
        try:
            deltas = {side: reader() for side, reader in readers.items()}
            choice = deltas.get("x", {}).pop("capacity_representation", representation)
            current = names[max(0, listing.currentRow())]
            local = {"automatic", "low", "high", "label", "tick_text", "interval", "minor_interval",
                     "logarithmic", "reversed"}
            shared = {key: val for key, val in deltas[current].items() if key not in local}
            for item in listing.selectedItems():
                side = names[listing.row(item)]
                if side != current:
                    deltas[side] = shared | deltas[side]
            for side, delta in deltas.items():
                if {"automatic", "low", "high"} & delta.keys() or (
                        side in applied and (applied[side].low is None) != (axes[side].low is None)):
                    delta["automatic"] = modes[side].currentData()
            updates = {side: axis_delta(axes[side], effective.get(side, {}), delta)
                       for side, delta in deltas.items() if delta or side in applied}
            if choice != representation or choice != current_representation:
                x = updates.get("x", axes["x"])
                updates["capacity_representation"] = choice
                updates["x"] = x.model_copy(update={"low": None, "high": None, "range_mode": "auto", "logarithmic": False})
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check axis properties", str(exc))
            return
        if preview is not None and updates != applied and updates:
            preview(updates)
            current_representation = choice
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
        delta.update(low=None, high=None, range_mode="auto")
    elif auto is False or {"low", "high"} & delta.keys():
        for key in ("low", "high"):
            delta.setdefault(key, effective.get(key, getattr(current, key)))
        if delta["low"] is None or delta["high"] is None:
            raise ValueError("Enter both limits for a manual range.")
        delta["range_mode"] = "manual"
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


_LEGEND_FIELDS = (
    ("left", "Position from left (%)", float), ("top", "Position from top (%)", float),
    ("width", "Box width (%; blank = automatic)", float), ("height", "Box height (%; blank = automatic)", float),
    ("columns", "Columns (blank = automatic)", int), ("horizontal", "Horizontal entry spacing", float),
    ("vertical", "Vertical entry spacing", float), ("symbol_gap", "Symbol–text spacing", float),
    ("padding", "Internal padding", float), ("background", "Legend background", "color"),
    ("opacity", "Background opacity (0 to 1)", float), ("border", "Show legend border", bool),
)


def edit_legend_entries(parent, app, entries):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Legend entries")
    body = QVBoxLayout(dialog)
    if not isinstance(entries, dict):
        entries = dict.fromkeys(entries, ())
    listing = QTreeWidget()
    listing.setRootIsDecorated(False)
    listing.setHeaderLabels(["Data object", "Show curve", "Show legend entry"])
    listing.header().setStretchLastSection(False)
    listing.header().setSectionResizeMode(0, listing.header().ResizeMode.Stretch)
    listing.setDragDropMode(QTreeWidget.InternalMove)
    listing.setSelectionMode(QTreeWidget.ExtendedSelection)
    options = app.legend_layout
    labels = dict(app.legend_labels)
    breaks = set(options.breaks)
    hidden = set(options.hidden)
    initial = {}
    for key in dict.fromkeys((*options.order, *entries)):
        if key not in entries:
            continue
        item = QTreeWidgetItem(listing, [labels.get(key, key) + ("   ↵" if key in breaks else "")])
        item.setData(0, Qt.UserRole, key)
        item.setFlags((item.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsDropEnabled)
        styles = [app.curves.get(k, CurveOptions()) for k in entries[key]]
        if styles:
            states = {curve.visible for curve in styles}
            item.setCheckState(1, Qt.PartiallyChecked if len(states) > 1 else Qt.Checked if True in states else Qt.Unchecked)
        shown = key not in hidden and (not styles or any(curve.legend_visible for curve in styles))
        item.setCheckState(2, Qt.Checked if shown else Qt.Unchecked)
        initial[key] = (item.checkState(1), item.checkState(2))
    body.addWidget(listing)
    bar = QHBoxLayout()
    body.addLayout(bar)

    def edit_row(action):
        item = listing.currentItem()
        if item is None:
            return
        key = item.data(0, Qt.UserRole)
        if action == "label":
            label, ok = QInputDialog.getText(dialog, "Legend label", "Text", text=labels.get(key, key))
            if ok:
                labels[key] = label or key
        else:
            breaks.symmetric_difference_update({key})
        item.setText(0, labels.get(key, key) + ("   ↵" if key in breaks else ""))

    def batch_menu(pos):
        from PySide6.QtWidgets import QMenu

        selected = listing.selectedItems()
        if not selected:
            return
        menu = QMenu(listing)
        for label, column, checked in (("Show curves", 1, Qt.Checked), ("Hide curves", 1, Qt.Unchecked),
                                        ("Show in legend", 2, Qt.Checked), ("Hide from legend", 2, Qt.Unchecked)):
            def apply(_checked=False, column=column, checked=checked):
                for item in selected:
                    if column == 2 or entries[item.data(0, Qt.UserRole)]:
                        item.setCheckState(column, checked)
            menu.addAction(label, apply)
        menu.exec(listing.viewport().mapToGlobal(pos))

    listing.setContextMenuPolicy(Qt.CustomContextMenu)
    listing.customContextMenuRequested.connect(batch_menu)

    for name, action in (("Edit label…", "label"), ("Toggle row break after entry", "break")):
        button = QPushButton(name)
        button.clicked.connect(lambda _, action=action: edit_row(action))
        bar.addWidget(button)
    _finish(dialog, body, dialog.accept)
    _size(dialog, 660)
    if not dialog.exec():
        return None
    items = [listing.topLevelItem(i) for i in range(listing.topLevelItemCount())]
    order = [item.data(0, Qt.UserRole) for item in items]
    curves = dict(app.curves)
    for key, item in zip(order, items):
        curve_state, legend_state = item.checkState(1), item.checkState(2)
        if curve_state != initial[key][0]:
            for trace in entries[key]:
                curves[trace] = curves.get(trace, CurveOptions()).model_copy(update={"visible": curve_state == Qt.Checked})
        if legend_state != initial[key][1]:
            if legend_state == Qt.Checked:
                hidden.discard(key)
                if entries[key] and not any(curves.get(k, CurveOptions()).legend_visible for k in entries[key]):
                    curves.update(legend_visibility(app.model_copy(update={"curves": curves}), entries[key], True))
            else:
                hidden.add(key)
    previous = [entry for entry in options.order if entry not in order]
    return app.model_copy(update={"legend_layout": options.model_copy(update={
        "order": order + previous, "breaks": sorted(breaks), "hidden": sorted(hidden)}),
        "legend_labels": labels, "curves": curves})


def edit_appearance(parent, current, *, effective=None, publication=False, preview=None, entries=(), tab=None):
    result = edit_plot_panels(parent, {0: ("Current plot", current, effective or {})}, 0,
                              publication=publication, preview=(lambda _, app: preview(app)) if preview else None,
                              entries={0: entries}, tab=tab)
    return result.get(0)


def edit_plot_panels(parent, panels, selected, *, publication=False, preview=None, extras=None, entries=None, tab=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Plot appearance")
    layout = QVBoxLayout(dialog)
    names = tuple(panels)
    listing, pages = _selector(layout, [panel[0] for panel in panels.values()])
    readers, applied, result, organization = {}, {}, {}, {}
    core = {key: (key, label, kind) for key, label, kind in GENERAL_FIELDS}
    general = tuple(core[k] for k in ("font", "font_size", "background", "frame", "grid"))
    if publication:
        general += (("publication_guides", "Show exclusion and reconstruction markers", bool),)
    legend_fields = tuple((f"legend_box_{key}", label, kind) for key, label, kind in _LEGEND_FIELDS)
    groups = {"General": general, "Legend": (core["legend"], core["legend_title"], *_text_fields("legend_style_"),
                                            *legend_fields),
              "Title": (core["title"], *_text_fields("title_"))}
    for index, (_, current, effective) in panels.items():
        widgets = {}
        for tab, actions in (extras or {}).get(index, {}).items():
            widgets[tab] = []
            for label, handler in actions:
                button = QPushButton(label)
                button.clicked.connect(handler)
                widgets[tab].append(button)
        if entries and entries.get(index):
            button = QPushButton("Organize legend entries…")
            def organize(_, index=index):
                style = organization.get(index, panels[index][1])
                if updated := edit_legend_entries(dialog, style, entries[index]):
                    organization[index] = updated
            button.clicked.connect(organize)
            widgets.setdefault("Legend", []).append(button)
        values = {f"legend_box_{key}": value for key, value in current.legend_layout.model_dump().items()}
        values |= current.model_dump() | _text_values("title_", current.title_style) | _text_values("legend_style_", current.legend_style)
        field_names = {name: [row[0] for row in rows] for name, rows in groups.items()}
        widget, read = field_panel(dialog, tuple(row for rows in groups.values() for row in rows), values,
                                   effective=effective, tabs=field_names | {name: [] for name in widgets if name not in field_names}, extras=widgets, tab=tab)
        pages.addWidget(widget)
        readers[index] = read
    listing.setCurrentRow(names.index(selected) if selected in names else 0)
    def submit(close):
        try:
            updates = {}
            for index, read in readers.items():
                delta = read()
                if not delta and index not in applied and index not in organization:
                    continue
                current = panels[index][1]
                title = _pop_style(delta, "title_", current.title_style)
                legend = _pop_style(delta, "legend_style_", current.legend_style)
                organized = organization.get(index, current)
                box = organized.legend_layout
                box_delta = {key: delta.pop(f"legend_box_{key}") for key, _, _ in _LEGEND_FIELDS
                             if f"legend_box_{key}" in delta}
                updates[index] = PlotAppearance.model_validate(current.model_dump() | delta |
                    {"title_style": title, "legend_style": legend, "legend_labels": organized.legend_labels,
                     "curves": organized.curves,
                     "legend_layout": LegendLayout.model_validate(box.model_dump() | box_delta)})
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

        legend.add_entry(pg.PlotDataItem([], []), appearance.legend_title, title=True)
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
        track = ((series if plot == "peak_tracking" else series.rsplit("-", 1)[0])
                 if plot in {"peak_tracking", "capacity_regions"} and not by_cell else "")
        groups.setdefault((cell, cycle, track), []).append(obj)
    positions = {cell: i for i, cell in enumerate(cells)}
    return [groups[k] for k in sorted(groups, key=lambda k: (positions[k[0]], k[1]))]


def palette_assignments(objects, key):
    from matplotlib.colors import to_hex
    from ..plotting import cycle_colors

    groups = _palette_groups(objects, key)
    return {obj.key: {"color": to_hex(color), "palette": key}
            for group, color in zip(groups, cycle_colors(len(groups), key)) for obj in group}


STATISTICS_FIELDS = (
    ("individuals", "Show individual cells", bool), ("mean", "Show mean", bool),
    ("sd", "Sample SD", {"none": "None", "bars": "Error bars", "band": "Shaded band"}),
    ("color", "SD color (blank uses group color)", "color"), ("opacity", "Band opacity (0–1)", float),
    ("boundaries", "Show band boundary lines", bool),
)


def edit_data(parent, objects, selected=(), *, statistics=None, graphical_groups=None, saved_curves=None, preview=None):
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
    saved_curves = saved_curves or {}
    stat_style = statistics
    active = []
    fields_widget = None
    read = lambda: {}
    group_editor = GroupProperties(dialog, tree, data, graphical_groups or [], lambda group: assign_group(group))

    def chosen():
        wanted = {key for item in tree.selectedItems() for key in group_editor.keys(item) if key in data}
        if linked.isChecked():
            pairs = {(key.rsplit("/", 3)[0], data[key].cycle) for key in wanted if data[key].cycle is not None}
            wanted |= {obj.key for obj in objects if (obj.key.rsplit("/", 3)[0], obj.cycle) in pairs}
        return [obj for obj in objects if obj.key in wanted]

    def stage(key, updates):
        base = data[key].style if key in data else saved_curves.get(key, CurveOptions())
        previous = staged.get(key, base)
        sizes = set(previous.explicit_sizes) | ({"size", "width"} & updates.keys())
        style = CurveOptions.model_validate(previous.model_dump() | (updates | {"explicit_sizes": sorted(sizes)}))
        if style != base:
            staged[key] = style
        else:
            staged.pop(key, None)

    def stage_group(group):
        for key, changes in group.assigned_styles({key: obj.branch for key, obj in data.items()}).items():
            if changes:
                stage(key, changes)
        group_editor.pending.discard(group.id)

    def assign_group(group):
        try:
            save_fields()
            stage_group(group_editor.groups[group.id])
            refresh(group_tab=True)
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check group styles", str(exc))

    def save_fields():
        nonlocal stat_style
        delta = read()
        stat_edits = {key.removeprefix("stat_"): delta.pop(key) for key in list(delta) if key.startswith("stat_")}
        if stat_edits and stat_style is not None:
            stat_style = StatisticsStyle.model_validate(stat_style.model_dump() | stat_edits)
        value = palette.currentData()
        staged_objects = [replace(obj, style=staged.get(obj.key, obj.style)) for obj in active]
        authored = palette_assignments(staged_objects, value) if value else {}
        if "color" in delta:
            delta["palette"] = ""
        for obj in active:
            updates = authored.get(obj.key, {}) | delta
            if not updates:
                continue
            stage(obj.key, updates)
            touched = set(updates) & GROUP_FIELDS.keys()
            for key, group in list(group_editor.groups.items()):
                if obj.key in group.members and touched:
                    overrides = dict(group.overrides)
                    overrides[obj.key] = sorted(set(overrides.get(obj.key, [])) | touched)
                    group_editor.groups[key] = group.model_copy(update={"overrides": overrides})
        palette.select("")
    def refresh(*_, group_tab=False):
        nonlocal active, fields_widget, read
        try:
            save_fields()
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check data properties", str(exc))
            return
        if fields_widget is not None:
            palette_controls.setParent(dialog)
            palette_controls.hide()
            group_editor.setParent(dialog)
            group_editor.hide()
            form.removeWidget(fields_widget)
            fields_widget.setParent(None)
            fields_widget.deleteLater()
        active = chosen()
        group_tab = group_editor.selected_group() is not None or group_tab
        if not active:
            fields_widget, read = field_panel(dialog, (), {}, tabs={"Group": []},
                                             extras={"Group": (group_editor,)})
            group_editor.show()
            form.addWidget(fields_widget, 1)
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
                "Color": ["color"], "Legend": [key for key in ("visible", "legend_visible", "label", "legend_order") if key in fields]}
        values = staged.get(active[0].key, active[0].style).model_dump()
        if stat_style is not None:
            stats = {f"stat_{key}": (f"stat_{key}", label, kind) for key, label, kind in STATISTICS_FIELDS}
            fields.update(stats)
            tabs["Statistics"] = list(stats)
            values.update({f"stat_{key}": val for key, val in stat_style.model_dump().items()})
        tabs["Group"] = []
        fields_widget, read = field_panel(dialog, fields.values(), values,
                                           effective=baseline[0], mixed=mixed, tabs=tabs,
                                           extras={"Color": (palette_controls,), "Group": (group_editor,)})
        palette_controls.show()
        group_editor.show()
        if group_tab:
            tabs_widget = fields_widget.findChild(QTabWidget)
            tabs_widget.setCurrentIndex(tabs_widget.count() - 1)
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
    last = ({}, statistics, list(graphical_groups or []))
    def submit(close):
        nonlocal last
        try:
            save_fields()
            for group in group_editor.groups.values():
                if group.id in group_editor.pending:
                    stage_group(group)
        except ValueError as exc:
            QMessageBox.warning(dialog, "Check data properties", str(exc))
            return
        state = (dict(staged), stat_style, list(group_editor.groups.values()))
        if preview and state != last:
            preview(*(state if graphical_groups is not None else state[:2]))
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
