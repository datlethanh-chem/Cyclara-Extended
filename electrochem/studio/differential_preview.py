"""Preview retained measurements and the capacity grid used for differentiation."""
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QTabWidget

from ..cycling import cumulative_charge
from ..differential import curve
from ..plotting import capacity_basis
from ..table import with_potential
from . import theme


def add_preview(layout, run, pair, bin_mV, interpolation):
    tabs = QTabWidget()
    qv = pg.PlotWidget(axisItems=theme.plain_axes())
    derivative = pg.PlotWidget(axisItems=theme.plain_axes())
    for graph, name in ((qv, "Voltage–capacity"), (derivative, "Differential capacity")):
        graph.addLegend()
        tabs.addTab(graph, name)
    layout.addWidget(tabs, 1)

    original = with_potential(run.loaded.tab, run.settings.potential_role)
    capacity_unit = derivative_unit = ""
    notes = []
    for branch in (pair.charge, pair.discharge):
        if branch is None:
            continue
        direction = branch.direction.capitalize()
        color = "#0072B2" if branch.direction == "charge" else "#D55E00"
        charge = capacity_basis(cumulative_charge(run.tab, run.seg, branch, run.settings.use_instrument_dq), run.settings)
        for name, source, style in (("Original", original, Qt.DashLine), ("Cleaned", run.tab, Qt.DotLine)):
            qv.plot(source.e[branch.rows], charge, name=f"{direction} · {name}", connect="finite",
                    pen=pg.mkPen(color, style=style))
            data = curve(source, run.seg, run.settings, branch, pair.index, bin_mV)
            if data is not None:
                capacity_unit, derivative_unit = data.capacity_unit, data.basis
                derivative.plot(data.voltage_V, data.dqdv, name=f"{direction} · {name}", connect="finite",
                                pen=pg.mkPen(color, style=style))
        if interpolation is None:
            continue
        data = curve(run.tab, run.seg, run.settings, branch, pair.index, bin_mV, interpolation=interpolation)
        if data is None:
            notes.append(f"{direction}: no usable derivative. Check branch interruptions, retained voltage overlap, "
                         "and whether a compatible stretch spans at least three grid nodes.")
            continue
        capacity_unit, derivative_unit = data.capacity_unit, data.basis
        notes.append(f"{direction}: {len(data.voltage_V)} Q(V) points, {np.count_nonzero(np.isfinite(data.dqdv))} "
                     f"supported derivative points, {data.bin_mV:.4g} mV spacing.")
        notes.extend(f"{direction}: {reason}" for reason in data.diagnostics)
        qv.plot(data.voltage_V, data.grid_capacity(), name=f"{direction} · Interpolated", connect="finite",
                pen=pg.mkPen(color, width=2))
        derivative.plot(data.voltage_V, data.dqdv, name=f"{direction} · Interpolated", connect="finite",
                        pen=pg.mkPen(color, width=2), symbol=np.where(data.reconstructed, "o", None).tolist(),
                        symbolBrush=None, symbolPen=color, symbolSize=6)
    theme.style_plot(qv, xlabel="Potential / voltage (V)", ylabel=f"Capacity ({capacity_unit})" if capacity_unit else "Capacity")
    theme.style_plot(derivative, xlabel="Potential / voltage (V)",
                     ylabel=f"Differential capacity ({derivative_unit})" if derivative_unit else "Differential capacity")
    note = QLabel("Click a legend sample to toggle its curve. Open circles mark derivative points influenced by cleaning-gap reconstruction."
                  + ("\n" + "\n".join(notes) if notes else ""))
    note.setWordWrap(True)
    layout.addWidget(note)
    return tabs
