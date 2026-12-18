"""One plot with independently selectable cycle-level quantities."""
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QCheckBox, QHBoxLayout

from ..cycling import cycle_capacity
from . import theme
from .plot_edit import CurveOptions
from .plot_interaction import nearest_plot_point

_VISIBLE = CurveOptions()


class TrendPlot:
    def __init__(self, owner, layout, primary, secondary, labels):
        self.owner = owner
        self.primary, self.secondary = primary, secondary
        self.boxes = {}
        bar = QHBoxLayout()
        layout.addLayout(bar)
        for key, label in zip(("primary", "charge", "discharge", "secondary"), labels):
            box = self.boxes[key] = QCheckBox(label)
            box.setChecked(True)
            box.toggled.connect(self._changed)
            bar.addWidget(box)
        bar.addStretch(1)
        p = self.plot = owner.new_plot(cycles_x=True, source=primary)
        p._cyclara_inspect = self.inspect
        self.cycles = {}
        layout.addWidget(p, 1)
        self.right = pg.ViewBox(enableMenu=False)
        p._trend_right_view = self.right
        p.scene().addItem(self.right)
        p.getAxis("right").linkToView(self.right)
        self.right.setXLink(p.getViewBox())
        p.getViewBox().sigResized.connect(self._resize)
        p.scene().sigMouseClicked.connect(self._focus)
        self._resize()

    def _resize(self):
        self.right.setGeometry(self.plot.getViewBox().sceneBoundingRect())
        self.right.linkedViewChanged(self.plot.getViewBox(), self.right.XAxis)

    def _focus(self, event):
        if event.button() == Qt.LeftButton and not event.isAccepted() and self.owner.rec:
            vb = self.plot.getViewBox()
            if vb.sceneBoundingRect().contains(event.scenePos()):
                cycle = round(vb.mapSceneToView(event.scenePos()).x())
                if cycle in self.owner.rec.available_cycles():
                    self.owner.focusRequested.emit(cycle)

    def _changed(self, *_):
        if self.owner.rec:
            app = self.owner.plot_tools.appearance(self.primary)
            self.owner.rec.plot_appearance[self.primary] = app.model_copy(update={
                "trend_visibility": {key: box.isChecked() for key, box in self.boxes.items()}})
            self.redraw()
            self.owner.plot_tools.refresh()
            self.owner.plotAppearanceChanged.emit()

    def redraw(self):
        from .views import CYCLE_TITLES, average_titles, capacity_titles, what_potential

        owner, plot = self.owner, self.plot
        plot.clear()
        self.right.clear()
        owner.plot_tools.traces.pop(plot, None)
        owner._points = []
        owner._drawn = []
        self.cycles = {}
        owner.readout.setText(" ")
        rec = owner.rec
        if rec is None or rec.run is None:
            return
        app = owner.plot_tools.appearance(self.primary)
        for key, box in self.boxes.items():
            with QSignalBlocker(box):
                box.setChecked(app.trend_visibility.get(key, True))
        settings = rec.run.settings
        rows = [row for row in rec.run.an.cycles if row.complete]
        capacity = self.primary == "capacity"
        if capacity:
            first, last = capacity_titles(settings), ("Coulombic efficiency (%)", "CE (%)")
            get = lambda row, field: (cycle_capacity(row, field, settings) if field != "secondary"
                                      else row.coulombic_efficiency_pct)
        else:
            _, sym = what_potential(settings)
            first, last = average_titles(settings), (f"Voltage hysteresis, Δ{sym} (V)", f"Δ{sym} (V)")
            rows = [row for row in rows if row.average_charge_voltage_V is not None
                    and row.average_discharge_voltage_V is not None]
            def get(row, field):
                return getattr(row, f"average_{field}_voltage_V" if field != "secondary" else "average_voltage_hysteresis_V")
        owner.set_empty(None if rows else "No complete cycles with this quantity.")
        if not rows:
            return
        options = owner.plot_tools
        tokens = theme.tokens()
        x = np.array([row.cycle for row in rows], float)
        y = {key: np.asarray([get(row, key) for row in rows], dtype=float)
             for key in ("charge", "discharge", "secondary")}
        self.cycles = {row.cycle: index for index, row in enumerate(rows)}
        self.values = y
        branch = {"charge": "charge", "discharge": "discharge", "secondary": ""}
        kind = {"charge": self.primary, "discharge": self.primary, "secondary": self.secondary}
        active = {key: self.boxes[key].isChecked() and (key == "secondary" or self.boxes["primary"].isChecked())
                  and np.isfinite(y[key]).any() and options.appearance(kind[key]).curves.get(
                      options.key(rec, kind[key], None, branch[key]), _VISIBLE).visible for key in y}
        primary = active["charge"] or active["discharge"]
        dual = plot._trend_dual = primary and active["secondary"]
        plot._trend_primary_kind = self.primary if primary or not active["secondary"] else self.secondary
        theme.style_plot(plot, xlabel=CYCLE_TITLES, ylabel=first if primary or not active["secondary"] else last)
        plot.showAxis("right", dual)
        if dual:
            plot.getAxis("right").setLabel(last[0])
            plot.getAxis("right").setStyle(showValues=True)
        plot.getViewBox().enableAutoRange()
        self.right.enableAutoRange(axis=pg.ViewBox.YAxis)
        for key, color, symbol in (("charge", "#A8507F" if not capacity else tokens.secondary, "o" if capacity else "t1"),
                                   ("discharge", "#0072B2" if not capacity else tokens.secondary, "o" if capacity else "t"),
                                   ("secondary", tokens.ink, "t1" if capacity else "s")):
            item = pg.PlotDataItem(x, y[key], pen=None, symbol=symbol, symbolSize=6, symbolPen=pg.mkPen(color),
                                   symbolBrush=None if key == "charge" and capacity else QColor(color),
                                   name="Discharge (filled)" if capacity and key == "discharge" else key)
            label = last[0] if key == "secondary" else key.capitalize()
            target = self.right if dual and key == "secondary" else plot.getViewBox()
            item._cyclara_target = target
            item._cyclara_enabled = active[key] or (self.boxes[key].isChecked() and self.boxes["primary"].isChecked()
                                                    and key != "secondary" and np.isfinite(y[key]).any())
            owner.keep(item, x, y[key], plot=plot, kind=kind[key], branch=branch[key], color=color, label=label)
            if target is self.right:
                self.right.addItem(item)
            else:
                plot.addItem(item)
            item.setVisible(active[key])
        owner.set_note(["Select a quantity to plot."] if not any(active.values()) else [])

    def inspect(self, scene):
        tools = self.owner.plot_tools
        items = {item: trace for trace in tools.traces.get(self.plot, {}).values()
                 for item in (trace.item, getattr(trace.item, "_cyclara_bar", None)) if item is not None}
        match = nearest_plot_point(self.plot, scene, items, max_pixels=18)
        if match is None:
            return None
        item, point = match
        target = item.getViewBox()
        x = target.mapSceneToView(point).x()
        cycle = round(10 ** x if target.state["logMode"][0] else x)
        if cycle not in self.cycles:
            return None
        trace = items[item]
        index = self.cycles[cycle]
        if self.primary == "capacity":
            from .views import capacity_unit

            unit = capacity_unit(self.owner.rec.run.settings)
            quantities = (("charge", "Charge capacity", unit), ("discharge", "Discharge capacity", unit),
                          ("secondary", "Coulombic efficiency", "%"))
        else:
            quantities = (("charge", "Charge potential", "V"), ("discharge", "Discharge potential", "V"),
                          ("secondary", "Voltage hysteresis", "V"))
        readings = [f"{label} {values[index]:.5g} {unit}" for key, label, unit in quantities
                    if np.isfinite((values := self.values[key])[index])]
        return " · ".join((self.owner.rec.label, f"Cycle {cycle}",
                           tools.options(trace).label or trace.label, *readings))
