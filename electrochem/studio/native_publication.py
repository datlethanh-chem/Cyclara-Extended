"""Reuse the comparison formatter for customised single-dataset figures."""
from dataclasses import replace

import numpy as np

from ..cycling import capacity_basis
from ..composition import ProfileAxes
from .comparison import ComparisonSettings, Member, collect
from .plot_edit import AxisOptions, orient_differential
from .strip import compress


def comparison_appearance(appearance, kind):
    if kind == "differential":
        appearance = orient_differential(appearance, "horizontal")
    return appearance.model_copy(deep=True)


GROUPS = {
    "potential_capacity": ("profiles",),
    "dqde": ("differential",),
    "capacity_efficiency": ("capacity", "efficiency"),
    "average_voltage": ("average_voltage", "hysteresis"),
    "overview_time": ("voltage_time", "current_time"),
    "summary": ("profiles", "capacity", "differential", "average_voltage", "efficiency", "hysteresis"),
}


def native_differential(data, units, orientation="vertical"):
    magnitude = max((float(np.nanmax(np.abs(trace.y))) for trace in data.series), default=1.) or 1.
    divisor = magnitude if units == "au" else 1.
    series = tuple(replace(trace, y=trace.y / divisor) for trace in data.series)
    return oriented_differential(replace(data, series=series, y_unit="a.u." if units == "au" else data.y_unit,
                                         native_differential=True), orientation)


def oriented_differential(data, orientation):
    if data.appearance.potential_axis == orientation:
        return data
    series = tuple(replace(trace, x=trace.y, y=trace.x) for trace in data.series)
    return replace(data, series=series, x_quantity=data.y_quantity, y_quantity=data.x_quantity,
                   x_unit=data.y_unit, y_unit=data.x_unit,
                   appearance=orient_differential(data.appearance, orientation))


def single_settings(rec, cycles, kind, axes):
    run = rec.valid_run()
    settings = ComparisonSettings({rec.dataset_id: Member(cycles=compress(cycles) or "1")},
                                  plot=kind, normalization=capacity_basis(run.settings) if run else "absolute",
                                  profile_axes=axes if kind == "profiles" else ProfileAxes())
    app = rec.plot_appearance.get(settings.appearance_key)
    if app is not None:
        settings.appearance[settings.appearance_key] = comparison_appearance(app, kind)
    return settings


def single_panels(run, options, name):
    from .publication import GridOptions, Page

    rec = options.studio_plot_record
    borrowed = replace(rec, run=run, composition=options.composition)
    panels = []
    for kind in GROUPS[name]:
        if kind == "efficiency" and name != "summary" and not options.show_ce:
            continue
        settings = single_settings(borrowed, run.selected, kind, options.profile_axes or ProfileAxes())
        if kind in {"profiles", "differential"} and not run.selected:
            settings.members[borrowed.dataset_id].cycles = ""
        data = collect([borrowed], settings)
        if kind in {"capacity", "efficiency", "average_voltage", "hysteresis"}:
            # Match the same complete-cycle rows used by the native publication builders.
            cycles = [c.cycle for c in run.an.cycles if c.complete and
                      (kind in {"capacity", "efficiency"} or
                       c.average_charge_voltage_V is not None and c.average_discharge_voltage_V is not None)]
            traces = []
            for trace in data.series:
                keep = np.isin(trace.x, cycles)
                traces.append(replace(trace, x=trace.x[keep], y=trace.y[keep], point_numbers=trace.point_numbers[keep],
                                      excluded=trace.excluded[keep]))
            data = replace(data, series=tuple(trace for trace in traces if np.isfinite(trace.y).any()))
        if kind == "differential":
            initial = rec.plot_appearance.get("differential")
            data = native_differential(data, options.dqde_units, initial.potential_axis if initial else "vertical")
            if initial is not None:
                data = replace(data, appearance=initial)
        if kind in {"efficiency", "hysteresis"} and panels:
            primary = (1 if kind == "efficiency" else 3) if name == "summary" else 0
            right = panels[primary].appearance.right
            if right != AxisOptions():
                data = replace(data, appearance=data.appearance.model_copy(update={"y": right}))
        if kind == "efficiency" and options.ce_range == "full":
            app = data.appearance
            if app.y.low is None:
                data = replace(data, appearance=app.model_copy(update={"y": app.y.model_copy(update={"low": 0., "high": 100.})}))
        panels.append(data)
    labels = ("(a)", "(b)", "(c)", "(d)", "(b)", "(d)") if name == "summary" else ()
    return Page(tuple(panels), labels=labels, grid=GridOptions(rows=2, columns=2) if name == "summary" else None,
                dual_ce=name == "capacity_efficiency" and options.show_ce)


def figure_builders(run, options, native):
    rec = options.studio_plot_record
    if rec is None or not (rec.plot_appearance or rec.plot_masks):
        return native
    axes = options.profile_axes or ProfileAxes()
    base_options = replace(options, studio_plot_record=replace(rec, plot_appearance={}))
    profile = f"profiles:{axes.mode}" if axes.mode != "capacity" else "profiles"

    def render(name, build):
        before = single_panels(run, base_options, name)
        edited = single_panels(run, options, name)
        return apply_overrides(build(), before, edited)

    for name, kinds in GROUPS.items():
        if name in native and (rec.plot_masks or
                               any((profile if k == "profiles" else k) in rec.plot_appearance for k in kinds)):
            build = native[name]
            native[name] = lambda name=name, build=build: render(name, build)
    return native


def axis_visibility(ax, axis, options, side):
    """Apply only explicit visibility overrides to a Matplotlib axis."""
    axis.label.set_visible(axis.label.get_visible() if options.show_title is None else options.show_title)
    for part, value, which in (("label", options.show_labels, "both"), ("", options.show_major, "major"),
                               ("", options.show_minor, "minor")):
        if value is not None:
            axis.set_tick_params(which=which, **{part + side: value})
    if options.show_spine is not None and side in ax.spines:
        ax.spines[side].set_visible(options.show_spine)


def _axis_delta(ax, dimension, source, edited):
    from matplotlib.ticker import AutoLocator, AutoMinorLocator, FormatStrFormatter, FuncFormatter, MultipleLocator, ScalarFormatter
    from ..scientific_text import decorate, mpl_text

    changes = {key for key in type(edited).model_fields if getattr(source, key) != getattr(edited, key)}
    if not changes:
        return
    axis = getattr(ax, f"{dimension}axis")
    side = axis.get_label_position()
    if "logarithmic" in changes:
        getattr(ax, f"set_{dimension}scale")("log" if edited.logarithmic else "linear")
    if {"low", "high", "range_mode"} & changes:
        if edited.low is None:
            current = getattr(ax, f"get_{dimension}lim")()
            getattr(ax, f"set_{dimension}lim")(*current, auto=True)
            ax.autoscale_view()
        else:
            getattr(ax, f"set_{dimension}lim")(*sorted((edited.low, edited.high), reverse=edited.reversed))
    if "interval" in changes and not edited.logarithmic:
        axis.set_major_locator(MultipleLocator(edited.interval) if edited.interval is not None else AutoLocator())
    if {"minor", "minor_interval"} & changes:
        axis.set_minor_locator(MultipleLocator(edited.minor_interval) if edited.minor_interval else AutoMinorLocator())
        axis.set_tick_params(which="minor", **{side: edited.minor})
    if "width" in changes:
        ax.spines[side].set_linewidth(edited.width)
    if "line_color" in changes and edited.line_color:
        ax.spines[side].set_color(edited.line_color)
        axis.set_tick_params(which="both", color=edited.line_color)
    if "reversed" in changes:
        axis.set_inverted(edited.reversed)
    if {"minor_length", "minor_width"} & changes:
        axis.set_tick_params(which="minor", length=edited.minor_length or edited.length * .35,
                             width=edited.minor_width or edited.width)
    if touches := changes & {"width", "length", "direction"}:
        axis.set_tick_params(which="major", **{key: getattr(edited, key) for key in touches})
    if {"scientific", "precision", "tick_labels"} & changes and not edited.logarithmic:
        if edited.scientific:
            formatter = ScalarFormatter(useMathText=True)
            formatter.set_powerlimits((0, 0))
        else:
            formatter = ScalarFormatter() if edited.precision is None else FormatStrFormatter(f"%.{edited.precision}f")
        axis.set_major_formatter(formatter)
    if "tick_labels" in changes:
        labels = {float(key): mpl_text(text) for key, text in edited.tick_labels.items()}
        previous = axis.get_major_formatter()
        previous.set_locs(axis.get_majorticklocs())
        axis.set_major_formatter(FuncFormatter(lambda value, pos: labels.get(value, previous(value, pos))))
    if "label" in changes:
        decorate(axis.label, edited.label)
    if "text_style" in changes:
        decorate(axis.label, **edited.text_style.model_dump())
    if "tick_style" in changes:
        for label in axis.get_ticklabels(which="both"):
            decorate(label, **edited.tick_style.model_dump())
    axis_visibility(ax, axis, edited, side)


def secondary_delta(top, before, edited):
    """Limit the ticks on the converted ruler without shifting its alignment."""
    if before == edited:
        return
    # Initialize the transform before setting locators. SecondaryAxis normally
    # sets it on the first draw, which would then replace the custom locator.
    top.apply_aspect()
    _axis_delta(top, "x", before, edited.model_copy(update={"low": before.low, "high": before.high,
                                                           "reversed": before.reversed,
                                                           "logarithmic": before.logarithmic}))
    if edited.low is not None or edited.logarithmic:
        from matplotlib.ticker import Locator, LogFormatterSciNotation, LogLocator

        class LimitedTicks(Locator):
            def __init__(self, base):
                self.base = base

            def __call__(self):
                view_low, view_high = sorted(self.axis.get_view_interval())
                lo, hi = (view_low, view_high) if edited.low is None else (
                    max(view_low, edited.low), min(view_high, edited.high))
                if hi < lo or (edited.logarithmic and hi <= 0):
                    return []
                values = self.base.tick_values(max(lo, hi / 1e12), hi) if edited.logarithmic else self.base()
                return [value for value in values if np.nextafter(lo, -np.inf) <= value <= np.nextafter(hi, np.inf)]

        major = LogLocator() if edited.logarithmic else top.xaxis.get_major_locator()
        major.set_axis(top.xaxis)
        top.xaxis.set_major_locator(LimitedTicks(major))
        if edited.logarithmic:
            top.xaxis.set_major_formatter(LogFormatterSciNotation())
        else:
            top.xaxis.set_minor_locator(LimitedTicks(top.xaxis.get_minor_locator()))


def _transpose_axes(ax, orientation):
    from copy import copy

    xlim, ylim = ax.get_xlim(), ax.get_ylim()
    xlabel, ylabel = ax.get_xlabel(), ax.get_ylabel()
    xaxis, yaxis = ax.xaxis, ax.yaxis
    xticks, yticks = [tuple(copy(getattr(axis, f"get_{name}")()) for name in
                           ("major_locator", "minor_locator", "major_formatter")) for axis in (xaxis, yaxis)]
    xscale, yscale = ax.get_xscale(), ax.get_yscale()
    for axis, scale, ticks in ((xaxis, yscale, yticks), (yaxis, xscale, xticks)):
        if axis.get_scale() != scale:
            (ax.set_xscale if axis is xaxis else ax.set_yscale)(scale)
        axis.set_major_locator(ticks[0])
        axis.set_minor_locator(ticks[1])
        axis.set_major_formatter(ticks[2])
    ax.set_xlabel(ylabel)
    ax.set_ylabel(xlabel)
    for zero in [line for line in ax.lines if line.get_gid() == "zero"]:
        (ax.axhline if orientation == "horizontal" else ax.axvline)(
            0, color=zero.get_color(), linewidth=zero.get_linewidth(), zorder=zero.get_zorder(), gid="zero")
        zero.remove()
    ax.set_xlim(ylim)
    ax.set_ylim(xlim)


def apply_overrides(fig, base, page):
    """Modify the existing publication artists, leaving all untouched properties alone."""
    from ..scientific_text import decorate
    from .plot_edit import CurveOptions, SYMBOLS, drawing
    from .line_styles import mpl_key, mpl_line

    # A source convention may already attach complete IDs to its lines.
    by_key = {line.get_gid(): line for ax in fig.axes for line in ax.lines if line.get_gid()}
    names = {"color": "color", "width": "linewidth", "line": "linestyle", "size": "markersize",
             "edge_color": "markeredgecolor", "edge_width": "markeredgewidth",
             "opacity": "alpha", "every": "markevery", "visible": "visible"}
    for index, (original, panel) in enumerate(zip(base.panels, page.panels)):
        if index >= len(fig.axes):
            break
        ax = fig.axes[index]
        ax._cyclara_panel = index
        before, after = original.appearance, panel.appearance
        transposed = panel.plot == "differential" and before.potential_axis != after.potential_axis
        new_capacity = (panel.plot == "profiles" and panel.profile_axes.mode == "capacity"
                        and original.x_quantity != panel.x_quantity)
        if transposed:
            _transpose_axes(ax, after.potential_axis)
        for trace in panel.series:
            line = by_key.get(trace.key, by_key.get(trace.key.split("/", 1)[-1]))
            if line is None:
                continue
            line.set_gid(trace.key)
            if transposed or new_capacity or trace.excluded.any():
                line.set_data(trace.x, trace.plotted_y)
            old, new = (app.curves.get(trace.key, CurveOptions()) for app in (before, after))
            edits = {name: getattr(new, key) for key, name in names.items()
                     if getattr(old, key) != getattr(new, key) and getattr(new, key) not in ("", "default")}
            for key, attr in (("width", "linewidth"), ("size", "markersize")):
                if key in new.explicit_sizes and key not in old.explicit_sizes:
                    edits[attr] = getattr(new, key)
            if old.symbol != new.symbol and new.symbol != "default":
                edits["marker"] = SYMBOLS[new.symbol][1]
            if old.filled != new.filled and new.filled is not None:
                edits["markerfacecolor"] = (new.color or line.get_color()) if new.filled else "none"
            if old.draw != new.draw:
                current_line = edits.get("linestyle", mpl_key(line))
                marker = edits.get("marker", line.get_marker())
                shape = next((key for key, value in SYMBOLS.items() if value[1] == marker), "none")
                stroke, shape = drawing(new, current_line, shape)
                edits.update(linestyle=stroke, marker=SYMBOLS[shape][1])
                if new.draw == "column" and new.visible:
                    limits = ax.get_xlim(), ax.get_ylim()
                    offset = {"charge": -.19, "discharge": .19}.get(trace.branch, 0)
                    ax.bar(trace.x + offset, trace.plotted_y, width=.36, color=new.color or line.get_color(),
                           edgecolor=new.edge_color or new.color or line.get_color(), alpha=new.opacity)
                    ax.set_xlim(*limits[0])
                    ax.set_ylim(*limits[1])
            if "linestyle" in edits:
                edits["linestyle"] = mpl_line(edits["linestyle"])
            line.set(**edits)
            if legend := ax.get_legend():
                for sample, text in zip(legend.legend_handles, legend.get_texts()):
                    if text.get_text() == line.get_label():
                        sample.set(**{key: val for key, val in edits.items() if key != "visible"})
                        if old.label != new.label:
                            decorate(text, new.label or line.get_label())
                        break
            if old.label != new.label and new.label:
                line.set_label(new.label)
        for dimension in ("x", "y"):
            source = AxisOptions() if transposed else getattr(before, dimension)
            settings = getattr(after, dimension)
            if transposed and settings.reversed:
                # The swapped limits already carry the reversal.
                source = source.model_copy(update={"reversed": True})
            _axis_delta(ax, dimension, source, settings)
        if new_capacity:
            decorate(ax.xaxis.label, after.x.label or panel.xlabel)
            if after.x.low is not None:
                ax.set_xlim(*sorted((after.x.low, after.x.high), reverse=after.x.reversed))
            elif panel.series:
                lo = min(float(np.nanmin(trace.x)) for trace in panel.series)
                hi = max(float(np.nanmax(trace.x)) for trace in panel.series)
                lower = min(0., lo) if after.capacity_representation == "conventional" else lo
                padding = .05 * (hi - lower or 1.)
                ax.set_xlim(*sorted((lower - padding, hi + padding), reverse=after.x.reversed))
        for top in ax.child_axes:
            if hasattr(top, "xaxis"):
                secondary_delta(top, before.top, after.top)
        if before.frame != after.frame:
            for side in ("top", "right"):
                ax.spines[side].set_visible(after.frame == "full")
        if before.font != after.font or before.font_size != after.font_size:
            from matplotlib.text import Text
            for artist in ax.findobj(Text):
                if (artist.get_gid() or "").startswith("differential-guide:"):
                    continue
                if before.font != after.font and after.font:
                    artist.set_fontfamily(after.font)
                if before.font_size != after.font_size and after.font_size is not None:
                    artist.set_fontsize(after.font_size)
        if original.profile_axes != panel.profile_axes:
            from ..plotting import composition_axes
            for child in ax.child_axes[:]:
                child.remove()
            composition_axes(ax, panel.profile_axes, panel.secondary, panel.xlabel)
        if before.background != after.background:
            ax.set_facecolor(after.background or "white")
        if before.grid != after.grid:
            ax.grid(bool(after.grid))
        if before.title != after.title or before.title_style != after.title_style:
            decorate(ax.title, after.title, **after.title_style.model_dump())
        if before.panel_label != after.panel_label or before.panel_style != after.panel_style:
            decorate(ax._left_title, after.panel_label, **after.panel_style.model_dump())
        legend = ax.get_legend()
        from .plot_edit import legend_groups, shown_legend_groups

        all_groups = {label for label, _ in legend_groups(panel)}
        shown_groups = {label for label, _ in shown_legend_groups(panel)}
        hidden_entries = all_groups - shown_groups
        for label in {f"Cycle {trace.cycle}" for trace in panel.series if trace.cycle is not None}:
            traces = [t for t in panel.series if t.cycle is not None and f"Cycle {t.cycle}" == label]
            if all(not after.curves.get(t.key, CurveOptions()).legend_visible for t in traces):
                hidden_entries.add(label)
        layout_changed = (before.legend_layout != after.legend_layout or bool(hidden_entries)
                          or after.legend_layout != type(after.legend_layout)())
        if layout_changed and legend is not None and after.legend != "hidden":
            from .legend_layout import legend_entries, mpl_legend
            entries = legend_entries(legend)
            # Source plots may already have applied the shared layout. Include
            # every available entry so a hidden entry can be restored in Figures.
            for handle, label in zip(*ax.get_legend_handles_labels()):
                if label not in {key for _, key in entries}:
                    entries.append((handle, label))
            default = {"loc": legend._loc if after.legend == "default" else after.legend,
                       "ncols": legend._ncols}
            title = legend.get_title().get_text() if before.legend_title == after.legend_title else after.legend_title
            legend.remove()
            mpl_legend(ax, [(h, key) for h, key in entries if key not in hidden_entries], after, default, title=title)
        elif legend is not None:
            if before.legend != after.legend:
                legend.set_visible(after.legend != "hidden")
                if after.legend not in {"default", "hidden"}:
                    legend.set_loc(after.legend)
            if before.legend_title != after.legend_title:
                decorate(legend.get_title(), after.legend_title)
            for label in (*legend.get_texts(), legend.get_title()):
                key = getattr(label, "_cyclara_legend_key", label.get_text())
                label._cyclara_legend_key = key
                if before.legend_labels.get(key) != after.legend_labels.get(key):
                    decorate(label, after.legend_labels.get(key, key))
                if before.legend_style != after.legend_style:
                    decorate(label, **after.legend_style.model_dump())
                if before.legend_font_size != after.legend_font_size and after.legend_font_size is not None:
                    label.set_fontsize(after.legend_font_size)
        if transposed or before.annotations != after.annotations:
            for artist in (*ax.texts, *ax.lines, *ax.patches):
                if (artist.get_gid() or "").startswith("annotation:"):
                    artist.remove()
            from .comparison import draw_annotations
            draw_annotations(ax, after.annotations)
        if (labels := getattr(ax, "_cyclara_differential_labels", None)) and (
                transposed or before.differential_guides != after.differential_guides):
            from .. import plotting
            from .differential_guides import draw_guides

            draw_guides(ax, labels, plotting._J.small_pt, after.potential_axis, after.differential_guides)
    return fig
