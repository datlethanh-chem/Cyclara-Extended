"""Validated publication layouts and the shared preview/export renderer."""
from dataclasses import dataclass, replace
from string import ascii_lowercase

import numpy as np
from pydantic import Field

from ..scientific_text import decorate
from .comparison import ComparisonData, build_figure, represent_capacity, write_tables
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


def journal_appearance(data, journal, *, initial=False, native=False):
    """Apply the existing journal defaults while retaining what the plot shows."""
    from ..plotting import JOURNALS, PUBLICATION_TRACE_WIDTH, style
    from .plot_edit import AxisOptions

    template = JOURNALS[journal]
    defaults = style(template)
    appearance = data.appearance
    family = defaults["font.family"]

    def typography(current, size):
        return current.model_copy(update={"family": family, "size": size})

    updates = {} if initial else {
        "font": family, "font_size": int(template.text_pt), "legend_font_size": None,
        "legend_style": typography(appearance.legend_style, template.small_pt),
        "title_style": typography(appearance.title_style, template.text_pt),
        "panel_style": typography(appearance.panel_style, template.panel_pt),
    }
    for side in (() if initial and native else ("x", "y", "top", "right")):
        axis = getattr(appearance, side)
        prefix = "x" if side in {"x", "top"} else "y"
        axis_updates = {
            "width": defaults["axes.linewidth"], "direction": defaults[f"{prefix}tick.direction"],
            "length": int(defaults[f"{prefix}tick.major.size"]), "minor_width": defaults[f"{prefix}tick.minor.width"],
            "minor": defaults[f"{prefix}tick.minor.visible"], "minor_length": defaults[f"{prefix}tick.minor.size"],
            "interval": None, "minor_interval": None, "precision": None, "scientific": False,
            "text_style": typography(axis.text_style, template.text_pt),
            "tick_style": typography(axis.tick_style, template.text_pt),
        }
        if initial:
            axis_updates = {key: value for key, value in axis_updates.items()
                            if getattr(axis, key) == getattr(AxisOptions(), key)}
        updates[side] = axis.model_copy(update=axis_updates)
    curves = dict(appearance.curves)
    for trace in data.series:
        original = curves.get(trace.key, CurveOptions())
        sizes = {"width": PUBLICATION_TRACE_WIDTH if journal == "nature" else defaults["lines.linewidth"],
                 "size": defaults["lines.markersize"]}
        if initial:
            inherited = CurveOptions()
            sizes = {key: value for key, value in sizes.items()
                     if key not in original.explicit_sizes and getattr(original, key) == getattr(inherited, key)}
        curves[trace.key] = original.model_copy(update=sizes | {
            "explicit_sizes": sorted(set(original.explicit_sizes) | sizes.keys())})
    if initial:
        updates["paper_defaults"] = True
    return appearance.model_copy(update=updates | {"curves": curves})


class StylePreset(Options):
    plot: str
    appearance: PlotAppearance
    curves: list[CurveOptions] = Field(default_factory=list)
    quantities: tuple[str, str, str, str] | None = None
    journal: str | None = None
    size_mm: tuple[float, float] | None = None

    @classmethod
    def from_plot(cls, data, *, rendered=None, journal=None, size_mm=None):
        rendered = rendered or {}
        styles = []
        for trace in legend_series(data):
            options, color, *_ = curve_presentation(data, trace)
            values = rendered.get(trace.key, rendered.get(trace.key.split("/", 1)[-1], {}))
            edits = {key: value for key, value in values.items()
                     if key in CurveOptions.model_fields and key not in {"visible", "legend_visible", "label"}}
            styles.append(options.model_copy(update={"color": color, "label": "", **edits,
                                                     "explicit_sizes": ["width", "size"]}))
        return cls(plot=data.plot, appearance=data.appearance.model_copy(update={"curves": {}}), curves=styles,
                   quantities=(data.x_quantity, data.x_unit, data.y_quantity, data.y_unit),
                   journal=journal, size_mm=size_mm)

    def for_plot(self, data):
        if data.plot != self.plot:
            raise ValueError("Choose a preset for this plot type.")
        curves = dict(data.appearance.curves)
        for trace, style in zip(legend_series(data), self.curves):
            previous = curves.get(trace.key, CurveOptions())
            curves[trace.key] = style.model_copy(update={"label": previous.label, "visible": previous.visible,
                                                        "legend_visible": previous.legend_visible})
        # Limits, scales and annotations are source-coordinate dependent.
        target = data.appearance
        changes = {"curves": curves, "annotations": target.annotations, "graphical_groups": target.graphical_groups,
                   "panel_label": target.panel_label, "legend_labels": target.legend_labels,
                   "title": target.title, "legend_title": target.legend_title,
                   "paper_defaults": target.paper_defaults,
                   "potential_axis": target.potential_axis, "differential_guides": target.differential_guides,
                   "capacity_representation": target.capacity_representation,
                   "legend_layout": self.appearance.legend_layout.model_copy(update={
                       key: getattr(target.legend_layout, key) for key in ("order", "breaks", "hidden")}),
                   "statistics": self.appearance.statistics.model_copy(
                       update={"individuals": target.statistics.individuals, "mean": target.statistics.mean})}
        for index, (side, quantity) in enumerate((("x", (data.x_quantity, data.x_unit)),
                                                  ("y", (data.y_quantity, data.y_unit)))):
            source, axis = getattr(self.appearance, side), getattr(target, side)
            compatible = self.quantities is None or self.quantities[index * 2:index * 2 + 2] == quantity
            changes[side] = source.model_copy(update={
                "low": axis.low, "high": axis.high, "range_mode": axis.range_mode, "logarithmic": axis.logarithmic,
                "label": axis.label, "reversed": axis.reversed, "tick_labels": axis.tick_labels,
                "interval": source.interval if compatible and not axis.logarithmic else axis.interval,
                "minor_interval": source.minor_interval if compatible and not axis.logarithmic else axis.minor_interval,
            })
        for side in ("top", "right"):
            axis = getattr(target, side)
            changes[side] = getattr(self.appearance, side).model_copy(update={
                key: getattr(axis, key) for key in ("label", "low", "high", "range_mode", "reversed", "tick_labels",
                                                   "interval", "minor_interval", "logarithmic")})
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
        from .native_publication import oriented_differential

        panels = []
        for index, data in enumerate(self.panels):
            key = self.style_key(name, index)
            appearance = styles.get(key, data.appearance)
            # Old comparison figure overrides predate orientation and used potential on X.
            if data.plot == "differential" and not data.native_differential and "potential_axis" not in appearance.model_fields_set:
                appearance = appearance.model_copy(update={"potential_axis": "horizontal"})
            if data.plot == "differential":
                data = oriented_differential(data, appearance.potential_axis)
            if data.plot == "profiles":
                data = represent_capacity(data, appearance.capacity_representation)
            panels.append(replace(data, appearance=appearance, profile_axes=axes.get(key, data.profile_axes)))
        return replace(self, panels=tuple(panels))


def comparison_page(data):
    if data.auxiliary is not None:
        if not data.series:
            return Page((data.auxiliary,))
        return Page((data, data.auxiliary), dual_ce=True)
    return Page((data,))


def _axis_signature(data, side):
    axis = getattr(data.appearance, side)
    quantity, unit = (data.x_quantity, data.x_unit) if side == "x" else (data.y_quantity, data.y_unit)
    style = (axis.logarithmic, axis.reversed, axis.low, axis.high, axis.interval, axis.minor,
             axis.minor_interval, axis.scientific, axis.precision)
    if side == "x" and data.profile_axes.mode != "capacity":
        profile = data.profile_axes
        style += (profile.mode, profile.reverse, profile.low, profile.high, profile.major, profile.minor,
                 profile.precision, profile.top_major, profile.top_minor, data.secondary)
    return quantity, unit, style


def build_page(page, journal, *, interactive=False):
    from matplotlib import pyplot as plt
    from .. import plotting

    if page.grid is None and len(page.panels) == 1:
        fig = build_figure(page.panels[0], journal, interactive=interactive)
        fig.axes[0]._cyclara_panel = 0
        return fig
    plotting.apply_style(journal)
    layout = page.grid or GridOptions(rows=len(page.panels), columns=1,
                                     shared_legend=page.dual_ce and page.panels[0].plot == "gitt")
    width = plotting.col_width("single" if len(page.panels) == 1 else "double", journal)
    height = width * (.69 if len(page.panels) == 1 else min(1.6, .62 * layout.rows))
    fig, axes = plt.subplots(1 if page.dual_ce else layout.rows, layout.columns,
                             figsize=(width, height), layout="constrained", squeeze=False)
    panels = list(axes.flat)
    if page.dual_ce:
        panels.append(panels[0].twinx())
    from .legend_layout import legend_entries, mpl_legend

    shared = {}
    for i, (axis, data) in enumerate(zip(panels, page.panels)):
        if page.dual_ce and i == 1:
            data = replace(data, appearance=data.appearance.model_copy(update={"x": page.panels[0].appearance.x}))
        build_figure(data, journal, ax=axis, panel=True, interactive=interactive)
        axis._cyclara_panel = i
        if not data.series:
            axis.text(.5, .5, "No compatible current results", ha="center", va="center", transform=axis.transAxes)
        if page.grid is not None:
            label = page.labels[i] if i < len(page.labels) and page.labels[i] else f"({ascii_lowercase[i]})"
            label = label if data.appearance.panel_label is None else data.appearance.panel_label
            rules = plotting.JOURNALS[journal]
            title = axis.set_title(label, loc="left", gid="panel-label", fontsize=rules.panel_pt, fontweight="bold")
            decorate(title, label, **data.appearance.panel_style.model_dump())
        if layout.shared_legend or page.dual_ce:
            if axis.get_legend() is not None:
                for handle, label in legend_entries(axis.get_legend()):
                    # Same label with a different marker or color still needs its own key.
                    key = (label, str(getattr(handle, "get_color", lambda: None)()),
                           str(getattr(handle, "get_marker", lambda: None)()),
                           str(getattr(handle, "get_linestyle", lambda: None)()),
                           str(getattr(handle, "get_markerfacecolor", lambda: None)()))
                    shared.setdefault(key, (handle, label))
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
    if shared:
        style = page.panels[0].appearance
        # Each panel has already removed its own hidden entries.
        style = style.model_copy(update={"legend_layout": style.legend_layout.model_copy(update={"hidden": []})})
        defaults = {"loc": "best"} if page.dual_ce else {"loc": "outside lower center", "ncols": min(4, len(shared))}
        mpl_legend(panels[0], list(shared.values()), style, defaults, figure=not page.dual_ce)
    return fig


def click_targets(fig):
    """Normalized panel boxes and finite artist paths for the raster preview."""
    from matplotlib.path import Path
    from matplotlib.transforms import Bbox
    width, height = fig.canvas.get_width_height()
    scale = np.array([width, height])
    if not getattr(fig, "axes", None):
        return []
    targets = []
    renderer = fig.canvas.get_renderer()
    for position, axis in enumerate(fig.axes):
        index = getattr(axis, "_cyclara_panel", position)
        box = axis.bbox
        lines = []
        for line in axis.lines:
            if not line.get_gid() or line.get_gid().startswith("annotation:") or not line.get_visible():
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
        artists = [(axis.title, "title", None), (axis._left_title, "panel_label", None)]
        artists.extend((artist, "annotation", int(artist.get_gid().split(":")[1])) for artist in axis.texts
                       if (artist.get_gid() or "").startswith("annotation:"))
        legends = ([axis.get_legend()] if axis.get_legend() is not None else []) + (fig.legends if position == 0 else [])
        visible_legends = [legend for legend in legends if legend.get_visible()]
        for legend in visible_legends:
            artists.append((legend.get_title(), "legend_title", None))
        texts = [(kind, key, tuple(artist.get_window_extent(renderer).extents / np.tile(scale, 2)),
                  _text_values(artist)) for artist, kind, key in artists
                 if artist.get_visible() and artist.get_text()]
        for artist in (*axis.lines, *axis.patches):
            gid = artist.get_gid() or ""
            if not gid.startswith("annotation:") or not artist.get_visible():
                continue
            if artist in axis.lines and artist.get_linestyle() == "None":
                continue
            bounds = Bbox.intersection(artist.get_window_extent(renderer).padded(6), box)
            if bounds is not None:
                effective = {}
                if points := getattr(artist, "_cyclara_endpoints", None):
                    effective["segment"] = (axis.transData.transform(points) / scale).tolist()
                texts.append(("annotation", int(gid.split(":")[1]),
                              tuple(bounds.extents / np.tile(scale, 2)), effective))
        for artist in (*axis.texts, *axis.patches):
            gid = artist.get_gid() or ""
            if not gid.startswith("differential-guide:"):
                continue
            bounds = artist.get_window_extent(renderer).padded(4)
            effective = _text_values(artist) if hasattr(artist, "get_text") else {}
            texts.append(("differential_guide", gid.split(":", 1)[1],
                          tuple(bounds.extents / np.tile(scale, 2)), effective))
        texts[:0] = [("legend_box", None, tuple(legend.get_window_extent(renderer).extents / np.tile(scale, 2)), {})
                     for legend in visible_legends]
        for legend in visible_legends:
            for handle, label in zip(legend.legend_handles, legend.get_texts()):
                extent = label.get_window_extent(renderer)
                if handle is not None:
                    sample = handle.get_window_extent(renderer)
                    if np.isfinite(sample.extents).all() and sample.width > 0:
                        extent = Bbox.union((extent, sample))
                key = getattr(label, "_cyclara_legend_key", label.get_text())
                texts.append(("legend_entry", key, tuple(extent.extents / np.tile(scale, 2)), _text_values(label)))
        axes = effective_axes(axis, legends)
        axes["differential_guides"] = getattr(axis, "_cyclara_differential_guides", {})
        axes["differential_labels"] = getattr(axis, "_cyclara_differential_labels", ("Discharge", "Charge"))
        targets.append((index, tuple(np.array(box.extents) / np.tile(scale, 2)), lines, texts, axes))
    return targets


def effective_axes(axis, legends):
    from matplotlib.colors import to_hex

    face = axis.get_facecolor()
    axes = {"curves": effective_curves(axis),
            "background": to_hex(face) if axis.patch.get_visible() and face[3] else "",
            "title": _text_values(axis.title), "panel_label": _text_values(axis._left_title)}
    for side, target in (("x", axis), ("y", axis), *(("top", child) for child in axis.child_axes if hasattr(child, "xaxis"))):
        dimension = "x" if side == "top" else side
        mpl_axis = getattr(target, f"{dimension}axis")
        primary = mpl_axis.get_label_position()
        opposite = {"left": "right", "right": "left", "bottom": "top", "top": "bottom"}[primary]
        spine = target.spines[primary]
        limits = getattr(target, f"get_{dimension}lim")()
        interval = np.diff(mpl_axis.get_majorticklocs())
        titles = _text_values(mpl_axis.label)
        ticks = mpl_axis.get_ticklabels()
        major = mpl_axis.majorTicks[0]
        minor = mpl_axis.minorTicks[0]
        ticks_side = "tick1line" if primary in {"left", "bottom"} else "tick2line"
        outer_side = "tick2line" if ticks_side == "tick1line" else "tick1line"

        def stroke(spine, line):
            major_line, minor_line = getattr(major, line), getattr(minor, line)
            return {"axis_width": spine.get_linewidth(), "major_width": major_line.get_markeredgewidth(),
                    "minor_width": minor_line.get_markeredgewidth(), "line_color": to_hex(spine.get_edgecolor()),
                    "length": major_line.get_markersize(), "minor_length": minor_line.get_markersize(),
                    "direction": major.get_tickdir(),
                    "show_major": mpl_axis.get_visible() and major_line.get_visible(),
                    "show_minor": mpl_axis.get_visible() and len(mpl_axis.get_minorticklocs()) > 0 and minor_line.get_visible()}

        axes[side] = {
            "text_style": {key: value for key, value in titles.items() if key != "text"},
            "tick_style": {key: value for key, value in _text_values(ticks[0]).items() if key != "text"} if ticks else {},
            "label": titles["text"], "limits": limits, "low": min(limits), "high": max(limits),
            "interval": float(interval[0]) if len(interval) and mpl_axis.get_scale() == "linear" and interval[0] > 0 else None,
            "minor_interval": _minor_interval(mpl_axis), "scale": mpl_axis.get_scale(),
            **stroke(spine, ticks_side),
            "opposite_style": stroke(target.spines[opposite], outer_side),
            "show_title": mpl_axis.get_visible() and mpl_axis.label.get_visible(),
            "show_labels": mpl_axis.get_visible() and bool(ticks),
            "show_spine": spine.get_visible(), "show_opposite": target.spines[opposite].get_visible(),
        }
    if legends:
        legend = legends[0]
        label = next(iter(legend.get_texts()), legend.get_title())
        axes["legend_style"] = {key: value for key, value in _text_values(label).items() if key != "text"}
        axes["legend_title"] = _text_values(legend.get_title())["text"]
    return axes


def origin_appearance(fig):
    """Read final style and geometry. The worksheet values come from the Page."""
    fig.canvas.draw()
    axes = {}
    visible_legends = [*fig.legends, *(ax.get_legend() for ax in fig.axes if ax.get_legend() is not None)]
    entries = {}
    for legend in visible_legends:
        if legend.get_visible():
            for text in legend.get_texts():
                label = _text_values(text)["text"]
                entries.setdefault(getattr(text, "_cyclara_legend_key", text.get_text()), (len(entries), label))
    for index, axis in enumerate(fig.axes):
        legend = axis.get_legend()
        legends = ([legend] if legend is not None else []) or (fig.legends if index == 0 else [])
        style = effective_axes(axis, legends)
        style["bounds"] = tuple(axis.get_position().bounds)
        style["legend_entries"] = entries
        style["curve_labels"] = {line.get_gid(): line.get_label() for line in axis.lines if line.get_gid()}
        guide_prefix = "differential-guide:"
        inverse = axis.transData.inverted()
        notes = []
        arrows = {}
        for label in axis.texts:
            if (label.get_gid() or "").startswith(guide_prefix):
                x, y = inverse.transform(label.get_transform().transform(label.get_position()))
                text = _text_values(label)
                notes.append({"kind": "text", "x": x, "y": y, "text": text.pop("text"), "style": text})
        for arrow in axis.patches:
            gid = arrow.get_gid() or ""
            if gid.startswith(guide_prefix) or getattr(arrow, "_cyclara_endpoints", None):
                from matplotlib.colors import to_hex

                # Export editable line segments using the final arrow geometry, including the head.
                polygons = arrow.get_transform().transform_path(arrow.get_path()).to_polygons(closed_only=False)
                segments = []
                for polygon in polygons:
                    vertices = inverse.transform(polygon)
                    segments.extend([float(x1), float(y1), float(x2), float(y2)]
                                    for (x1, y1), (x2, y2) in zip(vertices, vertices[1:])
                                    if (x1, y1) != (x2, y2) and np.isfinite([x1, y1, x2, y2]).all())
                geometry = {"kind": "arrow", "segments": segments, "width": arrow.get_linewidth(),
                            "color": to_hex(arrow.get_edgecolor())}
                if gid.startswith(guide_prefix):
                    notes.append(geometry)
                else:
                    arrows[int(gid.split(":")[1])] = geometry
        if notes:
            style["differential_guides"] = notes
        if arrows:
            style["annotation_arrows"] = arrows
        if legends and legends[0].get_visible():
            bbox = legends[0].get_window_extent(fig.canvas.get_renderer()).transformed(fig.transFigure.inverted())
            style["legend_anchor"] = (float(bbox.x0), float(bbox.y1))
            style["legend_columns"] = getattr(legends[0], "_ncols", 1)
        if legend is not None and not legend.get_visible():
            style["legend_hidden"] = True
        axes[getattr(axis, "_cyclara_panel", index)] = style
    return axes, tuple(fig.get_size_inches() * 25.4)

def effective_curves(axis):
    from matplotlib.colors import to_hex, to_rgba
    from .plot_edit import SYMBOLS
    from .line_styles import mpl_key

    styles = {}
    for line in axis.lines:
        key = line.get_gid()
        if not key or "/" not in key:
            continue
        marker = line.get_marker()
        marker = "None" if marker in (None, "", " ") else marker
        color = to_hex(line.get_color())
        face = line.get_markerfacecolor()
        marker_edge = line.get_markeredgecolor()
        styles[key] = {"color": color, "line": mpl_key(line), "width": line.get_linewidth(),
                       "marker": marker, "size": line.get_markersize(), "edge_color": to_hex(marker_edge),
                       "fill_color": to_hex(face) if to_rgba(face)[3] else "",
                       "every": line.get_markevery() if isinstance(line.get_markevery(), int) else 1,
                       "edge_width": line.get_markeredgewidth(), "filled": to_rgba(face)[3] > 0 and to_hex(face) != "#ffffff",
                       "symbol": next((name for name, value in SYMBOLS.items() if value[1] == marker), "none"),
                       "opacity": line.get_alpha() if line.get_alpha() is not None else 1.,
                       "visible": line.get_visible()}
    return styles


def _text_values(artist):
    from matplotlib.colors import to_hex

    return {"text": getattr(artist, "_cyclara_text", artist.get_text()), "family": artist.get_fontfamily()[0],
            "size": artist.get_fontsize(), "color": to_hex(artist.get_color()),
            "bold": artist.get_fontweight() in ("bold", 700), "italic": artist.get_fontstyle() != "normal"}


def _minor_interval(axis):
    spacing = np.diff(axis.get_minorticklocs())
    return float(min(spacing)) if len(spacing) and axis.get_scale() == "linear" and min(spacing) > 0 else None


def export_page(page, out, journal, formats, annotation, size, page_options, origin_options=None, *, native=None, title="Cyclara figure"):
    from .. import plotting, workflow
    from .figures import RENDER_LOCK

    with RENDER_LOCK:
        if native is None:
            fig = build_page(page, journal)
        else:
            from .native_publication import apply_overrides
            run, options, name, source = native
            fig = workflow.figure_builders(run, options)[name]()
            if source is not None and page is not None:
                apply_overrides(fig, source, page)
        try:
            workflow.configure_figure(fig, annotation, size, page_options=page_options)
            if origin_options is not None and page is not None:
                from ..origin_export import write_plot_package
                write_plot_package(out, page.panels, origin_options, figure=fig, title=title, dual_ce=page.dual_ce)
            if formats:
                plotting.save(fig, out / "figure", formats, dpi=page_options.dpi)
        finally:
            from matplotlib import pyplot as plt
            plt.close(fig)
    if page is None:
        return
    for i, data in enumerate(page.panels, 1):
        write_tables(out, data, f"panel_{i}")
    (out / "panel_notes.txt").write_text("\n".join(
        f"Panel {i}: {note}" for i, data in enumerate(page.panels, 1) for note in data.warnings
    ), encoding="utf-8")
