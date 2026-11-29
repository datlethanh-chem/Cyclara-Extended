"""Evolution controls and selection for named windows on the unshifted peak data."""
from dataclasses import asdict

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QInputDialog, QLabel, QMenu, QMessageBox, QPushButton, QWidget

from . import theme
from .comparison import ComparisonSettings, Member, collect
from .model import DATASET_COLORS
from .peak_tracking import METRICS, PeakDefinition, TrackingSettings, candidates
from .plot_controls import edit_fields
from .plot_edit import PlotAppearance
from .plot_interaction import nearest_plot_point


class PeakControls:
    def __init__(self, owner):
        self.owner = owner
        self.controls = QWidget()
        bar = QHBoxLayout(self.controls)
        bar.setContentsMargins(0, 0, 0, 0)
        manage = QPushButton("Peak windows…")
        menu = QMenu(manage)
        menu.addAction("Add voltage window…", self.add)
        menu.addAction("Edit voltage window…", self.edit)
        menu.addAction("Remove voltage window…", self.remove)
        manage.setMenu(menu)
        self.pick = QPushButton("Pick peak")
        self.pick.setCheckable(True)
        self.pick.setToolTip("Select a reference point on a waterfall trace.")
        detect = QPushButton("Detect reference peaks")
        detect.setToolTip("Detect peaks on the focused cycle for the selected branch.")
        detect.clicked.connect(self.detect)
        self.shown = QCheckBox("Show peak tracking")
        self.metric = QComboBox()
        self.metric.setToolTip("FWHM is measured at half prominence. Peak-window capacity is the absolute "
                               "change in capacity between neighbouring minima, including the baseline.")
        for key, label in METRICS.items():
            self.metric.addItem(label, key)
        self.shown.toggled.connect(self._display_changed)
        self.metric.currentIndexChanged.connect(self._display_changed)
        for widget in (manage, self.pick, detect, self.shown, self.metric):
            bar.addWidget(widget)
        bar.addStretch()
        self.plot = owner.new_plot(cycles_x=True, source="peak_tracking")
        self.plot.hide()
        self.plot.addLegend()
        self.plot.scene().sigMouseClicked.connect(self._click_track)
        self.note = QLabel()
        self.note.setWordWrap(True)
        bar.addWidget(self.note)
        self.data, self.waterfall, self.selection = None, None, None
        self._cache_key = None

    def settings(self):
        rec = self.owner.rec
        if rec is None:
            return None
        style = rec.plot_appearance.get("peak_tracking", PlotAppearance())
        return ComparisonSettings({rec.dataset_id: Member()}, plot="peak_tracking",
                                  peak_tracking=rec.peak_tracking,
                                  appearance={"peak_tracking": style})

    def _save(self, **changes):
        rec = self.owner.rec
        if rec is None:
            return
        try:
            rec.peak_tracking = TrackingSettings.model_validate(rec.peak_tracking.model_dump() | changes)
        except ValueError as exc:
            QMessageBox.warning(self.owner, "Peak tracking", str(exc))
            return
        self.owner.redraw()
        self.owner.configurationChanged.emit()

    def _display_changed(self, *_):
        self._save(shown=self.shown.isChecked(), metric=self.metric.currentData())

    def _reference(self):
        rec = self.owner.rec
        run = rec.valid_run() if rec else None
        if run is not None and run.all_cycles:
            cycle = self.owner.focus or run.all_cycles[0]
            return next((cv for _, cv in run.dqde_curves([cycle])
                         if cv.direction == self.owner.direction.currentData()), None)
        return None

    def _new(self, curve, voltage, *, manual=False):
        peaks = self.owner.rec.peak_tracking.peaks
        labels = {p.label for p in peaks}
        index = next(i for i in range(1, len(peaks) + 2) if f"P{i}" not in labels)
        return PeakDefinition(label=f"P{index}", color=DATASET_COLORS[(index - 1) % len(DATASET_COLORS)],
                              reference_cycle=curve.cycle, branch=curve.direction,
                              minimum_V=voltage - .035, maximum_V=voltage + .035,
                              corrections={str(curve.cycle): voltage} if manual else {})

    def _edit_window(self, initial):
        fields = (("label", "Peak name", str), ("color", "Colour", "color"),
                  ("branch", "Branch", {"charge": "Charge", "discharge": "Discharge"}),
                  ("reference_cycle", "Reference cycle", int),
                  ("minimum_V", "Window minimum (V)", float), ("maximum_V", "Window maximum (V)", float),
                  ("prominence", "Prominence fraction (0–1)", float),
                  ("min_height", "Minimum |dQ/dV| height (current units)", float),
                  ("separation_mV", "Minimum separation (mV)", float))

        def validate(entries):
            return PeakDefinition.model_validate(initial.model_dump() | entries)

        return edit_fields(self.owner, "Peak window", fields, initial.model_dump(), validate)

    def add(self):
        if curve := self._reference():
            lo, hi = curve.voltage_V[[0, -1]]
            initial = self._new(curve, float((lo + hi) / 2))
            if result := self._edit_window(initial):
                self._save(peaks=[*self.owner.rec.peak_tracking.peaks, result])
        else:
            self.owner.set_note(["Choose a cycle and branch with a current differential-capacity curve."])

    def _choose(self):
        peaks = self.owner.rec.peak_tracking.peaks if self.owner.rec else []
        if peaks:
            labels = [f"{p.label} · {p.branch}" for p in peaks]
            answer, ok = QInputDialog.getItem(self.owner, "Peak windows", "Peak", labels, editable=False)
            if ok:
                return peaks[labels.index(answer)]
        return None

    def edit(self):
        if (peak := self._choose()) and (changed := self._edit_window(peak)):
            self._save(peaks=[changed if p.id == peak.id else p for p in self.owner.rec.peak_tracking.peaks])

    def remove(self):
        if peak := self._choose():
            self._save(peaks=[p for p in self.owner.rec.peak_tracking.peaks if p.id != peak.id])

    def detect(self):
        curve = self._reference()
        if curve is None:
            self.owner.set_note(["Choose a cycle and branch with a current differential-capacity curve."])
            return
        found = sorted(sorted(candidates(curve), key=lambda p: p.prominence, reverse=True)[:6], key=lambda p: p.voltage_V)
        peaks = list(self.owner.rec.peak_tracking.peaks)
        for i, peak in enumerate(found):
            v = peak.voltage_V
            if any(p.branch == curve.direction and p.minimum_V <= v <= p.maximum_V for p in peaks):
                continue
            # Midpoints between neighbouring reference peaks keep seeded windows disjoint.
            definition = self._new(curve, v)
            labels = {p.label for p in peaks}
            index = next(j for j in range(1, len(peaks) + 2) if f"P{j}" not in labels)
            lo = max(definition.minimum_V, (v + found[i - 1].voltage_V) / 2) if i else definition.minimum_V
            hi = min(definition.maximum_V, (v + found[i + 1].voltage_V) / 2) if i + 1 < len(found) else definition.maximum_V
            peaks.append(definition.model_copy(update={"label": f"P{index}", "minimum_V": lo,
                                                       "maximum_V": hi, "color": DATASET_COLORS[(index - 1) % len(DATASET_COLORS)]}))
        if peaks != self.owner.rec.peak_tracking.peaks:
            self._save(peaks=peaks)
        else:
            self.owner.set_note(["No additional peaks detected on this reference cycle."])

    def pick_waterfall(self, event):
        if not self.pick.isChecked() or event.button() != Qt.LeftButton or self.waterfall is None:
            return False
        matched = nearest_plot_point(self.owner.plot, event.scenePos(), max_pixels=14)
        trace = getattr(matched[0], "_peak_trace", None) if matched else None
        if trace is None:
            return False
        coord = self.owner.plot.getViewBox().mapSceneToView(matched[1])
        voltage = coord.y() if self.waterfall.waterfall.vertical else coord.x()
        rec = self.owner.rec
        run = rec.valid_run() if rec else None
        curve = next((cv for _, cv in run.dqde_curves([trace.cycle]) if cv.direction == trace.branch), None) if run else None
        if curve is not None:
            i = int(np.argmin(abs(curve.voltage_V - voltage)))
            if result := self._edit_window(self._new(curve, float(curve.voltage_V[i]), manual=True)):
                self._save(peaks=[*rec.peak_tracking.peaks, result])
        self.pick.setChecked(False)
        event.accept()
        return True

    def update_results(self):
        rec = self.owner.rec
        run = rec.valid_run() if rec else None
        options = self.settings()
        key = (id(run), rec.label, options.to_dict()) if options else None
        if key != self._cache_key:
            self._cache_key = key
            self.data = collect([rec], options) if options else None
            self.owner.peakResultsChanged.emit(list(self.data.peak_results) if self.data else [])

    def refresh(self):
        rec = self.owner.rec
        run = rec.valid_run() if rec else None
        config = rec.peak_tracking if rec is not None else TrackingSettings()
        self.controls.setEnabled(run is not None)
        self.pick.setEnabled(self.owner.mode.currentData() == "waterfall")
        with QSignalBlocker(self.shown), QSignalBlocker(self.metric):
            self.shown.setChecked(config.shown)
            self.metric.setCurrentIndex(self.metric.findData(config.metric))
        self.plot.setVisible(config.shown)
        self.metric.setEnabled(config.shown)
        self.update_results()
        self.note.setText(f"{len(config.peaks)} tracked" if config.peaks else "")
        self.plot.clear()
        if self.plot.getPlotItem().legend is not None:
            self.plot.getPlotItem().legend.clear()
        if config.shown and self.data is not None:
            theme.style_plot(self.plot, xlabel=self.data.xlabel, ylabel=self.data.ylabel)
            for trace in self.data.series:
                item = pg.PlotDataItem(trace.x, trace.y, pen=trace.color, symbol="o", symbolSize=5,
                                       symbolPen=trace.color, symbolBrush=trace.color, connect="finite")
                item._peak_trace = trace
                self.plot.addItem(self.owner.keep(item, trace.x, trace.y, plot=self.plot, kind="peak_tracking",
                                                  branch=trace.track_id, color=trace.color, label=trace.legend))
        self.draw_waterfall_marks()

    def draw_waterfall_marks(self):
        if self.waterfall is None or self.data is None:
            return
        traces = {t.cycle: t for t in self.waterfall.series}
        for row in self.data.peak_results:
            trace = traces.get(row.cycle)
            if trace is None or row.branch != trace.branch or row.potential_V is None:
                continue
            selected = (row.cycle, row.branch, row.peak) == self.selection
            if not self.shown.isChecked() and not selected:
                continue
            axis = trace.y if self.waterfall.waterfall.vertical else trace.x
            i = int(np.argmin(abs(axis - row.potential_V)))
            if not np.isfinite(trace.plotted_y[i]):
                continue
            color = next(p.color for p in self.owner.rec.peak_tracking.peaks if p.branch == row.branch and p.label == row.peak)
            mark = pg.ScatterPlotItem([trace.x[i]], [trace.plotted_y[i]], symbol="o", size=13 if selected else 8,
                                     pen=pg.mkPen(color, width=2), brush=None)
            mark.sigClicked.connect(lambda *_, r=row: self.select(asdict(r), from_plot=True))
            self.owner.plot.addItem(mark, ignoreBounds=True)

    def _click_track(self, event):
        if event.button() != Qt.LeftButton:
            return
        matched = nearest_plot_point(self.plot, event.scenePos(), max_pixels=12)
        trace = getattr(matched[0], "_peak_trace", None) if matched else None
        if trace is None:
            return
        cycle = round(self.plot.getViewBox().mapSceneToView(matched[1]).x())
        row = next((p for p in self.data.peak_results
                    if (p.cycle, p.branch, p.peak) == (cycle, trace.branch, trace.label)), None)
        if row is not None:
            self.select(asdict(row), from_plot=True)

    def select(self, row, *, from_plot=False):
        if self.owner.rec is None or row["dataset_id"] != self.owner.rec.dataset_id:
            return
        cycle, branch = row["cycle"], row["branch"]
        self.selection = (cycle, branch, row["peak"])
        with QSignalBlocker(self.owner.mode), QSignalBlocker(self.owner.direction):
            if not from_plot and row["potential_V"] is not None:
                self.owner.mode.setCurrentIndex(self.owner.mode.findData("waterfall"))
            self.owner.direction.setCurrentIndex(self.owner.direction.findData(branch))
        self.owner._mode_changed()
        if cycle != self.owner.focus:
            self.owner.focusRequested.emit(cycle)
        else:
            self.owner.redraw()
        if from_plot:
            self.owner.peakSelected.emit(row)

    def correct(self, row, action):
        rec = self.owner.rec
        peak = next((p for p in rec.peak_tracking.peaks
                     if p.branch == row["branch"] and p.label == row["peak"]), None) if rec and row["dataset_id"] == rec.dataset_id else None
        if peak is None:
            return
        values = dict(peak.corrections)
        cycle = str(row["cycle"])
        if action == "correct":
            voltage, ok = QInputDialog.getDouble(self.owner, "Correct peak", "Voltage (V)",
                                                 row["potential_V"] if row["potential_V"] is not None else (peak.minimum_V + peak.maximum_V) / 2,
                                                 peak.minimum_V, peak.maximum_V, 6)
            if not ok:
                return
            values[cycle] = voltage
        elif action == "reject":
            values[cycle] = None
        else:
            values.pop(cycle, None)
        self._save(peaks=[p.model_copy(update={"corrections": values}) if p.id == peak.id else p
                          for p in rec.peak_tracking.peaks])
