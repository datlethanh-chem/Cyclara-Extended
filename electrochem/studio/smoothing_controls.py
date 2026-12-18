"""Dataset-scoped review of local voltage noise and ICA-only smoothing."""
from dataclasses import replace

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout)

from ..differential import LinearInterpolation, branch_voltage_profile, curve
from ..table import with_potential
from ..voltage_smoothing import NOISE_LABELS, VoltageSmoothing
from ..workflow import parse_cycles
from . import theme, worker
from .strip import compress


def preview_curves(run, config, bin_mV, interpolation):
    baseline = replace(interpolation, smoothing=None) if isinstance(interpolation, LinearInterpolation) else interpolation
    review = replace(baseline, smoothing=config) if isinstance(baseline, LinearInterpolation) else LinearInterpolation(smoothing=config)
    original = with_potential(run.loaded.tab, run.settings.potential_role)
    results = {}
    for pair in run.seg.pairs:
        for branch in (pair.charge, pair.discharge):
            if branch is None or not config.includes(pair.index, branch):
                continue
            before = curve(run.tab, run.seg, run.settings, branch, pair.index, bin_mV, interpolation=baseline)
            supported = before is not None
            profile_options = (review if supported or config.method == "none" else
                               replace(review, smoothing=replace(config, method="none")))
            profile = branch_voltage_profile(run.tab, run.seg, run.settings, branch, profile_options,
                                             run._voltage_cache)
            after = (before if config.method == "none" or not supported else
                     curve(run.tab, run.seg, run.settings, branch, pair.index, bin_mV, interpolation=review,
                           voltage_cache=run._voltage_cache))
            results[pair.index, branch.direction] = (branch, original.e[branch.rows], profile, before, after)
    return results


class SmoothingDialog(QDialog):
    def __init__(self, parent, record, save, highlight, mark_selected, selection):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(f"Noise detection and smoothing · {record.label}")
        self.setObjectName("voltage-smoothing")
        self.record, self.save, self.highlight, self.selection = record, save, highlight, selection
        self.pending = False
        self.closed = False
        self.finished.connect(lambda: setattr(self, "closed", True))
        self.results = {}
        self.flags = {}
        self.reviewed_run = None
        self.reviewed_settings = None
        default = VoltageSmoothing(cycles=tuple(record.selected_cycles()))
        current = record.differential.smoothing or default
        self.manual_rows = current.rows
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.cycles = QLineEdit(compress(list(current.cycles)))
        self.cycles.setPlaceholderText("For example, 1,3,7:10")
        form.addRow("Cycles in this dataset", self.cycles)
        self.directions = self.combo(form, "Branches", (
            ("Both", ("charge", "discharge")), ("Charge", ("charge",)), ("Discharge", ("discharge",))), current.directions)
        self.method = self.combo(form, "Smoothing", (("None", "none"), ("Moving median", "median"),
                                 ("Local polynomial", "polynomial")), current.method)
        self.scope = self.combo(form, "Smooth within", (("Entire selected branch", "branch"),
                                ("Detected noise regions", "noise"), ("Manually selected rows", "manual")), current.scope)
        manual = QHBoxLayout()
        pick = QPushButton("Use Data Cleaning selection")
        pick.clicked.connect(self._use_selection)
        manual.addWidget(pick)
        self.row_count = QLabel(f"{len(self.manual_rows):,} rows")
        manual.addWidget(self.row_count)
        form.addRow(manual)
        self.window = QSpinBox()
        self.window.setRange(5, 501)
        self.window.setSingleStep(2)
        self.window.setValue(current.window)
        presets = QComboBox()
        presets.addItem("Window presets")
        for count in (5, 7, 11, 15, 21, 31):
            presets.addItem(str(count), count)
        presets.activated.connect(lambda i: self.window.setValue(presets.itemData(i)) if i else None)
        window_row = QHBoxLayout()
        window_row.addWidget(self.window)
        window_row.addWidget(presets)
        form.addRow("Window (points)", window_row)
        self.order = QSpinBox()
        self.order.setRange(1, 5)
        self.order.setValue(current.order)
        form.addRow("Local fit order", self.order)
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setDecimals(3)
        self.tolerance.setRange(.001, 100)
        self.tolerance.setValue(current.tolerance_mV)
        form.addRow("Residual tolerance (mV)", self.tolerance)

        self.shown = QComboBox()
        self.shown.currentIndexChanged.connect(self._draw)
        form.addRow("Preview branch", self.shown)
        graphs = QHBoxLayout()
        self.profile, self.derivative = (pg.PlotWidget(axisItems=theme.plain_axes()) for _ in range(2))
        for graph in (self.profile, self.derivative):
            graph.addLegend(offset=(5, 5))
            graph.setMinimumHeight(155)
            graphs.addWidget(graph, 1)
        layout.addLayout(graphs, 1)
        self.note = QLabel("Preview uses the applied exclusions and the same dQ/dV grid settings for both curves. "
                           "Review noise candidates before editing exclusions. Smoothing requires Linear Q(V).")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Close)
        self.preview = self.buttons.addButton("Preview", QDialogButtonBox.ActionRole)
        self.reset = self.buttons.addButton("Reset to original", QDialogButtonBox.ResetRole)
        self.select = self.buttons.addButton("Select detected points", QDialogButtonBox.ActionRole)
        self.select.setEnabled(False)
        self.select.clicked.connect(lambda: mark_selected(self.flags))
        self.preview.clicked.connect(lambda: self._process(False))
        self.buttons.button(QDialogButtonBox.Apply).clicked.connect(lambda: self._process(True))
        self.reset.clicked.connect(self._reset)
        self.buttons.rejected.connect(self.close)
        layout.addWidget(self.buttons)
        self.inputs = (self.cycles, self.directions, self.method, self.scope, self.window,
                       self.order, self.tolerance, pick, presets)
        self.resize(960, 600)

    @staticmethod
    def combo(form, title, choices, current):
        box = QComboBox()
        for label, value in choices:
            box.addItem(label, value)
        if isinstance(current, tuple):
            for index in range(box.count()):
                if tuple(box.itemData(index)) == current:
                    box.setCurrentIndex(index)
                    break
        else:
            box.setCurrentIndex(box.findData(current))
        form.addRow(title, box)
        return box

    def _use_selection(self):
        rows = self.selection()
        if rows:
            self.manual_rows = tuple(sorted(rows))
            self.row_count.setText(f"{len(rows):,} rows")
            self.scope.setCurrentIndex(self.scope.findData("manual"))
        else:
            self.note.setText("Select measurements with Rectangle selection or X range in Data Cleaning first.")

    def _reset(self):
        self.method.setCurrentIndex(self.method.findData("none"))
        self.save(None)
        self.highlight({})
        self.results = {}
        self.flags = {}
        self.reviewed_run = None
        self.shown.clear()
        self._enable(True)
        self.note.setText("Restored measured voltage for dQ/dV. Preview again after the analysis updates.")

    def _process(self, apply):
        if self.pending:
            return
        record = self.record
        run = record.valid_run()
        if run is None or run.tab.e is None:
            self.note.setText("Wait for the dataset analysis to finish and confirm the voltage column.")
            return
        missing = []
        cycles = parse_cycles(self.cycles.text(), run.all_cycles, missing, report_ranges=True)
        if missing or not cycles:
            self.note.setText("Enter available cycles. Check these values: " + ", ".join(map(str, missing)))
            return
        current = record.differential
        interpolation = record.analysis_interpolation()
        try:
            config = VoltageSmoothing(self.method.currentData(), self.scope.currentData(), self.window.value(),
                                      self.order.value(), self.tolerance.value(), tuple(cycles),
                                      tuple(self.directions.currentData()), self.manual_rows)
            if config.method != "none":
                if not isinstance(interpolation, LinearInterpolation) or interpolation.conservative:
                    raise ValueError("Choose Linear Q(V) interpolation in dQ/dV processing before applying smoothing.")
                if config.scope == "manual" and not config.rows:
                    raise ValueError("Capture a Data Cleaning selection before smoothing manually selected rows.")
        except ValueError as exc:
            self.note.setText(str(exc))
            return

        if self.reviewed_run is run and self.reviewed_settings == (current, config):
            if apply and self.results:
                self.save(config)
            return
        self.pending = True
        self.note.setText("Fitting the selected cycles and branches…")
        self._enable(False)
        self.job_source = run, current, config, apply
        worker.start(worker.Job(None, preview_curves, run, config, current.bin_mV, interpolation),
                     done=self._ready, failed=self._failed)

    def _enable(self, enabled):
        for field in self.inputs:
            field.setEnabled(enabled)
        self.preview.setEnabled(enabled)
        self.reset.setEnabled(enabled)
        self.buttons.button(QDialogButtonBox.Apply).setEnabled(enabled)
        self.select.setEnabled(enabled and bool(self.flags))

    def _failed(self, _, message, _details):
        if self.closed:
            return
        self.pending = False
        self.note.setText(message)
        self._enable(True)

    def _ready(self, _, results):
        if self.closed:
            return
        self.pending = False
        self._enable(True)
        run, current, config, apply = self.job_source
        if self.record.valid_run() is not run or self.record.differential != current:
            self.note.setText("The dataset or its processing changed. Preview the current results again.")
            return
        self.results = results
        self.reviewed_run, self.reviewed_settings = run, (current, config)
        self.flags = {branch.start + int(row): int(profile.noise[row])
                      for branch, _, profile, *_ in results.values() for row in np.flatnonzero(profile.noise)}
        self.highlight(self.flags)
        previous = self.shown.currentData()
        self.shown.blockSignals(True)
        self.shown.clear()
        for cycle, direction in results:
            self.shown.addItem(f"Cycle {cycle} · {direction.capitalize()}", (cycle, direction))
        for index, key in enumerate(results):
            if previous and tuple(previous) == key:
                self.shown.setCurrentIndex(index)
                break
        self.shown.blockSignals(False)
        self._draw()
        self._enable(True)
        if apply and results:
            self.save(config)

    def _draw(self, *_):
        for graph in (self.profile, self.derivative):
            graph.clear()
        key = self.shown.currentData()
        if not key:
            self.note.setText("No branches match the chosen cycles and directions.")
            return
        _, original, profile, before, after = self.results[tuple(key)]
        for name, voltage, cv, color in (("Measured", original, before, "#0072B2"),
                                         ("Processed", profile.voltage, after, "#D55E00")):
            self.profile.plot(profile.capacity, voltage, pen=pg.mkPen(color), name=name, connect="finite")
            if cv is not None:
                self.derivative.plot(cv.voltage_V, cv.dqdv, pen=pg.mkPen(color), name=name, connect="finite")
        for flag, color in ((1, "#CC3366"), (2, "#8750A0")):
            rows = profile.noise == flag
            if rows.any():
                self.profile.plot(profile.capacity[rows], original[rows], name=NOISE_LABELS[flag], pen=None,
                                  symbol="o", symbolSize=5, symbolBrush=color, symbolPen=color)
        cv = after if after is not None else before
        unit = cv.capacity_unit if cv is not None else ""
        theme.style_plot(self.profile, xlabel=f"Branch capacity ({unit})" if unit else "Branch capacity", ylabel="Voltage (V)")
        theme.style_plot(self.derivative, xlabel="Voltage (V)", ylabel=f"dQ/dE ({cv.basis})" if cv is not None else "dQ/dE")
        unsupported = " · dQ/dE unavailable for this branch" if after is None else ""
        changed = np.count_nonzero(np.isfinite(profile.measured) & (profile.measured != profile.voltage))
        self.note.setText(f"{len(self.flags):,} candidates in selected branches · {changed:,} smoothed rows in preview"
                          f"{unsupported}. Applied exclusions and measured capacity stay the same.")
