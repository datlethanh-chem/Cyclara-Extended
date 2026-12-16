"""Shared interactive controls for single-dataset plots."""
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QMenu

from . import theme
from .plot_clipboard import xy_columns
from .plot_interaction import nearest_plot_point
from .plot_controls import apply_pg_axis, clicked_axis
from .line_styles import qt_key, qt_pen
from .plot_edit import AxisOptions, CurveOptions, PlotAppearance, SYMBOLS, drawing, safe_spacing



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

    def register(self, plot, item, x, y, kind, cycle, branch, color, label, *, key=None):
        rec = self.owner.rec
        if rec is None:
            return item
        key = key or self.key(rec, kind, cycle, branch)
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
        if kind == "gitt":
            return self.owner.display.appearance_key
        axes = self.owner.rec.profile_axes
        return f"profiles:{axes.mode}" if kind == "profiles" and axes.mode != "capacity" else kind

    def appearance(self, kind):
        if kind == "gitt":
            return self.owner.appearance()
        return self.owner.rec.plot_appearance.get(self.appearance_key(kind), PlotAppearance())

    def options(self, trace):
        return self.appearance(trace.kind).curves.get(trace.key, CurveOptions())

    def save(self, kind, **changes):
        current = self.appearance(kind)
        self.owner.rec.plot_appearance[self.appearance_key(kind)] = current.model_copy(update=changes)
        if changes.get("capacity_representation", current.capacity_representation) != current.capacity_representation:
            self.owner.redraw()
        if hasattr(self.owner, "flexible") and ("curves" in changes or "trend_visibility" in changes):
            self.owner.flexible.redraw()
        if kind == "differential" and "differential_guides" in changes:
            self.owner.refresh_guides()
        self.refresh()
        self.owner.plotAppearanceChanged.emit()

    def entries(self, plot):
        drawn = plot.getPlotItem().items
        if right := getattr(plot, "_trend_right_view", None):
            drawn = [*drawn, *right.addedItems]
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
            appearance = self.appearance(getattr(plot, "_trend_primary_kind", traces[0].kind))
            for trace in traces:
                self._apply(trace, self.options(trace) if trace.key in self.appearance(trace.kind).curves else None)
            self._decorate(plot, traces, appearance)
            from .reference_lines import draw_pg_annotations
            kind = getattr(plot, "_trend_primary_kind", traces[0].kind)
            draw_pg_annotations(plot, appearance, lambda notes, kind=kind: self.save(kind, annotations=notes))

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
            inherited_line = qt_key(pg.mkPen(default) if default is not None else None)
            marker = next((key for key, value in SYMBOLS.items() if trace.defaults["symbol"] == value[0]), "none")
            line, marker = drawing(options, inherited_line if options.line == "default" else options.line,
                                   marker if options.symbol == "default" else options.symbol)
            width = options.width if options.width != CurveOptions().width or "width" in options.explicit_sizes or default is None else pg.mkPen(default).widthF()
            attrs["pen"] = None if line == "none" else qt_pen(color, width, line)
            pg_marker = SYMBOLS[marker][0]
            attrs["symbol"] = ([pg_marker if i % options.every == 0 else None for i in range(len(trace.x))]
                               if pg_marker and options.every > 1 else pg_marker)
            filled = options.filled
            if filled is None:
                brush = trace.defaults["symbolBrush"]
                filled = brush is not None and pg.mkBrush(brush).style() != Qt.NoBrush
            attrs.update(symbolPen=pg.mkPen(edge, width=options.edge_width), symbolBrush=color if filled else None,
                         symbolSize=options.size if options.size != CurveOptions().size or "size" in options.explicit_sizes else trace.defaults["symbolSize"])
        trace.item.setData(trace.x, trace.y, connect="finite", **attrs)
        visible = getattr(trace.item, "_cyclara_enabled", True) and (options is None or options.visible)
        trace.item.setVisible(visible)
        target = getattr(trace.item, "_cyclara_target", None)
        if target is not None:
            if bar := getattr(trace.item, "_cyclara_bar", None):
                target.removeItem(bar)
                trace.item._cyclara_bar = None
            if visible and options is not None and options.draw == "column":
                good = np.isfinite(trace.x) & np.isfinite(trace.y)
                offset = {"charge": -.19, "discharge": .19}.get(trace.branch, 0)
                bar = pg.BarGraphItem(x=trace.x[good] + offset, height=trace.y[good],
                                      width=.36, brush=color, pen=pg.mkPen(edge, width=options.edge_width))
                target.addItem(bar)
                trace.item._cyclara_bar = bar
        for companion in getattr(trace.item, "_cyclara_companions", ()):
            companion.setVisible(visible)

    def _decorate(self, plot, traces, appearance):
        from .plot_properties import apply_legend_text, draw_legend_title, draw_plot_title
        from .legend_item import plot_legend
        legend = plot_legend(plot)
        legend.setVisible(appearance.legend != "hidden")
        legend.clear()
        legend.setLabelTextColor(theme.tokens().ink)
        legend.setLabelTextSize(f"{appearance.legend_font_size or appearance.font_size or 9}pt")
        draw_legend_title(legend, appearance)
        grouped = {}
        for trace in sorted(traces, key=lambda t: self.options(t).legend_order):
            custom = self.options(trace).label
            label = custom or (f"Cycle {trace.cycle}" if trace.cycle else trace.label)
            key = trace.key if custom or not trace.cycle else trace.cycle
            grouped.setdefault(key, (label, []))[1].append(trace)
        for label, group in grouped.values():
            visible = any(t.item.isVisible() for t in group)
            representative = next((t.item for t in group if t.item.isVisible()), group[0].item)
            legend.add_entry(representative, label)
            apply_legend_text(legend, legend.items[-1][1], label, appearance)
            for entry in legend.items[-1]:
                entry.setOpacity(1 if visible else .35)
                entry.mouseClickEvent = lambda e, group=group: self._legend_click(e, plot, group)
        kind = getattr(plot, "_trend_primary_kind", traces[0].kind)
        legend.configure(appearance, lambda value: self.save(kind, legend_layout=value),
                         lambda: self.edit_general(kind, "Legend"))
        draw_plot_title(plot, appearance)
        if appearance.background or getattr(plot, "_styled_background", False):
            plot.setBackground(appearance.background or theme.tokens().view)
            plot._styled_background = bool(appearance.background)
        if appearance.grid is not None:
            plot.showGrid(x=appearance.grid, y=appearance.grid, alpha=.15)
        if appearance.x.logarithmic or appearance.y.logarithmic or getattr(plot, "_custom_log", False):
            plot.setLogMode(x=appearance.x.logarithmic, y=appearance.y.logarithmic)
            plot._custom_log = appearance.x.logarithmic or appearance.y.logarithmic
        for side in ("x", "y", "top", "right"):
            settings = getattr(appearance, side)
            if settings != AxisOptions() or appearance.font or appearance.font_size is not None:
                apply_pg_axis(plot, side, settings, appearance)
        if appearance.frame == "left-bottom":
            plot.getPlotItem().showAxis("right", False)
            if not getattr(plot.getAxis("top"), "mapping", None):
                plot.getPlotItem().showAxis("top", False)

    def _legend_click(self, event, plot, traces):
        event._cyclara_legend = True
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
        traces = {trace.item: trace for trace in self.entries(plot)}
        match = nearest_plot_point(plot, scene, traces, max_pixels=10)
        return traces[match[0]] if match is not None else None

    def _click(self, plot, event):
        if getattr(event, "_cyclara_legend", False):
            return
        if not self.owner.rec or getattr(self.owner, "compact", False):
            return
        if event.button() == Qt.RightButton or event.double():
            key = clicked_axis(plot, event.scenePos())
            if key is not None:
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
        kind = getattr(plot, "_trend_primary_kind", traces[0].kind)
        from .plot_controls import pg_axis_values
        from .plot_properties import edit_axes

        current = self.appearance(kind)
        names = ["x", "y"]
        if getattr(plot.getAxis("top"), "mapping", None) is not None:
            names.append("top")
        if getattr(plot, "_trend_dual", False):
            names.append("right")
        axes = {name: getattr(current, name) for name in names}
        edit_axes(self.owner, axes, {name: pg_axis_values(plot, name, value) for name, value in axes.items()},
                  direction, preview=lambda updates: self.save(kind, **updates),
                  representation=current.capacity_representation if kind == "profiles" and
                  self.owner.rec.profile_axes.mode == "capacity" else None)

    def copy(self, plot, traces):
        if traces:
            if traces[0].kind == "gitt":
                self.owner.copy_xy(traces)
                return
            text = xy_columns([(t.label, t.x, t.y) for t in traces],
                              plot.getAxis("bottom").labelText or "X",
                              plot.getAxis("left").labelText or "Y")
            QApplication.clipboard().setText(text)

    def edit(self, kind, keys):
        from .plot_properties import DataObject, edit_data

        traces = [trace for entries in self.traces.values() for trace in entries.values()
                  if trace.kind == kind or trace.key in keys or hasattr(self.owner, "flexible")]
        options = [self.options(trace) for trace in traces]
        objects = [DataObject(trace.key, self.owner.rec.label, trace.cycle,
                              getattr(getattr(trace.item, "_peak_trace", None), "branch", trace.branch),
                              trace.label or trace.branch or trace.kind, style, self._effective(trace, style),
                              trace.kind in {"capacity", "efficiency", "average_voltage", "hysteresis"})
                   for trace, style in zip(traces, options)]
        original = {target: self.appearance(target) for target in dict.fromkeys(t.kind for t in traces)}
        groups = {g.id: g for appearance in original.values() for g in appearance.graphical_groups}
        linked_targets = {key.rsplit("/", 3)[1] for group in groups.values() for key in group.members}
        original.update({target: self.appearance(target) for target in linked_targets - original.keys()})
        saved_curves = {key: style for app in original.values() for key, style in app.curves.items()}

        def apply(updates, _, graphical_groups):
            for target, app in original.items():
                changed = app.curves | {key: style for key, style in updates.items() if key.rsplit("/", 3)[1] == target}
                retained = [g for g in graphical_groups
                            if any(key.rsplit("/", 3)[1] == target for key in g.members)
                            or not g.members and (target == kind or g.id in {item.id for item in app.graphical_groups})]
                retained += [g for g in app.graphical_groups if g.id not in groups]
                current = self.appearance(target)
                if current.curves != changed or current.graphical_groups != retained:
                    self.save(target, curves=changed, graphical_groups=retained)

        edit_data(self.owner, objects, keys, preview=apply, graphical_groups=list(groups.values()), saved_curves=saved_curves)

    @staticmethod
    def _effective(trace, style):
        pen = trace.item.opts["pen"]
        pen = pg.mkPen(pen) if pen is not None else None
        marker = trace.defaults["symbol"]
        default_symbol = next((key for key, value in SYMBOLS.items() if value[0] == marker), "none")
        line = qt_key(pen)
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

    def set_differential_orientation(self, value):
        from .plot_edit import orient_differential

        current = self.appearance("differential")
        if value != current.potential_axis:
            self.owner.rec.plot_appearance["differential"] = orient_differential(current, value)
            self.owner.redraw()
            self.refresh()
            self.owner.plotAppearanceChanged.emit()

    def menu(self, plot, traces, screen):
        menu = QMenu(self.owner)
        entries = self.entries(plot)
        if entries:
            menu.addAction("Data properties…", lambda: self.edit(entries[0].kind,
                           [t.key for t in traces] if traces else [t.key for t in entries]))
            menu.addAction("Axis properties…", lambda: self.edit_axis(plot, "x"))
        if traces:
            first = traces[0]
            keys = [t.key for t in traces]
            kind = first.kind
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
        if entries:
            from .reference_lines import reference_menu
            kind = getattr(plot, "_trend_primary_kind", entries[0].kind)
            reference_menu(menu, self.owner, plot, lambda: self.appearance(kind),
                           lambda notes: self.save(kind, annotations=notes))
        menu.addAction("Copy plot image", lambda: QApplication.clipboard().setPixmap(plot.grab()))
        menu.addAction("Pan", lambda: self.owner.interaction.toggle("pan"))
        menu.addAction("Rectangle zoom", lambda: self.owner.interaction.toggle("zoom"))
        menu.addAction("Fit", plot.enableAutoRange)
        source = entries[0].kind if entries else self.owner.plot_sources.get(plot)
        if source == "gitt":
            self.owner.pulse_menu(menu)
        if source == "differential":
            if entries and not self.owner.compact:
                menu.addAction("Charge/Discharge annotations…", self.owner.edit_guides)
            orientation = menu.addMenu("Potential axis")
            current = self.appearance(source)
            for value, label in (("vertical", "Vertical"), ("horizontal", "Horizontal")):
                action = orientation.addAction(label, lambda _=False, value=value: self.set_differential_orientation(value))
                action.setCheckable(True)
                action.setChecked(value == current.potential_axis)
        if source in {"profiles", "differential", "waterfall", "peak_tracking", "capacity", "efficiency", "average_voltage",
                      "hysteresis", "voltage_time", "current_time", "gitt"}:
            menu.addAction("Open in Figures", lambda: self.owner.publicationRequested.emit(source))
        menu.addAction("Open in Separate Window", lambda: self.owner.detachRequested.emit(source or ""))
        menu.exec(screen.toPoint() if hasattr(screen, "toPoint") else screen)

    def edit_general(self, kind, tab=None):
        current = self.appearance(kind)
        from .plot_properties import edit_appearance, interactive_appearance
        plot = next((plot for plot in self.owner.plots if any(t.kind == kind for t in self.entries(plot))), None)
        def apply(value):
            self.owner.rec.plot_appearance[self.appearance_key(kind)] = value
            self.refresh()
            self.owner.plotAppearanceChanged.emit()

        legend = plot.getPlotItem().legend if plot else None
        edit_appearance(self.owner, current, effective=interactive_appearance(plot, current) if plot else None,
                        preview=apply, entries=getattr(legend, "entry_names", ()), tab=tab)
