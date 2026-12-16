"""The GITT workspace uses Studio's plots, tables, and publication series."""
from dataclasses import replace

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QDoubleSpinBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..gitt import (FitInterval, LEGACY_WARNING, Parameters, POINT_NAMES, original_row, point_candidates, quality_issues,
                    sqrt_fit_points)
from . import theme
from .gitt_data import (AXES, DIFFUSION_METHODS, LEGACY_DIFFUSION_METHODS, PLOTS, appearance_for, dataset_analysis, dataset_sqrt_fits,
                        effective_parameters, plot_data)
from .line_styles import qt_pen
from .plot_controls import ReadableCombo, edit_fields
from .plot_edit import curve_presentation
from .publication import comparison_page
from .views import View


def edit_parameters(parent, rec):
    general = (("threshold_mA", "Pulse current threshold (mA)", float),
               ("duration_s", "Programmed pulse duration (s)", float),
               ("tail_points", "Points for the relaxation fit", int),
               ("ignore_last", "Final relaxation points to ignore", int))
    characteristics = tuple(field for key in POINT_NAMES for field in (
        (f"{key}_anchor", f"{key.upper()} anchor", {"start": "Region start", "end": "Region end"}),
        (f"{key}_offset", f"{key.upper()} rows inward from anchor", int)))
    legacy = rec.gitt_parameters.diffusion_version == "legacy"
    geometry = (("molar_volume", "Legacy molar volume (cm³/mol)", float),) if legacy else (
        ("density_g_cm3", "Active material density (g/cm³)", float),)
    material = (
        ("mass_mg", "Active material mass (mg)", float), ("molar_mass", "Molar mass (g/mol)", float),
        *geometry, ("area_cm2", "Geometric electrode area (cm²)", float),
        ("ion", "Alkali ion (Li, Na, K, …)", str), ("initial_x", "Initial alkali content", float),
        ("reference_molar_mass", "Alkali reference molar mass (g/mol)", float),
        ("electrons", "Electrons per ion", float),
        ("charge_decreases_x", "Charging changes alkali content",
         {None: "Use composition or notebook default", True: "Decreases", False: "Increases"}))
    quality = (("duration_tolerance_pct", "Pulse duration deviation tolerance (%)", float),
               ("min_relaxation_s", "Minimum measured relaxation (s)", float),
               ("max_tail_slope_mV_h", "Maximum absolute relaxation-tail slope (mV/h)", float),
               ("min_sqrt_r_squared", "Minimum √t fit R²", float))
    saved = rec.gitt_parameters.model_dump()
    initial = {key: value for key, value in saved.items() if key not in {"e1", "e2", "e3", "e4"}}
    initial.update(saved["quality"])
    for key in POINT_NAMES:
        initial.update({f"{key}_{name}": value for name, value in saved[key].items()})
    inherited = effective_parameters(rec).model_dump()
    effective = {key: inherited[key] for key, *_ in material}
    effective.pop("charge_decreases_x")

    def validate(changes):
        merged = saved | {key: value for key, value in changes.items() if key in saved}
        for key in POINT_NAMES:
            merged[key] = {name: changes.get(f"{key}_{name}", value) for name, value in saved[key].items()}
        merged["quality"] = {name: changes.get(name, value) for name, value in saved["quality"].items()}
        if not merged.get("ion"):
            merged["ion"] = None
        return Parameters.model_validate(merged)

    tabs = {
        "Pulse and fit": [field[0] for field in general],
        "Characteristic points": [field[0] for field in characteristics],
        "Material and composition": [field[0] for field in material],
        "Quality thresholds": [field[0] for field in quality],
    }
    return edit_fields(parent, "GITT parameters", (*general, *characteristics, *material, *quality), initial, validate,
                       effective=effective, tabs=tabs, changed_only=True)


class GittView(View):
    title = "GITT"
    configurationChanged = Signal()
    resultsChanged = Signal(object)
    qualityResultsChanged = Signal(object)
    sqrtResultsChanged = Signal(object, object)
    parametersChanged = Signal(object, object, str)
    originRequested = Signal()
    compositionRequested = Signal(object)

    def __init__(self, parent=None, *, detached=False):
        super().__init__(parent)
        self.detached = detached
        self.local_display = None
        self.data = None
        self.result = None
        self.sqrt_rows = (), ()
        self.quality_rows = ()
        self.fit_region = None
        self.point_picker = None
        self.picking = None
        top = QHBoxLayout()
        second = QHBoxLayout()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.addLayout(top)
        self.legacy_banner = QWidget()
        legacy_row = QHBoxLayout(self.legacy_banner)
        legacy_row.setContentsMargins(0, 0, 0, 0)
        warning = QLabel("⚠ Legacy GITT diffusivity uses superseded equations.")
        warning.setWordWrap(True)
        warning.setToolTip(LEGACY_WARNING)
        legacy_row.addWidget(warning, 1)
        recalculate = QPushButton("Recalculate diffusivity…")
        recalculate.clicked.connect(self.recalculate_diffusion)
        legacy_row.addWidget(recalculate)
        self.legacy_banner.hide()
        body.addWidget(self.legacy_banner)
        body.addLayout(second)
        self.picker = ReadableCombo()
        self.axis = ReadableCombo()
        self.branch = ReadableCombo()
        self.diffusion_method = ReadableCombo()
        for widget, values, field, name in (
            (self.picker, PLOTS, "plot", "GITT plot"),
            (self.axis, AXES, "axis", "Horizontal axis"),
            (self.branch, {"both": "Both directions", "charge": "Charge", "discharge": "Discharge"}, "direction", "Direction"),
            (self.diffusion_method, DIFFUSION_METHODS, "diffusion_method", "Diffusivity method"),
        ):
            for key, label in values.items():
                widget.addItem(label, key)
            widget.setAccessibleName(name)
            widget.currentIndexChanged.connect(lambda _, box=widget, field=field: self.change(**{field: box.currentData()}))
            top.addWidget(widget)
        top.addStretch(1)
        button = QPushButton("GITT parameters…")
        button.clicked.connect(self.edit_parameters)
        top.addWidget(button)
        figures = QPushButton("Open in Figures")
        figures.clicked.connect(lambda: self.publicationRequested.emit("gitt"))
        top.addWidget(figures)

        self.previous = QPushButton("‹")
        self.previous.setAccessibleName("Previous GITT pulse")
        self.next = QPushButton("›")
        self.next.setAccessibleName("Next GITT pulse")
        self.pulse_label = QLabel("Pulse")
        self.pulse = QSpinBox()
        self.pulse.setAccessibleName("GITT pulse number")
        self.pulse.setMinimum(1)
        self.pulse.valueChanged.connect(lambda pulse: self.change(pulse=pulse))
        self.previous.clicked.connect(lambda: self.pulse.stepBy(-1))
        self.next.clicked.connect(lambda: self.pulse.stepBy(1))
        for widget in (self.pulse_label, self.previous, self.pulse, self.next):
            second.addWidget(widget)
        self.current = QCheckBox("Show current")
        self.fit_tail = QCheckBox("Show tail fit")
        self.relative = QCheckBox("Relative time")
        for widget, field in ((self.current, "current"), (self.fit_tail, "fit"), (self.relative, "relative_time")):
            widget.toggled.connect(lambda checked, field=field: self.change(**{field: checked}))
            second.addWidget(widget)
        second.addStretch(1)
        composition = QPushButton("Composition parameters…")
        composition.clicked.connect(lambda: self.compositionRequested.emit(self.rec) if self.rec is not None else None)
        second.addWidget(composition)
        origin = QPushButton("Export to Origin…")
        origin.clicked.connect(self.originRequested)
        second.addWidget(origin)
        self.interval_controls = QWidget()
        controls = QHBoxLayout(self.interval_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        self.fit_start = QDoubleSpinBox()
        self.fit_end = QDoubleSpinBox()
        for box, label in ((self.fit_start, "Fit start"), (self.fit_end, "Fit end")):
            box.setAccessibleName(f"{label} (relative s)")
            box.setRange(0., 1e15)
            box.setDecimals(8)
            box.setSuffix(" s")
            box.setKeyboardTracking(False)
            box.editingFinished.connect(self.edit_interval)
            controls.addWidget(QLabel(label))
            controls.addWidget(box)
        apply_all = QPushButton("Apply to compatible pulses")
        apply_all.clicked.connect(lambda: self.edit_interval(shared=True))
        controls.addWidget(apply_all)
        self.use_shared = QPushButton("Use shared interval")
        self.use_shared.clicked.connect(self.reset_interval)
        controls.addWidget(self.use_shared)
        controls.addStretch(1)
        body.addWidget(self.interval_controls)
        self.plot = self.new_plot(source="gitt")
        body.addWidget(self.plot, 1)
        pi = self.plot.getPlotItem()
        self.right = pg.ViewBox(enableMenu=False)
        pi.scene().addItem(self.right)
        self.right.setXLink(pi.vb)
        pi.getAxis("right").linkToView(self.right)
        pi._trend_right_view = self.right
        self.plot._trend_right_view = self.right
        self.plot._trend_primary_kind = "gitt"
        pi.vb.sigResized.connect(lambda: self.right.setGeometry(pi.vb.sceneBoundingRect()))

    @property
    def display(self):
        return self.local_display if self.detached and self.local_display is not None else self.rec.gitt_display

    def appearance(self):
        return appearance_for(self.rec, self.display)

    def settings(self):
        from .comparison import ComparisonSettings, Member

        return ComparisonSettings({self.rec.dataset_id: Member()}, plot="gitt", gitt_display=self.display,
                                  appearance={self.display.appearance_key: self.appearance()})

    def change(self, **fields):
        if self.rec is None:
            return
        updated = self.display.model_copy(update=fields)
        if updated == self.display:
            return
        self.picking = None
        if self.detached:
            self.local_display = updated
        else:
            self.rec.gitt_display = updated
        self.redraw()
        self.configurationChanged.emit()

    def inspect(self, step):
        self.change(plot="pulse", pulse=int(step))

    def inspect_sqrt(self, step):
        self.change(plot="sqrt_time", pulse=int(step))

    def set_point(self, step, name, measurement):
        table, result = dataset_analysis(self.rec) if self.rec is not None else (None, None)
        if result is None or not 1 <= step <= len(result.pulses):
            return False
        pulse = result.pulses[step - 1]
        key = pulse.summary.pulse_start_row
        params = self.rec.gitt_parameters
        overrides = dict(params.point_overrides)
        points = dict(overrides.get(key, {}))
        if name is None:
            points.clear()
        elif measurement is None:
            points.pop(name, None)
        else:
            candidates = point_candidates(table, pulse, name)
            ids = candidates + 1 if table.source_rows is None else table.source_rows[candidates] + 1
            if not np.any(ids == measurement):
                self.set_note([f"{name.upper()} requires a measured row with valid potential in its region, "
                               "ordered before or after its partner."])
                return False
            points[name] = measurement
        if points:
            overrides[key] = points
        else:
            overrides.pop(key, None)
        self.picking = None
        self.parametersChanged.emit(self.rec, params.model_copy(update={"point_overrides": overrides}),
                                    f"Set GITT {name.upper()}" if measurement is not None else "Reset GITT points")
        # Also remove temporary selection markers when the selected point was already set.
        if self.point_picker is not None:
            self.redraw()
        return True

    def toggle_exclusion(self, step):
        _, result = dataset_analysis(self.rec) if self.rec is not None else (None, None)
        if result is None or not 1 <= step <= len(result.pulses):
            return
        params = self.rec.gitt_parameters
        key = result.pulses[step - 1].summary.pulse_start_row
        action = "Restore" if key in params.excluded_pulses else "Exclude"
        self.parametersChanged.emit(self.rec, params.model_copy(update={"excluded_pulses": params.excluded_pulses ^ {key}}),
                                    f"{action} GITT pulse {step}")

    def pulse_menu(self, menu):
        if self.rec is None or not self.result or not self.result.pulses or self.display.plot not in {"pulse", "sqrt_time"}:
            return
        step = self.display.pulse
        pulse = self.result.pulses[step - 1]
        if self.display.plot == "pulse":
            choose = menu.addMenu("Select characteristic point")
            reset = menu.addMenu("Reset points to automatic")
            overrides = self.rec.gitt_parameters.point_overrides.get(pulse.summary.pulse_start_row, {})
            for name in POINT_NAMES:
                choose.addAction(name.upper(), lambda _=False, name=name: self.pick_point(name))
                reset.addAction(name.upper(), lambda _=False, name=name: self.set_point(step, name, None)).setEnabled(
                    name in overrides)
            reset.addAction("Entire pulse", lambda: self.set_point(step, None, None)).setEnabled(bool(overrides))
            if self.picking:
                menu.addAction("Cancel point selection", lambda: self.pick_point(None))
        label = "Restore pulse to kinetic analysis" if pulse.summary.excluded else "Exclude pulse from kinetic analysis"
        menu.addAction(label, lambda: self.toggle_exclusion(step))

    def pick_point(self, name):
        self.picking = name
        self.redraw()

    def _show_point_picker(self, table, pulse):
        name, rec = self.picking, self.rec
        rows = point_candidates(table, pulse, name)
        if not len(rows):
            self.set_note([f"No eligible measured points for {name.upper()}."])
            return
        zero = table.t[pulse.start] if self.display.relative_time else 0.
        item = self.point_picker = pg.PlotDataItem(table.t[rows] - zero, table.e[rows], pen=None, symbol="o",
                                                  symbolSize=10, symbolBrush=None, symbolPen="#E69F00")
        item.setZValue(5)
        self.plot.addItem(item, ignoreBounds=True)
        self.set_note([f"Click a highlighted measured point to set {name.upper()}."])

        def finish(measurement):
            if self.point_picker is item and self.rec is rec:
                self.set_point(pulse.summary.step, name, measurement)

        def clicked(_, points, __):
            if points:
                measurement = original_row(table, rows[points[0].index()])
                QTimer.singleShot(0, lambda: finish(measurement))

        item.sigPointsClicked.connect(clicked)

    def edit_interval(self, *, shared=False, bounds=None):
        if self.rec is None or self.result is None or not self.result.pulses or self.display.plot != "sqrt_time":
            return
        start, end = bounds if bounds is not None else (self.fit_start.value(), self.fit_end.value())
        # Opening the controls and tabbing through them keeps the automatic endpoint.
        summary = self.data.gitt_sqrt_fits[0]
        if not shared and bounds is None and (start, end) == (
                round(summary.fit_start_s, self.fit_start.decimals()), round(summary.fit_end_s, self.fit_end.decimals())):
            return
        try:
            interval = FitInterval(start_s=start, end_s=end)
        except ValueError:
            self.set_note(["Fit end must be later than fit start."])
            return
        pulse_key = str(self.result.pulses[self.display.pulse - 1].summary.pulse_start_row)
        overrides = dict(self.display.pulse_intervals)
        if shared:
            overrides.pop(pulse_key, None)
            self.change(shared_interval=interval, pulse_intervals=overrides)
        else:
            self.change(pulse_intervals=overrides | {pulse_key: interval})

    def reset_interval(self):
        if self.result is not None and self.result.pulses:
            pulse_key = str(self.result.pulses[self.display.pulse - 1].summary.pulse_start_row)
            overrides = dict(self.display.pulse_intervals)
            overrides.pop(pulse_key, None)
            self.change(pulse_intervals=overrides)

    def _show_interval(self, table, pulse, summary):
        for box, value in ((self.fit_start, summary.fit_start_s), (self.fit_end, summary.fit_end_s)):
            with QSignalBlocker(box):
                box.setValue(value)
        self.use_shared.setEnabled(str(pulse.summary.pulse_start_row) in self.display.pulse_intervals)
        span = float(table.t[pulse.end] - table.t[pulse.start])
        if (span <= 0 or self.data.appearance.x.logarithmic
                or not 0 <= summary.fit_start_s < summary.fit_end_s <= span):
            return
        region = self.fit_region = pg.LinearRegionItem(
            np.sqrt([summary.fit_start_s, summary.fit_end_s]), bounds=(0., np.sqrt(span)), brush=(0, 114, 178, 28))
        region.setZValue(3)

        def finish():
            if self.fit_region is region:
                self.edit_interval(bounds=tuple(float(value**2) for value in region.getRegion()))

        region.sigRegionChangeFinished.connect(lambda _: QTimer.singleShot(0, finish))
        self.plot.addItem(region, ignoreBounds=True)

    def edit_parameters(self):
        if self.rec is not None and (params := edit_parameters(self, self.rec)) is not None:
            self.parametersChanged.emit(self.rec, params, "Edit GITT parameters")

    def recalculate_diffusion(self):
        rec = self.rec
        if rec is None or rec.gitt_parameters.diffusion_version != "legacy":
            return
        current = effective_parameters(rec)
        density = current.density_g_cm3
        if density is None and current.molar_mass is not None and current.molar_volume is not None:
            density = current.molar_mass / current.molar_volume
        geometry = (f"The existing material inputs give a density of {density:g} g/cm³."
                    if density is not None else "Enter the active material density in GITT parameters to calculate D_app.")
        if QMessageBox.question(self, "Recalculate legacy GITT diffusivity",
                                "Apply the corrected equations to this dataset? This updates GITT, comparison and "
                                f"figure results in the open project. The saved project changes when you save.\n\n{geometry}",
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        params = rec.gitt_parameters.model_copy(update={"diffusion_version": "corrected", "density_g_cm3": density})
        self.parametersChanged.emit(rec, params, "Recalculate GITT diffusivity")

    def show_record(self, rec, selected, focus):
        if self.rec is not rec:
            self.local_display = None
            self.picking = None
            self.result = None
            self.data = None
            self.plot_tools.traces.clear()
            self.plot.clear()
            self.right.clear()
        self.rec = rec
        if self.isVisible():
            self.redraw()

    def showEvent(self, event):
        super().showEvent(event)
        self.redraw()

    def set_selection(self, selected, focus):
        pass                            # GITT steps are independent of cycling-cycle selection

    def redraw(self):
        self.fit_region = None
        self.point_picker = None
        self.plot.clear()
        self.right.clear()
        self.plot_tools.traces.clear()
        self._points.clear()
        self._drawn.clear()
        if self.rec is None or self.rec.loaded is None or self.rec.loaded.tab is None:
            self.legacy_banner.hide()
            self.data, self.result = None, None
            self.set_empty("Open a measurement file to analyse GITT.")
            self.resultsChanged.emit(None)
            self._update_sqrt_tables((), ())
            self._update_quality_table(())
            return
        table, result = dataset_analysis(self.rec)
        legacy = self.rec.gitt_parameters.diffusion_version == "legacy"
        self.legacy_banner.setVisible(legacy)
        for key, label in (LEGACY_DIFFUSION_METHODS if legacy else DIFFUSION_METHODS).items():
            self.diffusion_method.setItemText(self.diffusion_method.findData(key), label)
        display = self.display
        if result.pulses and display.pulse > len(result.pulses):
            display = display.model_copy(update={"pulse": len(result.pulses)})
            if self.detached:
                self.local_display = display
            else:
                self.rec.gitt_display = display
        for widget, value in ((self.picker, display.plot), (self.axis, display.axis), (self.branch, display.direction),
                              (self.diffusion_method, display.diffusion_method)):
            with QSignalBlocker(widget):
                widget.setCurrentIndex(widget.findData(value))
        with QSignalBlocker(self.pulse):
            self.pulse.setMaximum(max(1, len(result.pulses)))
            self.pulse.setValue(display.pulse)
        for widget, value in ((self.current, display.current), (self.fit_tail, display.fit), (self.relative, display.relative_time)):
            with QSignalBlocker(widget):
                widget.setChecked(value)
        raw, sqrt_mode = display.plot == "raw", display.plot == "sqrt_time"
        profile = display.plot in {"pulse", "sqrt_time"}
        for widget in (self.pulse_label, self.previous, self.pulse, self.next):
            widget.setVisible(profile)
        for widget in (self.fit_tail, self.relative):
            widget.setVisible(display.plot == "pulse")
        self.interval_controls.setVisible(sqrt_mode and bool(result.pulses))
        self.diffusion_method.setVisible(display.plot == "diffusion")
        self.current.setVisible(raw)
        self.axis.setVisible(not (raw or profile))
        self.branch.setVisible(not (raw or profile))
        self.previous.setEnabled(display.pulse > 1)
        self.next.setEnabled(display.pulse < len(result.pulses))
        data = self.data = plot_data(self.rec, display)
        right_data = data.auxiliary if data.series else None
        left_data = data if data.series or data.auxiliary is None else data.auxiliary
        self.set_empty(None)
        self.set_note(list(data.warnings))
        theme.style_plot(self.plot, xlabel=left_data.xlabel, ylabel=left_data.ylabel)
        self.plot._trend_dual = right_data is not None
        self.plot.showAxis("right", self.plot._trend_dual)
        if right_data is not None:
            self.plot.getAxis("right").setLabel(right_data.ylabel)
            self.plot.getAxis("right").setStyle(showValues=True)
        for series, target in ((left_data, self.plot), (right_data, self.right)):
            if series is None:
                continue
            for trace in series.series:
                _, color, line, (symbol, _), filled, label = curve_presentation(series, trace)
                item = pg.PlotDataItem(trace.x, trace.plotted_y, connect="finite", symbol=symbol,
                                       pen=None if line == "none" else qt_pen(color, 1.4, line),
                                       symbolPen=color, symbolBrush=color if filled else None, symbolSize=6)
                target.addItem(item)
                self.plot_tools.register(self.plot, item, trace.x, trace.plotted_y, "gitt", None,
                                         trace.branch, color, label, key=trace.key)
                if raw and len(trace.x) > 5000 and np.isfinite(trace.x).all() and np.isfinite(trace.y).all():
                    item.setDownsampling(auto=True, method="peak")
                    item.setClipToView(True)
                if target is self.right:
                    item.setLogMode(data.appearance.x.logarithmic, data.appearance.right.logarithmic)
                else:
                    self._points.append((self.plot, trace.x, trace.plotted_y,
                                         lambda index, t=trace: f"{t.label} · {t.x[index]:.5g}, {t.y[index]:.5g}"))
                if not (raw or profile):
                    callback = self.inspect_sqrt if trace.track_id.startswith("sqrt:") else self.inspect
                    item.sigPointsClicked.connect(lambda _, points, __, trace=trace, callback=callback:
                                                  callback(trace.point_numbers[points[0].index()]) if points else None)
        self.plot.setLogMode(x=data.appearance.x.logarithmic, y=left_data.appearance.y.logarithmic)
        self.plot.enableAutoRange()
        self.right.enableAutoRange(axis=pg.ViewBox.YAxis)
        self.plot_tools.refresh()
        if self.result is not result:
            self.result = result
            self.resultsChanged.emit(result)
        if not self.detached:
            fits = dataset_sqrt_fits(self.rec, display, range(1, len(result.pulses) + 1))
            chosen = fits.get(display.pulse)
            points = sqrt_fit_points(table, result.pulses[display.pulse - 1], chosen) if chosen else ()
            self._update_sqrt_tables(tuple(fit.summary for fit in fits.values()), points)
            thresholds = self.rec.gitt_parameters.quality
            self._update_quality_table(tuple(
                replace(pulse.summary, quality=" • ".join(quality_issues(
                    table, pulse, fits[pulse.summary.step].summary, thresholds))) for pulse in result.pulses))
        if sqrt_mode and result.pulses:
            self._show_interval(table, result.pulses[display.pulse - 1], data.gitt_sqrt_fits[0])
        if display.plot == "pulse" and result.pulses and self.picking:
            self._show_point_picker(table, result.pulses[display.pulse - 1])

    def _update_quality_table(self, rows):
        if self.quality_rows != rows:
            self.quality_rows = rows
            self.qualityResultsChanged.emit(rows)

    def _update_sqrt_tables(self, summaries, points):
        updated = summaries, points
        if self.sqrt_rows != updated:
            self.sqrt_rows = updated
            self.sqrtResultsChanged.emit(summaries, points)

    def copy_xy(self, traces):
        from PySide6.QtWidgets import QApplication
        from .plot_clipboard import figure_columns

        if self.data is not None:
            keys = {trace.key for trace in traces}
            page = comparison_page(self.data)
            page = replace(page, panels=tuple(replace(panel, series=tuple(t for t in panel.series if t.key in keys))
                                              for panel in page.panels))
            QApplication.clipboard().setText(figure_columns(page, tuple(range(len(page.panels)))))


class GittWindow(QDialog):
    """A detached view of the same dataset and GITT analysis cache."""

    def __init__(self, main, record):
        super().__init__(main, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.main, self.record = main, record
        self.setWindowTitle(f"GITT · {record.label}")
        self.view = GittView(self, detached=True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.view)
        self.view.show_record(record, [], None)
        self.view.publicationRequested.connect(lambda _: main.open_gitt_publication(self.view))
        self.view.originRequested.connect(lambda: main.export_plot_origin(self.view))
        self.view.compositionRequested.connect(main._edit_composition)
        self.view.detachRequested.connect(lambda _: main.open_plot_window("gitt"))
        self.view.configurationChanged.connect(main.gitt_configuration_changed)
        self.view.parametersChanged.connect(main.change_gitt_parameters)
        self.view.plotAppearanceChanged.connect(main.update_plot_appearance)
        self.resize(900, 600)

    def schedule_refresh(self):
        if self.record in self.main.records:
            self.view.redraw()
        else:
            self.close()

    def closeEvent(self, event):
        if self in self.main.plot_windows:
            self.main.plot_windows.remove(self)
        super().closeEvent(event)
