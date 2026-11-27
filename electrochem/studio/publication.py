"""Validated publication layouts and the shared preview/export renderer."""
from dataclasses import dataclass, replace
from string import ascii_lowercase

import numpy as np
from pydantic import Field

from .comparison import ComparisonData, build_figure, write_tables
from .plot_edit import CurveOptions, Options, PlotAppearance, curve_presentation, legend_series


class PageOptions(Options):
    dpi: int = Field(default=600, ge=72, le=1200)
    margin_mm: float | None = Field(default=None, ge=0, le=50, allow_inf_nan=False)
    spacing: float = Field(default=.08, ge=0, le=1, allow_inf_nan=False)


class GridOptions(Options):
    rows: int = Field(default=1, ge=1, le=3)
    columns: int = Field(default=2, ge=1, le=3)
    share_x: bool = False
    share_y: bool = False
    shared_legend: bool = False


class StylePreset(Options):
    plot: str
    appearance: PlotAppearance
    curves: list[CurveOptions] = Field(default_factory=list)
    quantities: tuple[str, str, str, str] | None = None

    @classmethod
    def from_plot(cls, data):
        styles = []
        for trace in legend_series(data):
            options, color, *_ = curve_presentation(data, trace)
            styles.append(options.model_copy(update={"color": color, "label": ""}))
        return cls(plot=data.plot, appearance=data.appearance.model_copy(update={"curves": {}}), curves=styles,
                   quantities=(data.x_quantity, data.x_unit, data.y_quantity, data.y_unit))

    def for_plot(self, data):
        if data.plot != self.plot:
            raise ValueError("Choose a preset for this plot type.")
        curves = dict(data.appearance.curves)
        for trace, style in zip(legend_series(data), self.curves):
            name = curves.get(trace.key, CurveOptions()).label
            curves[trace.key] = style.model_copy(update={"label": name})
        # Limits, scales and annotations are source-coordinate dependent.
        changes = {"curves": curves, "annotations": data.appearance.annotations}
        for index, (side, quantity) in enumerate((("x", (data.x_quantity, data.x_unit)),
                                                  ("y", (data.y_quantity, data.y_unit)))):
            source, target = getattr(self.appearance, side), getattr(data.appearance, side)
            compatible = self.quantities is None or self.quantities[index * 2:index * 2 + 2] == quantity
            changes[side] = source.model_copy(update={
                "low": target.low, "high": target.high, "logarithmic": target.logarithmic,
                "label": source.label if compatible else target.label,
                "interval": source.interval if compatible and not target.logarithmic else target.interval,
                "minor_interval": source.minor_interval if compatible and not target.logarithmic else target.minor_interval,
            })
        return self.appearance.model_copy(update=changes)


@dataclass(frozen=True)
class Page:
    panels: tuple[ComparisonData, ...]
    labels: tuple[str, ...] = ()
    grid: GridOptions | None = None
    dual_ce: bool = False
    panel_ids: tuple[str, ...] = ()

    def style_key(self, name, index):
        return f"{name}:{self.panel_ids[index] if self.panel_ids else index}"

    def styled(self, styles, axes, name):
        return replace(self, panels=tuple(
            replace(data, appearance=styles.get(self.style_key(name, index), data.appearance),
                    profile_axes=axes.get(self.style_key(name, index), data.profile_axes))
            for index, data in enumerate(self.panels)
        ))


def _axis_signature(data, side):
    axis = getattr(data.appearance, side)
    quantity, unit = (data.x_quantity, data.x_unit) if side == "x" else (data.y_quantity, data.y_unit)
    style = axis.logarithmic, axis.low, axis.high, axis.interval, axis.minor, axis.minor_interval, axis.scientific, axis.precision
    if side == "x" and data.profile_axes.mode != "capacity":
        profile = data.profile_axes
        style = (profile.mode, profile.reverse, profile.low, profile.high, profile.major, profile.minor,
                 profile.precision, profile.top_major, profile.top_minor, data.secondary)
    return quantity, unit, style


def build_page(page, journal):
    from matplotlib import pyplot as plt
    from .. import plotting

    plotting.apply_style(journal)
    layout = page.grid or GridOptions(rows=len(page.panels), columns=1)
    width = plotting.col_width("single" if len(page.panels) == 1 else "double", journal)
    height = width * (.69 if len(page.panels) == 1 else min(1.6, .62 * layout.rows))
    fig, axes = plt.subplots(1 if page.dual_ce else layout.rows, layout.columns,
                             figsize=(width, height), layout="constrained", squeeze=False)
    panels = list(axes.flat)
    if page.dual_ce:
        panels.append(panels[0].twinx())
    legend_entries = {}
    for i, (axis, data) in enumerate(zip(panels, page.panels)):
        build_figure(data, journal, ax=axis, panel=True)
        axis._cyclara_panel = i
        if not data.series:
            axis.text(.5, .5, "No compatible current results", ha="center", va="center", transform=axis.transAxes)
        if page.grid is not None:
            label = page.labels[i] if i < len(page.labels) and page.labels[i] else f"({ascii_lowercase[i]})"
            axis.set_title(label + ("  " + axis.get_title() if axis.get_title() else ""), loc="left", parse_math=False)
        if layout.shared_legend or page.dual_ce:
            if axis.get_legend() is not None:
                for handle, label in zip(*axis.get_legend_handles_labels()):
                    # Same label with a different marker or color still needs its own key.
                    key = (label, str(getattr(handle, "get_color", lambda: None)()),
                           str(getattr(handle, "get_marker", lambda: None)()),
                           str(getattr(handle, "get_linestyle", lambda: None)()),
                           str(getattr(handle, "get_markerfacecolor", lambda: None)()))
                    legend_entries.setdefault(key, (handle, label))
                axis.get_legend().remove()
    for axis in panels[len(page.panels):]:
        fig.delaxes(axis)
    if page.dual_ce:
        left, right = panels
        right.patch.set_visible(False)
        right.xaxis.set_visible(False)
        right.yaxis.set_label_position("right")
        right.yaxis.tick_right()
        left.tick_params(axis="y", right=False)
        right.tick_params(axis="y", left=False)
    for side, enabled in (("x", layout.share_x), ("y", layout.share_y)):
        if enabled and page.panels:
            signatures = [_axis_signature(data, side) for data in page.panels]
            if len(set(signatures)) == 1:
                root = panels[0]
                ranges = [getattr(ax, f"get_{side}lim")() for ax in panels[:len(page.panels)]]
                lo = min(min(bounds) for bounds in ranges)
                hi = max(max(bounds) for bounds in ranges)
                for axis in panels[1:len(page.panels)]:
                    getattr(axis, f"share{side}")(root)
                bounds = (hi, lo) if ranges[0][0] > ranges[0][1] else (lo, hi)
                getattr(root, f"set_{side}lim")(*bounds)
            else:
                fig.text(.01, .005, f"{side.upper()} axes kept independent: incompatible quantities, scales or limits.",
                         fontsize=6)
    if legend_entries:
        handles, labels = zip(*legend_entries.values())
        if page.dual_ce:
            panels[0].legend(handles, labels, loc="best")
        else:
            fig.legend(handles, labels, loc="outside lower center", ncols=min(4, len(handles)))
    return fig


def click_targets(fig):
    """Normalized panel boxes and finite artist paths for the raster preview."""
    from matplotlib.path import Path
    width, height = fig.canvas.get_width_height()
    scale = np.array([width, height])
    if not getattr(fig, "axes", None):
        return []
    targets = []
    for axis in fig.axes:
        index = getattr(axis, "_cyclara_panel", 0)
        box = axis.bbox
        lines = []
        for line in axis.lines:
            if line.get_gid() is None or not line.get_visible():
                continue
            path = line.get_transform().transform_path(line.get_path())
            # Use the same display simplification as Matplotlib, then bound hit-test data.
            path = path.cleaned(remove_nans=True, clip=tuple(box.extents), simplify=True)
            values = path.vertices
            if len(values) > 1500:
                keep = np.linspace(0, len(values) - 1, 1500, dtype=int)
                values, codes = values[keep], path.codes[keep]
            else:
                codes = path.codes
            keep = (codes != Path.STOP) & np.isfinite(values).all(axis=1)
            if keep.any():
                lines.append((line.get_gid(), values[keep] / scale))
        targets.append((index, tuple(np.array(box.extents) / np.tile(scale, 2)), lines))
    return targets


def export_page(page, out, journal, formats, annotation, size, page_options):
    from .. import plotting, workflow
    from .figures import RENDER_LOCK

    with RENDER_LOCK:
        fig = build_page(page, journal)
        try:
            workflow.configure_figure(fig, annotation, size, page_options=page_options)
            plotting.save(fig, out / "figure", formats, dpi=page_options.dpi)
        finally:
            from matplotlib import pyplot as plt
            plt.close(fig)
    for i, data in enumerate(page.panels, 1):
        write_tables(out, data, f"panel_{i}")
    (out / "panel_notes.txt").write_text("\n".join(
        f"Panel {i}: {note}" for i, data in enumerate(page.panels, 1) for note in data.warnings
    ), encoding="utf-8")
