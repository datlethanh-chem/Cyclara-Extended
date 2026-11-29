"""Regional contributions from measured, acquisition-order capacity profiles."""
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Literal
from uuid import uuid4

import numpy as np
from pydantic import Field, model_validator

from ..composition import chronology, profile_coordinates
from ..cycling import CAPACITY_UNITS, cumulative_charge
from ..differential import LinearInterpolation, detect_branch_voltage_noise
from .plot_edit import Color, Number, Options, PlotAppearance
from .quantitative import crossings, replicate_points

RegionMetric = Literal["capacity", "stacked", "percentage", "retention"]
REGION_METRICS = {"capacity": "Region capacity", "stacked": "Stacked capacity", "percentage": "Branch contribution (%)",
                  "retention": "Region retention (%)"}
CYCLE_BRANCHES = ("charge", "discharge")


class CapacityRegion(Options):
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=80)
    axis: Literal["voltage", "composition"] = "voltage"
    lower: Number
    upper: Number
    branch: Literal["charge", "discharge", "both"] = "both"
    color: Color = "#0072B2"

    @model_validator(mode="after")
    def increasing(self):
        if not self.name.strip() or self.lower >= self.upper:
            raise ValueError("Enter a region name and two increasing limits.")
        return self


class RegionSettings(Options):
    regions: list[CapacityRegion] = Field(default_factory=list, max_length=40)
    metric: RegionMetric = "capacity"
    normalization: Literal["native", "absolute", "specific", "areal"] = "native"
    reference_cycle: int | None = Field(default=None, ge=1)
    complete_history: bool = False
    shown: bool = False

    @model_validator(mode="after")
    def unique(self):
        if len({r.id for r in self.regions}) != len(self.regions):
            raise ValueError("Region identifiers must be unique.")
        names = [(r.name.strip().casefold(), branch) for r in self.regions for branch in directions(r.branch)]
        if len(set(names)) != len(names):
            raise ValueError("Use a unique region name within each branch.")
        return self


def directions(branch):
    return CYCLE_BRANCHES if branch == "both" else (branch,)


@dataclass(frozen=True)
class RegionResult:
    dataset: str
    cycle: int
    branch: str
    region: str
    coordinate: str
    limit_unit: str
    lower: float
    upper: float
    capacity: float | None
    capacity_unit: str
    contribution_pct: float | None
    reference_cycle: int | None
    retention_pct: float | None
    status: str
    dataset_id: str
    region_id: str


def measured_profile(run, branch, axis, composition_entry=None):
    """Return x, cumulative mAh and measured edge support, including pauses."""
    tab, seg, settings = run.tab, run.seg, run.settings
    charge = cumulative_charge(tab, seg, branch, settings.use_instrument_dq) / 3.6
    connected = np.asarray(seg.edges.supported[branch.start:branch.end], dtype=bool).copy()
    if tab.paused is not None:
        pauses = np.asarray(tab.paused)
        rows = np.flatnonzero(pauses) if pauses.dtype == bool else pauses.astype(int)
        inside = rows[(rows > branch.start) & (rows <= branch.end)]
        connected[inside - branch.start - 1] = False

    if axis == "composition":
        if composition_entry is None:
            return None
        _, x = profile_coordinates(tab, seg, settings, branch, composition_entry)
    else:
        if tab.e is None:
            return None
        x = np.array(tab.e[branch.rows], dtype=float, copy=True)
        # Applied automatic and manual exclusions are already in run.tab. Reuse
        # the detector for optional local ICA cleaning, without deriving a curve.
        options = run.interpolation
        if isinstance(options, LinearInterpolation) and options.auto_clean:
            points = detect_branch_voltage_noise(tab, seg, settings, branch, options)
            excluded = [p.row - branch.start for p in points if p.excluded]
            x[excluded] = np.nan
    return x, charge, connected


def sections(x, q, connected):
    """Continuous runs of measured points. Include isolated exact observations."""
    finite = np.isfinite(x) & np.isfinite(q)
    links = connected & finite[:-1] & finite[1:]
    starts = np.flatnonzero(finite & ~np.r_[False, links])
    ends = np.flatnonzero(finite & ~np.r_[links, False]) + 1
    return tuple(slice(lo, hi) for lo, hi in zip(starts, ends))


def region_capacity(profile, lower, upper, label="Coordinate"):
    """Require a unique crossing at both limits on one supported trajectory."""
    if profile is None:
        return None, "No valid coordinate or composition anchor"
    x, q, linked = profile
    spans = sections(x, q, linked)
    endpoints = ([], [])
    for n, span in enumerate(spans):
        for target, results in zip((lower, upper), endpoints):
            values, plateau = crossings(x[span], q[span], target)
            if plateau:
                return None, f"Ambiguous {label.lower()} plateau at {target:g}"
            results.extend((n, value) for value in values)
    if any(len(matches) > 1 for matches in endpoints):
        return None, f"Multiple {label.lower()} crossings at a region limit"
    if any(not matches for matches in endpoints):
        return None, "Incomplete region: boundary outside measured support or inside a gap"
    (a, q1), (b, q2) = (matches[0] for matches in endpoints)
    if a != b:
        return None, "Region crosses an unsupported interval or cleaning gap"
    return abs(float(q2 - q1)), "Valid"


def _overlaps(regions, branch):
    for axis in ("voltage", "composition"):
        bounds = sorted((r.lower, r.upper) for r in regions if r.axis == axis and branch in directions(r.branch))
        if any(hi > nlo for (_, hi), (nlo, _) in zip(bounds, bounds[1:])):
            return True
    return False


def analyse_regions(rec, run, config, cycles, branch_choice, normalization, voltage_problem="", reference_override=None):
    """Evaluate each region per cycle and branch. Missing limits stay missing."""
    from .comparison import _capacity_settings, _denominator

    s = _capacity_settings(run.settings, normalization)
    scale = _denominator(s) if s is not None else None
    requested_ref = reference_override or config.reference_cycle or run.settings.reference_cycle
    wanted = set(cycles)
    measure = wanted | (set(run.all_cycles) if requested_ref == "first" else {requested_ref})
    pairs = {pair.index: pair for pair in run.seg.pairs if pair.index in measure}
    definitions = [region for region in config.regions if set(directions(region.branch)) & set(directions(branch_choice))]
    material = rec.composition
    entries = (chronology(run.tab, run.seg, run.settings, material, measure)
               if material and any(r.axis == "composition" for r in definitions) else {})
    profiles = {}
    for region in definitions:
        for side in directions(region.branch):
            if side not in directions(branch_choice):
                continue
            results = {}
            for cycle in sorted(measure):
                pair = pairs.get(cycle)
                branch = getattr(pair, side) if pair else None
                if branch is None:
                    results[cycle] = (None, None, "Missing branch")
                    continue
                if region.axis == "voltage" and voltage_problem:
                    results[cycle] = (None, None, voltage_problem)
                    continue
                key = branch.index, region.axis
                if key not in profiles:
                    profiles[key] = measured_profile(run, branch, region.axis, entries.get(branch.index))
                profile = profiles[key]
                amount, status = region_capacity(profile, region.lower, region.upper, region.axis)
                total = float(profile[1][-1]) if profile is not None else None
                if amount is not None and (not branch.complete or not profile[2].all() or not total or not np.isfinite(total)):
                    total = None
                    status = "Valid region; total branch capacity unavailable"
                results[cycle] = amount, total, status
            reference = (next((cycle for cycle, (amount, _, _) in results.items() if amount is not None and amount > 0), None)
                         if requested_ref == "first" else requested_ref)
            baseline = results[reference][0] if reference is not None else None
            for cycle in sorted(wanted):
                amount, total, status = results[cycle]
                relative = amount / baseline * 100 if amount is not None and baseline is not None and baseline > 0 else None
                percent = amount / total * 100 if amount is not None and total is not None else None
                if amount is not None and relative is None:
                    status += f"; cycle {reference} reference unavailable or zero" if reference else "; no valid reference cycle"
                if amount is not None and scale is None:
                    status += "; missing mass or area for normalization"
                yield RegionResult(rec.label, cycle, side, region.name, region.axis, "V" if region.axis == "voltage" else "x", region.lower, region.upper,
                                   amount / scale if amount is not None and scale is not None else None,
                                   CAPACITY_UNITS[normalization], percent, reference, relative, status,
                                   rec.dataset_id, region.id)


def comparison_data(records, options):
    from ..workflow import parse_cycles
    from .comparison import ComparisonData, Series, _potential_conflict, ref_text
    from .plot_edit import CurveOptions

    rows, series, warnings = [], [], []
    signatures = defaultdict(lambda: defaultdict(list))
    stack_blocked = set()
    metric = options.region_metric
    field = {"capacity": "capacity", "stacked": "capacity", "percentage": "contribution_pct",
             "retention": "retention_pct"}[metric]
    multiple = sum(member.enabled for member in options.members.values()) > 1
    for rec in records:
        member = options.members.get(rec.dataset_id)
        if member is None or not member.enabled:
            continue
        config = options.region_definitions.get(rec.dataset_id, rec.capacity_regions)
        label = member.label.strip() or rec.label
        run = rec.valid_run()
        if run is None or not config.regions:
            warnings.append(f"{label}: {'current results unavailable' if run is None else 'no capacity regions configured'}.")
            continue
        if run.settings.charge is None:
            warnings.append(f"{label}: confirm the charge and discharge convention.")
            continue
        voltage_problem = _potential_conflict(run) or (
            "Confirm the cell configuration and voltage reference"
            if not (run.settings.terminal_voltage or run.settings.reference) else "")
        cycles = run.all_cycles if options.complete_history else parse_cycles(member.cycles, run.all_cycles)
        override = (None if member.retention == "default" else "first"
                    if member.retention == "first" else int(member.retention))
        found = tuple(replace(row, dataset=label) for row in analyse_regions(
            rec, run, config, cycles, member.branch, options.normalization, voltage_problem, override))
        rows.extend(found)
        tracks = defaultdict(list)
        for row in found:
            tracks[row.region_id, row.branch].append(row)
        for side in directions(member.branch):
            if _overlaps(config.regions, side):
                warnings.append(f"{label} {side}: regions overlap. Summing them can double-count capacity.")
                stack_blocked.add((rec.dataset_id, side))
            if len({r.axis for r in config.regions if side in directions(r.branch)}) > 1:
                stack_blocked.add((rec.dataset_id, side))
                if metric == "stacked":
                    warnings.append(f"{label} {side}: voltage and composition regions cannot share a stack.")
        for definition in config.regions:
            for side in directions(definition.branch):
                if not (points := tracks.get((definition.id, side))):
                    continue
                x = np.array([p.cycle for p in points])
                y = np.array([getattr(p, field) for p in points], dtype=float)
                track = Series(rec.dataset_id, f"{label} · {definition.name}" if multiple else definition.name,
                               definition.color, rec.source_name, rec.source_fingerprint or rec.dataset_id,
                               None, side, x, y, plot="capacity_regions", point_numbers=x,
                               point_scope=f"region:{definition.id}-{side}:",
                               excluded=np.zeros(len(x), dtype=bool), default_symbol="circle", group=member.group.strip(),
                               track_id=f"{definition.id}-{side}")
                series.append(track)
                material = rec.composition
                scale = ((run.settings.terminal_voltage, ref_text(run.settings.reference or ""))
                         if definition.axis == "voltage" else
                         ((material.ion.casefold(), material.formula.casefold(), material.molar_mass,
                           material.electrons, material.charge_reaction, material.reference, material.start_branch)
                          if material else ()))
                signature = (definition.axis, definition.lower, definition.upper, scale,
                             points[0].reference_cycle if metric == "retention" else None)
                signatures[definition.name.strip().casefold(), side][signature].append(track)
    means = []
    for (name, side), variants in signatures.items():
        if len(variants) > 1:
            warnings.append(f"{name} {side}: incompatible region limits, coordinate scales or references.")
        if not options.replicate_statistics or metric == "stacked":
            continue
        grouped = defaultdict(list)
        for tracks in variants.values():
            for group in {track.group for track in tracks} - {""}:
                grouped[group].append([trace for trace in tracks if trace.group == group])
        for group, matches in grouped.items():
            if len(matches) > 1:
                warnings.append(f"{group} · {name} {side}: no pooled mean for incompatible regions.")
                continue
            tracks = matches[0]
            values = replicate_points(tracks, {trace.dataset_id: group for trace in tracks}, warnings)[group, side]
            xs = np.array(sorted(values))
            mean, sd, counts = zip(*(values[int(x)] for x in xs))
            if not any(counts):
                continue
            style = options.group_styles.get(group, CurveOptions())
            template = tracks[0]
            region = next(row.region for row in rows if row.region.casefold().strip() == name)
            means.append(replace(template, dataset_id=f"group:{group}", label=f"{style.label or group} · {region} mean",
                                 color=style.color or template.color, source="", sha256="", x=xs,
                                 y=np.asarray(mean, dtype=float), sd=np.asarray(sd, dtype=float), contributors=counts,
                                 point_numbers=xs, excluded=np.zeros(len(xs), dtype=bool)))
    if options.replicate_statistics and metric == "stacked":
        warnings.append("Stacks show individual cells. Select a line metric for replicate means and SD.")
    appearance = options.appearance.get("capacity_regions", PlotAppearance())
    if metric == "stacked" and (appearance.x.logarithmic or appearance.y.logarithmic):
        warnings.append("Capacity stacks use linear axes and a zero baseline.")
        appearance = appearance.model_copy(update={
            side: getattr(appearance, side).model_copy(update={"logarithmic": False}) for side in ("x", "y")})
    if any(row.status != "Valid" for row in rows):
        warnings.append("See the Capacity regions table for missing boundaries, branch totals and references.")
    ylabel = {"percentage": "Contribution to branch capacity", "retention": "Region capacity retention"}.get(
        metric, "Region capacity")
    unit = "%" if metric in {"percentage", "retention"} else CAPACITY_UNITS[options.normalization]
    return ComparisonData("capacity_regions", "Cycle", "", ylabel, unit, (*series, *means),
                          tuple(dict.fromkeys(warnings)), appearance,
                          region_results=tuple(rows), stack_regions=metric == "stacked",
                          nonstackable=frozenset(stack_blocked))


def stacks(data):
    """Same complete, non-overlapping stacks in both renderers. Hidden series remain independent."""
    from .plot_edit import visible_curve

    lanes = defaultdict(list)
    for trace in data.series:
        lane = trace.dataset_id, trace.branch
        if lane not in data.nonstackable:
            lanes[lane].append(trace)
    segments = {}
    width = .82 / max(1, len(lanes))
    for i, traces in enumerate(lanes.values()):
        common = set.intersection(*(set(trace.x[np.isfinite(trace.plotted_y)]) for trace in traces))
        x = np.array(sorted(common))
        if not x.size:
            continue
        bottom = np.zeros(len(x))
        for trace in traces:
            if not visible_curve(data, trace):
                continue
            heights = trace.plotted_y[np.searchsorted(trace.x, x)]
            segments[trace.key] = (x - .41 + width * (i + .5), bottom.copy(), heights, width * .9)
            bottom += heights
    return segments
