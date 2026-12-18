"""Interactive views (pyqtgraph).

Every curve is computed with the same functions the publication figures use
(cumulative_charge, capacity_basis, differential.curve), from the analysed
Table, never from a display copy. One selection (cycles and a focused cycle)
drives every view; the focused cycle is drawn on top and thicker, and named in
the readout under each plot, never over the data.

Values that need an answer the researcher has not given are not drawn; the
view's note line says which and why (U01 principle P10).
"""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QPointF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
                               QCheckBox, QDoubleSpinBox, QInputDialog, QMessageBox, QPushButton, QSlider, QSplitter)

from ..reference import reference_text as ref_text
from ..cleaning import retained_time_points, retained_voltage_points
from ..composition import (RELATIVE_CAPACITY, ProfileAxes, capacity_origins, chronology, common_transform,
                           primary_label, profile_coordinates, signed_branch_value)
from .composition_controls import CompositionTopAxis, configure_axes
from ..cycling import CAPACITY_UNITS, capacity_basis as basis_of, cumulative_charge, cycle_capacity
from ..palettes import CUSTOM, DIVERGING, SEQUENTIAL, palette_map
from ..plotting import capacity_basis
from .palette_controls import PaletteCombo
from .plot_edit import PlotAppearance
from . import theme
from .line_styles import qt_pen
from .model import Record, reason_for
from .motion import Motion, animate
from .native_plot_tools import NativePlotTools
from .plot_controls import ReadableCombo
from .plot_cache import differential_curves

pg.setConfigOptions(antialias=True, useOpenGL=False)

SUP_M1 = "⁻¹"
SUP_M2 = "⁻²"


# ------------------------------------------------------------------ labels (plain text for the screen)
def potential_text(tab, s) -> str:
    if s.terminal_voltage:
        return "Cell voltage (V)"
    if s.reference:
        return f"Potential vs. {ref_text(s.reference)} (V)"
    return f"Potential, {tab.labels.get('potential', 'E').split('/')[0]} (V)"


def capacity_text(s) -> str:
    """Axis title from the one basis decision (cycling.capacity_basis), as are all capacity values."""
    return {"specific": f"Specific capacity (mAh g{SUP_M1})", "areal": f"Areal capacity (mAh cm{SUP_M2})",
            "absolute": "Capacity (mAh)"}[basis_of(s)]


def capacity_unit(s) -> str:
    return CAPACITY_UNITS[basis_of(s)]


def what_potential(s) -> tuple[str, str]:
    """('cell voltage', 'V') or ('potential vs. Li⁺/Li', 'E') or ('potential', 'E')."""
    if s.terminal_voltage:
        return "cell voltage", "V"
    if s.reference:
        return f"potential vs. {ref_text(s.reference)}", "E"
    return "potential", "E"


# Axis titles as variants, fullest first: the plot shows the longest one that fits along its axis
# (theme.fit_titles), so a title is shortened, never cut off. The quantity symbol keeps the unit.
CYCLE_TITLES = ("Cycle number", "Cycle")
CE_TITLES = ("Coulombic efficiency (%)", "CE (%)")


def capacity_titles(s) -> tuple:
    unit = CAPACITY_UNITS[basis_of(s)]
    first = capacity_text(s)
    return tuple(dict.fromkeys((first, f"Capacity ({unit})", f"Q ({unit})")))


def potential_titles(tab, s) -> tuple:
    """Still names the reference for as long as there is room for it."""
    if s.terminal_voltage:
        return ("Cell voltage (V)", "Voltage (V)", "V (V)")
    if s.reference:
        r = ref_text(s.reference)
        return (f"Potential vs. {r} (V)", f"E vs. {r} (V)", "E (V)")
    return (potential_text(tab, s), "E (V)")


def average_titles(s) -> tuple:
    what, sym = what_potential(s)
    out = [f"Average {what} (V)"]
    if s.reference and not s.terminal_voltage:
        out.append(f"Mean {sym} vs. {ref_text(s.reference)} (V)")
    out.append(f"Mean {sym} (V)")
    return tuple(out)



NO_CYCLES = ("Cycles appear once you say which current direction charges the cell. "
             "Until then the Timeline and Data views show every recorded row.")
NO_DQDE = ("None of the shown cycles has a dQ/d{sym} curve: every branch is interrupted or paused partway, "
           "crosses incompatible acquisition steps, has too few usable voltage–capacity pairs, or spans too few bins. The cycle "
           "notes name the interrupted and paused branches.")


def no_curve_why(run, cycle, direction) -> str:
    """Why that branch has no dQ/dE curve, in a few words: the conditions of differential.curve."""
    pair = next((p for p in run.seg.pairs if p.index == cycle), None)
    br = (pair.charge if direction == "charge" else pair.discharge) if pair is not None else None
    if br is not None and getattr(br, "curve_breaks", 0):
        return "interrupted"
    if br is not None and getattr(br, "pauses", 0):
        return "paused partway"
    from ..differential import LinearInterpolation, sorted_xy_interruption
    if br is not None and isinstance(run.interpolation, LinearInterpolation) and not run.interpolation.conservative:
        valid = np.isfinite(run.tab.e[br.rows])
        if run.tab.mode is not None:
            valid &= ~np.isin(run.tab.mode[br.rows], (2, 3))
        if reason := sorted_xy_interruption(run.tab, run.seg, br, np.flatnonzero(valid)):
            return reason.lower()
        return "too few usable voltage–capacity pairs or too narrow a voltage range"
    if br is not None and any(br.start <= row <= br.end for row in run.tab.excluded_voltage_rows):
        return "insufficient unambiguous voltage support after cleaning"
    return "too few points or too narrow a range outside constant-voltage stages"


def withheld_note(run, withheld, sym="E", shown=6) -> str:
    """The branches of the shown cycles that have no dQ/dE curve (Run.dqde_and_withheld) and why, for a note."""
    if not withheld:
        return ""
    keys = sorted(withheld, key=lambda x: (x[0], x[1] != "charge"))
    items = [f"cycle {c} {d} ({no_curve_why(run, c, d)})" for c, d in keys[:shown]]
    more = f" and {len(keys) - shown} more" if len(keys) > shown else ""
    return f"No dQ/d{sym} curve for {', '.join(items)}{more}."


def fmt(v, d=4):
    return "n/a" if v is None or not np.isfinite(v) else f"{v:.{d}g}"


# ------------------------------------------------------------------ base

class View(QWidget):
    """A view with a note line above and a readout line below its plots."""
    focusRequested = Signal(int)
    detachRequested = Signal(str)
    publicationRequested = Signal(str)
    plotAppearanceChanged = Signal()
    title = ""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rec: Record | None = None
        self.selected: list[int] = []
        self.focus: int | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setProperty("role", "withheld")
        self.note.hide()
        lay.addWidget(self.note)
        self.body = QWidget()
        lay.addWidget(self.body, 1)
        self.empty = QLabel("")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setProperty("role", "secondary")
        self.empty.setMinimumHeight(120)
        self.empty.hide()
        lay.addWidget(self.empty, 1)
        self.readout = QLabel(" ")
        self.readout.setProperty("role", "muted")
        self.readout.setFont(theme.font(8.5, tabular=True))
        lay.addWidget(self.readout)
        self.plots: list[pg.PlotWidget] = []
        self.plot_sources = {}
        self.plot_tools = NativePlotTools(self)
        from .plot_interaction import PlotInteraction
        self.interaction = PlotInteraction(self)
        self.interaction.changed.connect(lambda: self.readout.setVisible(self.interaction.mode == "inspect"))
        self._points: list = []            # (plot, x, y, label) for the readout
        self._drawn: list = []             # (item, x, y) for the first-reveal animation

    def new_plot(self, xlabel=None, ylabel=None, cycles_x=False, source=None) -> pg.PlotWidget:
        w = pg.PlotWidget(axisItems=theme.plain_axes(integer_bottom=cycles_x))
        self.interaction.register(w)
        w.setFocusPolicy(Qt.ClickFocus)       # not a Tab stop: Tab goes from the questions to the cycle list
        w.setMinimumHeight(120)
        theme.style_plot(w, xlabel=xlabel, ylabel=ylabel)
        w.scene().sigMouseMoved.connect(lambda pos, w=w: self._hover(w, pos))
        w.setAccessibleName(self.title or "plot")
        self.plots.append(w)
        self.plot_sources[w] = source
        self.plot_tools.install(w)
        return w

    def set_empty(self, text: str | None):
        """Replace the plots by a sentence saying what is missing, instead of empty axes."""
        self.empty.setText(text or "")
        self.empty.setVisible(bool(text))
        self.body.setVisible(not text)

    def set_note(self, lines):
        lines = [x for x in lines if x]
        self.note.setText("  ".join(lines))
        self.note.setVisible(bool(lines))

    def show_record(self, rec, selected, focus):
        self.rec, self.selected, self.focus = rec, list(selected), focus
        self.plot_tools.traces.clear()
        self.redraw()
        self.plot_tools.refresh()

    def set_selection(self, selected, focus):
        self.selected, self.focus = list(selected), focus
        self.plot_tools.traces.clear()
        self.redraw()
        self.plot_tools.refresh()

    def colors(self) -> dict:
        """Selected cycles take the ramp; a focused cycle outside the selection (browsing with the keyboard
        or the table) is drawn as a preview in the selection colour, dashed, and is not exported."""
        sel = sorted(self.selected)
        cols = {c: col for c, col in zip(sel, theme.ramp(len(sel)))}
        if self.focus is not None and self.focus not in cols:
            cols[self.focus] = QColor(theme.tokens().selection)
        return cols

    def drawn(self) -> list:
        """Cycles to draw, the focused one last so it sits on top."""
        cyc = list(dict.fromkeys(list(self.selected) + ([self.focus] if self.focus is not None else [])))
        return sorted(cyc, key=lambda c: (c == self.focus, c))

    def preview(self, c) -> bool:
        return c == self.focus and c not in self.selected

    def keep(self, item, x, y, *, plot=None, kind=None, cycle=None, branch="", color=None, label=None):
        self._drawn.append((item, np.asarray(x), np.asarray(y)))
        if kind is not None:
            self.track(plot, item, x, y, kind, cycle, branch, color, label)
        return item

    def track(self, plot, item, x, y, kind, cycle=None, branch="", color=None, label=None):
        if self.rec is not None:
            label = label or " · ".join(filter(None, (self.rec.label, f"cycle {cycle}" if cycle else "", branch)))
            self.plot_tools.register(plot, item, np.asarray(x), np.asarray(y), kind, cycle, branch,
                                     color or self.rec.display_color, label)
        return item

    def reveal(self):
        """Trace the curves in once, the first time a file's results are shown. Never on later redraws."""
        items = [d for d in self._drawn if d[1].size > 1]
        if not items or not Motion.moving() or (self.rec and self.rec.plot_appearance):
            return
        boxes = [w.getPlotItem().getViewBox() for w in self.plots]
        for vb in boxes:
            vb.disableAutoRange()              # hold the final range so nothing jumps while the data grow

        def step(v):
            for it, x, y in items:
                n = max(2, int(len(x) * v))
                it.setData(x[:n], y[:n])

        def done():
            for it, x, y in items:
                it.setData(x, y)
        animate(self, Motion.ms(700), step, done)

    def redraw(self):
        pass

    def restyle(self):
        for w in self.plots:
            theme.style_plot(w)
        self.redraw()
        self.plot_tools.refresh()

    def fit(self):
        for w in self.plots:
            w.getPlotItem().enableAutoRange()

    # nearest measured point under the cursor, in screen distance
    def _hover(self, w, pos):
        if self.interaction.mode != "inspect":
            return
        if inspect := getattr(w, "_cyclara_inspect", None):
            self.readout.setText(inspect(pos) or " ")
            return
        pi = w.getPlotItem()
        vb = pi.getViewBox()
        if not vb.sceneBoundingRect().contains(pos):
            return
        p = vb.mapSceneToView(pos)
        px, py = vb.viewPixelSize()
        best, best_d = None, 18.0 ** 2
        for plot, x, y, label in self._points:
            if plot is not w or x.size == 0:
                continue
            d = ((x - p.x()) / px) ** 2 + ((y - p.y()) / py) ** 2
            k = int(np.nanargmin(d)) if np.isfinite(d).any() else None
            if k is not None and d[k] < best_d:
                best_d, best = d[k], (label, x[k], y[k], k)
        if best:
            label, xv, yv, k = best
            self.readout.setText(label(k) if callable(label) else f"{label}: {fmt(xv)}, {fmt(yv)}")
        else:
            self.readout.setText(" ")


def _legend(plot, t):
    """The plot's legend (created once; pyqtgraph keeps one per plot), in the current theme's colours."""
    lg = plot.getPlotItem().addLegend(offset=(-10, 10))
    lg.setLabelTextColor(t.secondary)
    lg.setLabelTextSize(f"{8.5 * theme.scale():.1f}pt")
    return lg


def _pen(color, width=1.4, style=Qt.SolidLine):
    return pg.mkPen(color, width=width, style=style, cosmetic=True, capStyle=Qt.RoundCap, joinStyle=Qt.RoundJoin)


# ------------------------------------------------------------------ potential vs capacity

class ProfilesView(View):
    compositionRequested = Signal()
    profileAxesRequested = Signal()
    title = "Voltage profiles"

    def __init__(self, parent=None, compact=False):
        super().__init__(parent)
        self.compact = compact
        lay = QVBoxLayout(self.body); lay.setContentsMargins(0, 0, 0, 0)
        if not compact:
            controls = QHBoxLayout()
            for label, action in (("Composition parameters…", self.compositionRequested),
                                  ("Horizontal axes…", self.profileAxesRequested)):
                button = QPushButton(label)
                button.clicked.connect(action)
                controls.addWidget(button)
            controls.addStretch()
            lay.addLayout(controls)
        self.plot = self.new_plot()
        if not compact:
            self.plot.getPlotItem().setAxisItems({"top": CompositionTopAxis()})
        lay.addWidget(self.plot)

    def redraw(self):
        pi = self.plot.getPlotItem()
        pi.clear()
        self._points = []
        self._drawn = []
        rec = self.rec
        if not rec or not rec.run:
            self.set_note([])
            return
        run, s, tab = rec.run, rec.run.settings, rec.run.tab
        self.set_empty(None if run.seg.pairs else NO_CYCLES)
        notes = []
        if s.charge is None:
            notes.append("Branches are paired by current sign only until the charging direction is stated.")
        if not s.energy_allowed:
            notes.append("The potential axis is named from the file column until you say what it measures.")
        axes = ProfileAxes() if self.compact else rec.profile_axes
        material = rec.composition
        converted = axes.mode != "capacity"
        order = self.drawn()
        entries = chronology(tab, run.seg, s, material, order) if converted and material and rec.current else {}
        transforms, unavailable = [], False
        title = primary_label(axes.mode, material.label if material else "Apparent alkali content x")
        pairs = {p.index: p for p in run.seg.pairs}
        cols = self.colors()
        unit = capacity_unit(s)
        relative = not self.compact and not converted and self.plot_tools.appearance("profiles").capacity_representation == "relative"
        origins = {}
        if relative:
            last = max((br.index for c in order if c in pairs for br in (pairs[c].charge, pairs[c].discharge)
                        if br is not None), default=None)
            if last is not None:
                origins = capacity_origins(tab, run.seg, s, last)
        for c in order:
            p = pairs.get(c)
            if p is None:
                continue
            for br in (p.charge, p.discharge):
                if br is None:
                    continue
                if converted:
                    entry = entries.get(br.index)
                    if entry is None:
                        unavailable = True
                        continue
                    signed, content = profile_coordinates(tab, run.seg, s, br, entry)
                    q = signed if axes.mode == "capacity_bottom" else content
                    transforms.append(entry[0])
                    unavailable |= entry[3] < len(q)
                else:
                    q = capacity_basis(cumulative_charge(tab, run.seg, br, s.use_instrument_dq), s)
                    if relative:
                        q = capacity_basis(origins[br.index], s) + signed_branch_value(br.direction, q)
                q, e, _ = retained_voltage_points(tab, run.seg, q, br)
                focus = c == self.focus
                item = pg.PlotDataItem(q, e, pen=_pen(cols[c], 2.6 if focus else 1.3,
                                                      Qt.DashLine if self.preview(c) else Qt.SolidLine), connect="finite")
                item.setZValue(10 if focus else 1)
                pi.addItem(self.keep(item, q, e, plot=self.plot, kind="profiles", cycle=c,
                                     branch=br.direction, color=cols[c]))
                d = br.direction
                self._points.append((self.plot, q, e,
                                     lambda k, c=c, d=d, q=q, e=e: f"Cycle {c}, {d}: "
                                     f"{q[k]:.4g} {title if converted else unit} at {e[k]:.4f} V"))
        pi.enableAutoRange()
        secondary = common_transform(transforms) if axes.mode not in {"capacity", "composition"} else None
        if unavailable:
            notes.append("Composition needs material parameters, active mass and a valid charge anchor. Interrupted history is withheld.")
        if transforms and axes.mode not in {"capacity", "composition"} and secondary is None:
            notes.append("Different composition anchors prevent a shared top axis.")
        xlabel = title if converted else ((f"{RELATIVE_CAPACITY} ({unit})", "Q − Q₀") if relative else capacity_titles(s))
        theme.style_plot(self.plot, xlabel=xlabel, ylabel=potential_titles(tab, s))
        if not self.compact:
            pi.getAxis("bottom").tick_precision = None
            pi.getAxis("bottom").setTickSpacing()
            configure_axes(self.plot, axes, secondary, title=title)
        self.set_note(notes if not self.compact else [])


# ------------------------------------------------------------------ capacity and efficiency

class CapacityView(View):
    title = "Capacity and efficiency"

    def __init__(self, parent=None, compact=False):
        super().__init__(parent)
        self.compact = compact
        lay = QVBoxLayout(self.body); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(2)
        if not compact:
            from .trend_plot import TrendPlot
            self.flexible = TrendPlot(self, lay, "capacity", "efficiency", ('Show capacity', 'Charge', 'Discharge', 'Show coulombic efficiency'))
            self.top = self.flexible.plot
            return
        self.top = self.new_plot(cycles_x=True)
        self.bottom = self.new_plot(cycles_x=True)
        self.bottom.setXLink(self.top)
        # the lower plot also carries the cycle axis: in a small panel equal heights leave it a usable plot area
        lay.addWidget(self.top, 1 if compact else 3)
        lay.addWidget(self.bottom, 1 if compact else 2)
        for w in (self.top, self.bottom):
            w.scene().sigMouseClicked.connect(lambda ev, w=w: self._click(w, ev))

    def _click(self, w, ev):
        if ev.button() != Qt.LeftButton:
            return
        if not self.rec or not self.rec.run:
            return
        vb = w.getPlotItem().getViewBox()
        if vb.sceneBoundingRect().contains(ev.scenePos()):
            c = int(round(vb.mapSceneToView(ev.scenePos()).x()))
            if c in self.rec.available_cycles():
                self.focusRequested.emit(c)

    def redraw(self):
        if not self.compact:
            self.flexible.redraw()
            return
        for w in (self.top, self.bottom):
            w.getPlotItem().clear()
        self._points = []
        self._drawn = []
        rec = self.rec
        if not rec or not rec.run:
            return
        s, an = rec.run.settings, rec.run.an
        rows = [c for c in an.cycles if c.complete]
        both = any(c.charge_branch is not None and c.discharge_branch is not None for c in an.cycles)
        self.set_empty(None if rows else (NO_CYCLES if s.charge is None else
                                          "No cycle is complete: a branch of each pair reaches the end of the file or "
                                          "has an unsupported interval (the Cycles table says which)." if both else
                                          "No cycle has both a charge and a discharge."))
        theme.style_plot(self.top, xlabel=None, ylabel=capacity_titles(s))
        theme.style_plot(self.bottom, xlabel=CYCLE_TITLES, ylabel=CE_TITLES)
        t = theme.tokens()
        n = np.array([c.cycle for c in rows], float)

        def get(c, side):                     # the same basis as the axis title (review finding r01)
            v = cycle_capacity(c, side, s)
            return np.nan if v is None else v
        qd = np.array([get(c, "discharge") for c in rows], float)
        qc = np.array([get(c, "charge") for c in rows], float)
        ce = np.array([np.nan if c.coulombic_efficiency_pct is None else c.coulombic_efficiency_pct for c in rows], float)
        notes = []
        if not rows:
            r = reason_for("discharge_capacity_mAh", rec.answers, rec.run) or "no complete charge and discharge pair"
            notes.append(f"Capacity per cycle is withheld: {r}.")
        if rows and not np.isfinite(ce).any():
            notes.append(f"Coulombic efficiency is withheld: {reason_for('coulombic_efficiency_pct', rec.answers, rec.run) or 'not defined'}.")
        self.set_note(notes if not self.compact else [])
        if not rows:
            return
        base = QColor(t.secondary)
        size = 6 if len(n) <= 150 else 4
        if not self.compact:
            _legend(self.top, t)
        capacity_items = {}
        for branch, y, fill in (("charge", qc, None), ("discharge", qd, base)):
            point = pg.PlotDataItem(n, y, pen=None, symbol="o", symbolSize=size,
                                    symbolPen=pg.mkPen(base, width=1.1), symbolBrush=fill)
            capacity_items[branch] = point
            self.top.addItem(self.keep(point, n, y, plot=self.top, kind="capacity", branch=branch, color=base,
                                       label=f"{branch.capitalize()} · {rec.label}"))
        if np.isfinite(ce).any():
            point = pg.PlotDataItem(n, ce, pen=None, symbol="t1", symbolSize=size + 1, symbolBrush=t.ink)
            self.bottom.addItem(self.keep(point, n, ce, plot=self.bottom, kind="efficiency",
                                          color=t.ink, label=f"Coulombic efficiency · {rec.label}"))
        cols = self.colors()
        idx = {int(c): k for k, c in enumerate(n)}
        highlighted = []
        for c, col in cols.items():
            if c in idx:
                k = idx[c]
                ring = pg.mkPen(t.selection, width=2.0) if c == self.focus else pg.mkPen(col, width=1.0)
                marker = pg.ScatterPlotItem([n[k]], [qd[k]], symbol="o", size=size + 5, pen=ring,
                                           brush=pg.mkBrush(col))
                self.top.addItem(marker)
                highlighted.append(marker)
        capacity_items["discharge"]._cyclara_companions = highlighted
        if self.focus in idx:
            for w in (self.top, self.bottom):
                w.addItem(pg.InfiniteLine(self.focus, angle=90, pen=pg.mkPen(t.selection, width=1, style=Qt.DashLine)))
        unit = capacity_unit(s)

        def lab(k):
            return (f"Cycle {int(n[k])}: discharge {fmt(qd[k])} {unit}, charge {fmt(qc[k])} {unit}, "
                    f"CE {fmt(ce[k], 5)} %")
        self._points += [(self.top, n, qd, lab), (self.top, n, qc, lab), (self.bottom, n, ce, lab)]
        for w in (self.top, self.bottom):
            w.getPlotItem().enableAutoRange()


# ------------------------------------------------------------------ differential capacity

class DifferentialView(View):
    processingRequested = Signal()
    title = "Differential capacity"

    def __init__(self, parent=None, compact=False):
        super().__init__(parent)
        self.compact = compact
        lay = QVBoxLayout(self.body); lay.setContentsMargins(0, 0, 0, 0)
        if not compact:
            processing = QPushButton("dQ/dV processing…")
            processing.clicked.connect(self.processingRequested)
            lay.addWidget(processing, alignment=Qt.AlignLeft)
        self.plot = self.new_plot(source="differential")
        lay.addWidget(self.plot)
        self.guide_labels = ()
        if not compact:
            from .differential_guide_controls import PlotGuides
            self.guides = PlotGuides(self.plot)

    def redraw(self):
        pi = self.plot.getPlotItem()
        pi.clear()
        self._points = []
        self._drawn = []
        self.guide_labels = ()
        self.refresh_guides()
        rec = self.rec
        if not rec or not rec.run:
            return
        run, s, tab = rec.run, rec.run.settings, rec.run.tab
        sym = "V" if s.terminal_voltage else "E"
        unit = f"{capacity_unit(s)} V{SUP_M1}"
        if not run.seg.pairs:
            self.set_note([])
            self.set_empty(NO_CYCLES)
            return
        self.set_empty(None)
        horizontal = self.plot_tools.appearance("differential").potential_axis == "horizontal"
        derivative = f"dQ/d{sym} ({unit})", f"dQ/d{sym}"
        potential = potential_titles(tab, s)
        x_title, y_title = (potential, derivative) if horizontal else (derivative, potential)
        theme.style_plot(self.plot, xlabel=x_title, ylabel=y_title)
        t = theme.tokens()
        pi.addItem(pg.InfiniteLine(0, angle=0 if horizontal else 90, pen=pg.mkPen(t.line_strong, width=1)))
        cols = self.colors()
        order = self.drawn()
        curves, withheld = differential_curves(run, order)
        if withheld and not curves:
            self.set_note([])                        # no note of an earlier selection above the sentence
            self.set_empty(NO_DQDE.format(sym=sym))
            return
        for c, cv in curves:
            x, y = (cv.voltage_V, cv.dqdv) if horizontal else (cv.dqdv, cv.voltage_V)
            focus = c == self.focus
            item = pg.PlotDataItem(x, y, pen=_pen(cols.get(c, t.muted), 2.4 if focus else 1.2,
                                                                   Qt.DashLine if self.preview(c) else Qt.SolidLine), connect="finite")
            item.setZValue(10 if focus else 1)
            if cv.reconstructed is not None and cv.reconstructed.any():
                idx = cv.reconstructed
                marker = pi.plot(x[idx], y[idx], pen=None, symbol="o", symbolSize=6,
                                 symbolBrush=None, symbolPen=cols.get(c, t.muted))
                item._cyclara_companions = [marker]
            pi.addItem(self.keep(item, x, y, plot=self.plot, kind="differential", cycle=c,
                                 branch=cv.direction, color=cols.get(c, t.muted)))
            self._points.append((self.plot, x, y,
                                 lambda k, c=c, cv=cv: f"Cycle {c}, {cv.direction}: dQ/d{sym} {cv.dqdv[k]:.4g} {unit} "
                                                       f"at {cv.voltage_V[k]:.4f} V ({cv.bin_mV:g} mV bins)"))
        origin = any(cv.origin_style for _, cv in curves)
        grid_description = ("Uniform Q(V) grid per branch" if origin else f"Capacity interpolated on a {run.dqde_mv:g} mV grid")
        diagnostics = list(dict.fromkeys(reason for _, cv in curves for reason in cv.diagnostics))
        reviewed = [(c, cv) for c, cv in curves if cv.eligible_voltage_rows]
        if reviewed:
            details = [f"Cycle {c} {cv.direction}: {reason}" for c, cv in reviewed for reason in cv.diagnostics]
            self.note.setToolTip("\n".join(details))
            diagnostics = []
            if details:
                exclusions = sum(point.excluded for _, cv in reviewed for point in cv.voltage_noise)
                if getattr(run.interpolation, "auto_clean", False):
                    diagnostics.append(f"{exclusions} automatic ICA exclusions across the displayed branches.")
                diagnostics.append("Hover for processing details. Open Processing preview to review points.")
        else:
            self.note.setToolTip("")
        self.set_note([] if self.compact else
                      [f"{grid_description}; constant-voltage stages excluded; "
                       + ("open circles mark reconstructed bins. Gaps indicate insufficient support."
                          if run.interpolation is not None else
                          "discharge below zero, charge above zero." if horizontal else "discharge left, charge right."),
                       *diagnostics, withheld_note(run, withheld, sym)])
        self.note.setProperty("role", "muted"); self.note.style().unpolish(self.note); self.note.style().polish(self.note)
        pi.enableAutoRange()
        if curves and not self.compact:
            from .differential_guides import branch_labels
            self.guide_labels = branch_labels([curve for _, curve in curves])
            self.refresh_guides()

    def refresh_guides(self):
        if self.compact:
            return
        if not self.rec or not self.guide_labels:
            self.guides.update((), None, None)
            return
        record = self.rec
        self.guides.update(self.guide_labels, self.plot_tools.appearance("differential"),
                           lambda key, note: self._move_guide(key, note) if self.rec is record else None)

    def _move_guide(self, key, note):
        from .differential_guides import transpose

        appearance = self.plot_tools.appearance("differential")
        if appearance.potential_axis == "horizontal":
            note = transpose(note)
        self.plot_tools.save("differential", differential_guides=appearance.differential_guides | {key: note})

    def edit_guides(self):
        from .differential_guide_controls import GuideDialog
        from PySide6.QtWidgets import QDialog

        if dialog := self.findChild(QDialog, "differential-guide-properties"):
            dialog.raise_()
            dialog.activateWindow()
            return
        record = self.rec

        def state():
            return (self.plot_tools.appearance("differential"), self.guide_labels) if self.rec is record and self.guide_labels else None

        dialog = GuideDialog(self, state, lambda guides: self.plot_tools.save("differential", differential_guides=guides),
                             self.plotAppearanceChanged)
        dialog.setObjectName("differential-guide-properties")
        dialog.show()


# ------------------------------------------------------------------ average voltage

class VoltageView(View):
    configurationChanged = Signal()
    polarisationResultsChanged = Signal(list)
    originRequested = Signal()
    title = "Average voltage"

    def __init__(self, parent=None, compact=False):
        super().__init__(parent)
        self.compact = compact
        lay = QVBoxLayout(self.body); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(2)
        if not compact:
            from .polarisation_controls import PolarisationControls
            from .trend_plot import TrendPlot

            self.polarisation = PolarisationControls(self, lay)
            legacy = QVBoxLayout(self.polarisation.legacy)
            legacy.setContentsMargins(0, 0, 0, 0)
            self.flexible = TrendPlot(self, legacy, "average_voltage", "hysteresis", ('Show average potential', 'Charge', 'Discharge', 'Show voltage hysteresis'))
            self.top = self.flexible.plot
            return
        self.top = self.new_plot(cycles_x=True)
        self.bottom = self.new_plot(cycles_x=True)
        self.bottom.setXLink(self.top)
        lay.addWidget(self.top, 1 if compact else 3)
        lay.addWidget(self.bottom, 1 if compact else 2)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.compact:
            self.polarisation.update_results()

    def redraw(self):
        if not self.compact:
            if not self.polarisation.refresh():
                self.flexible.redraw()
                if message := self.empty.text():
                    self.set_empty(None)
                    self.set_note([message])
            return
        for w in (self.top, self.bottom):
            w.getPlotItem().clear()
        self._points = []
        self._drawn = []
        rec = self.rec
        if not rec or not rec.run:
            return
        s, an, tab = rec.run.settings, rec.run.an, rec.run.tab
        what, sym = what_potential(s)          # names the reference, as every other potential axis does
        theme.style_plot(self.top, ylabel=average_titles(s))
        theme.style_plot(self.bottom, xlabel=CYCLE_TITLES, ylabel=(f"Hysteresis, Δ{sym} (V)", f"Δ{sym} (V)"))
        rows = [c for c in an.cycles if c.complete and c.average_charge_voltage_V is not None
                and c.average_discharge_voltage_V is not None]
        if not rows:
            why = reason_for('average_charge_voltage_V', rec.answers, rec.run) or "no complete cycle"
            self.set_empty(NO_CYCLES if s.charge is None else f"Average voltages are withheld: {why}.")
            self.set_note([])
            return
        self.set_empty(None)
        self.set_note([])
        t = theme.tokens()
        n = np.array([c.cycle for c in rows], float)
        vc = np.array([c.average_charge_voltage_V for c in rows]); vd = np.array([c.average_discharge_voltage_V for c in rows])
        # the cycle's own hysteresis: withheld (nan) for a pair with a step that ended at once (cycling.degenerate)
        hy = np.array([np.nan if c.average_voltage_hysteresis_V is None else c.average_voltage_hysteresis_V
                       for c in rows], float)
        ok = np.isfinite(hy)
        size = 6 if len(n) <= 150 else 4
        if not self.compact:
            _legend(self.top, t)
        for plot, x, y, kind, branch, color, label in (
            (self.top, n, vc, "average_voltage", "charge", "#A8507F" if t.name == "light" else "#E59AC5", "Charge"),
            (self.top, n, vd, "average_voltage", "discharge", "#0072B2" if t.name == "light" else "#56B4E9", "Discharge"),
            (self.bottom, n[ok], hy[ok], "hysteresis", "", t.ink, "Hysteresis"),
        ):
            point = pg.PlotDataItem(x, y, pen=None, symbol="t1" if branch == "charge" else "t" if branch else "s",
                                    symbolSize=size, symbolBrush=color)
            plot.addItem(self.keep(point, x, y, plot=plot, kind=kind, branch=branch, color=color,
                                   label=f"{label} · {rec.label}"))
        if self.focus is not None:
            for w in (self.top, self.bottom):
                w.addItem(pg.InfiniteLine(self.focus, angle=90, pen=pg.mkPen(t.selection, width=1, style=Qt.DashLine)))

        def lab(k):
            return (f"Cycle {int(n[k])}: average charge {vc[k]:.4f} V, discharge {vd[k]:.4f} V, "
                    + (f"hysteresis {hy[k]:.4f} V" if ok[k] else "hysteresis withheld (a step that ended at once)"))

        def lab_ok(k):
            return lab(int(np.flatnonzero(ok)[k]))

        self._points += [(self.top, n, vc, lab), (self.top, n, vd, lab), (self.bottom, n[ok], hy[ok], lab_ok)]
        for w in (self.top, self.bottom):
            w.getPlotItem().enableAutoRange()


# ------------------------------------------------------------------ timeline

class TimelineView(View):
    title = "Timeline"

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self.body); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(2)
        self.top = self.new_plot()
        self.bottom = self.new_plot()
        self.bottom.setXLink(self.top)
        lay.addWidget(self.top, 1)
        lay.addWidget(self.bottom, 1)
        for w in (self.top, self.bottom):
            w.scene().sigMouseClicked.connect(lambda ev, w=w: self._click(w, ev))
        self._spans = []

    def _click(self, w, ev):
        if ev.button() != Qt.LeftButton:
            return
        vb = w.getPlotItem().getViewBox()
        if not vb.sceneBoundingRect().contains(ev.scenePos()):
            return
        th = vb.mapSceneToView(ev.scenePos()).x()
        for c, a, b in self._spans:
            if a <= th <= b:
                self.focusRequested.emit(c)
                return

    def redraw(self):
        for w in (self.top, self.bottom):
            w.getPlotItem().clear()
        self._points = []
        self._spans = []
        rec = self.rec
        if not rec or not rec.loaded:
            return
        tab = rec.run.tab if rec.run else rec.loaded.tab          # the potential column the analysis uses
        s = rec.run.settings if rec.run else None
        t = theme.tokens()
        th = tab.t / 3600.0
        theme.style_plot(self.top, ylabel=potential_titles(tab, s) if s else ("Potential (V)", "E (V)"))
        theme.style_plot(self.bottom, xlabel=("Time (h)", "t (h)"), ylabel=("Current (mA)", "I (mA)"))
        big = tab.n > 100_000
        for w, y, col in ((self.top, tab.e, "#0072B2" if t.name == "light" else "#56B4E9"),
                          (self.bottom, tab.i * 1e3 if tab.i is not None else None, "#D55E00" if t.name == "light" else "#FF8A3D")):
            if y is None:
                continue
            x = th
            if w is self.top and rec.run is not None:
                x, y, _ = retained_voltage_points(tab, rec.run.seg, th)
            elif rec.run is not None and tab.source_rows is not None:
                x, y, _ = retained_time_points(rec.run.seg, th, y)
            item = pg.PlotDataItem(x, y, pen=_pen(col, 1.0))
            kind = "voltage_time" if w is self.top else "current_time"
            label = f"{rec.label} · {'Potential' if w is self.top else 'Current'}"
            w.addItem(self.track(w, item, x, y, kind, color=col, label=label))
            if big and not (tab.excluded_voltage_rows and w is self.top):
                # after addItem: pyqtgraph 0.14 looks up the item's view while the scene adopts it, before the
                # ViewBox is its parent, and clip-to-view then asks the PlotWidget for autoRangeEnabled (an
                # AttributeError on every large file). Time is monotonic, so peak downsampling is valid.
                item.setDownsampling(auto=True, method="peak")
                item.setClipToView(True)
        self.bottom.addItem(pg.InfiniteLine(0, angle=0, pen=pg.mkPen(t.line_strong, width=1)))
        if rec.run:
            pairs = {p.index: p for p in rec.run.seg.pairs}
            cols = self.colors()
            for c in sorted(set(self.selected) | ({self.focus} if self.focus else set())):
                p = pairs.get(c)
                if p is None:
                    continue
                brs = [b for b in (p.charge, p.discharge) if b is not None]
                a = float(tab.t[brs[0].start] / 3600.0)
                b = float(tab.t[brs[-1].rows][-1] / 3600.0)
                self._spans.append((c, a, b))
                col = QColor(cols.get(c, QColor(t.muted)))
                col.setAlphaF(0.16)
                for w in (self.top, self.bottom):
                    reg = pg.LinearRegionItem((a, b), movable=False, brush=pg.mkBrush(col),
                                              pen=pg.mkPen(t.selection, width=1.5) if c == self.focus else pg.mkPen(None))
                    reg.setZValue(-10)
                    w.addItem(reg)
        if tab.e is not None:
            self._points.append((self.top, th, tab.e, lambda k: f"t = {th[k]:.4f} h, row {k + 1}: {tab.e[k]:.4f} V, "
                                                              f"{tab.i[k] * 1e3:.5g} mA"))
        if tab.i is not None:
            self._points.append((self.bottom, th, tab.i * 1e3, lambda k: f"t = {th[k]:.4f} h, row {k + 1}: {tab.i[k] * 1e3:.5g} mA, "
                                                                       f"{tab.e[k]:.4f} V"))
        self.set_note(["Click a shaded stretch to focus its cycle. Every recorded row is drawn."
                       + (" Display decimation keeps each chunk's minimum and maximum." if big else "")])
        self.note.setProperty("role", "muted"); self.note.style().unpolish(self.note); self.note.style().polish(self.note)
        for w in (self.top, self.bottom):
            w.getPlotItem().enableAutoRange()


# ------------------------------------------------------------------ overview (2 x 2)

class OverviewView(View):
    """The four cycling panels at a glance, arranged for the room there is.

    2 x 2 where each row of panels gets a readable height; one row of four on a short, wide area;
    on a short, narrow one, the two main panels (profiles, capacity and efficiency), since
    dQ/dE and average voltage have their own views one click away."""
    title = "Overview"
    ROW_MIN = 250            # a panel row below this height cannot show a stacked pair legibly
    COL_MIN = 200            # nor a panel narrower than this
    ASPECT = 1.4             # when both arrangements fit, the one whose panels are nearest this width/height

    def __init__(self, parent=None):
        super().__init__(parent)
        grid = QGridLayout(self.body); grid.setContentsMargins(0, 0, 0, 0); grid.setSpacing(10)
        self.grid = grid
        self.children_views = [ProfilesView(compact=True), CapacityView(compact=True),
                               DifferentialView(compact=True), VoltageView(compact=True)]
        for k, v in enumerate(self.children_views):
            v.focusRequested.connect(self.focusRequested)
            for w in v.plots:
                w.setMinimumHeight(56)       # the overview decides the arrangement; the panels may be small
            grid.addWidget(v, k // 2, k % 2)
        self.shape = "grid"
        self.body.installEventFilter(self)           # the panels' room changes with the note line, not only the view
        self.readout.hide()
        self.raw = TimelineView()                    # what the file holds, before cycles exist
        self.layout().insertWidget(2, self.raw, 1)
        self.raw.hide()

    def show_record(self, rec, selected, focus):
        self.rec = rec
        no_cycles = bool(rec and rec.loaded and (rec.run is None or not rec.run.seg.pairs))
        self.body.setVisible(not no_cycles)
        self.raw.setVisible(no_cycles)
        if no_cycles:
            self.raw.show_record(rec, [], None)
            self.set_note(["The recorded potential and current. Say which current direction charges the cell "
                           "to pair the branches into cycles; the four cycling panels then replace this view."])
            self.note.setProperty("role", "secondary"); self.note.style().unpolish(self.note); self.note.style().polish(self.note)
            return
        self.note.setProperty("role", "withheld"); self.note.style().unpolish(self.note); self.note.style().polish(self.note)
        for v in self.children_views:
            v.show_record(rec, selected, focus)
        notes = []
        if rec and rec.run:
            s = rec.run.settings
            if s.charge is None:
                notes.append("Efficiency, retention and paired capacities are withheld until the charging direction is stated.")
            if not s.energy_allowed:
                notes.append("Average voltage and energy are withheld until you say what the potential column measures.")
        self.set_note(notes)

    def set_selection(self, selected, focus):
        for v in self.children_views:
            v.set_selection(selected, focus)

    def eventFilter(self, obj, e):
        if obj is self.body and e.type() == QEvent.Resize:
            self.arrange(e.size())
        return False

    def arrange(self, size=None):
        w, h = (size.width(), size.height()) if size is not None else (self.body.width(), self.body.height())
        if w <= 0 or h <= 0:
            return
        grid_ok, row_ok = h >= 2 * self.ROW_MIN + 10, w >= 4 * self.COL_MIN + 30
        if grid_ok and row_ok:
            import math                  # aspect ratios compare as ratios: distance in log space
            shape = min(("grid", (w / 2) / (h / 2)), ("row", (w / 4) / h),
                        key=lambda s: abs(math.log(s[1] / self.ASPECT)))[0]
        else:
            shape = "grid" if grid_ok else "row" if row_ok else "pair"
        if shape == self.shape:
            return
        self.shape = shape
        g = self.grid
        places = {"grid": [(0, 0), (0, 1), (1, 0), (1, 1)], "row": [(0, 0), (0, 1), (0, 2), (0, 3)],
                  "pair": [(0, 0), (0, 1), None, None]}[shape]
        for v in self.children_views:
            g.removeWidget(v)
        for v, place in zip(self.children_views, places):
            if place is None:
                v.hide()
            else:
                g.addWidget(v, *place)
                v.show()
        cols = {"grid": 2, "row": 4, "pair": 2}[shape]
        for c in range(4):
            g.setColumnStretch(c, 1 if c < cols else 0)
        for r in range(2):
            g.setRowStretch(r, 1 if (r == 0 or shape == "grid") else 0)

    def reveal(self):
        for v in self.children_views:
            if v.isVisible():
                v.reveal()

    def restyle(self):
        for v in self.children_views:
            v.restyle()
        self.raw.restyle()

    def fit(self):
        for v in self.children_views + [self.raw]:
            v.fit()


# ------------------------------------------------------------------ any column

class DataView(View):
    title = "Data"
    COLUMNS = [("Time (h)", lambda t: t.t / 3600.0), ("Time (s)", lambda t: t.t),
               ("Potential (V)", lambda t: t.e), ("Current (mA)", lambda t: None if t.i is None else t.i * 1e3),
               ("Step (Ns)", lambda t: t.ns), ("Mode", lambda t: t.mode), ("Cycle number (file)", lambda t: t.cycle),
               ("Instrument charge (mAh)", lambda t: None if t.q_instrument is None else t.q_instrument / 3.6),
               ("Temperature (°C)", lambda t: t.temperature), ("Row", lambda t: np.arange(1, t.n + 1, dtype=float))]

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self.body); lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.x = QComboBox(); self.y = QComboBox()
        for c in (self.x, self.y):
            c.setMinimumWidth(170)
            c.currentIndexChanged.connect(self.redraw)
        lx, ly = QLabel("Horizontal"), QLabel("Vertical")
        lx.setBuddy(self.x); ly.setBuddy(self.y)
        bar.addWidget(lx); bar.addWidget(self.x); bar.addSpacing(12); bar.addWidget(ly); bar.addWidget(self.y)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.plot = self.new_plot()
        lay.addWidget(self.plot, 1)

    def show_record(self, rec, selected, focus):
        self.rec, self.selected, self.focus = rec, list(selected), focus
        tab = (rec.run.tab if rec.run else rec.loaded.tab) if rec and rec.loaded else None
        for combo, default in ((self.x, "Time (h)"), (self.y, "Potential (V)")):
            keep = combo.currentText() or default
            combo.blockSignals(True)
            combo.clear()
            if tab is not None:
                for name, fn in self.COLUMNS:
                    if fn(tab) is not None:
                        combo.addItem(name)
            combo.setCurrentText(keep if combo.findText(keep) >= 0 else default)
            combo.blockSignals(False)
        self.redraw()

    def redraw(self):
        pi = self.plot.getPlotItem()
        pi.clear()
        self._points = []
        rec = self.rec
        if not rec or not rec.loaded:
            return
        tab = rec.run.tab if rec.run else rec.loaded.tab
        f = dict(self.COLUMNS)
        xn, yn = self.x.currentText(), self.y.currentText()
        if xn not in f or yn not in f:
            return
        x, y = f[xn](tab), f[yn](tab)
        if x is None or y is None:
            return
        theme.style_plot(self.plot, xlabel=xn, ylabel=yn)
        t = theme.tokens()
        item = pg.PlotDataItem(x, y, pen=_pen("#0072B2" if t.name == "light" else "#56B4E9", 1.0))
        pi.addItem(item)
        if tab.n > 100_000 and not tab.excluded_voltage_rows and np.all(np.diff(x) >= 0):          # after addItem: see TimelineView.redraw
            item.setDownsampling(auto=True, method="peak"); item.setClipToView(True)
        self._points.append((self.plot, np.asarray(x, float), np.asarray(y, float),
                             lambda k: f"row {k + 1}: {xn} {x[k]:.6g}, {yn} {y[k]:.6g}"))
        self.set_note(["Applied voltage exclusions leave gaps. Use Data Cleaning to view the original measurements."
                       if tab.excluded_voltage_rows else
                       "Columns as recorded, read from the analysed table. Nothing here is recalculated."])
        self.note.setProperty("role", "muted"); self.note.style().unpolish(self.note); self.note.style().polish(self.note)
        pi.enableAutoRange()


# ------------------------------------------------------------------ dQ/dE evolution over cycles

class EvolutionView(View):
    """dQ/dE against potential for every cycle: a colour map (potential across, cycle up, |dQ/dE| as colour) or
    a waterfall of the selected cycles, offset one above the other.

    The map shows differential.evolution_grid of run.dqde_curves(every cycle), the grid figures 6 and 7 and
    dqde_map.csv use; the waterfall draws the selected cycles' own curves, the numbers of dqde_curves.csv.
    Nothing here is recalculated for display: the readout under the cursor gives the stored value."""
    title = "dQ/dV Evolution"
    configurationChanged = Signal()
    peakResultsChanged = Signal(list)
    regionResultsChanged = Signal(list)
    peakSelected = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self.body); lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.mode = ReadableCombo(); self.mode.addItem("Waterfall", "waterfall"); self.mode.addItem("Colour map", "map")
        self.direction = QComboBox(); self.direction.addItem("Charge", "charge"); self.direction.addItem("Discharge", "discharge")
        for label, combo in (("Show", self.mode), ("Branch", self.direction)):
            lab = QLabel(label); lab.setBuddy(combo)
            combo.setAccessibleName(label)
            combo.currentIndexChanged.connect(self.redraw)
            bar.addWidget(lab); bar.addWidget(combo); bar.addSpacing(12)
        self.map_palette = PaletteCombo(self, inherited=True, categories=(SEQUENTIAL, DIVERGING, CUSTOM),
                                        inherit_label="Default map colors")
        self.map_palette.setAccessibleName("Evolution color map")
        self.map_palette.currentIndexChanged.connect(self._map_palette_changed)
        self.edit_map_palette = QPushButton("Edit palette…")
        self.edit_map_palette.clicked.connect(self.map_palette.customize)
        for widget in (self.map_palette, self.edit_map_palette):
            widget.hide()
            bar.addWidget(widget)
        surface = QPushButton("3D surface…")
        surface.clicked.connect(lambda: self.publicationRequested.emit("dqde_surface"))
        bar.addWidget(surface)
        bar.addStretch(1)
        lay.addLayout(bar)
        settings = QHBoxLayout()
        self.stack_options = QWidget()
        self.stack_options.setLayout(settings)
        settings.setContentsMargins(0, 0, 0, 0)
        self.auto_spacing = QCheckBox("Auto spacing")
        self.auto_spacing.setChecked(True)
        self.spacing = QDoubleSpinBox()
        self.spacing.setAccessibleName("Waterfall offset in displayed dQ/dV units")
        self.spacing.setDecimals(6)
        self.spacing.setRange(0., 1e12)
        self.spacing.setValue(1.)
        self.spacing_slider = QSlider(Qt.Horizontal)
        self.spacing_slider.setAccessibleName("Waterfall offset")
        self.spacing_slider.setToolTip("Offset from zero to twice the automatic spacing")
        self.spacing_slider.setRange(0, 200)
        self.spacing_slider.setMaximumWidth(110)
        self.reverse_stack = QCheckBox("Reverse order")
        self.cycle_labels = QCheckBox("Cycle labels")
        self._cycle_labels = {}
        label_button = QPushButton("Edit labels…")
        label_button.clicked.connect(self._edit_cycle_labels)
        bar.insertWidget(bar.count() - 1, label_button)
        self._label_button = label_button
        self.cycle_labels.setChecked(True)
        self.orientation = QComboBox()
        self.orientation.addItem("dQ/dV vertical", False)
        self.orientation.addItem("dQ/dV horizontal", True)
        for widget in (self.auto_spacing, self.spacing, self.spacing_slider, self.reverse_stack,
                       self.cycle_labels, self.orientation):
            settings.addWidget(widget)
        settings.addStretch(1)
        lay.addWidget(self.stack_options)
        self.stack_options.hide()
        self._auto_offset = 1.
        self.spacing_slider.valueChanged.connect(lambda value: self.spacing.setValue(self._auto_offset * value / 100))
        for signal in (self.auto_spacing.toggled, self.spacing.valueChanged, self.reverse_stack.toggled,
                       self.cycle_labels.toggled, self.orientation.currentIndexChanged):
            signal.connect(self._stack_changed)
        self.plot = self.new_plot()
        from .peak_controls import PeakControls
        self.tracking = PeakControls(self)
        lay.addWidget(self.tracking.controls)
        from .region_controls import RegionControls
        self.regions = RegionControls(self)
        lay.addWidget(self.regions.controls)
        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.plot)
        split.addWidget(self.tracking.plot)
        split.addWidget(self.regions.view)
        split.setSizes([600, 420, 420])
        lay.addWidget(split, 1)
        self.plot.scene().sigMouseClicked.connect(self._click)
        self.image = pg.ImageItem()
        self.image.setZValue(-5)
        self.cbar = None
        self.grid = None                   # the filled DqdeGrid on display (map mode)
        self._cache_run = None
        self._curves = []
        self._grids = {}
        self._dirty = False
        self.direction.currentIndexChanged.connect(self._mode_changed)
        self.mode.currentIndexChanged.connect(self._mode_changed)

    def _mode_changed(self, *_):
        if self.rec is not None:
            self.rec.evolution_mode = self.mode.currentData()
            self.rec.evolution_branch = self.direction.currentData()
        self.configurationChanged.emit()

    def show_record(self, rec, selected, focus):
        if rec is not self.rec:
            self.tracking.selection = None
            self.tracking.pick.setChecked(False)
            self.tracking._cache_key = None
            self.peakResultsChanged.emit([])
            self.regions._key = None
            self.regionResultsChanged.emit([])
        if rec is not None:
            with QSignalBlocker(self.map_palette):
                self.map_palette.select(rec.plot_appearance.get("dqde_map", PlotAppearance()).map_palette)
            with QSignalBlocker(self.mode), QSignalBlocker(self.direction):
                self.mode.setCurrentIndex(self.mode.findData(rec.evolution_mode))
                self.direction.setCurrentIndex(self.direction.findData(rec.evolution_branch))
        super().show_record(rec, selected, focus)

    def peak_settings(self):
        return self.tracking.settings()

    def region_settings(self):
        return self.regions.settings()

    def _refresh_secondary(self):
        self.tracking.refresh()
        self.regions.refresh()

    def _unavailable_evolution(self, message):
        self.set_empty(message)
        self.body.show()
        self.plot.hide()
        self._show_cbar(False)
        self._refresh_secondary()

    def _edit_cycle_labels(self):
        initial = "\n".join(f"{cycle}={label}" for cycle, label in self._cycle_labels.items())
        text, accepted = QInputDialog.getMultiLineText(self, "Waterfall cycle labels", "One cycle=label per line", initial)
        if accepted:
            try:
                labels = {}
                for line in text.splitlines():
                    if line.strip():
                        cycle, label = line.split("=", 1)
                        labels[str(int(cycle))] = label.strip()
            except ValueError:
                QMessageBox.warning(self, "Check cycle labels", "Enter a cycle number and label on each line, for example 9=After formation.")
                return
            self._cycle_labels = labels
            self._stack_changed()

    def _stack_changed(self, *_):
        if self.mode.currentData() == "waterfall":
            self.redraw()
            self.plot_tools.refresh()
            self.configurationChanged.emit()

    def waterfall_settings(self, *, preview=False):
        from .comparison import ComparisonSettings, Member
        from .plot_edit import CurveOptions, PlotAppearance
        from .strip import compress
        from .waterfall import Waterfall

        rec = self.rec
        run = rec.valid_run() if rec else None
        if run is None:
            return None
        cycles = self.drawn() if preview else self.selected
        branch = self.direction.currentData()
        appearance = rec.plot_appearance.get("waterfall", PlotAppearance())
        colors = self.colors()
        styles = {}
        for cycle in cycles:
            key = self.plot_tools.key(rec, "waterfall", cycle, branch)
            style = appearance.curves.get(key, CurveOptions())
            styles[key] = style.model_copy(update={
                "color": style.color or QColor(colors.get(cycle, theme.tokens().muted)).name(),
                "width": style.width if key in appearance.curves else 2.4 if cycle == self.focus else 1.2,
                "line": "--" if preview and self.preview(cycle) else style.line,
            })
        return ComparisonSettings({rec.dataset_id: Member(cycles=compress(sorted(set(cycles))))},
                                  plot="waterfall", normalization=basis_of(run.settings),
                                  appearance={"waterfall": appearance.model_copy(update={"curves": styles})},
                                  waterfall=Waterfall(branch=branch, reverse=self.reverse_stack.isChecked(),
                                                      spacing=None if self.auto_spacing.isChecked() else self.spacing.value(),
                                                      vertical=self.orientation.currentData(), labels=self.cycle_labels.isChecked(),
                                                      cycle_labels=self._cycle_labels.copy()))

    # the data: computed once per analysis, from the run, with the functions the figures use
    def curves_for(self, run):
        if self._cache_run is not run:
            self._cache_run = run
            self._curves = run.dqde_curves(run.all_cycles)
            self._grids = {}
        return self._curves

    def grid_for(self, run, direction):
        from ..differential import evolution_grid
        curves = self.curves_for(run)
        if direction not in self._grids:
            g = evolution_grid(curves, direction)
            self._grids[direction] = g.filled() if g is not None else None
        return self._grids[direction]

    def _map_palette_changed(self, *_):
        if self.rec is None:
            return
        key = self.map_palette.currentData() or ""
        current = self.rec.plot_appearance.get("dqde_map", PlotAppearance())
        self.rec.plot_appearance["dqde_map"] = current.model_copy(update={"map_palette": key})
        self.redraw()
        self.plotAppearanceChanged.emit()

    def _cmap(self):
        import matplotlib.pyplot as plt
        from ..plotting import MAP_CMAP
        cm = palette_map(self.map_palette.currentData() or "") or plt.get_cmap(MAP_CMAP)
        x = np.linspace(0.0, 1.0, cm.N)
        return pg.ColorMap(x, np.rint(cm(x) * 255).astype(np.ubyte))

    def showEvent(self, e):
        super().showEvent(e)
        if self._dirty:
            self.redraw()

    def redraw(self):
        pi = self.plot.getPlotItem()
        self.plot.show()
        pi.clear()
        self._points = []
        self._drawn = []
        self.grid = None
        self.tracking.waterfall = None
        rec = self.rec
        if not rec or not rec.run:
            self.set_note([])
            self._refresh_secondary()
            return
        if rec.valid_run() is None:
            self._refresh_secondary()
        if not self.isVisible() and self._cache_run is not rec.run:
            self._dirty = True                 # every cycle's curve is computed only when the view is shown
            return
        self._dirty = False
        run, s, tab = rec.run, rec.run.settings, rec.run.tab
        if not run.seg.pairs:
            self.set_note([])
            self._unavailable_evolution(NO_CYCLES)
            return
        direction = self.direction.currentData()
        sym = "V" if s.terminal_voltage else "E"
        unit = f"{capacity_unit(s)} V{SUP_M1}"
        t = theme.tokens()
        left = pi.getAxis("left")
        left.setTicks(None)
        pi.getAxis("bottom").setTicks(None)
        self.stack_options.setVisible(self.mode.currentData() == "waterfall")
        self._label_button.setVisible(self.mode.currentData() == "waterfall")
        self.map_palette.setVisible(self.mode.currentData() == "map")
        self.edit_map_palette.setVisible(self.mode.currentData() == "map")
        if self.mode.currentData() == "map":
            g = self.grid_for(run, direction)
            if g is None:
                self.set_note([])
                self._unavailable_evolution(f"No {direction} branch has a dQ/d{sym} curve.")
                return
            self.set_empty(None)
            self.grid = g
            theme.style_plot(self.plot, xlabel=potential_titles(tab, s), ylabel=CYCLE_TITLES)
            pi.showGrid(x=False, y=False)              # no grid lines drawn across the colours
            step = g.bin_mV / 1000.0
            from PySide6.QtCore import QRectF
            from PySide6.QtWidgets import QGraphicsRectItem
            rect = QRectF(float(g.voltage_V[0]) - step / 2, float(g.cycles[0]) - 0.5, len(g.voltage_V) * step, len(g.cycles))
            bg = QGraphicsRectItem(rect)
            from ..plotting import NOT_MEASURED
            bg.setBrush(pg.mkBrush(NOT_MEASURED if t.name == "light" else t.line_strong))
            bg.setPen(pg.mkPen(None))
            bg.setZValue(-10)
            pi.addItem(bg)
            mag = np.abs(g.dqde)
            top = float(np.nanmax(mag)) if np.isfinite(mag).any() else 1.0
            self.image.setImage(mag.T, levels=(0.0, top or 1.0), autoLevels=False)
            self.image.setColorMap(self._cmap())
            self.image.setRect(rect)
            pi.addItem(self.image)
            label = f"|dQ/d{sym}| ({unit})"
            if self.cbar is None:
                self.cbar = pg.ColorBarItem(values=(0.0, top or 1.0), colorMap=self._cmap(), interactive=False,
                                            colorMapMenu=False)
                self.cbar.setImageItem(self.image, insert_in=pi)
            else:
                self.cbar.setLevels((0.0, top or 1.0))
                self.cbar.setColorMap(self._cmap())
                self.cbar.setImageItem(self.image)
            self._style_cbar(label, t)
            self._show_cbar(True)
            if self.focus is not None and g.cycles[0] <= self.focus <= g.cycles[-1]:
                pi.addItem(pg.InfiniteLine(self.focus, angle=0, pen=pg.mkPen(t.selection, width=1, style=Qt.DashLine)))
            self.set_note([f"|dQ/d{sym}| of every cycle on one grid of {g.bin_mV:g} mV nodes (each curve resampled by "
                           "less than one bin); grey where the branch was not measured or has no dQ/d" + sym +
                           " curve (interrupted or paused inside it, as its cycle note says, or too few points or "
                           "too narrow a range outside constant-voltage stages). Peak tables use each branch's own "
                           "grid. The dashed line marks the focused cycle."])
        else:
            self._show_cbar(False)
            from .comparison import collect
            from .plot_edit import curve_presentation
            from .waterfall import tick_labels

            settings = self.waterfall_settings(preview=True)
            data = collect([rec], settings) if settings else None
            if data is None or not data.series:
                self.set_note([])
                self._unavailable_evolution(f"None of the selected cycles has a current {direction} dQ/d{sym} curve.")
                return
            self.set_empty(None)
            theme.style_plot(self.plot, xlabel=data.xlabel, ylabel=data.ylabel)
            config = data.waterfall
            self.spacing.setEnabled(config.spacing is not None)
            self.spacing_slider.setEnabled(config.spacing is not None)
            self._auto_offset = .7 * max(float(np.nanmax(np.abs(trace.raw_differential))) for trace in data.series) or 1.
            with QSignalBlocker(self.spacing), QSignalBlocker(self.spacing_slider):
                if config.spacing is None:
                    self.spacing.setValue(self._auto_offset)
                self.spacing_slider.setValue(round(100 * self.spacing.value() / self._auto_offset))
            self.tracking.waterfall = data
            for trace in data.series:
                opts, color, line, *_ = curve_presentation(data, trace)
                item = pg.PlotDataItem(trace.x, trace.plotted_y, connect="finite",
                                       pen=qt_pen(color, opts.width, line))
                item.setZValue(10 if trace.cycle == self.focus else 1)
                item._peak_trace = trace
                pi.addItem(self.keep(item, trace.x, trace.plotted_y, plot=self.plot, kind="waterfall",
                                     cycle=trace.cycle, branch=trace.branch, color=color, label=trace.legend))
                self._points.append((self.plot, trace.x, trace.plotted_y,
                                     lambda k, t=trace: f"Cycle {t.cycle}, {t.branch}: dQ/d{sym} "
                                                        f"{t.raw_differential[k]:.4g} {unit}, offset {t.offset:.4g}"))
            if ticks := tick_labels(data):
                pi.getAxis("bottom" if config.vertical else "left").setTicks([ticks])
            self.set_note(data.warnings[:2])
        self.note.setProperty("role", "muted"); self.note.style().unpolish(self.note); self.note.style().polish(self.note)
        pi.enableAutoRange()
        self._refresh_secondary()
        self.plot_tools.refresh()

    def _click(self, ev):
        """A click on the map focuses the cycle under it, as a click on the capacity plot does."""
        if self.tracking.pick_waterfall(ev):
            return
        if self.grid is None or self.mode.currentData() != "map" or not self.rec or not self.rec.run:
            return
        vb = self.plot.getPlotItem().getViewBox()
        if vb.sceneBoundingRect().contains(ev.scenePos()):
            c = int(round(vb.mapSceneToView(ev.scenePos()).y()))
            if c in self.rec.available_cycles():
                self.focusRequested.emit(c)

    def _show_cbar(self, on):
        if self.cbar is not None:
            self.cbar.setVisible(on)

    def _style_cbar(self, label, t):
        ax = getattr(self.cbar, "axis", None)
        if ax is None:
            return
        ax.setPen(pg.mkPen(QColor(t.muted), width=1))
        ax.setTextPen(pg.mkPen(QColor(t.secondary)))
        ax.setStyle(tickFont=theme.font(8.5, tabular=True))
        ax.setLabel(label, color=t.secondary)

    def readout_at(self, x, y) -> str:
        """The stored value of the grid node under (potential x, cycle y), in words."""
        g = self.grid
        if g is None or not len(g.cycles):
            return " "
        step = g.bin_mV / 1000.0
        j = int(round((x - float(g.voltage_V[0])) / step))
        k = int(round(y)) - int(g.cycles[0])
        if not (0 <= j < len(g.voltage_V) and 0 <= k < len(g.cycles)):
            return " "
        s = self.rec.run.settings
        sym = "V" if s.terminal_voltage else "E"
        c, v, d = int(g.cycles[k]), float(g.voltage_V[j]), float(g.dqde[k, j])
        if not np.isfinite(g.dqde[k]).any():
            return f"Cycle {c}: no {g.direction} dQ/d{sym} curve"
        if not np.isfinite(d):
            return f"Cycle {c}, {g.direction}: not measured at {v:.4f} V"
        flag = ", includes reconstructed values" if g.reconstructed is not None and g.reconstructed[k, j] else ""
        return (f"Cycle {c}, {g.direction}: dQ/d{sym} {d:.4g} {capacity_unit(s)} V{SUP_M1} at {v:.4f} V "
                f"(grid node, {g.bin_mV:g} mV bins{flag})")

    def _hover(self, w, pos):
        if self.interaction.mode != "inspect":
            return
        if self.mode.currentData() != "map" or self.grid is None:
            return super()._hover(w, pos)
        vb = w.getPlotItem().getViewBox()
        if not vb.sceneBoundingRect().contains(pos):
            return
        p = vb.mapSceneToView(pos)
        self.readout.setText(self.readout_at(p.x(), p.y()))
