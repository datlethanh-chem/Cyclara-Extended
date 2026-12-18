"""Plot-only appearance and exclusion settings shared by the interactive and publication plots."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import uuid4

from ..palettes import CATEGORICAL, category, valid_palette
from .line_styles import checked_line

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Number = Annotated[float, Field(allow_inf_nan=False)]
Spacing = Annotated[float, Field(gt=0, allow_inf_nan=False)]
SYMBOLS = {"none": (None, "None"), "circle": ("o", "o"), "square": ("s", "s"), "triangle": ("t1", "^"),
           "inverted triangle": ("t", "v"), "star": ("star", "*"),
           "diamond": ("d", "D"), "cross": ("x", "x"), "plus": ("+", "+")}


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Typography(Options):
    family: str = ""
    size: float | None = Field(default=None, ge=5, le=48, allow_inf_nan=False)
    color: Color | Literal[""] = ""
    bold: bool | None = None
    italic: bool | None = None


class AxisOptions(Options):
    label: str = ""
    low: Number | None = None
    high: Number | None = None
    range_mode: Literal["auto", "manual"] | None = None
    interval: Spacing | None = None
    minor: bool = False
    minor_interval: Spacing | None = None
    direction: Literal["in", "out"] = "in"
    length: int = Field(default=5, ge=1, le=20)
    width: float = Field(default=1.0, gt=0, le=5)
    precision: int | None = Field(default=None, ge=0, le=12)
    logarithmic: bool = False
    scientific: bool = False
    reversed: bool = False
    line_color: Color | Literal[""] = ""
    minor_length: float | None = Field(default=None, ge=1, le=20, allow_inf_nan=False)
    minor_width: float | None = Field(default=None, gt=0, le=5)
    font: str = ""
    font_size: int | None = Field(default=None, ge=6, le=36)

    text_style: Typography = Field(default_factory=Typography)
    tick_style: Typography = Field(default_factory=Typography)
    tick_labels: dict[str, str] = Field(default_factory=dict)
    show_title: bool | None = None
    show_major: bool | None = None
    show_minor: bool | None = None
    show_labels: bool | None = None
    show_spine: bool | None = None

    @model_validator(mode="after")
    def limits(self):
        if (self.low is None) != (self.high is None) or (self.low is not None and self.low >= self.high):
            raise ValueError("Enter two increasing limits, or leave both blank for automatic limits.")
        if self.logarithmic and self.low is not None and self.low <= 0:
            raise ValueError("Logarithmic limits must both be positive.")
        if self.logarithmic and (self.interval is not None or self.minor_interval is not None):
            raise ValueError("Fixed tick intervals are available on linear axes only.")
        return self


class CurveOptions(Options):
    palette: str = ""  # optional source of the stored RGB color
    explicit_sizes: list[Literal["width", "size"]] = Field(default_factory=list)

    @field_validator("palette")
    @classmethod
    def known_palette(cls, key):
        if key and not valid_palette(key):
            raise ValueError("Unknown publication palette")
        return key

    draw: Literal["inherit", "line", "symbol", "both", "column"] = "inherit"
    color: Color | Literal[""] = ""
    width: float = Field(default=1.4, gt=0, le=20)
    line: str = "default"

    @field_validator("line")
    @classmethod
    def known_line(cls, value):
        return checked_line(value) if value != "default" else value

    visible: bool = True
    legend_visible: bool = True
    symbol: Literal["default", "none", "circle", "square", "triangle", "inverted triangle", "diamond", "star", "cross", "plus"] = "default"
    filled: bool | None = None
    edge_color: Color | Literal[""] = ""
    edge_width: float = Field(default=1.0, ge=0, le=10)
    legend_order: int = Field(default=0, ge=0)
    size: float = Field(default=6, gt=0, le=50)
    every: int = Field(default=1, ge=1)
    opacity: float = Field(default=1, ge=0, le=1)
    label: str = ""


GroupField = Literal["color", "line", "symbol", "filled", "width", "size", "opacity"]


class GraphicalGroup(Options):
    id: str = Field(default_factory=lambda: uuid4().hex)
    name: str = Field(min_length=1, max_length=120)
    members: list[str] = Field(default_factory=list)
    increment_by: Literal["dataset", "cycle", "curve"] = "cycle"
    link_branches: bool = True
    palette: str = ""
    branch_fill: bool = False
    rules: dict[GroupField, list[str | float | bool]] = Field(default_factory=dict)
    overrides: dict[str, list[GroupField]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_group(self):
        if self.palette and not valid_palette(self.palette):
            raise ValueError("Unknown group palette.")
        if len(set(self.members)) != len(self.members) or any(len(key.rsplit("/", 3)) != 4 for key in self.members):
            raise ValueError("Invalid or repeated group members.")
        if not self.overrides.keys() <= set(self.members):
            raise ValueError("An override must belong to a group member.")
        for field, values in self.rules.items():
            if len(values) > 64:
                raise ValueError("Group sequences support up to 64 entries.")
            for value in values:
                CurveOptions.model_validate({field: value})
                if ((field in {"line", "symbol"} and value == "default") or
                        field == "color" and not value):
                    raise ValueError("Choose an explicit style or use Keep existing.")
        return self

    def with_members(self, members):
        return self.model_copy(update={"members": members, "overrides": {
            key: self.overrides[key] for key in members if key in self.overrides}})

    def assigned_styles(self, branches=None):
        """Resolve ordered appearance without ever consulting scientific data."""
        from matplotlib.colors import to_hex
        from ..plotting import cycle_colors

        branches = branches or {}
        indices = {}
        positions = {}
        for key in self.members:
            dataset, plot, cycle, end = key.rsplit("/", 3)
            branch = branches.get(key, end)
            if self.increment_by == "dataset":
                unit = dataset
            elif self.increment_by == "cycle" and cycle != "0":
                unit = dataset, cycle
            elif self.link_branches and branch in {"charge", "discharge"} and plot != "peak_tracking":
                track = end.rsplit("-", 1)[0] if plot == "capacity_regions" else ""
                unit = dataset, plot, cycle, track
            else:
                unit = key
            positions[key] = indices.setdefault(unit, len(indices))

        colors = cycle_colors(len(indices), self.palette) if self.palette else []
        assigned = {}
        for key, position in positions.items():
            changes = {field: values[position % len(values)] for field, values in self.rules.items() if values}
            if colors:
                changes.update(color=to_hex(colors[position]), palette=self.palette)
            elif "color" in changes:
                changes["palette"] = ""
            if self.branch_fill:
                branch = branches.get(key, key.rsplit("/", 1)[1])
                if branch in {"charge", "discharge"}:
                    changes["filled"] = branch == "discharge"
            overrides = set(self.overrides.get(key, ()))
            if "color" in overrides:
                overrides.add("palette")
            assigned[key] = {field: value for field, value in changes.items() if field not in overrides}
        return assigned


class Annotation(Options):
    kind: Literal["text", "vertical", "horizontal", "x-range", "y-range", "arrow"]
    x: Number = 0.0
    y: Number = 0.0
    end: Number = 0.0
    end_y: Number = 0.0
    text: str = ""
    visible: bool = True
    style: Typography = Field(default_factory=Typography)
    color: Color | Literal[""] = ""
    line: str = "--"
    arrow_style: Literal["filled", "open", "line"] = "filled"

    _line_pattern = field_validator("line")(checked_line)

    width: float = Field(default=1.0, gt=0, le=20)

    @model_validator(mode="after")
    def range_order(self):
        if ((self.kind == "x-range" and self.x >= self.end) or
                (self.kind == "y-range" and self.y >= self.end)):
            raise ValueError("A shaded range needs an end greater than its start.")
        return self


class StatisticsStyle(Options):
    individuals: bool = True
    mean: bool = True
    sd: Literal["none", "bars", "band"] = "bars"
    color: Color | Literal[""] = ""
    opacity: float = Field(default=.22, ge=0, le=1, allow_inf_nan=False)
    boundaries: bool = False


class LegendLayout(Options):
    left: float | None = Field(default=None, ge=0, le=100)
    top: float | None = Field(default=None, ge=0, le=100)
    width: float | None = Field(default=None, gt=0, le=100)
    height: float | None = Field(default=None, gt=0, le=100)
    columns: int | None = Field(default=None, ge=1, le=20)
    horizontal: float = Field(default=8., ge=0, le=48)
    vertical: float = Field(default=3., ge=0, le=48)
    symbol_gap: float = Field(default=4., ge=0, le=48)
    padding: float = Field(default=5., ge=0, le=48)
    background: Color | Literal[""] = ""
    opacity: float = Field(default=1., ge=0, le=1)
    border: bool = False
    order: list[str] = Field(default_factory=list)
    breaks: list[str] = Field(default_factory=list)
    hidden: list[str] = Field(default_factory=list)

    def rows(self, entries, columns):
        """Lay out legend entries without changing the underlying curve order."""
        priority = {label: index for index, label in enumerate(self.order)}
        order = sorted(range(len(entries)), key=lambda i: priority.get(entries[i], len(priority)))
        hidden, breaks = set(self.hidden), set(self.breaks)
        rows, row = [], []
        for index in order:
            if entries[index] in hidden:
                continue
            row.append(index)
            if len(row) == columns or entries[index] in breaks:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        return rows


class PlotAppearance(Options):
    map_palette: str = ""
    paper_defaults: bool = False
    capacity_representation: Literal["conventional", "relative"] = "conventional"
    potential_axis: Literal["vertical", "horizontal"] = "vertical"
    differential_guides: dict[str, Annotation] = Field(default_factory=dict)

    @field_validator("map_palette")
    @classmethod
    def known_map_palette(cls, key):
        if key and (not valid_palette(key) or category(key) == CATEGORICAL):
            raise ValueError("Unknown color map")
        return key

    x: AxisOptions = Field(default_factory=AxisOptions)
    y: AxisOptions = Field(default_factory=AxisOptions)
    top: AxisOptions = Field(default_factory=AxisOptions)
    right: AxisOptions = Field(default_factory=AxisOptions)
    trend_visibility: dict[str, bool] = Field(default_factory=dict)
    statistics: StatisticsStyle = Field(default_factory=StatisticsStyle)
    curves: dict[str, CurveOptions] = Field(default_factory=dict)
    graphical_groups: list[GraphicalGroup] = Field(default_factory=list)
    show_excluded: bool = False
    publication_guides: bool = False
    title: str = ""
    title_style: Typography = Field(default_factory=Typography)
    legend_title: str = ""
    legend_labels: dict[str, str] = Field(default_factory=dict)
    legend_style: Typography = Field(default_factory=Typography)
    legend_layout: LegendLayout = Field(default_factory=LegendLayout)
    panel_label: str | None = None
    panel_style: Typography = Field(default_factory=Typography)
    legend: Literal["default", "upper left", "upper right", "lower left", "lower right", "hidden"] = "default"
    grid: bool | None = None
    frame: Literal["full", "left-bottom"] = "full"
    legend_font_size: int | None = Field(default=None, ge=6, le=36)
    font: str = ""
    font_size: int | None = Field(default=None, ge=6, le=36)
    background: Color | Literal[""] = ""
    annotations: list[Annotation] = Field(default_factory=list)


    @model_validator(mode="after")
    def unique_groups(self):
        keys = [member for group in self.graphical_groups for member in group.members]
        if len(set(keys)) != len(keys) or len({g.id for g in self.graphical_groups}) != len(self.graphical_groups):
            raise ValueError("Each curve can belong to one graphical group in a plot.")
        return self


def orient_differential(appearance, orientation):
    """Keep axis properties and annotations attached to their physical quantities."""
    if appearance.potential_axis == orientation:
        return appearance
    kinds = {"vertical": "horizontal", "horizontal": "vertical", "x-range": "y-range", "y-range": "x-range"}
    notes = [note.model_copy(update={"kind": kinds.get(note.kind, note.kind), "x": note.y, "y": note.x,
                                     **({"end": note.end_y, "end_y": note.end} if note.kind == "arrow" else {})})
             for note in appearance.annotations]
    return appearance.model_copy(update={"potential_axis": orientation, "x": appearance.y,
                                         "y": appearance.x, "annotations": notes})


def curve_presentation(data, trace):
    """Resolve inherited line/marker styles once for both backends."""
    options = data.appearance.curves.get(trace.key) or CurveOptions()
    profile = data.plot in {"profiles", "differential", "waterfall", "voltage_time", "current_time"}
    marker = trace.default_symbol if options.symbol == "default" else options.symbol
    if marker == "default":
        marker = ("none" if profile else "circle" if data.plot in {"capacity", "rate"} or trace.branch == "charge" else "square")
    line = options.line
    if line == "default":
        line = trace.style if profile or trace.sd is not None or data.plot in {
            "peak_tracking", "capacity_regions", "gitt", "gitt_comparison"} else "none"
    filled = options.filled if options.filled is not None else (profile or trace.branch != "charge")
    line, marker = drawing(options, line, marker)
    return options, options.color or trace.color, line, SYMBOLS[marker], filled, options.label or trace.legend


def drawing(options, line, marker):
    if options.draw in {"line", "both"} and line == "none" and options.line == "default":
        line = "-"
    elif options.draw in {"symbol", "column"}:
        line = "none"
    if options.draw in {"line", "column"}:
        marker = "none"
    elif options.draw in {"symbol", "both"} and marker == "none":
        marker = "circle"
    return line, marker


def visible_curve(data, trace):
    style = data.appearance.curves.get(trace.key)
    settings = data.appearance.statistics
    has_statistics = data.statistics_available
    return ((style is None or style.visible) and (not has_statistics or
             (settings.mean if trace.sd is not None else settings.individuals)))


def visible_uncertainty(data, trace):
    style = data.appearance.curves.get(trace.key)
    return trace.sd is not None and data.appearance.statistics.sd != "none" and (style is None or style.visible)


def sd_bounds(trace):
    """The band uses finite sample SD only. NaNs break unsupported intervals."""
    import numpy as np

    values = trace.plotted_y
    if trace.statistics_domain == "log10":
        factor = np.power(10., trace.sd)
        return values / factor, values * factor
    return np.where(np.isfinite(trace.sd), values - trace.sd, np.nan), np.where(
        np.isfinite(trace.sd), values + trace.sd, np.nan)


def curve_effective(data, trace):
    options, color, line, marker, filled, label = curve_presentation(data, trace)
    symbol = next(key for key, value in SYMBOLS.items() if value == marker)
    return options.model_dump() | {"color": color, "edge_color": options.edge_color or color,
                                   "line": line, "symbol": symbol, "filled": filled, "label": label}



def safe_spacing(settings, lo, hi):
    """Bound explicit tick counts for unusually large ranges or tiny intervals."""
    interval = settings.interval
    if interval is not None and hi - lo <= 500 * interval:
        return interval
    return None


def legend_series(data):
    return sorted(data.series, key=lambda trace: (
        data.appearance.curves[trace.key].legend_order if trace.key in data.appearance.curves else 0))


def legend_groups(data):
    """A pair shares a legend by default; a custom label names a separate branch."""
    groups = {}
    for trace in legend_series(data):
        opts = data.appearance.curves.get(trace.key)
        if opts and opts.label:
            key, label = trace.key, opts.label
        elif data.plot in {"profiles", "differential"}:
            key, label = (trace.dataset_id, trace.cycle), f"{trace.label} · cycle {trace.cycle}"
        elif data.plot in {"capacity", "rate"} and trace.sd is None:
            key, label = (trace.dataset_id,), trace.label
        else:
            key, label = trace.key, trace.legend
        group = groups.setdefault(key, (label, []))
        group[1].append(trace)
    return list(groups.values())


def shown_legend_groups(data):
    styles = data.appearance.curves
    return [(label, members) for label, group in legend_groups(data)
            if (members := [trace for trace in group if trace.key not in styles or styles[trace.key].legend_visible])]


def legend_visibility(appearance, keys, visible):
    curves = dict(appearance.curves)
    for key in keys:
        curves[key] = curves.get(key, CurveOptions()).model_copy(update={"legend_visible": visible})
    return curves


def branch_legend(data):
    return data.plot in {"capacity", "rate"} and any(t.branch in {"charge", "discharge"} for t in data.series)
