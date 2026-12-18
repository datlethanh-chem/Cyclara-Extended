"""Original measurement inspection and draft voltage masks."""

from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QUndoCommand
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QPushButton, QSplitter, QTableView, QVBoxLayout, QWidget,
)

from .panels import Panel
from ..table import with_potential
from . import theme
from ..cleaning import exclude_voltage
from ..differential import LinearInterpolation, detect_branch_voltage_noise
from ..voltage_smoothing import NOISE_LABELS

NOISE_COLORS = {1: "#CC3366", 2: "#8750A0"}


class Measurements(QAbstractTableModel):
    checked = Signal(int, bool)
    headers = ("Include", "Original row ID", "Cycle", "Step", "Branch", "Time (s)", "Potential / voltage (V)",
               "Current (mA)", "Instrument charge (mAh)", "Voltage status")
    branch_names = {0: "", 1: "Charge", 2: "Discharge", 3: "Rest"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.arrays = ()
        self.ids = np.empty(0, dtype=int)
        self.lookup = self.ids
        self.mask = np.empty(0, dtype=bool)
        self.filters = (None, None, 0, 0)
        self.order = (1, Qt.AscendingOrder)
        self.changing = False
        self.noise = {}

    def populate(self, tab, run):
        n = tab.n if tab is not None else 0
        empty = np.full(n, np.nan)
        cycles = tab.cycle if tab is not None and tab.cycle is not None else np.full(n, np.nan)
        branches = np.zeros(n, dtype=np.uint8)
        if run is not None:
            for branch in run.seg.branches:
                branches[branch.rows] = {"charge": 1, "discharge": 2}.get(branch.direction, 0)
            if tab.mode is not None:
                branches[tab.mode == 3] = 3
            if tab.cycle is None:
                for pair in run.seg.pairs:
                    for branch in (pair.charge, pair.discharge):
                        if branch is not None:
                            cycles[branch.rows] = pair.index
        ids = tab.source_rows if tab is not None and tab.source_rows is not None else np.arange(n)
        self.arrays = (ids + 1, cycles, tab.ns if tab is not None and tab.ns is not None else empty,
                       branches, tab.t if tab is not None else empty,
                       tab.e if tab is not None and tab.e is not None else empty,
                       tab.i * 1000 if tab is not None and tab.i is not None else empty,
                       tab.q_instrument / 3.6 if tab is not None and tab.q_instrument is not None else empty)
        self.mask = np.zeros(n, dtype=bool)

    def set_mask(self, rows):
        self.mask.fill(False)
        if rows:
            self.mask[list(rows)] = True
        self.rebuild()

    def rebuild(self):
        self.changing = True
        self.beginResetModel()
        if self.arrays:
            cycle, step, direction, status = self.filters
            keep = np.ones(len(self.mask), dtype=bool)
            if cycle is not None:
                keep &= self.arrays[1] == cycle
            if step is not None:
                keep &= self.arrays[2] == step
            if direction:
                keep &= self.arrays[3] == direction
            if status:
                keep &= self.mask if status == 2 else ~self.mask
            ids = np.flatnonzero(keep)
            column, order = self.order
            values = self.mask if column in (0, 9) else self.arrays[column - 1]
            if column == 1:
                self.ids = ids if order == Qt.AscendingOrder else ids[::-1]
            else:
                sortable = values[ids]
                ranked = np.argsort(sortable if order == Qt.AscendingOrder else -sortable.astype(float), kind="stable")
                self.ids = ids[ranked]
        self.lookup = np.full(len(self.mask), -1, dtype=int)
        self.lookup[self.ids] = np.arange(len(self.ids))
        self.endResetModel()
        self.changing = False

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.ids)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[section]
        return None

    def flags(self, index):
        return super().flags(index) | Qt.ItemIsUserCheckable if index.isValid() and index.column() == 0 else super().flags(index)

    def value(self, row, column):
        if column in (0, 9):
            return "Excluded" if self.mask[row] else "Included"
        value = self.arrays[column - 1][row]
        if column == 4:
            return self.branch_names[value]
        if not np.isfinite(value):
            return ""
        return str(int(value)) if column <= 3 else format(value, ".15g")

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row, column = self.ids[index.row()], index.column()
        if role == Qt.CheckStateRole and column == 0:
            return Qt.Unchecked if self.mask[row] else Qt.Checked
        flag = self.noise.get(row)
        if flag and column in (6, 9):
            if role == Qt.ToolTipRole:
                return NOISE_LABELS[flag]
            if role == Qt.BackgroundRole:
                color = QColor(NOISE_COLORS[flag])
                color.setAlpha(63)
                return color
            if role == Qt.DisplayRole and column == 9:
                return f"{self.value(row, column)} · {NOISE_LABELS[flag]}"
        if role == Qt.DisplayRole and column:
            return self.value(row, column)
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if index.isValid() and index.column() == 0 and role == Qt.CheckStateRole:
            self.checked.emit(int(self.ids[index.row()]), Qt.CheckState(value) == Qt.Checked)
            return True
        return False

    def sort(self, column, order=Qt.AscendingOrder):
        if 0 <= column < len(self.headers):
            self.order = column, order
            self.rebuild()


class DraftCommand(QUndoCommand):
    def __init__(self, view, record, before, after):
        super().__init__("Edit voltage exclusions")
        self.view, self.record = view, record
        self.before, self.after = before, after

    def _set(self, state):
        if self.record not in self.view.records():
            self.view.status.emit("That file was closed; the step was dropped")
            self.setObsolete(True)
            return
        self.view.set_draft(self.record, *state)

    def redo(self):
        self._set(self.after)

    def undo(self):
        self._set(self.before)


class CleaningPlotBox(pg.ViewBox):
    rectangleDragged = Signal(object, object, bool)
    selecting_rectangle = False

    def mouseDragEvent(self, event, axis=None):
        if self.selecting_rectangle and axis is None and event.button() == Qt.LeftButton:
            event.accept()
            self.rectangleDragged.emit(self.mapSceneToView(event.buttonDownScenePos()),
                                       self.mapSceneToView(event.scenePos()), event.isFinish())
        else:
            super().mouseDragEvent(event, axis)


class CleaningView(QWidget):
    applyRequested = Signal(object)
    toleranceChanged = Signal(object, float)
    changed = Signal()
    status = Signal(str)
    smoothingRequested = Signal(object)

    plots = {"Potential / voltage vs. time": (5, 6), "Potential / voltage vs. capacity": (8, 6),
             "Current vs. time": (5, 7), "Capacity vs. time": (5, 8)}
    marker_budget = 30000

    def __init__(self, undo, records):
        super().__init__()
        self.undo, self.records = undo, records
        self.record = self.table_source = self.run = None
        self.selected = set()
        self.syncing = False
        self.rectangle = None
        self.drawing_rectangle = False
        self.model = Measurements(self)
        layout = QVBoxLayout(self)
        scope = QLabel("Voltage-only cleaning preserves charge, current and cycle boundaries. "
                       "Current-only and whole-row exclusions are unavailable.")
        scope.setWordWrap(True)
        layout.addWidget(scope)
        filters = QHBoxLayout()
        self.cycle = QLineEdit()
        self.step = QLineEdit()
        for field, name in ((self.cycle, "Cycle"), (self.step, "Step")):
            field.setPlaceholderText(f"All {name.lower()}s")
            field.setAccessibleName(f"{name} filter")
            field.editingFinished.connect(self._filter)
            filters.addWidget(field)
        self.branch = QComboBox()
        self.branch.addItems(("All branches", "Charge", "Discharge", "Rest"))
        self.visibility = QComboBox()
        self.visibility.addItems(("All measurements", "Included only", "Excluded only"))
        self.yx = QComboBox()
        self.yx.addItems(self.plots)
        for combo in (self.branch, self.visibility):
            combo.currentIndexChanged.connect(self._filter)
        self.yx.currentIndexChanged.connect(self._change_axes)
        for combo in (self.branch, self.visibility, self.yx):
            filters.addWidget(combo)
        layout.addLayout(filters)
        detection = QHBoxLayout()
        self.auto_exclude = QCheckBox("Exclude detected voltage-reversal points")
        self.auto_exclude.setToolTip("Proposes draft exclusions for review. Apply Cleaning and Recalculate updates the analysis.")
        self.auto_exclude.toggled.connect(self._toggle_automatic)
        detection.addWidget(self.auto_exclude)
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setDecimals(3)
        self.tolerance.setRange(.01, 100.)
        self.tolerance.setValue(.5)
        self.tolerance.setSuffix(" mV")
        self.tolerance.setAccessibleName("Voltage reversal tolerance")
        self.tolerance.setToolTip("Shared with dQ/dV processing")
        self.tolerance.editingFinished.connect(self._tolerance_changed)
        detection.addWidget(self.tolerance)
        self.noise_button = QPushButton("Noise detection and smoothing…")
        self.noise_button.clicked.connect(lambda: self.smoothingRequested.emit(self.record))
        detection.addWidget(self.noise_button)
        detection.addStretch()
        layout.addLayout(detection)

        split = QSplitter(Qt.Vertical)
        self.plot_box = CleaningPlotBox()
        self.graph = pg.PlotWidget(viewBox=self.plot_box, axisItems=theme.plain_axes())
        self.plot_box.rectangleDragged.connect(self._draw_rectangle)
        self.rectangle_timer = QTimer(self, singleShot=True, interval=20)
        self.rectangle_timer.timeout.connect(self._select_rectangle)
        self.graph.setMinimumHeight(100)
        self.plot_rows = self.viewport_rows = self.rendered_rows = np.empty(0, dtype=int)
        self.markers = {}
        self.noise_markers = {}
        self.marker_timer = QTimer(self, singleShot=True, interval=25)
        self.marker_timer.timeout.connect(self._render_markers)
        self.graph.getViewBox().sigRangeChanged.connect(lambda *_: self.marker_timer.start())
        from .plot_interaction import PlotInteraction
        self.interaction = PlotInteraction(self, default="select")
        self.interaction.register(self.graph)
        self.interaction.changed.connect(self._mode_changed)
        tools = QHBoxLayout()
        for icon, label, mode in (("cursor", "Inspect measurements", "inspect"), ("point", "Select a measurement", "select"),
                                  ("pan", "Pan", "pan"), ("zoom", "Rectangle zoom", "zoom"),
                                  ("crosshair", "Crosshair guides", "guides")):
            tools.addWidget(self.interaction.button(icon, label, mode))
        from .plot_controls import plot_button
        tools.addWidget(plot_button("fit", "Fit measurements", self.graph.enableAutoRange))
        self.rectangle_tool = self.interaction.button("select", "Rectangle selection", "rectangle")
        tools.addWidget(self.rectangle_tool)
        clear = QPushButton("Clear selection")
        clear.clicked.connect(self.clear_selection)
        tools.addWidget(clear)
        tools.addStretch(1)
        layout.addLayout(tools)
        self.graph.scene().sigMouseMoved.connect(self._inspect)
        self.graph.scene().sigMouseClicked.connect(self._click)
        split.addWidget(self.graph)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.verticalHeader().hide()
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(1, Qt.AscendingOrder)
        self.model.modelReset.connect(self._model_reset)
        self.model.checked.connect(lambda row, checked: self.edit({row}, not checked))
        self.table.selectionModel().selectionChanged.connect(self._table_selection)
        self.table_panel = Panel(self.table, "Measurement table", edge="bottom")
        self.table_height = 160
        def remember_table(opened):
            if not opened:
                self.table_height = split.sizes()[1] or self.table_height
            else:
                self.table_panel.set_open(True)
                split.setSizes([max(100, split.height() - self.table_height), self.table_height])
        self.table_panel.toggled.connect(remember_table)
        split.addWidget(self.table_panel)
        layout.addWidget(split, 1)

        controls = QHBoxLayout()
        for title, action in (("Exclude selected", lambda: self.edit(self.selected, True)),
                              ("Restore selected", lambda: self.edit(self.selected, False)),
                              ("Restore all", lambda: self.edit(self.record.draft_voltage_exclusions, False) if self.record else None),
                              ("X range…", self._range), ("Copy rows", self._copy),
                              ("Export…", self._export)):
            button = QPushButton(title)
            button.clicked.connect(action)
            controls.addWidget(button)
        layout.addLayout(controls)
        footer = QHBoxLayout()
        self.show_excluded = QCheckBox("Show excluded points")
        self.show_excluded.setChecked(True)
        self.show_excluded.toggled.connect(self._plot)
        footer.addWidget(self.show_excluded)
        self.counts = QLabel()
        self.counts.setWordWrap(True)
        footer.addWidget(self.counts, 1)
        self.apply = QPushButton("Apply Cleaning and Recalculate")
        self.apply.setProperty("kind", "primary")
        self.apply.clicked.connect(self._apply)
        footer.addWidget(self.apply)
        layout.addLayout(footer)

    def show_record(self, record):
        source = record.loaded.tab if record and record.loaded else None
        run = record.run if record else None
        if record is self.record and source is self.table_source and run is self.run:
            self._counts()
            return
        if record is not self.record or source is not self.table_source:
            self.selected.clear()
            self.model.noise = {}
            self._dismiss_rectangle()
        self.record, self.table_source, self.run = record, source, run
        if record is not None:
            self.initialize_automatic(record)
        tab = with_potential(source, record.effective_settings().potential_role) if source is not None else None
        self.model.populate(tab, run)
        self.model.set_mask(record.draft_voltage_exclusions if tab is not None else ())

    def set_draft(self, record, rows, automatic, enabled, pending):
        if record not in self.records():
            return
        record.draft_voltage_exclusions = rows
        record.draft_automatic_voltage_exclusions = automatic
        record.cleaning_auto_exclude, record.cleaning_auto_pending = enabled, pending
        if self.record is record:
            self.model.set_mask(rows)
            self._counts()
        self.changed.emit()

    def _edit_draft(self, rec, rows, automatic, *, enabled=None, pending=None):
        before = (rec.draft_voltage_exclusions, rec.draft_automatic_voltage_exclusions,
                  rec.cleaning_auto_exclude, rec.cleaning_auto_pending)
        after = (rows, automatic, before[2] if enabled is None else enabled, before[3] if pending is None else pending)
        if before != after:
            self.undo.push(DraftCommand(self, rec, before, after))

    def _tolerance_changed(self):
        rec = self.record
        if rec is not None and self.tolerance.value() != rec.differential.tolerance_mV:
            self.toleranceChanged.emit(rec, self.tolerance.value())

    @staticmethod
    def _detected_rows(rec, manual, settings):
        run = rec.run
        if run is None or run.loaded is not rec.loaded or run.settings != rec.effective_settings() or not run.seg.pairs:
            return None
        raw = with_potential(run.loaded.tab, run.settings.potential_role)
        if raw.e is None:
            return None
        tab = exclude_voltage(raw, manual)
        options = LinearInterpolation(auto_clean=True, tolerance_mV=settings.tolerance_mV, keep_rows=settings.keep_rows)
        return frozenset(point.row for pair in run.seg.pairs for branch in (pair.charge, pair.discharge) if branch is not None
                         for point in detect_branch_voltage_noise(tab, run.seg, run.settings, branch, options)
                         if point.excluded)

    def initialize_automatic(self, rec):
        if rec.cleaning_auto_pending and rec.automatic_cleaning_enabled:
            manual = rec.draft_voltage_exclusions - rec.draft_automatic_voltage_exclusions
            detected = self._detected_rows(rec, manual, rec.differential)
            if detected is not None:
                rec.draft_voltage_exclusions = manual | detected
                rec.draft_automatic_voltage_exclusions = detected
                rec.cleaning_auto_pending = False

    def recheck_automatic(self, rec, settings, *, enabled=None):
        manual = rec.draft_voltage_exclusions - rec.draft_automatic_voltage_exclusions
        detected = self._detected_rows(rec, manual, settings)
        if detected is not None:
            self._edit_draft(rec, manual | detected, detected, enabled=enabled, pending=False)
        elif enabled:
            self._edit_draft(rec, rec.draft_voltage_exclusions, rec.draft_automatic_voltage_exclusions,
                             enabled=True, pending=True)

    def _toggle_automatic(self, enabled):
        rec = self.record
        if rec is None:
            return
        if enabled:
            self.recheck_automatic(rec, rec.differential, enabled=True)
            if not rec.draft_automatic_voltage_exclusions:
                self.status.emit("No supported voltage-reversal exclusions detected.")
        else:
            self._edit_draft(rec, rec.draft_voltage_exclusions - rec.draft_automatic_voltage_exclusions,
                             frozenset(), enabled=False, pending=False)
        self._counts()

    def edit(self, rows, exclude):
        rec = self.record
        if rec is None or self.table_source is None or self.table_source.e is None:
            self.status.emit("Scientific cleaning requires a voltage or potential signal.")
            return
        prior = rec.draft_voltage_exclusions
        rows = frozenset(rows)
        result = prior | rows if exclude else prior - rows
        self._edit_draft(rec, result, rec.draft_automatic_voltage_exclusions - rows)

    def _filter(self):
        try:
            cycle, step = (int(field.text()) if field.text().strip() else None for field in (self.cycle, self.step))
        except ValueError:
            self.status.emit("Enter a whole number or leave the cycle and step filters blank.")
            return
        self.model.filters = cycle, step, self.branch.currentIndex(), self.visibility.currentIndex()
        self.model.rebuild()

    def _model_reset(self):
        self._sync_table()
        self._plot()
        self._counts()

    def _counts(self):
        rec = self.record
        total = len(self.model.mask)
        draft = int(np.count_nonzero(self.model.mask))
        applied = len(rec.voltage_exclusions) if rec else 0
        automatic = len(rec.draft_automatic_voltage_exclusions) if rec else 0
        self.counts.setText(f"{total:,} rows · {total - draft:,} included · {draft:,} draft ({automatic:,} auto) · "
                            f"{applied:,} applied · {len(self.selected):,} selected")
        can_clean = rec is not None and self.table_source is not None and self.table_source.e is not None
        with QSignalBlocker(self.auto_exclude), QSignalBlocker(self.tolerance):
            self.auto_exclude.setChecked(bool(rec and rec.automatic_cleaning_enabled))
            self.auto_exclude.setEnabled(bool(can_clean and (automatic or (rec.run and rec.run.seg.pairs))))
            self.tolerance.setEnabled(can_clean)
            if can_clean and not self.tolerance.hasFocus():
                self.tolerance.setValue(rec.differential.tolerance_mV)
        self.apply.setEnabled(bool(can_clean and (rec.draft_voltage_exclusions != rec.voltage_exclusions
                                   or rec.draft_automatic_voltage_exclusions != rec.automatic_voltage_exclusions)))
        self.noise_button.setEnabled(bool(can_clean and rec.valid_run()))

    def _apply(self):
        if self.record is not None and self.apply.isEnabled():
            self.applyRequested.emit(self.record)
            self._counts()

    def _table_selection(self, *_):
        if self.syncing or self.model.changing:
            return
        self.selected = {int(self.model.ids[index.row()]) for index in self.table.selectionModel().selectedRows()}
        self._highlight()
        self._counts()

    def _sync_table(self, scroll=False):
        self.syncing = True
        try:
            positions = sorted(self.model.lookup[row] for row in self.selected if self.model.lookup[row] >= 0)
            selection = QItemSelection()
            if positions:
                runs = np.split(positions, np.flatnonzero(np.diff(positions) != 1) + 1)
                for segment in runs:
                    selection.select(self.model.index(segment[0], 0), self.model.index(segment[-1], 0))
            self.table.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            if scroll and positions:
                self.table.scrollTo(self.model.index(positions[0], 0))
        finally:
            self.syncing = False

    def select_rows(self, rows, extend=False):
        self.selected = self.selected | set(rows) if extend else set(rows)
        self._sync_table(scroll=True)
        self._highlight()
        self._counts()

    def _axes(self):
        x, y = self.plots[self.yx.currentText()]
        return self.model.arrays[x - 1], self.model.arrays[y - 1]

    def _visible_rows(self):
        x, y = self._axes()
        ids = np.sort(self.model.ids)
        available = np.isfinite(x[ids]) & np.isfinite(y[ids])
        if not self.show_excluded.isChecked():
            available &= ~self.model.mask[ids]
        return ids[available]

    def _sample(self, rows):
        return rows[::max(1, math.ceil(len(rows) / self.marker_budget))]

    def _change_axes(self):
        self._dismiss_rectangle()
        self._plot()

    def _plot(self, *_):
        self.marker_timer.stop()
        if self.rectangle is not None:
            self.graph.removeItem(self.rectangle)
        self.graph.clear()
        if self.rectangle is not None:
            self.graph.addItem(self.rectangle, ignoreBounds=True)
        self.highlight = None
        self.plot_rows = self.viewport_rows = self.rendered_rows = np.empty(0, dtype=int)
        self.markers.clear()
        self.noise_markers.clear()
        col_x, col_y = self.plots[self.yx.currentText()]
        theme.style_plot(self.graph, xlabel=self.model.headers[col_x], ylabel=self.model.headers[col_y])
        if not self.model.arrays:
            return
        x, y = self._axes()
        self.plot_rows = ids = self._visible_rows()
        if not ids.size:
            if self.rectangle is not None:
                self._select_rectangle()
            return
        # A non-drawing item gives Fit the bounds of all filtered measurements.
        # The marker items can then change with the viewport without zoom feedback.
        bounds = self.graph.plot([x[ids].min(), x[ids].max()], [y[ids].min(), y[ids].max()],
                                 pen=pg.mkPen((0, 0, 0, 0)))
        bounds._cyclara_snap = False
        for excluded, color, symbol in ((False, theme.tokens().secondary, "o"), (True, "#808080", "x")):
            item = pg.PlotDataItem(pen=None, symbol=symbol, symbolSize=4, symbolBrush=color, symbolPen=color)
            item._cyclara_snap = not excluded
            self.graph.addItem(item, ignoreBounds=True)
            self.markers[excluded] = item
        for flag, color in NOISE_COLORS.items():
            item = pg.PlotDataItem(pen=None, symbol="o", symbolSize=8, symbolBrush=None, symbolPen=color)
            item._cyclara_snap = False
            self.graph.addItem(item, ignoreBounds=True)
            self.noise_markers[flag] = item
        self._render_markers()
        if self.rectangle is not None:
            self._select_rectangle()
        if len(self.viewport_rows) > len(self.rendered_rows):
            self.status.emit("Zoom in to see every marker. The table and range tools use every row.")

    def _render_markers(self):
        if not self.markers:
            return
        x, y = self._axes()
        view = self.graph.getViewBox()
        rows = self.plot_rows
        for values, bounds, automatic in zip((x, y), view.viewRange(), view.autoRangeEnabled()):
            if not automatic:
                coordinates = values[rows]
                rows = rows[(coordinates >= bounds[0]) & (coordinates <= bounds[1])]
        self.viewport_rows = rows
        displayed = []
        for excluded, item in self.markers.items():
            sample = self._sample(rows[self.model.mask[rows] == excluded])
            item.setData(x[sample], y[sample])
            displayed.append(sample)
        self.rendered_rows = np.concatenate(displayed)
        for flag, item in self.noise_markers.items():
            if self.model.noise:
                flagged = (row for row, kind in self.model.noise.items() if kind == flag)
                sample = self._sample(np.intersect1d(rows, np.fromiter(flagged, dtype=int)))
                item.setData(x[sample], y[sample])
            else:
                item.setData([], [])
        self._highlight()

    def show_voltage_noise(self, record, flags):
        if record is self.record:
            self.model.noise = flags
            if count := self.model.rowCount():
                self.model.dataChanged.emit(self.model.index(0, 6), self.model.index(count - 1, 9))
            self._render_markers()

    def _highlight(self):
        if not self.model.arrays:
            return
        if self.highlight is not None:
            self.graph.removeItem(self.highlight)
        rows = self._sample(np.intersect1d(self.viewport_rows, np.fromiter(self.selected, dtype=int)))
        x, y = self._axes()
        self.highlight = pg.PlotDataItem(x[rows], y[rows], pen=None, symbol="o", symbolSize=9,
                                         symbolPen="#FF9800", symbolBrush=None)
        self.highlight._cyclara_snap = False
        self.graph.addItem(self.highlight, ignoreBounds=True)

    def _dismiss_rectangle(self):
        self.rectangle_timer.stop()
        self.drawing_rectangle = False
        if self.rectangle is not None:
            self.graph.removeItem(self.rectangle)
            self.rectangle = None

    def clear_selection(self):
        self._dismiss_rectangle()
        if self.interaction.mode == "rectangle":
            self.interaction.set_mode("select")
        if self.model.arrays:
            self.select_rows(set())

    def _mode_changed(self):
        armed = self.interaction.mode == "rectangle"
        if armed and not self.plot_box.selecting_rectangle:
            self.status.emit("Drag between opposite corners to select measurements. Press Esc to clear.")
        if not armed:
            self._dismiss_rectangle()
        self.plot_box.selecting_rectangle = armed

    def _inspect(self, scene):
        box = self.graph.getViewBox()
        if self.interaction.mode == "inspect" and box.sceneBoundingRect().contains(scene):
            point = box.mapSceneToView(scene)
            self.graph.setToolTip(f"X {point.x():.6g} · Y {point.y():.6g}")

    def _click(self, event):
        view = self.graph.getViewBox()
        if (self.interaction.mode != "select" or not self.model.arrays or event.button() != Qt.LeftButton or self.rectangle is not None
                or not view.sceneBoundingRect().contains(event.scenePos())):
            return
        rows = self.rendered_rows
        if not rows.size:
            return
        x, y = self._axes()
        point = view.mapSceneToView(event.scenePos())
        dx, dy = map(abs, view.viewPixelSize())
        if dx > 0 and dy > 0:
            metric = ((x[rows] - point.x()) / dx)**2 + ((y[rows] - point.y()) / dy)**2
            index = int(np.argmin(metric))
            if metric[index] <= 100:
                self.select_rows({int(rows[index])}, bool(event.modifiers() & Qt.ControlModifier))

    def _draw_rectangle(self, anchor, point, finished):
        if not self.model.arrays:
            return
        x, y = sorted((anchor.x(), point.x())), sorted((anchor.y(), point.y()))
        if x[0] == x[1] or y[0] == y[1]:
            if finished and self.drawing_rectangle:
                self.clear_selection()
            return
        position, size = (x[0], y[0]), (x[1] - x[0], y[1] - y[0])
        if not self.drawing_rectangle:
            self._dismiss_rectangle()
            self.drawing_rectangle = True
            self.rectangle = pg.RectROI(position, size, pen="#FF9800", handlePen="#FF9800",
                                        handleHoverPen="#ffaa40")
            for corner in ((0, 0), (1, 0), (0, 1)):
                self.rectangle.addScaleHandle(corner, tuple(1 - value for value in corner))
            self.rectangle.setZValue(10)
            self.graph.addItem(self.rectangle, ignoreBounds=True)
            self.rectangle.sigRegionChanged.connect(self._queue_rectangle_selection)
            self.rectangle.sigRegionChangeFinished.connect(self._select_rectangle)
        else:
            self.rectangle.setPos(position, update=False)
            self.rectangle.setSize(size, finish=False)
        if finished:
            self.drawing_rectangle = False
            self._select_rectangle()
        else:
            self._queue_rectangle_selection()

    def _queue_rectangle_selection(self):
        if not self.rectangle_timer.isActive():
            self.rectangle_timer.start()

    def _select_rectangle(self):
        self.rectangle_timer.stop()
        if self.rectangle is None:
            return
        left, bottom = self.rectangle.pos()
        width, height = self.rectangle.size()
        self._select_limits(left, left + width, bottom, bottom + height, rows=self.plot_rows)

    def _numeric_range(self, title):
        text, accepted = QInputDialog.getText(self, title, "Enter minimum and maximum, separated by a comma")
        if accepted:
            try:
                lo, hi = map(float, text.split(","))
                if not (math.isfinite(lo) and math.isfinite(hi) and lo <= hi):
                    raise ValueError
            except ValueError:
                self.status.emit("Enter two increasing, finite limits.")
            else:
                return lo, hi
        return None

    def _range(self):
        limits = self._numeric_range("Select X range")
        if limits is not None:
            self._select_limits(*limits)

    def _select_limits(self, lo, hi, bottom=-np.inf, top=np.inf, *, rows=None):
        if not self.model.arrays:
            return
        rows = self._visible_rows() if rows is None else rows
        x, y = self._axes()
        keep = (x[rows] >= lo) & (x[rows] <= hi) & (y[rows] >= bottom) & (y[rows] <= top)
        selected = set(map(int, rows[keep]))
        if selected != self.selected:
            self.select_rows(selected)

    def _copy(self):
        rows = [int(self.model.ids[index.row()]) for index in self.table.selectionModel().selectedRows()]
        if rows:
            fields = range(1, len(self.model.headers))
            QApplication.clipboard().setText("\n".join(
                ["\t".join(self.model.headers[1:])] +
                ["\t".join(self.model.value(row, column) for column in fields) for row in rows]))

    def _export(self):
        if self.record is None or self.table_source is None:
            return
        path, _ = QFileDialog.getExistingDirectory(self, "Export original and cleaned measurements")
        if not path:
            return
        try:
            self.export_measurements(Path(path))
            self.status.emit("Exported original, cleaned and excluded-row CSV files.")
        except OSError as exc:
            self.status.emit(f"Could not export measurements: {exc}")

    def export_measurements(self, directory):
        applied = self.record.voltage_exclusions
        for name in ("original", "cleaned", "exclusions"):
            with (directory / f"{name}_measurements.csv").open("x", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                if name == "exclusions":
                    writer.writerow(("original_row_id", "scope", "source_sha256"))
                    writer.writerows((self.model.arrays[0][row], "voltage", self.record.source_fingerprint)
                                     for row in sorted(applied))
                    continue
                writer.writerow(self.model.headers[1:])
                for row in range(len(self.model.mask)):
                    values = [self.model.value(row, col) for col in range(1, len(self.model.headers))]
                    values[-1] = "Excluded" if row in applied else "Included"
                    if name == "cleaned" and row in applied:
                        values[5] = ""
                    writer.writerow(values)
