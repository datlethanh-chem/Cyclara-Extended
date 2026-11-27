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
    borrowed = replace(rec, run=run)
    panels = []
    for kind in GROUPS[name]:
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
                dual_ce=name == "capacity_efficiency")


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
