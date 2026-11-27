"""Shared interactive controls for single-dataset plots."""
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QMenu

from ..scientific_text import qt_text
from . import theme
from .plot_clipboard import xy_columns
from .plot_controls import GENERAL_FIELDS, edit_axis_options, edit_curves, edit_fields, pg_axis_values
from .plot_edit import AxisOptions, CurveOptions, PlotAppearance, SYMBOLS, safe_spacing

PENS = {"-": Qt.SolidLine, "--": Qt.DashLine, "-.": Qt.DashDotLine, ":": Qt.DotLine}


@dataclass
class Trace:
    item: pg.PlotDataItem
    x: np.ndarray
    y: np.ndarray
    kind: str
    cycle: int | None
    branch: str
    color: str
    label: str
    key: str
    defaults: dict
    applied: CurveOptions | None = None


class NativePlotTools:
    def __init__(self, owner):
        self.owner = owner
        self.traces = {}
        self.legend_pending = None
        self.legend_timer = QTimer(owner, singleShot=True)
        self.legend_timer.timeout.connect(self._legend_toggle)

    def install(self, plot):
        plot.scene().sigMouseClicked.connect(lambda event: self._click(plot, event))

    def register(self, plot, item, x, y, kind, cycle, branch, color, label):
        rec = self.owner.rec
        if rec is None:
            return item
        key = self.key(rec, kind, cycle, branch)
        defaults = {name: item.opts.get(name) for name in
                    ("pen", "symbol", "symbolPen", "symbolBrush", "symbolSize")}
        trace = Trace(item, x, y, kind, cycle, branch, QColor(color).name(), label, key, defaults)
        entries = self.traces.setdefault(plot, {})
        entries[key] = trace
        return item

    @staticmethod
    def key(rec, kind, cycle, branch):
        return f"{rec.dataset_id}/{kind}/{cycle or 0}/{branch}"

    def appearance_key(self, kind):
        axes = self.owner.rec.profile_axes
        return f"profiles:{axes.mode}" if kind == "profiles" and axes.mode != "capacity" else kind

    def appearance(self, kind):
        return self.owner.rec.plot_appearance.get(self.appearance_key(kind), PlotAppearance())

    def options(self, trace):
        return self.appearance(trace.kind).curves.get(trace.key, CurveOptions())

    def save(self, kind, **changes):
        self.owner.rec.plot_appearance[self.appearance_key(kind)] = self.appearance(kind).model_copy(update=changes)
        self.refresh()
        self.owner.plotAppearanceChanged.emit()

    def entries(self, plot):
        drawn = plot.getPlotItem().items
        entries = self.traces.get(plot, {})
        stale = [key for key, trace in entries.items() if trace.item not in drawn]
        for key in stale:
            entries.pop(key)
        return list(entries.values())

    def refresh(self):
        if not self.owner.rec or getattr(self.owner, "compact", False):
            return
        for plot in self.owner.plots:
            traces = self.entries(plot)
            if not traces:
                legend = plot.getPlotItem().legend
                if legend is not None:
                    legend.clear()
                continue
            appearance = self.appearance(traces[0].kind)
            for trace in traces:
                self._apply(trace, appearance.curves.get(trace.key))
            self._decorate(plot, traces, appearance)

    def _apply(self, trace, options):
        if trace.applied == options:
            return
        trace.applied = options
        attrs = trace.defaults.copy()
        if options is not None:
            color = QColor(options.color or trace.color)
            color.setAlphaF(options.opacity)
            edge = QColor(options.edge_color or options.color or trace.color)
            edge.setAlphaF(options.opacity)
            default = trace.defaults["pen"]
            line = options.line
            if line == "none":
                attrs["pen"] = None
            elif line != "default" or default is not None:
                style = PENS.get(line, pg.mkPen(default).style() if default is not None else Qt.SolidLine)
                attrs["pen"] = pg.mkPen(color, width=options.width, style=style)
            marker = trace.defaults["symbol"] if options.symbol == "default" else SYMBOLS[options.symbol][0]
            attrs["symbol"] = marker
            if marker and options.every > 1:
                attrs["symbol"] = [marker if i % options.every == 0 else None for i in range(len(trace.x))]
            filled = options.filled if options.filled is not None else trace.branch != "charge"
            attrs.update(symbolPen=pg.mkPen(edge, width=options.edge_width),
                         symbolBrush=color if filled else None, symbolSize=options.size)
        trace.item.setData(trace.x, trace.y, connect="finite", **attrs)
        visible = options is None or options.visible
        trace.item.setVisible(visible)
        for companion in getattr(trace.item, "_cyclara_companions", ()):
            companion.setVisible(visible)

    def _decorate(self, plot, traces, appearance):
        legend = plot.getPlotItem().legend or plot.addLegend(colCount=2)
        legend.setVisible(appearance.legend != "hidden")
        legend.clear()
        legend.setLabelTextColor(theme.tokens().ink)
        legend.setLabelTextSize(f"{appearance.legend_font_size or appearance.font_size or 9}pt")
        legend.setBrush(pg.mkBrush(QColor(appearance.background or theme.tokens().view)))
        right, lower = appearance.legend.endswith("right"), appearance.legend.startswith("lower")
        legend.anchor((int(right), int(lower)), (int(right), int(lower)),
                      (-10 if right else 10, -10 if lower else 10))
        grouped = {}
        for trace in sorted(traces, key=lambda t: self.options(t).legend_order):
            custom = self.options(trace).label
            label = custom or (f"Cycle {trace.cycle}" if trace.cycle else trace.label)
            key = trace.key if custom or not trace.cycle else trace.cycle
            grouped.setdefault(key, (label, []))[1].append(trace)
        for label, group in grouped.values():
            visible = any(t.item.isVisible() for t in group)
            representative = next((t.item for t in group if t.item.isVisible()), group[0].item)
            legend.addItem(representative, qt_text(label))
            for entry in legend.items[-1]:
                entry.setOpacity(1 if visible else .35)
                entry.mouseClickEvent = lambda e, group=group: self._legend_click(e, plot, group)
        if appearance.title or getattr(plot, "_styled_title", False):
            plot.setTitle(qt_text(appearance.title) or None)
            plot._styled_title = bool(appearance.title)
        if appearance.background or getattr(plot, "_styled_background", False):
            plot.setBackground(appearance.background or theme.tokens().view)
            plot._styled_background = bool(appearance.background)
        if appearance.grid is not None:
            plot.showGrid(x=appearance.grid, y=appearance.grid, alpha=.15)
        if appearance.x.logarithmic or appearance.y.logarithmic or getattr(plot, "_custom_log", False):
            plot.setLogMode(x=appearance.x.logarithmic, y=appearance.y.logarithmic)
            plot._custom_log = appearance.x.logarithmic or appearance.y.logarithmic
        for name, direction, options in (("bottom", "x", appearance.x), ("left", "y", appearance.y)):
            if options == AxisOptions() and not appearance.font and appearance.font_size is None:
                continue
            axis = plot.getAxis(name)
            axis.tick_precision = options.precision
            axis.setStyle(tickLength=options.length * (-1 if options.direction == "in" else 1))
            axis.setPen(pg.mkPen(theme.tokens().muted, width=options.width))
            if options.label or appearance.font or appearance.font_size is not None:
                font = {"font-family": appearance.font or theme.FAMILY,
                        "font-size": f"{appearance.font_size or 9}pt"}
                plot.setLabel(name, qt_text(options.label) if options.label else axis.labelText, **font)
            span = plot.viewRange()[0 if direction == "x" else 1]
            step = safe_spacing(options, *sorted(span))
            axis.setTickSpacing(levels=([(step, 0)] + ([(options.minor_interval or step / 2, 0)]
                                                      if options.minor else [])) if step else None)
            if options.low is not None:
                bounds = np.log10([options.low, options.high]) if options.logarithmic else (options.low, options.high)
                (plot.setXRange if direction == "x" else plot.setYRange)(*bounds, padding=0)
        if appearance.frame == "left-bottom":
            plot.getPlotItem().showAxis("right", False)
            if not getattr(plot.getAxis("top"), "mapping", None):
                plot.getPlotItem().showAxis("top", False)

    def _legend_click(self, event, plot, traces):
        event.accept()
        if event.button() == Qt.RightButton:
            self.menu(plot, traces, event.screenPos())
        elif event.button() == Qt.LeftButton:
            if event.double():
                self.legend_timer.stop()
                self.legend_pending = None
                self.isolate(plot, traces)
            else:
                self.legend_pending = (plot, tuple(t.key for t in traces))
                self.legend_timer.start(QApplication.doubleClickInterval())

    def _legend_toggle(self):
        pending, self.legend_pending = self.legend_pending, None
        if pending is not None:
            plot, keys = pending
            traces = [t for t in self.entries(plot) if t.key in keys]
            self.visibility(traces, not any(t.item.isVisible() for t in traces))

    def nearest(self, plot, scene):
        box = plot.getViewBox()
        if not box.sceneBoundingRect().contains(scene):
            return None
        view = box.mapSceneToView(scene)
        dx, dy = map(abs, box.viewPixelSize())
        if not dx or not dy:
            return None
        found, distance = None, 100
        for trace in self.entries(plot):
            if not trace.item.isVisible():
                continue
            xx, yy = trace.item.getData()
            if xx is None or not len(xx):
                continue
            near = (abs(xx - view.x()) <= 10 * dx) & (abs(yy - view.y()) <= 10 * dy)
            if near.any():
                step = np.min(((xx[near] - view.x()) / dx) ** 2 + ((yy[near] - view.y()) / dy) ** 2)
                if step < distance:
                    found, distance = trace, step
        return found

    def _click(self, plot, event):
        if not self.owner.rec or getattr(self.owner, "compact", False):
            return
        if event.button() == Qt.RightButton or event.double():
            for side, key in (("bottom", "x"), ("left", "y"), ("top", "x")):
                axis = plot.getAxis(side)
                if axis.isVisible() and axis.sceneBoundingRect().contains(event.scenePos()):
                    event.accept()
                    self.edit_axis(plot, key)
                    return
        if event.button() == Qt.RightButton:
            trace = self.nearest(plot, event.scenePos())
            event.accept()
            self.menu(plot, [trace] if trace else [], event.screenPos())

    def edit_axis(self, plot, direction):
        traces = self.entries(plot)
        if not traces:
            return
        kind = traces[0].kind
        if direction == "x" and kind == "profiles" and self.owner.rec.profile_axes.mode != "capacity":
            self.owner.profileAxesRequested.emit()
            return
        current = getattr(self.appearance(kind), direction)
        options = edit_axis_options(self.owner, f"{direction.upper()} axis properties", current,
                                    pg_axis_values(plot, direction, current))
        if options is not None:
            self.save(kind, **{direction: options})

    def copy(self, plot, traces):
        if traces:
            text = xy_columns([(t.label, t.x, t.y) for t in traces],
                              plot.getAxis("bottom").labelText or "X",
                              plot.getAxis("left").labelText or "Y")
            QApplication.clipboard().setText(text)

    def edit(self, kind, keys):
        appearance = self.appearance(kind)
        traces = [trace for entries in self.traces.values() for key, trace in entries.items() if key in keys]
        if not traces:
            return
        options = [self.options(trace) for trace in traces]
        effective = [self._effective(trace, style) for trace, style in zip(traces, options)]
        updated = edit_curves(self.owner, "Curve properties", options, effective)
        if updated is not None:
            self.save(kind, curves=appearance.curves | {trace.key: style for trace, style in zip(traces, updated)})

    @staticmethod
    def _effective(trace, style):
        pen = trace.item.opts["pen"]
        pen = pg.mkPen(pen) if pen is not None else None
        marker = trace.defaults["symbol"]
        default_symbol = next((key for key, value in SYMBOLS.items() if value[0] == marker), "none")
        line = next((key for key, value in PENS.items() if pen is not None and value == pen.style()), "none")
        brush = trace.defaults["symbolBrush"]
        filled = brush is not None and pg.mkBrush(brush).style() != Qt.NoBrush
        return style.model_dump() | {"color": style.color or trace.color,
                                     "edge_color": style.edge_color or style.color or trace.color,
                                     "width": pen.widthF() if pen is not None else style.width,
                                     "label": style.label or trace.label or "",
                                     "line": line, "symbol": default_symbol if style.symbol == "default" else style.symbol,
                                     "size": trace.item.opts["symbolSize"] or style.size,
                                     "filled": filled if style.filled is None else style.filled}

    def store(self, kind, keys, options):
        curves = dict(self.appearance(kind).curves)
        for key in keys:
            if options is None:
                curves.pop(key, None)
            else:
                existing = curves.get(key, CurveOptions())
                curves[key] = options if len(keys) == 1 else options.model_copy(update={"label": existing.label})
        self.save(kind, curves=curves)

    def paste(self, kind, keys):
        try:
            options = CurveOptions.model_validate_json(QApplication.clipboard().text())
        except ValueError:
            self.owner.readout.setText("The clipboard does not contain Cyclara curve appearance.")
            return
        self.store(kind, keys, options)

    def visibility(self, traces, visible):
        if traces:
            curves = dict(self.appearance(traces[0].kind).curves)
            for trace in traces:
                curves[trace.key] = self.options(trace).model_copy(update={"visible": visible})
            self.save(traces[0].kind, curves=curves)

    def isolate(self, plot, traces):
        keys = {t.key for t in traces}
        entries = self.entries(plot)
        if not entries:
            return
        restore = {t.key for t in entries if t.item.isVisible()} == keys
        curves = dict(self.appearance(entries[0].kind).curves)
        for trace in entries:
            curves[trace.key] = self.options(trace).model_copy(update={"visible": restore or trace.key in keys})
        self.save(entries[0].kind, curves=curves)

    def menu(self, plot, traces, screen):
        menu = QMenu(self.owner)
        entries = self.entries(plot)
        if traces:
            first = traces[0]
            keys = [t.key for t in traces]
            kind = first.kind
            menu.addAction("Curve properties…", lambda: self.edit(kind, keys))
            partner = [t for t in entries if t.cycle is not None and t.cycle == first.cycle]
            if len(partner) > 1:
                menu.addAction("Style both branches…", lambda: self.edit(kind, [t.key for t in partner]))
                menu.addAction("Copy cycle as XY columns", lambda: self.copy(plot, partner))
            menu.addAction("Copy curve as XY columns", lambda: self.copy(plot, traces))
            menu.addAction("Copy curve appearance", lambda: QApplication.clipboard().setText(self.options(first).model_dump_json()))
            menu.addAction("Paste curve appearance", lambda: self.paste(kind, keys))
            menu.addAction("Reset curve appearance", lambda: self.store(kind, keys, None))
            menu.addAction("Isolate curves", lambda: self.isolate(plot, traces))
            menu.addSeparator()
        if entries:
            kind = entries[0].kind
            menu.addAction("Copy all visible curves as XY columns",
                           lambda: self.copy(plot, [t for t in entries if t.item.isVisible()]))
            menu.addAction("Plot appearance…", lambda: self.edit_general(kind))
        menu.addAction("Copy plot image", lambda: QApplication.clipboard().setPixmap(plot.grab()))
        menu.addAction("Pan", lambda: plot.getViewBox().setMouseMode(pg.ViewBox.PanMode))
        menu.addAction("Rectangle zoom", lambda: plot.getViewBox().setMouseMode(pg.ViewBox.RectMode))
        menu.addAction("Fit", plot.enableAutoRange)
        source = entries[0].kind if entries else self.owner.plot_sources.get(plot)
        if source in {"profiles", "differential", "capacity", "efficiency", "average_voltage",
                      "hysteresis", "voltage_time", "current_time"}:
            menu.addAction("Open in Figures", lambda: self.owner.publicationRequested.emit(source))
        menu.addAction("Open in Separate Window", lambda: self.owner.detachRequested.emit(source or ""))
        menu.exec(screen.toPoint() if hasattr(screen, "toPoint") else screen)

    def edit_general(self, kind):
        current = self.appearance(kind)
        result = edit_fields(self.owner, "Plot appearance", GENERAL_FIELDS, current.model_dump(),
                             lambda fields: PlotAppearance.model_validate(current.model_dump() | fields), changed_only=True)
        if result is not None:
            self.owner.rec.plot_appearance[self.appearance_key(kind)] = result
            self.refresh()
            self.owner.plotAppearanceChanged.emit()
