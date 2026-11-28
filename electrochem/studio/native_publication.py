"""Reuse the comparison formatter for customised single-dataset figures."""
from dataclasses import replace

from ..cycling import capacity_basis
from ..composition import ProfileAxes
from .comparison import ComparisonSettings, Member, build_figure, collect
from .strip import compress


def comparison_appearance(appearance, kind):
    # The single-cell derivative has potential on Y; Comparison has it on X.
    if kind != "differential":
        return appearance.model_copy(deep=True)
    annotations = [
        note.model_copy(update={"kind": {"vertical": "horizontal", "horizontal": "vertical"}.get(note.kind, note.kind),
                                "x": note.y, "y": note.x})
        for note in appearance.annotations if note.kind != "x-range"
    ]
    return appearance.model_copy(update={"x": appearance.y, "y": appearance.x, "annotations": annotations}, deep=True)


GROUPS = {
    "potential_capacity": ("profiles",),
    "dqde": ("differential",),
    "capacity_efficiency": ("capacity", "efficiency"),
    "average_voltage": ("average_voltage", "hysteresis"),
    "overview_time": ("voltage_time", "current_time"),
    "summary": ("profiles", "capacity", "differential", "average_voltage"),
}


def native_differential(data, units):
    import numpy as np

    magnitude = max((float(np.nanmax(np.abs(trace.y))) for trace in data.series), default=1.) or 1.
    divisor = magnitude if units == "au" else 1.
    series = tuple(replace(trace, x=trace.y / divisor, y=trace.x) for trace in data.series)
    return replace(data, series=series, x_quantity=data.y_quantity, y_quantity=data.x_quantity,
                   x_unit="a.u." if units == "au" else data.y_unit, y_unit=data.x_unit,
                   appearance=comparison_appearance(data.appearance, "differential"))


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
        if kind == "efficiency" and not options.show_ce:
            continue
        settings = single_settings(borrowed, run.selected, kind, options.profile_axes or ProfileAxes())
        data = collect([borrowed], settings)
        if kind == "differential":
            initial = rec.plot_appearance.get("differential")
            data = native_differential(data, options.dqde_units)
            if initial is not None:
                data = replace(data, appearance=initial)
        if kind == "efficiency" and options.ce_range == "full":
            app = data.appearance
            if app.y.low is None:
                data = replace(data, appearance=app.model_copy(update={"y": app.y.model_copy(update={"low": 0., "high": 100.})}))
        panels.append(data)
    return Page(tuple(panels), grid=GridOptions(rows=2, columns=2) if name == "summary" else None,
                dual_ce=name == "capacity_efficiency" and options.show_ce)


def figure_builders(run, options, native):
    rec = options.studio_plot_record
    axes = options.profile_axes or ProfileAxes()
    groups = {
        "potential_capacity": ("profiles",),
        "dqde": ("differential",),
        "capacity_efficiency": ("capacity", "efficiency"),
        "average_voltage": ("average_voltage", "hysteresis"),
        "overview_time": ("voltage_time", "current_time"),
    }
    if rec is None or not rec.plot_appearance:
        return native

    def data(kind):
        settings = ComparisonSettings({rec.dataset_id: Member(cycles=compress(run.selected) or "1")},
                                      plot=kind, normalization=capacity_basis(run.settings),
                                      profile_axes=axes if kind == "profiles" else ProfileAxes())
        app = rec.plot_appearance.get(settings.appearance_key)
        if app is not None:
            settings.appearance[settings.appearance_key] = comparison_appearance(app, kind)
        borrowed = replace(rec, run=run)
        data = collect([borrowed], settings)
        if kind == "differential":
            # Render the native figure with precisely the native orientation and axis tools.
            series = tuple(replace(trace, x=trace.y, y=trace.x) for trace in data.series)
            return replace(data, series=series, x_quantity=data.y_quantity, y_quantity=data.x_quantity,
                           x_unit=data.y_unit, y_unit=data.x_unit, appearance=app or data.appearance)
        return data

    def render(kinds):
        kinds = tuple(kind for kind in kinds if kind != "efficiency" or options.show_ce)
        first = data(kinds[0])
        if len(kinds) == 1:
            return build_figure(first, options.journal)
        from matplotlib import pyplot as plt
        from .. import plotting
        plotting.apply_style(options.journal)
        width = plotting.col_width("double", options.journal)
        fig, panels = plt.subplots(2, 1, figsize=(width, .8 * width), layout="constrained")
        for axis, series in zip(panels, (first, data(kinds[1]))):
            build_figure(series, options.journal, ax=axis)
        return fig

    profile = f"profiles:{axes.mode}" if axes.mode != "capacity" else "profiles"
    for figure, kinds in groups.items():
        if figure in native and any((profile if k == "profiles" else k) in rec.plot_appearance for k in kinds):
            native[figure] = lambda kinds=kinds: render(kinds)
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
    from matplotlib.ticker import AutoMinorLocator, FormatStrFormatter, FuncFormatter, MultipleLocator, ScalarFormatter
    from ..scientific_text import decorate, mpl_text

    changes = {key for key in type(edited).model_fields if getattr(source, key) != getattr(edited, key)}
    if not changes:
        return
    axis = getattr(ax, f"{dimension}axis")
    side = axis.get_label_position()
    if "logarithmic" in changes:
        getattr(ax, f"set_{dimension}scale")("log" if edited.logarithmic else "linear")
    if {"low", "high"} & changes:
        if edited.low is None:
            current = getattr(ax, f"get_{dimension}lim")()
            getattr(ax, f"set_{dimension}lim")(*current, auto=True)
            ax.autoscale_view()
        else:
            getattr(ax, f"set_{dimension}lim")(edited.low, edited.high)
    if "interval" in changes and edited.interval is not None:
        axis.set_major_locator(MultipleLocator(edited.interval))
    if {"minor", "minor_interval"} & changes:
        axis.set_minor_locator(MultipleLocator(edited.minor_interval) if edited.minor_interval else AutoMinorLocator())
        if not edited.minor:
            axis.set_tick_params(which="minor", **{side: False})
    if "width" in changes:
        ax.spines[side].set_linewidth(edited.width)
    if touches := changes & {"width", "length", "direction"}:
        axis.set_tick_params(which="major", **{key: getattr(edited, key) for key in touches})
    if "scientific" in changes and edited.scientific:
        formatter = ScalarFormatter(useMathText=True)
        formatter.set_powerlimits((0, 0))
        axis.set_major_formatter(formatter)
    elif "precision" in changes and edited.precision is not None:
        axis.set_major_formatter(FormatStrFormatter(f"%.{edited.precision}f"))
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


def apply_overrides(fig, base, page):
    """Modify the existing publication artists, leaving all untouched properties alone."""
    from ..scientific_text import decorate
    from .plot_edit import CurveOptions, SYMBOLS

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
        for trace in panel.series:
            line = by_key.get(trace.key, by_key.get(trace.key.split("/", 1)[-1]))
            if line is None:
                continue
            line.set_gid(trace.key)
            old, new = (app.curves.get(trace.key, CurveOptions()) for app in (before, after))
            edits = {name: getattr(new, key) for key, name in names.items()
                     if getattr(old, key) != getattr(new, key) and getattr(new, key) not in ("", "default")}
            if old.symbol != new.symbol and new.symbol != "default":
                edits["marker"] = SYMBOLS[new.symbol][1]
            if old.filled != new.filled and new.filled is not None:
                edits["markerfacecolor"] = (new.color or line.get_color()) if new.filled else "none"
            line.set(**edits)
            if legend := ax.get_legend():
                for sample, text in zip(legend.legend_handles, legend.get_texts()):
                    if text.get_text() == line.get_label():
                        sample.set(**{key: val for key, val in edits.items() if key != "visible"})
                        if old.label != new.label:
                            decorate(text, new.label or line.get_label())
                        break
        for dimension in ("x", "y"):
            _axis_delta(ax, dimension, getattr(before, dimension), getattr(after, dimension))
        for top in ax.child_axes:
            if hasattr(top, "xaxis"):
                _axis_delta(top, "x", before.top, after.top)
        if before.frame != after.frame:
            for side in ("top", "right"):
                ax.spines[side].set_visible(after.frame == "full")
        if before.font != after.font or before.font_size != after.font_size:
            from matplotlib.text import Text
            for artist in ax.findobj(Text):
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
        if legend is not None:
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
        if before.annotations != after.annotations:
            for artist in (*ax.texts, *ax.lines, *ax.patches):
                if (artist.get_gid() or "").startswith("annotation:"):
                    artist.remove()
            from .comparison import draw_annotations
            draw_annotations(ax, after.annotations)
    return fig
