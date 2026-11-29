"""Plot-only appearance and exclusion settings shared by the interactive and publication plots."""
from __future__ import annotations

from typing import Annotated, Literal

from ..palettes import CATEGORICAL, category, valid_palette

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
    size: int | None = Field(default=None, ge=6, le=48)
    color: Color | Literal[""] = ""
    bold: bool | None = None
    italic: bool | None = None


class AxisOptions(Options):
    label: str = ""
    low: Number | None = None
    high: Number | None = None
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
    minor_length: int | None = Field(default=None, ge=1, le=20)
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

    @field_validator("palette")
    @classmethod
    def known_palette(cls, key):
        if key and not valid_palette(key):
            raise ValueError("Unknown publication palette")
        return key

    draw: Literal["inherit", "line", "symbol", "both", "column"] = "inherit"
    color: Color | Literal[""] = ""
    width: float = Field(default=1.4, gt=0, le=20)
    line: Literal["default", "-", "--", ":", "-.", "none"] = "default"
    visible: bool = True
    symbol: Literal["default", "none", "circle", "square", "triangle", "inverted triangle", "diamond", "star", "cross", "plus"] = "default"
    filled: bool | None = None
    edge_color: Color | Literal[""] = ""
    edge_width: float = Field(default=1.0, ge=0, le=10)
    legend_order: int = Field(default=0, ge=0)
    size: float = Field(default=6, gt=0, le=50)
    every: int = Field(default=1, ge=1)
    opacity: float = Field(default=1, ge=0, le=1)
    label: str = ""


class Annotation(Options):
    kind: Literal["text", "vertical", "horizontal", "x-range"]
    x: Number = 0.0
    y: Number = 0.0
    end: Number = 0.0
    text: str = ""
    visible: bool = True
    style: Typography = Field(default_factory=Typography)
    color: Color | Literal[""] = ""
    line: Literal["-", "--", ":", "-."] = "--"
    width: float = Field(default=1.0, gt=0, le=20)

    @model_validator(mode="after")
    def range_order(self):
        if self.kind == "x-range" and self.x >= self.end:
            raise ValueError("A shaded range needs an end greater than its start.")
        return self


class StatisticsStyle(Options):
    individuals: bool = True
    mean: bool = True
    sd: Literal["none", "bars", "band"] = "bars"
    color: Color | Literal[""] = ""
    opacity: float = Field(default=.22, ge=0, le=1, allow_inf_nan=False)
    boundaries: bool = False


class PlotAppearance(Options):
    map_palette: str = ""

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
    show_excluded: bool = False
    publication_guides: bool = False
    title: str = ""
    title_style: Typography = Field(default_factory=Typography)
    legend_title: str = ""
    legend_labels: dict[str, str] = Field(default_factory=dict)
    legend_style: Typography = Field(default_factory=Typography)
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


def curve_presentation(data, trace):
    """Resolve inherited line/marker styles once for both backends."""
    options = data.appearance.curves.get(trace.key) or CurveOptions()
    profile = data.plot in {"profiles", "differential", "waterfall", "voltage_time", "current_time"}
    marker = trace.default_symbol if options.symbol == "default" else options.symbol
    if marker == "default":
        marker = ("none" if profile else "circle" if data.plot in {"capacity", "rate"} or trace.branch == "charge" else "square")
    line = options.line
    if line == "default":
        line = trace.style if profile or trace.sd is not None or data.plot == "peak_tracking" else "none"
    filled = options.filled if options.filled is not None else (profile or trace.branch != "charge")
    line, marker = drawing(options, line, marker)
    return options, options.color or trace.color, line, SYMBOLS[marker], filled, options.label or trace.legend


def drawing(options, line, marker):
    if options.draw in {"line", "both"} and line == "none":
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


def branch_legend(data):
    return data.plot in {"capacity", "rate"} and any(t.branch in {"charge", "discharge"} for t in data.series)
