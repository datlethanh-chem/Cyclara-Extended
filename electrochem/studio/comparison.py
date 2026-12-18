"""Comparison settings and scientific series shared by the plot and both exports."""

from __future__ import annotations

import csv
import json
import hashlib
from dataclasses import asdict, dataclass, field, replace
from functools import cached_property
from math import isfinite

import numpy as np

from .. import plotting
from ..cleaning import retained_time_points, retained_voltage_points
from ..scientific_text import decorate, mpl_text
from ..composition import (RELATIVE_CAPACITY, ProfileAxes, Transform, capacity_origins, chronology, common_transform,
                           profile_coordinates, signed_branch_value)
from ..cycling import CAPACITY_UNITS, Settings, capacity_basis, cumulative_charge, cycle_capacity
from ..table import CELL_NAMES
from ..workflow import Run, parse_cycles
from ..gitt import SqrtFitPoint, SqrtFitSummary
from .views import ref_text
from .line_styles import mpl_line
from .plot_cache import differential_curves
from ..voltage_smoothing import SMOOTHING_COLUMNS, VoltageSmoothing
from .capacity_regions import RegionMetric, RegionResult, RegionSettings
from .peak_tracking import PeakResult, TrackingSettings
from .polarisation import PolarisationResult, PolarisationSettings
from .quantitative import (RateStage, extract, replicate_points, retention_reference, stage_group_rows,
                           stage_rows)
from .plot_edit import (CurveOptions, PlotAppearance, branch_legend, curve_presentation, shown_legend_groups, legend_series,
                        safe_spacing, sd_bounds, visible_curve, visible_uncertainty)

from .waterfall import Waterfall
from .gitt_data import Display as GittDisplay
from .gitt_comparison import GittComparison, PLOT as GITT_COMPARISON, collect_gitt
from .rate_plot import RateOptions, RatePoint, band_sections, connected_xy, connections, rate_series

PLOTS = {
    "profiles": "Potential / voltage vs. capacity",
    "capacity": "Capacity vs. cycle",
    "rate": "Rate capability — Capacity vs. cycle",
    "efficiency": "Coulombic efficiency vs. cycle",
    "retention": "Capacity retention vs. cycle",
    "differential": "Differential capacity vs. potential",
    "average_voltage": "Average voltage vs. cycle",
    "hysteresis": "Voltage hysteresis vs. cycle",
    "voltage_time": "Potential / voltage vs. time",
    "current_time": "Current vs. time",
    "waterfall": "dQ/dV waterfall",
    "peak_tracking": "Peak tracking",
    "capacity_regions": "Capacity regions",
    "polarisation": "Polarisation",
    GITT_COMPARISON: "GITT comparison",
}
TIME_PLOTS = {"voltage_time", "current_time"}
REPLICATE_PLOTS = {"capacity", "efficiency", "retention", "rate", "capacity_regions", "polarisation", GITT_COMPARISON}
BASES = {"absolute": "Absolute", "specific": "Gravimetric", "areal": "Areal"}
BRANCHES = {"both": ("charge", "discharge"), "charge": ("charge",), "discharge": ("discharge",)}
CURVES = {"profiles", "differential"}
DQU = {"absolute": "mAh/V", "specific": "mAh/(g V)", "areal": "mAh/(cm2 V)"}
LINE_STYLES = ("-", "--", "-.", ":")


@dataclass
class Member:
    enabled: bool = True
    cycles: str = "1"
    branch: str = "both"
    label: str = ""
    color: str = ""
    group: str = ""
    retention: str = "default"
    stages: list[RateStage] = field(default_factory=list)
    gitt_pulses: str = "all"


@dataclass
class ComparisonSettings:
    members: dict[str, Member] = field(default_factory=dict)
    plot: str = "profiles"
    normalization: str = "absolute"
    complete_history: bool = True
    journal: str = "nature"
    formats: tuple[str, ...] = ("pdf", "svg", "png")
    appearance: dict[str, PlotAppearance] = field(default_factory=dict)

    profile_axes: ProfileAxes = field(default_factory=ProfileAxes)
    waterfall: Waterfall = field(default_factory=Waterfall)
    replicate_statistics: bool = False
    group_styles: dict[str, CurveOptions] = field(default_factory=dict)
    rate: RateOptions = field(default_factory=RateOptions)
    extraction_mode: str = "voltage_at_capacity"
    extraction_value: float | None = None
    peak_tracking: TrackingSettings | None = None
    region_metric: RegionMetric = "capacity"
    region_definitions: dict[str, RegionSettings] = field(default_factory=dict)
    polarisation: PolarisationSettings = field(default_factory=lambda: PolarisationSettings(mode="curve"))
    polarisation_definitions: dict[str, PolarisationSettings] = field(default_factory=dict)
    gitt_display: GittDisplay | None = None
    gitt_comparison: GittComparison = field(default_factory=GittComparison)

    @property
    def appearance_key(self):
        if self.plot == "gitt":
            return (self.gitt_display or GittDisplay()).appearance_key
        if self.plot == GITT_COMPARISON:
            return self.gitt_comparison.appearance_key
        if self.plot == "polarisation":
            return f"polarisation:{self.polarisation.mode}:{self.polarisation.axis}"
        return (f"profiles:{self.profile_axes.mode}" if self.plot == "profiles" and self.profile_axes.mode != "capacity"
                else self.plot)

    def to_dict(self):
        data = asdict(self)
        data["formats"] = list(self.formats)
        data["waterfall"] = self.waterfall.model_dump()
        data["rate"] = self.rate.model_dump()
        data["profile_axes"] = self.profile_axes.model_dump(mode="json")
        data["region_definitions"] = {key: config.model_dump(mode="json") for key, config in self.region_definitions.items()}
        data["polarisation"] = self.polarisation.model_dump(mode="json")
        data["polarisation_definitions"] = {
            key: config.model_dump(mode="json") for key, config in self.polarisation_definitions.items()}
        data["peak_tracking"] = self.peak_tracking.model_dump(mode="json") if self.peak_tracking else None
        data["gitt_display"] = self.gitt_display.model_dump(mode="json") if self.gitt_display else None
        data["gitt_comparison"] = self.gitt_comparison.model_dump(mode="json")
        for key, member in self.members.items():
            data["members"][key]["stages"] = [stage.model_dump(mode="json") for stage in member.stages]
        data["group_styles"] = {key: value.model_dump(mode="json") for key, value in self.group_styles.items()}
        data["appearance"] = {key: value.model_dump(mode="json") for key, value in self.appearance.items()}
        return data

    @classmethod
    def from_dict(cls, data):
        fields = dict(data)
        fields["waterfall"] = Waterfall.model_validate(fields.get("waterfall", {}))
        fields["rate"] = RateOptions.model_validate(fields.get("rate", {}))
        fields["profile_axes"] = ProfileAxes.model_validate(fields.get("profile_axes", {}))
        if fields.get("peak_tracking") is not None:
            fields["peak_tracking"] = TrackingSettings.model_validate(fields["peak_tracking"])
        if fields.get("gitt_display") is not None:
            fields["gitt_display"] = GittDisplay.model_validate(fields["gitt_display"])
        fields["gitt_comparison"] = GittComparison.model_validate(fields.get("gitt_comparison", {}))
        fields["region_definitions"] = {key: RegionSettings.model_validate(config) for key, config in fields.get("region_definitions", {}).items()}
        fields["polarisation"] = PolarisationSettings.model_validate(fields.get("polarisation", {"mode": "curve"}))
        fields["polarisation_definitions"] = {
            key: PolarisationSettings.model_validate(config)
            for key, config in fields.get("polarisation_definitions", {}).items()}
        fields["members"] = {
            key: Member(**(member | {"stages": [RateStage.model_validate(stage) for stage in member.get("stages", [])]}))
            for key, member in fields.get("members", {}).items()
        }
        fields["group_styles"] = {key: CurveOptions.model_validate(value)
                                  for key, value in fields.get("group_styles", {}).items()}
        fields["appearance"] = {key: PlotAppearance.model_validate(value)
                                for key, value in fields.get("appearance", {}).items()}
        if "formats" in fields:
            fields["formats"] = tuple(fields["formats"])
        return cls(**fields)


@dataclass(frozen=True)
class Series:
    dataset_id: str
    label: str
    color: str
    source: str
    sha256: str
    cycle: int | None
    branch: str
    x: np.ndarray
    y: np.ndarray
    style: str = "-"
    reference_cycle: int | None = None
    bin_mV: float | None = None
    plot: str = ""
    point_scope: str = ""
    point_numbers: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))
    excluded: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=bool))

    reference_capacity_mAh: float | None = None
    group: str = ""
    sd: np.ndarray | None = None
    contributors: tuple[int, ...] = ()
    reconstructed: np.ndarray | None = None
    interpolation: dict | None = None
    capacity: np.ndarray | None = None
    original_profile_capacity: np.ndarray | None = None
    apparent_content: np.ndarray | None = None
    composition: dict | None = None
    transform: Transform | None = None
    raw_differential: np.ndarray | None = None
    offset: float = 0.
    rate_points: tuple[RatePoint, ...] = ()
    rate_summary: bool = False
    default_symbol: str = "default"
    track_id: str = ""
    statistics_domain: str = ""
    gitt_pulse: int | None = None

    def sd_unit(self, unit):
        return "log₁₀ decades" if self.statistics_domain == "log10" else unit

    @property
    def key(self):
        return f"{self.dataset_id}/{self.plot}/{self.cycle or 0}/{self.track_id or self.branch}"

    def point_id(self, index):
        number = self.point_numbers[index]
        return f"{self.point_scope}{number}" if number >= 0 else ""

    @property
    def plotted_y(self):
        return np.where(self.excluded, np.nan, self.y) if self.excluded.any() else self.y

    @property
    def legend(self):
        cycle = f" · cycle {self.cycle}" if self.cycle is not None else ""
        branch = f" · {self.branch}" if self.branch else ""
        return f"{self.label}{cycle}{branch}"


@dataclass(frozen=True)
class ComparisonData:
    plot: str
    x_quantity: str
    x_unit: str
    y_quantity: str
    y_unit: str
    series: tuple[Series, ...] = ()
    warnings: tuple[str, ...] = ()
    appearance: PlotAppearance = field(default_factory=PlotAppearance)
    scientific_voltage_exclusions: dict[str, list[int]] = field(default_factory=dict)
    stages: tuple[tuple[RateStage, str], ...] = ()
    stage_summary: tuple[dict, ...] = ()
    extraction: tuple[dict, ...] = ()
    extraction_marker: tuple[str, float] | None = None
    profile_axes: ProfileAxes = field(default_factory=ProfileAxes)
    secondary: Transform | None = None
    waterfall: Waterfall | None = None
    rate: RateOptions | None = None
    peak_results: tuple[PeakResult, ...] = ()
    region_results: tuple[RegionResult, ...] = ()
    polarisation_results: tuple[PolarisationResult, ...] = ()
    stack_regions: bool = False
    nonstackable: frozenset[tuple[str, str]] = frozenset()
    native_differential: bool = False
    profile_inputs: dict[str, tuple[Run, Settings]] = field(default_factory=dict, repr=False, compare=False)
    auxiliary: ComparisonData | None = None
    gitt_sqrt_fits: tuple[SqrtFitSummary, ...] = ()
    gitt_sqrt_points: tuple[SqrtFitPoint, ...] = ()

    @cached_property
    def statistics_available(self):
        return any(trace.sd is not None for trace in self.series)

    @property
    def xlabel(self):
        return axis_title(self.x_quantity, self.x_unit)

    @property
    def ylabel(self):
        return axis_title(self.y_quantity, self.y_unit)


def axis_title(quantity, unit):
    return f"{quantity} ({unit})" if unit else quantity


def represent_capacity(data, representation):
    """Convert profile X coordinates while preserving voltage, row IDs and curve settings."""
    if data.plot != "profiles" or data.profile_axes.mode != "capacity":
        return data
    relative = representation == "relative"
    if relative == (data.x_quantity == RELATIVE_CAPACITY):
        return data
    offsets = {}
    for dataset_id, (run, settings) in data.profile_inputs.items():
        pairs = {pair.index: pair for pair in run.seg.pairs}
        branches = {(trace.cycle, trace.branch): getattr(pairs[trace.cycle], trace.branch)
                    for trace in data.series if trace.dataset_id == dataset_id}
        if branches:
            origins = capacity_origins(run.tab, run.seg, run.settings, max(branch.index for branch in branches.values()))
            offsets.update({(dataset_id, *key): plotting.capacity_basis(origins[branch.index], settings)
                            for key, branch in branches.items()})
    series = []
    for trace in data.series:
        offset = offsets[trace.dataset_id, trace.cycle, trace.branch]
        x = offset + signed_branch_value(trace.branch, trace.x) if relative else signed_branch_value(trace.branch, trace.x - offset)
        series.append(replace(trace, x=x))
    return replace(data, series=tuple(series), x_quantity=RELATIVE_CAPACITY if relative else "Capacity")


def _capacity_settings(settings, basis):
    mass, area = settings.active_mass_mg, settings.area_cm2
    if basis == "specific" and not (mass is not None and isfinite(mass) and mass > 0):
        return None
    if basis == "areal" and not (area is not None and isfinite(area) and area > 0):
        return None
    return replace(settings, active_mass_mg=mass if basis == "specific" else None,
                   area_cm2=area if basis == "areal" else None)


def _denominator(settings):
    basis = capacity_basis(settings)
    if basis == "specific":
        return settings.active_mass_mg * 1e-3
    if basis == "areal":
        return settings.area_cm2
    return 1.0


def _potential_conflict(run):
    """Require the user's configuration and reject a contradictory known EC-Lab channel."""
    column = run.tab.labels.get("potential", "")
    if run.tab.e is None or not column:
        return "no resolved potential/voltage signal"
    if column in ("Ece/V", "<Ece>/V"):
        return "the selected channel is counter-electrode potential"
    if not run.settings.terminal_voltage and (column in CELL_NAMES or column.startswith("derived:")):
        return "the resolved channel is cell voltage, incompatible with the half-cell answer"
    if (run.settings.terminal_voltage and column in ("Ewe/V", "<Ewe>/V")
            and any(name in run.tab.potentials for name in ("Ece/V", "<Ece>/V", *CELL_NAMES))):
        return "the resolved working-electrode channel is ambiguous for terminal voltage"
    return None


def _profile(run, branch, settings):
    x = plotting.capacity_basis(cumulative_charge(run.tab, run.seg, branch, run.settings.use_instrument_dq), settings)
    return retained_voltage_points(run.tab, run.seg, x, branch)


def _describe(items):
    return ", ".join(map(str, items[:12])) + ("…" if len(items) > 12 else "")


def collect(records, options: ComparisonSettings) -> ComparisonData:
    """Read existing runs. Never change the active dataset, its inputs or its selected cycles."""
    if options.plot == "gitt":
        from .gitt_data import collect_study
        return collect_study(records, options)
    if options.plot == GITT_COMPARISON:
        return collect_gitt(records, options)
    if options.plot == "polarisation":
        from .polarisation import comparison_data
        return comparison_data(records, options)
    if options.plot == "capacity_regions":
        from .capacity_regions import comparison_data
        return comparison_data(records, options)
    if options.plot == "peak_tracking":
        from .peak_tracking import comparison_data
        return comparison_data(records, options)
    if options.plot == "waterfall":
        from .waterfall import collect_waterfall
        return collect_waterfall(records, options)
    plot, basis = options.plot, options.normalization
    axes = options.profile_axes if plot == "profiles" else ProfileAxes()
    compositional = axes.mode != "capacity"
    if compositional:
        basis = "specific"
    curves = plot in CURVES
    needs_capacity = plot in {"profiles", "capacity", "differential", "rate"}
    warnings, inputs, series = [], [], []
    potential = "Potential"
    counts = {}
    for rec in records:
        member = options.members.get(rec.dataset_id)
        if member is not None and member.enabled:
            label = member.label.strip() or rec.label
            counts[label] = counts.get(label, 0) + 1

    for rec in records:
        member = options.members.get(rec.dataset_id)
        if member is None or not member.enabled:
            continue
        label = member.label.strip() or rec.label
        if counts[label] > 1:
            label = f"{label} [{rec.dataset_id[:8]}]"
        run = rec.valid_run()
        if run is None:
            warnings.append(f"{label}: results unavailable ({rec.analysis_status}).")
            continue
        if plot not in TIME_PLOTS and not (run.settings.terminal_voltage or run.settings.reference):
            warnings.append(f"{label}: confirm the cell configuration and, for half-cells, the reference.")
            continue
        if curves and (problem := _potential_conflict(run)):
            warnings.append(f"{label}: {problem}.")
            continue
        settings = _capacity_settings(run.settings, basis) if needs_capacity else run.settings
        if settings is None:
            required = "active-material mass" if basis == "specific" else "electrode area"
            warnings.append(f"{label}: {BASES[basis].lower()} capacity requires a confirmed positive {required}.")
            continue
        available = run.all_cycles
        missing = []
        selected = (available if not curves and options.complete_history
                    else parse_cycles(member.cycles, available, missing, report_ranges=True))
        if missing:
            warnings.append(f"{label}: missing cycles, clipped ranges or invalid entries: {_describe(missing)}.")
        if not selected and plot not in TIME_PLOTS:
            warnings.append(f"{label}: no available cycles for this selection.")
            continue
        inputs.append((rec, member, label, run, settings, selected))

    configurations = {run.settings.terminal_voltage for _, _, _, run, _, _ in inputs}
    references = {ref_text(run.settings.reference) for _, _, _, run, _, _ in inputs if run.settings.reference}
    references_cycles = {run.settings.reference_cycle for _, _, _, run, _, _ in inputs}
    blocked = False
    if len(configurations) > 1 and plot != "current_time":
        warnings.append("Incompatible cell configurations. Enable only half-cells or only full cells.")
        blocked = True
    if len(references) > 1:
        warnings.append("Different potential reference scales: " + ", ".join(sorted(references)) + ".")
        blocked |= curves or plot in {"average_voltage", "voltage_time", "hysteresis"}
    if (plot == "retention" and len(references_cycles) > 1 and not options.replicate_statistics
            and all(member.retention == "default" for _, member, *_ in inputs)):
        detail = ", ".join(f"{label}: {run.settings.reference_cycle}" for _, _, label, run, _, _ in inputs)
        warnings.append(f"Incompatible retention baselines ({detail}). Select cells with the same reference cycle.")
        blocked = True
    if configurations == {True}:
        potential = "Cell voltage"
    elif len(references) == 1 and configurations == {False}:
        potential = f"Potential vs. {next(iter(references))}"
    if plot == "differential":
        bins = sorted({run.dqde_mv for _, _, _, run, _, _ in inputs
                       if getattr(run.interpolation, "spacing", None) != "points"})
        if any(run.interpolation is not None for _, _, _, run, _, _ in inputs):
            warnings.append("Open circles mark reconstructed dQ/dV bins. Gaps indicate insufficient support.")
        if any(getattr(run.interpolation, "spacing", None) == "points" for _, _, _, run, _, _ in inputs):
            warnings.append("Fixed-point grids can have different voltage spacing across branches. See the CSV.")
        if len(bins) > 1:
            warnings.append("Different dQ/dE bin widths (mV): " + ", ".join(f"{v:g}" for v in bins) + ".")

    stage_summary = []
    stage_markers = {}
    rate_regions = ()
    if not blocked:
        for rec, member, label, run, settings, cycles in inputs:
            before = len(series)
            _collect_cell(series, warnings, plot, basis, rec, member, label, run, settings, cycles)
            if compositional:
                series[before:] = _compose_profiles(series[before:], rec, run, axes, warnings)
            if not curves and plot not in TIME_PLOTS and member.stages:
                for stage in member.stages:
                    stage_markers.setdefault(stage, []).append(label)
                normalized = _capacity_settings(run.settings, basis)
                if normalized is not None:
                    stage_summary.extend(stage_rows(run, normalized, label, rec.dataset_id, member.group.strip(),
                                                     member.stages, BRANCHES[member.branch], CAPACITY_UNITS[basis],
                                                     cycles=set(cycles) if plot == "rate" else None))
                else:
                    warnings.append(f"{label}: normalization metadata required for the stage summary.")
        if options.replicate_statistics and plot in {"capacity", "efficiency", "retention"}:
            series.extend(_group_curves(series, options, warnings))
        if plot == "retention" and series:
            warnings.append("Retention uses each cell’s own discharge reference. See the comparison warnings and CSV.")
        if plot == "rate":
            series, stage_summary, rate_regions = rate_series(series, inputs, stage_summary, options, warnings)
            if (options.replicate_statistics and options.rate.mode != "summary"
                    and any(member.group.strip() for _, member, *_ in inputs)):
                warnings.append("Rate replicates are aggregated from one stage result per cell in the stage summary mode.")
        elif options.replicate_statistics:
            stage_summary.extend(tuple(stage_group_rows(stage_summary)))

    cap = CAPACITY_UNITS[basis]
    quantities = {
        "profiles": ("Capacity", cap, potential, "V"),
        "capacity": ("Cycle", "", "Capacity", cap),
        "rate": ({"actual": "Cycle", "aligned": "Stage-aligned cycle position",
                  "summary": "C-rate stage"}[options.rate.mode], "", "Capacity", cap),
        "efficiency": ("Cycle", "", "Coulombic efficiency", "%"),
        "retention": ("Cycle", "", "Capacity retention", "%"),
        "average_voltage": ("Cycle", "", f"Average {potential.lower()}", "V"),
        "hysteresis": ("Cycle", "", f"{potential} hysteresis", "V"),
        "voltage_time": ("Time", "h", potential, "V"),
        "current_time": ("Time", "h", "Current", "mA"),
        "differential": (potential, "V", "dQ/dV" if configurations == {True} else "dQ/dE", DQU[basis]),
    }
    appearance = options.appearance.get(options.appearance_key)
    if appearance is None:
        appearance = options.appearance.get(plot, PlotAppearance())
        if compositional:
            from .plot_edit import AxisOptions
            appearance = appearance.model_copy(update={"annotations": [], "x": AxisOptions()})
    appearance = appearance.model_copy(deep=True)
    for field, axis in (("x", appearance.x), ("y", appearance.y)):
        if axis.logarithmic and any(np.any(np.isfinite(getattr(trace, field)) & (getattr(trace, field) <= 0))
                                    for trace in series):
            warnings.append(f"Logarithmic {field.upper()} axis does not display nonpositive values.")
    cleaning = {rec.dataset_id: [row + 1 for row in sorted(run.tab.excluded_voltage_rows)]
                for rec, _, _, run, _, _ in inputs if run.tab.excluded_voltage_rows}
    if cleaning:
        warnings.append("Scientific voltage exclusions are applied before the plotted results are calculated.")
    qty = quantities[plot]
    secondary = None
    if compositional:
        labels = {trace.transform.label for trace in series}
        label = next(iter(labels)) if len(labels) == 1 else "Apparent alkali content x"
        qty = (("Signed specific capacity", "mAh/g") if axes.mode == "capacity_bottom"
               else (label, "")) + qty[2:]
        if axes.mode != "composition":
            secondary = common_transform([trace.transform for trace in series])
            if series and secondary is None:
                warnings.append("The selected profiles use different composition transforms. The shared top axis is unavailable.")
        if options.extraction_value is not None:
            warnings.append("Capacity measurements use E vs. Q mode.")
    marker = None
    extracted = ()
    if plot == "profiles" and not compositional and options.extraction_value is not None:
        marker = options.extraction_mode, options.extraction_value
        extracted = extract(series, *marker, qty[1], qty[3])
    stages = tuple((stage, stage.label if len(names) == len(inputs) else f"{stage.label} ({', '.join(names)})")
                   for stage, names in stage_markers.items())
    if plot == "rate" and options.rate.mode != "actual":
        stages = rate_regions
    if (plot != "rate" or options.rate.mode == "actual") and any(len(names) != len(inputs) for names in stage_markers.values()):
        warnings.append("Rate stage definitions vary by cell. The stage table lists each dataset’s definitions.")
    warnings.sort(key=lambda message: "Large cleaning gap reconstructed" not in message)
    if plot == "differential":
        appearance = appearance.model_copy(update={"potential_axis": "horizontal"})
    data = ComparisonData(plot, *qty, tuple(series), tuple(warnings), appearance, cleaning,
                          stages, tuple(stage_summary), extracted, marker, axes, secondary,
                          rate=options.rate if plot == "rate" else None,
                          profile_inputs={rec.dataset_id: (run, settings) for rec, _, _, run, settings, _ in inputs}
                          if plot == "profiles" and not compositional else {})
    return represent_capacity(data, appearance.capacity_representation)


def _compose_profiles(traces, rec, run, axes, warnings):
    material = rec.composition
    if material is None:
        warnings.append(f"{rec.label}: enter composition parameters under Plot tools.")
        return
    entries = chronology(run.tab, run.seg, run.settings, material, [trace.cycle for trace in traces])
    pairs = {pair.index: pair for pair in run.seg.pairs}
    missing = []
    for trace in traces:
        branch = getattr(pairs[trace.cycle], trace.branch)
        entry = entries.get(branch.index)
        if entry is None:
            missing.append(f"{trace.cycle} {trace.branch}")
            continue
        signed, content = profile_coordinates(run.tab, run.seg, run.settings, branch, entry)
        good = trace.point_numbers >= 0
        x = np.full(trace.x.shape, np.nan)
        apparent = x.copy()
        rows = trace.point_numbers[good] - branch.start
        x[good] = signed[rows] if axes.mode == "capacity_bottom" else content[rows]
        apparent[good] = content[rows]
        if entry[3] < len(signed):
            missing.append(f"{trace.cycle} {trace.branch} (partial)")
        yield replace(trace, x=x, original_profile_capacity=trace.x, apparent_content=apparent,
                      composition=material.model_dump(mode="json"), transform=entry[0])
    if missing:
        warnings.append(f"{rec.label}: composition withheld where charge history has no valid anchor: {_describe(missing)}.")


def group_color(group, options):
    style = options.group_styles.get(group)
    if style is not None and style.color:
        return style.color
    colors = ("#117733", "#AA4499", "#332288", "#DDCC77", "#44AA99")
    names = sorted({member.group.strip() for member in options.members.values()} - {""})
    return colors[names.index(group) % len(colors)]


def _group_curves(series, options, warnings):
    groups = {key: member.group.strip() for key, member in options.members.items()}
    results = replicate_points(series, groups, warnings)
    for (group, branch), cycles in results.items():
        xs = np.arange(min(cycles), max(cycles) + 1)
        means, sd, counts = zip(*(cycles.get(int(cycle), (None, None, 0)) for cycle in xs))
        y = np.asarray(means, dtype=float)
        if np.isfinite(y).any():
            style = options.group_styles.get(group, CurveOptions())
            yield Series(f"group:{group}", style.label or f"{group} mean", group_color(group, options),
                         "", "", None, branch, xs, y, style="--" if branch == "discharge" else "-", plot=options.plot,
                         point_numbers=np.full(len(xs), -1), excluded=np.zeros(len(xs), dtype=bool),
                         group=group, sd=np.asarray(sd, dtype=float), contributors=counts, default_symbol=style.symbol)


def _collect_cell(series, warnings, plot, basis, rec, member, label, run, settings, cycles):
    branches = BRANCHES[member.branch]
    before = len(series)
    masks = {}
    for key in rec.plot_masks:
        scope, _, number = key.partition(":")
        masks.setdefault(scope + ":", []).append(int(number))

    def add(x, y, *, cycle=None, branch="", style="-", ref=None, bin_width=None, scope=None, numbers=None, reference_capacity=None, reconstructed=None, interpolation=None, capacity=None):
        if not np.any(np.isfinite(x) & np.isfinite(y)):
            return
        if numbers is None:
            numbers = np.arange(len(x)) if cycle is not None else x
        if scope is None:
            scope = hashlib.sha256(repr((plot, branch, cycle, run.settings.charge, run.settings.cycle_order, ref,
                                         tuple((p.index, p.charge.start if p.charge else None,
                                                p.discharge.end if p.discharge else None) for p in run.seg.pairs)
                                         )).encode()).hexdigest() + ":"
        masked = masks.get(scope)
        excluded = np.isin(numbers, masked) if masked else np.zeros(len(x), dtype=bool)
        series.append(Series(rec.dataset_id, label, member.color or rec.display_color, rec.source_name,
                             rec.source_fingerprint, cycle, branch, np.array(x), np.array(y), style, ref, bin_width,
                             plot, scope, numbers, excluded, reference_capacity, member.group.strip(),
                             reconstructed=reconstructed, interpolation=interpolation, capacity=capacity))

    if plot in TIME_PLOTS:
        values = run.tab.e if plot == "voltage_time" else run.tab.i
        if values is not None:
            t = run.tab.t / 3600.
            if plot == "voltage_time":
                t, values, numbers = retained_voltage_points(run.tab, run.seg, t)
            else:
                t, values, numbers = retained_time_points(run.seg, t, values * 1e3)
            add(t, values, scope="row:", numbers=numbers)
    elif plot in CURVES:
        pairs = {pair.index: pair for pair in run.seg.pairs}
        differential = {}
        withheld = set()
        if plot == "differential":
            resolved, withheld = differential_curves(run, cycles)
            differential = {(cycle, cv.direction): cv for cycle, cv in resolved}
        unavailable, partial, no_dqde = [], [], []
        for index, cycle in enumerate(cycles):
            for side in branches:
                branch = getattr(pairs[cycle], side)
                if branch is None:
                    unavailable.append(f"{cycle} {side}")
                    continue
                style = LINE_STYLES[index % len(LINE_STYLES)]
                if plot == "profiles":
                    x, y, numbers = _profile(run, branch, settings)
                    if not branch.complete or branch.unsupported_edges:
                        partial.append(f"{cycle} {side}")
                    add(x, y, cycle=cycle, branch=side, style=style, scope="row:", numbers=numbers)
                elif (cycle, side) in withheld:
                    no_dqde.append(f"{cycle} {side}")
                else:
                    cv = differential[(cycle, side)]
                    if cv.basis != DQU[capacity_basis(run.settings)]:
                        no_dqde.append(f"{cycle} {side} (unexpected units)")
                        continue
                    factor = _denominator(run.settings) / _denominator(settings)
                    source = (side, branch.start, branch.end, cv.bin_mV,
                              run.tab.labels.get("potential"), float(cv.voltage_V[0]))
                    if run.interpolation is not None:
                        source += (run.interpolation, tuple(sorted(run.tab.excluded_voltage_rows)))
                    if cv.smoothing is not None:
                        source += (cv.smoothing,)
                    scope = hashlib.sha256(repr(source).encode()).hexdigest() + ":"
                    for diagnostic in cv.diagnostics:
                        warnings.append(f"{label}, cycle {cycle} {side}: {diagnostic}")
                    add(cv.voltage_V, cv.dqdv * factor, cycle=cycle, branch=side, style=style,
                        bin_width=cv.bin_mV, scope=scope, reconstructed=cv.reconstructed,
                        interpolation=(asdict(run.interpolation) | {"smoothing": asdict(cv.smoothing) if cv.smoothing else None}
                                       if run.interpolation is not None else None),
                        capacity=cv.capacity * factor if cv.origin_style else None)
        for entries, reason in ((unavailable, "branches unavailable"), (partial, "partial profiles or unsupported intervals"),
                                (no_dqde, "dQ/dE withheld")):
            if entries:
                warnings.append(f"{label}: {reason}: {_describe(entries)}.")
    else:
        rows = {row.cycle: row for row in run.an.cycles}
        xs = np.array(sorted(cycles))
        if plot in {"average_voltage", "hysteresis"}:
            sides = branches if plot == "average_voltage" else ("",)
            for side in sides:
                field = f"average_{side}_voltage_V" if side else "average_voltage_hysteresis_V"
                values = [getattr(rows[c], field) if c in rows and rows[c].complete else None for c in xs]
                add(xs, np.array(values, dtype=float), branch=side)
        elif plot in {"capacity", "rate"}:
            for side in branches:
                values = [cycle_capacity(rows[c], side, settings) if c in rows and rows[c].complete else None for c in xs]
                add(xs, np.array(values, dtype=float), branch=side)
                missing = [c for c, value in zip(xs, values) if value is None]
                if missing:
                    warnings.append(f"{label}: {side} capacity unavailable at cycles {_describe(missing)}.")
        else:
            ref = capacity = None
            if plot == "retention":
                ref, capacity, available = retention_reference(run, member.retention)
                if capacity is None:
                    warnings.append(f"{label}: invalid or unavailable discharge reference cycle {ref}.")
                else:
                    warnings.append(f"{label}: discharge reference cycle {ref}, {capacity:.6g} mAh.")
                if member.retention == "default":
                    values = [rows[c].capacity_retention_pct if c in rows else None for c in xs]
                else:
                    values = [100 * available[c] / capacity if capacity and c in available else None for c in xs]
            else:
                values = [rows[c].coulombic_efficiency_pct if c in rows else None for c in xs]
            add(xs, np.array(values, dtype=float), ref=ref, reference_capacity=capacity)
            missing = [c for c, value in zip(xs, values) if value is None]
            if missing:
                warnings.append(f"{label}: {PLOTS[plot].split(' vs.')[0]} unavailable at cycles {_describe(missing)}.")
    if len(series) == before:
        warnings.append(f"{label}: no plottable data for these cycles and branches.")


def write_csv(path, data: ComparisonData, *, original=False):
    capacity_unit = next((CAPACITY_UNITS[basis] for basis, unit in DQU.items() if unit == (data.x_unit if data.waterfall and data.waterfall.vertical else data.y_unit)), "")
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        gitt = data.plot == GITT_COMPARISON
        columns = ("dataset_id", "dataset_label", "source_file", "source_sha256", "cycle", "branch",
                         "x_quantity", "x_unit", "x", "y_quantity", "y_unit", "y", "reference_cycle", "bin_mV", "point_id", "excluded",
                         "group", "sample_sd", "n_cells", "reference_discharge_mAh",
                         "linear_QV", "max_gap_mV", "max_excluded_rows", "interpolated_gap",
                         "resampled_capacity", "resampled_capacity_unit", "grid_mode",
                         "requested_points", "requested_minimum_V", "requested_maximum_V",
                         "original_specific_capacity_mAh_g", "apparent_alkali_content", "alkali_ion",
                         "reference_molar_mass_g_mol", "anchor_x0", "electrons_per_ion",
                         "charge_reaction", "composition_reference", "composition_reference_cycle", "composition_anchor_branch",
                         "effective_anchor_cycle", "unshifted_differential", "waterfall_offset", "waterfall_orientation",
                         "rate_mode", "rate_stage", "rate_stage_id", "rate_label", "aligned_position",
                         "stage_start_cycle", "stage_end_cycle", "stage_metric")
        smoothing = any((trace.interpolation or {}).get("smoothing") for trace in data.series)
        writer.writerow(columns + (("gitt_pulse", "statistics_domain", "sd_unit") if gitt else ())
                        + (SMOOTHING_COLUMNS if smoothing else ()))
        for trace in data.series:
            if not original and not (visible_curve(data, trace) or visible_uncertainty(data, trace)):
                continue
            interpolation = trace.interpolation or {}
            spec = interpolation.get("smoothing")
            metadata = VoltageSmoothing(**spec).metadata() if spec else {}
            material = trace.composition or {}
            for index, (x, y) in enumerate(zip(trace.x, trace.y if original else trace.plotted_y)):
                excluded = bool(trace.excluded[index])
                rate = trace.rate_points[index] if trace.rate_points else None
                cycle = ("" if data.plot in {"gitt", GITT_COMPARISON} else rate.cycle if rate else trace.cycle if trace.cycle is not None
                         else "" if data.plot in TIME_PLOTS else int(x))
                row = (trace.dataset_id, trace.label, trace.source, trace.sha256, cycle, trace.branch,
                                 data.x_quantity, data.x_unit, x if np.isfinite(x) else "",
                                 data.y_quantity, data.y_unit, y if np.isfinite(y) else "",
                                 trace.reference_cycle, trace.bin_mV, trace.point_id(index), excluded, trace.group,
                                 trace.sd[index] if trace.sd is not None and np.isfinite(trace.sd[index]) else "",
                                 trace.contributors[index] if trace.contributors else "", trace.reference_capacity_mAh,
                                 trace.interpolation is not None if trace.plot in {"differential", "waterfall"} else "",
                                 interpolation.get("max_gap_mV", ""),
                                 interpolation.get("max_excluded", ""),
                                 bool(trace.reconstructed[index]) if trace.reconstructed is not None else "",
                                 trace.capacity[index] if trace.capacity is not None and np.isfinite(trace.capacity[index]) else "",
                                 capacity_unit if trace.capacity is not None else "",
                                 *(interpolation.get(key, "") for key in
                                   ("spacing", "points", "minimum_V", "maximum_V")),
                                 trace.original_profile_capacity[index] if trace.original_profile_capacity is not None else "",
                                 trace.apparent_content[index] if trace.apparent_content is not None else "",
                                 material.get("ion"), material.get("molar_mass"),
                                 trace.transform.origin if trace.transform else "",
                                 *(material.get(key) for key in
                                   ("electrons", "charge_reaction", "reference", "reference_cycle", "start_branch")),
                                 trace.transform.anchor_cycle if trace.transform else "",
                                 trace.raw_differential[index] if trace.raw_differential is not None
                                 and np.isfinite(trace.raw_differential[index]) else "",
                                 trace.offset if data.waterfall else "",
                                 ("horizontal" if data.waterfall.vertical else "vertical") if data.waterfall else "",
                                 data.rate.mode if data.rate else "", rate.stage if rate else "",
                                 rate.stage_id if rate else "", rate.label if rate else "",
                                 rate.aligned_x if rate else "", rate.start if rate else "", rate.end if rate else "",
                                 data.rate.metric if data.rate and data.rate.mode == "summary" else "")
                if gitt:
                    step = trace.point_numbers[index]
                    row += (trace.gitt_pulse or (step if step > 0 else ""), trace.statistics_domain,
                            trace.sd_unit(data.y_unit) if trace.sd is not None else "")
                if smoothing:
                    row += tuple(metadata.get(key, "") for key in SMOOTHING_COLUMNS)
                writer.writerow(row)


def write_tables(out, data, stem):
    """Export plotted points and the scientific provenance used by the comparison."""
    from .quantitative import write_rows

    write_csv(out / f"{stem}.csv", data)
    if any(trace.sd is not None for trace in data.series):
        write_csv(out / f"{stem}_replicates.csv", data, original=True)
    write_rows(out / f"{stem}_rate_stages.csv", data.stage_summary)
    write_rows(out / f"{stem}_measurements.csv", data.extraction)
    from dataclasses import asdict

    write_rows(out / f"{stem}_peak_tracking.csv", [asdict(row) for row in data.peak_results])
    write_rows(out / f"{stem}_capacity_regions.csv", [asdict(row) for row in data.region_results])
    write_rows(out / f"{stem}_polarisation.csv", [asdict(row) for row in data.polarisation_results])
    write_rows(out / f"{stem}_gitt_sqrt_fits.csv", [asdict(row) for row in data.gitt_sqrt_fits])
    write_rows(out / f"{stem}_gitt_sqrt_points.csv", [asdict(row) for row in data.gitt_sqrt_points])
    if any(trace.excluded.any() for trace in data.series):
        write_csv(out / f"{stem}_original.csv", data, original=True)
    metadata = {"appearance": data.appearance.model_dump(mode="json"),
                "profile_axes": data.profile_axes.model_dump(mode="json"),
                "rate_stages": [dict(stage.model_dump(mode="json"), display_label=label)
                                for stage, label in data.stages],
                "measurement": data.extraction_marker,
                "scientific_voltage_exclusions": data.scientific_voltage_exclusions, "plot_only_exclusions": {
        trace.key: [trace.point_id(i) for i, excluded in enumerate(trace.excluded) if excluded]
        for trace in data.series if trace.excluded.any()}}
    (out / f"{stem}_plot_settings.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def _finite_tick(value):
    try:
        return isfinite(float(value))
    except ValueError:
        return False


def draw_annotations(ax, notes):
    from matplotlib.patches import FancyArrowPatch

    xlim, ylim = ax.get_xlim(), ax.get_ylim()
    for index, note in enumerate(notes):
        if not note.visible:
            continue
        if note.kind in {"vertical", "horizontal"}:
            vertical = note.kind == "vertical"
            (ax.axvline if vertical else ax.axhline)(note.x if vertical else note.y, color=note.color or "gray",
                                                     linewidth=note.width, linestyle=mpl_line(note.line),
                                                     gid=f"annotation:{index}")
            if note.text:
                text = ax.annotate("", (note.x, .97) if vertical else (.97, note.y),
                                   xycoords=("data", "axes fraction") if vertical else ("axes fraction", "data"),
                                   ha="right", va="bottom", clip_on=True, gid=f"annotation:{index}")
                text.set_in_layout(False)
                decorate(text, note.text, **note.style.model_dump())
        elif note.kind == "arrow":
            points = ((note.x, note.y), (note.end, note.end_y))
            if (ax.get_xscale() == "log" and min(note.x, note.end) <= 0
                    or ax.get_yscale() == "log" and min(note.y, note.end_y) <= 0):
                continue
            head = {"filled": "-|>", "open": "->", "line": "-"}[note.arrow_style]
            arrow = FancyArrowPatch(*points, transform=ax.transData, arrowstyle=head, mutation_scale=10,
                                    shrinkA=0, shrinkB=0, color=note.color or "gray",
                                    linewidth=note.width, linestyle=mpl_line(note.line), gid=f"annotation:{index}")
            arrow._cyclara_endpoints = points
            ax.add_artist(arrow)
            if note.text:
                text = ax.text(note.x, note.y, note.text, clip_on=True, gid=f"annotation:{index}")
                text.set_in_layout(False)
                decorate(text, note.text, **note.style.model_dump())
        elif note.kind in {"x-range", "y-range"}:
            vertical = note.kind == "x-range"
            (ax.axvspan if vertical else ax.axhspan)(note.x if vertical else note.y, note.end,
                                                     color="gray", alpha=0.2, gid=f"annotation:{index}")
        else:
            label = ax.text(note.x, note.y, note.text, clip_on=True, gid=f"annotation:{index}")
            label.set_in_layout(False)
            decorate(label, note.text, **note.style.model_dump())
    ax.set_xlim(xlim)
    ax.set_ylim(ylim)


def build_figure(data: ComparisonData, journal, *, ax=None, panel=False, interactive=False):
    """Use Cyclara's publication style and the same numeric arrays as PyQtGraph and CSV."""
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    plotting.apply_style(journal)
    appearance = data.appearance
    if ax is None:
        role = "single" if appearance.paper_defaults else "double"
        width = plotting.col_width(role, journal)
        ratio = plotting.SINGLE_PANEL_ASPECT if appearance.paper_defaults else .63
        fig, ax = plt.subplots(figsize=(width, width * ratio), layout="constrained")
    else:
        fig = ax.figure
    from matplotlib.ticker import AutoMinorLocator, FormatStrFormatter, MultipleLocator

    labels = {visible.key: label for label, group in shown_legend_groups(data)
              if label not in appearance.legend_layout.hidden
              if (visible := next((trace for trace in group if visible_curve(data, trace)
                                   or visible_uncertainty(data, trace)), None))}
    from .capacity_regions import stacks
    stacked = stacks(data) if data.stack_regions else {}
    for trace in legend_series(data):
        options, color, line, (_, marker), filled, label = curve_presentation(data, trace)
        visible = visible_curve(data, trace)
        uncertainty = visible_uncertainty(data, trace)
        if not (visible or uncertainty):
            continue
        if data.stack_regions:
            if trace.key in stacked:
                x, bottom, heights, width = stacked[trace.key]
                ax.bar(x, heights, width=width, bottom=bottom, color=color, alpha=options.opacity,
                       edgecolor=options.edge_color or color, linewidth=options.edge_width, label=labels.get(trace.key))
            ax.plot(trace.x, trace.plotted_y, linestyle="None", marker="None", color=color, gid=trace.key)
        elif visible and options.draw == "column":
            lane = {"charge": -.19, "discharge": .19}.get(trace.branch, 0.)
            ax.bar(trace.x + lane, trace.plotted_y, width=.36, color=color, alpha=options.opacity,
                   edgecolor=options.edge_color or color, linewidth=options.edge_width, label=labels.get(trace.key))
            ax.plot(trace.x, trace.plotted_y, linestyle="None", marker="None", color=color, gid=trace.key)
        elif visible:
            x, y = connected_xy(trace.x, trace.plotted_y, connections(trace))
            ax.plot(x, y, color=color, linestyle=mpl_line(line), linewidth=options.width,
                    marker=marker, markersize=options.size, markerfacecolor=color if filled else "none",
                    markeredgecolor=options.edge_color or color, markeredgewidth=options.edge_width,
                    markevery=options.every, alpha=options.opacity, label=labels.get(trace.key), gid=trace.key)
        if appearance.publication_guides and trace.reconstructed is not None:
            idx = trace.reconstructed & np.isfinite(trace.plotted_y)
            if idx.any():
                label = "Reconstructed" if "Reconstructed" not in ax.get_legend_handles_labels()[1] else None
                ax.scatter(trace.x[idx], trace.plotted_y[idx], facecolors="none", edgecolors=color, s=12, label=label)
        if uncertainty:
            stats = appearance.statistics
            shade = stats.color or color
            sd_label = labels.get(trace.key) if not visible else None
            lo, hi = sd_bounds(trace)
            if stats.sd == "bars":
                errors = [trace.plotted_y - lo, hi - trace.plotted_y] if trace.statistics_domain == "log10" else trace.sd
                ax.errorbar(trace.x, trace.plotted_y, yerr=errors, fmt="none", ecolor=shade,
                            alpha=options.opacity, label=sd_label)
            else:
                for section in band_sections(trace, trace.x, lo, hi):
                    xx = trace.x[section]
                    ax.fill_between(xx, lo[section], hi[section], facecolor=shade, alpha=stats.opacity, linewidth=0,
                                    label=sd_label)
                    sd_label = None
                    if stats.boundaries:
                        ax.plot(xx, lo[section], color=shade, linewidth=.6)
                        ax.plot(xx, hi[section], color=shade, linewidth=.6)
        if appearance.publication_guides and trace.excluded.any():
            ax.scatter(trace.x[trace.excluded], trace.y[trace.excluded], color="#888888", marker="x", s=10)
    plotting.box(ax, appearance.x.label or data.xlabel, appearance.y.label or data.ylabel)
    top = None
    if data.profile_axes.mode != "capacity":
        # The legacy profile formatter sets X limits, direction and ticks. Run
        # it first, so explicit Axis Properties take precedence.
        profile = data.profile_axes
        if appearance.x.range_mode == "auto":
            profile = profile.model_copy(update={"low": None, "high": None})
        top = plotting.composition_axes(ax, profile, data.secondary, appearance.x.label or data.xlabel)
        if appearance.x.label:
            ax.set_xlabel(appearance.x.label, parse_math=False)
    ax.xaxis.label.set_parse_math(False)
    ax.yaxis.label.set_parse_math(False)
    if data.x_quantity == RELATIVE_CAPACITY:
        decorate(ax.xaxis.label, appearance.x.label or data.xlabel)
    if data.plot in {"differential", "waterfall"}:
        notes = {warning for warning in data.warnings if "reconstruct" in warning.lower() or "interpolat" in warning.lower()
                 or "resampl" in warning.lower()}
        notes.update("Uniform Q(V) resampling" for trace in data.series
                     if trace.interpolation is not None and "spacing" in trace.interpolation)
        fig._cyclara_processing = sorted(set(getattr(fig, "_cyclara_processing", ())) | notes)
    if data.rate and data.rate.mode != "actual":
        if data.stages:
            xlim = (.5, len(data.stages) + .5)
            if appearance.x.low is None:
                ax.set_xlim(*xlim)
            ax.set_xticks(range(1, len(data.stages) + 1))
    elif data.x_quantity == "Cycle" and not appearance.x.logarithmic:
        ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    for axis, settings, scale, limits, current, side, opposite in (
        (ax.xaxis, appearance.x, ax.set_xscale, ax.set_xlim, ax.get_xlim, "bottom", "top"),
        (ax.yaxis, appearance.y, ax.set_yscale, ax.set_ylim, ax.get_ylim, "left", "right"),
    ):
        ax.spines[side].set_linewidth(settings.width)
        ax.spines[opposite].set_linewidth(settings.width)
        if settings.line_color:
            ax.spines[side].set_color(settings.line_color)
            axis.set_tick_params(which="both", color=settings.line_color)
        ax.spines[opposite].set_visible(appearance.frame == "full")
        length = settings.length if appearance.paper_defaults else settings.length * .6
        axis.set_tick_params(which="major", length=length, width=settings.width,
                             direction=settings.direction, **{opposite: appearance.frame == "full"})
        axis.set_tick_params(which="minor", length=settings.minor_length or settings.length * 0.35, width=settings.minor_width or settings.width,
                             direction=settings.direction, **{opposite: appearance.frame == "full"})
        if settings.logarithmic:
            scale("log", nonpositive="mask")
        if settings.low is not None:
            limits(*sorted((settings.low, settings.high), reverse=settings.reversed))
        elif settings.reversed:
            axis.set_inverted(True)
        if spacing := safe_spacing(settings, *sorted(current())):
            axis.set_major_locator(MultipleLocator(spacing))
        if settings.minor and not settings.logarithmic:
            lo, hi = sorted(current())
            interval = settings.minor_interval
            axis.set_minor_locator(MultipleLocator(interval) if interval and hi - lo <= 500 * interval
                                   else AutoMinorLocator(2) if appearance.paper_defaults else AutoMinorLocator())
        if settings.precision is not None and not settings.logarithmic:
            axis.set_major_formatter(FormatStrFormatter(f"%.{settings.precision}f"))
        if settings.scientific and not settings.logarithmic:
            from matplotlib.ticker import ScalarFormatter
            formatter = ScalarFormatter(useMathText=True)
            formatter.set_powerlimits((0, 0))
            axis.set_major_formatter(formatter)
    if appearance.grid is not None:
        ax.grid(appearance.grid)
    if appearance.background:
        ax.set_facecolor(appearance.background)
    if appearance.title:
        ax.set_title(appearance.title, parse_math=False)
    draw_annotations(ax, appearance.annotations)
    xlim, ylim = ax.get_xlim(), ax.get_ylim()
    boundaries = set()
    for stage, label in data.stages:
        lo, hi = stage.start - .5, stage.end + .5
        if stage.shade:
            ax.axvspan(lo, hi, color="gray", alpha=.12, zorder=0)
        if stage.boundaries:
            boundaries.update((lo, hi))
        top = stage.position == "top"
        ax.text(lo + (hi - lo) * stage.label_fraction, .96 if top else .04, label, ha="center",
                va="top" if top else "bottom", color=stage.color or None,
                transform=ax.get_xaxis_transform(), clip_on=True, parse_math=False)
    for value in sorted(boundaries):
        ax.axvline(value, color="gray", linestyle=":", linewidth=.7)
    if data.extraction_marker and data.series:
        mode, value = data.extraction_marker
        vertical = mode == "voltage_at_capacity"
        if not (appearance.x if vertical else appearance.y).logarithmic or value > 0:
            (ax.axvline if vertical else ax.axhline)(value, color="#CC6677", linestyle="--")
    if boundaries or data.stages or data.extraction_marker or appearance.annotations:
        ax.set_xlim(xlim)
        ax.set_ylim(ylim)
    if data.plot == "differential" and (data.native_differential or appearance.differential_guides) and data.series:
        from .differential_guides import draw_guides

        draw_guides(ax, ("Discharge", "Charge"), plotting.JOURNALS[journal].small_pt,
                    appearance.potential_axis, appearance.differential_guides)
    if branch_legend(data) and appearance.legend != "hidden":
        for label, fill in (("Charge", "none"), ("Discharge", "black")):
            ax.plot([], [], linestyle="none", marker="o", markeredgecolor="black",
                    markerfacecolor=fill, label=label)
    from .legend_layout import mpl_legend

    default_legend = {"loc": appearance.legend}
    if appearance.legend == "default":
        default_legend = {"loc": "best" if panel or data.secondary else "lower left", "ncols": min(3, len(data.series))}
        if appearance.paper_defaults and not panel and labels:
            captions = list(labels.values())
            ncol = plotting._ncol(len(captions), ax, max(captions, key=len))
            if appearance.y.low is None:
                plotting.legend_band(ax, len(captions), ncol, "top")
            default_legend = {"loc": "upper left", "ncols": ncol}
        elif not panel and not data.secondary:
            default_legend["bbox_to_anchor"] = (0, 1.01)
    entries = list(zip(*ax.get_legend_handles_labels()))
    if interactive:
        from matplotlib.lines import Line2D

        labels = {label for _, label in entries}
        groups = shown_legend_groups(data)
        for label, group in groups:
            if label in labels:
                continue
            trace = next((t for t in group if not appearance.curves.get(t.key, CurveOptions()).visible
                          and (not data.statistics_available or
                               (appearance.statistics.mean if t.sd is not None else appearance.statistics.individuals)
                               or (t.sd is not None and appearance.statistics.sd != "none"))), None)
            if trace is not None:
                options, color, line, (_, marker), filled, _ = curve_presentation(data, trace)
                sample = Line2D([], [], color=color, linestyle=mpl_line(line), marker=marker,
                                markerfacecolor=color if filled else "none", markersize=options.size,
                                linewidth=options.width, alpha=.35)
                entries.append((sample, label))
                labels.add(label)
        order = {label: i for i, (label, _) in enumerate(groups)}
        entries.sort(key=lambda entry: order.get(entry[1], len(order)))
    mpl_legend(ax, entries, appearance, default_legend)
    if appearance.font or appearance.font_size:
        from matplotlib.text import Text
        for label in ax.findobj(Text):
            if appearance.font:
                label.set_fontfamily(appearance.font)
            if appearance.font_size:
                label.set_fontsize(appearance.font_size)
    if ax.get_legend() is not None and appearance.legend_font_size is not None:
        for label in ax.get_legend().get_texts():
            label.set_fontsize(appearance.legend_font_size)
    if data.waterfall is not None and data.waterfall.labels:
        from .waterfall import tick_labels
        if ticks := tick_labels(data):
            lim = ax.get_xlim() if data.waterfall.vertical else ax.get_ylim()
            (ax.set_xticks if data.waterfall.vertical else ax.set_yticks)(*[list(part) for part in zip(*ticks)])
            (ax.set_xlim if data.waterfall.vertical else ax.set_ylim)(lim)
    decorate(ax.title, appearance.title, **appearance.title_style.model_dump())
    from .native_publication import axis_visibility, secondary_delta
    from .plot_edit import AxisOptions
    if top is not None:
        decorate(top.xaxis.label, top.get_xlabel())
        secondary_delta(top, AxisOptions(), appearance.top)
    for axis, options in ((ax.xaxis, appearance.x), (ax.yaxis, appearance.y)):
        style = {"family": options.font, "size": options.font_size}
        style.update({k: v for k, v in options.text_style.model_dump().items() if v not in ("", None)})
        decorate(axis.label, axis.label.get_text(), **style)
        if options.tick_labels:
            from matplotlib.ticker import FuncFormatter
            formatter = axis.get_major_formatter()
            formatter.set_locs(axis.get_majorticklocs())
            overrides = {float(key): text for key, text in options.tick_labels.items()
                         if _finite_tick(key)}
            axis.set_major_formatter(FuncFormatter(
                lambda value, pos, original=formatter, labels=overrides:
                mpl_text(labels[value]) if value in labels else original(value, pos)))
        for label in (axis.get_offset_text(), *axis.get_ticklabels(which="both")):
            decorate(label, **({"family": options.font, "size": options.font_size}
                              | {k: v for k, v in options.tick_style.model_dump().items() if v not in ("", None)}))
    axis_visibility(ax, ax.xaxis, appearance.x, "bottom")
    axis_visibility(ax, ax.yaxis, appearance.y, "left")
    if ax.get_legend() is not None:
        for label in (*ax.get_legend().get_texts(), ax.get_legend().get_title()):
            decorate(label, **appearance.legend_style.model_dump())
    return fig
