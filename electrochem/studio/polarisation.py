"""Voltage differences on overlapping, measured charge and discharge coordinates."""
from collections import defaultdict
from dataclasses import dataclass, replace
from math import isfinite
from typing import Literal
from uuid import uuid4

import numpy as np
from pydantic import Field, model_validator

from ..composition import chronology, profile_coordinates
from .capacity_regions import measured_profile, sections
from .peak_tracking import track
from .plot_edit import Color, CurveOptions, Number, Options, PlotAppearance
from .quantitative import replicate_points, summarize

Axis = Literal["composition", "common_capacity"]
Mode = Literal["overview", "average_voltage", "hysteresis", "curve", "positions", "peaks", "regions", "energy"]
Quantity = Literal["difference", "charge", "discharge"]
UNITS = {"composition": "x", "common_capacity": "mAh/g"}
AXES = {"composition": "Apparent composition x", "common_capacity": "Common signed capacity"}
MODES = {"average_voltage": "Average charge and discharge potential",
         "hysteresis": "Full-cycle average voltage hysteresis",
         "curve": "Hysteresis vs. common coordinate", "positions": "Potential at selected positions",
         "peaks": "Peak potential separation", "regions": "Region-average hysteresis", "energy": "Energy efficiency"}
QUANTITIES = {"difference": "Charge − discharge", "charge": "Charge potential", "discharge": "Discharge potential"}
VALID = "Valid"


class Position(Options):
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=80)
    axis: Axis = "composition"
    value: Number
    color: Color = "#0072B2"


class PeakPair(Options):
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=80)
    charge_id: str = Field(min_length=1, max_length=64)
    discharge_id: str = Field(min_length=1, max_length=64)
    color: Color = "#0072B2"


class PolarisationSettings(Options):
    mode: Mode = "overview"
    axis: Axis = "composition"
    grid_points: int = Field(default=201, ge=11, le=5001)
    quantity: Quantity = "difference"
    unit: Literal["V", "mV"] = "mV"
    complete_history: bool = False
    positions: list[Position] = Field(default_factory=list, max_length=40)
    peak_pairs: list[PeakPair] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def unique(self):
        for definitions in (self.positions, self.peak_pairs):
            names = {item.name.strip().casefold() for item in definitions}
            if "" in names or len(names) != len(definitions) or len({item.id for item in definitions}) != len(definitions):
                raise ValueError("Use unique, nonblank names and identifiers.")
        return self


@dataclass(frozen=True)
class PolarisationResult:
    dataset: str
    cycle: int
    analysis: str
    name: str = ""
    coordinate: float | None = None
    coordinate_unit: str = ""
    lower: float | None = None
    upper: float | None = None
    charge_V: float | None = None
    discharge_V: float | None = None
    difference_V: float | None = None
    difference_mV: float | None = None
    energy_efficiency_pct: float | None = None
    status: str = VALID
    dataset_id: str = ""
    definition_id: str = ""


def voltage_spans(coordinate, voltage, connected):
    """Monotone, linked XY spans with no interpolation across repeated, ambiguous x."""
    out = []
    if not len(coordinate):
        return out
    for span in sections(coordinate, voltage, connected):
        x, y = coordinate[span], voltage[span]
        if x[0] > x[-1]:
            x, y = x[::-1], y[::-1]
        delta = np.diff(x)
        if np.any(delta < 0):
            continue
        # Collapse identical paired observations. If charge did not move but
        # voltage did, remove that ambiguous x and break both adjacent links.
        starts = np.r_[0, np.flatnonzero(delta > 0) + 1]
        ambiguous = np.minimum.reduceat(y, starts) != np.maximum.reduceat(y, starts)
        x, y = x[starts], y[starts]
        valid = ~ambiguous
        for keep in sections(x, np.where(valid, y, np.nan), np.ones(len(x) - 1, dtype=bool)):
            out.append((x[keep], y[keep]))
    return sorted(out, key=lambda xy: xy[0][0])


def aligned_profiles(run, pair, entries, axis):
    """Voltage on coordinates that share the same existing coulometric anchor."""
    branches = pair.charge, pair.discharge
    if any(branch is None for branch in branches):
        return (), (), "Missing charge or discharge branch"
    anchors = [entries.get(branch.index) for branch in branches]
    if any(anchor is None for anchor in anchors) or anchors[0][0] != anchors[1][0]:
        return (), (), "No shared coulometric anchor for charge and discharge"
    profiles = []
    for branch, entry in zip(branches, anchors):
        voltage = measured_profile(run, branch, "voltage")
        if voltage is None:
            return (), (), "No measured voltage"
        signed, apparent = profile_coordinates(run.tab, run.seg, run.settings, branch, entry)
        profiles.append(voltage_spans(apparent if axis == "composition" else signed, voltage[0], voltage[2]))
    return profiles[0], profiles[1], VALID if all(profiles) else "No supported voltage profile"


def paired_spans(charge, discharge):
    """Intersect supported spans and preserve every native knot in each overlap."""
    i = j = 0
    while i < len(charge) and j < len(discharge):
        cx, cv = charge[i]
        dx, dv = discharge[j]
        lo, hi = max(cx[0], dx[0]), min(cx[-1], dx[-1])
        if lo < hi:
            xx = np.unique(np.r_[lo, cx[(cx > lo) & (cx < hi)], dx[(dx > lo) & (dx < hi)], hi])
            yield xx, np.interp(xx, cx, cv), np.interp(xx, dx, dv)
        if cx[-1] <= dx[-1]:
            i += 1
        if dx[-1] <= cx[-1]:
            j += 1


def potential_at(spans, value):
    matches = [float(np.interp(value, xx, yy)) for xx, yy in spans if xx[0] <= value <= xx[-1]]
    return matches[0] if len(matches) == 1 else None


def region_average(spans, lo, hi):
    """Average on one fully supported affine-capacity interval, using exact linear knots."""
    candidates = [(x, charge, discharge) for x, charge, discharge in spans if x[0] <= lo < hi <= x[-1]]
    if len(candidates) != 1:
        return None, None
    x, charge, discharge = candidates[0]
    grid = np.r_[lo, x[(x > lo) & (x < hi)], hi]
    return tuple(float(np.trapezoid(np.interp(grid, x, y), grid) / (hi - lo)) for y in (charge, discharge))


def _sample(spans, points):
    if not spans:
        return ()
    grid = np.linspace(spans[0][0][0], spans[-1][0][-1], points)
    sampled = []
    for x, charge, discharge in spans:
        xx = np.r_[x[0], grid[(grid > x[0]) & (grid < x[-1])], x[-1]]
        sampled.append((xx, np.interp(xx, x, charge), np.interp(xx, x, discharge)))
    return tuple(sampled)


def _voltages(row, charge, discharge, status=VALID):
    finite = lambda value: value if value is not None and np.isfinite(value) else None
    charge, discharge = finite(charge), finite(discharge)
    difference = charge - discharge if charge is not None and discharge is not None else None
    return replace(row, charge_V=charge, discharge_V=discharge, difference_V=difference,
                   difference_mV=1000 * difference if difference is not None else None, status=status)


def cycle_rows(rec, run, cycles, analysis, label=None):
    """Read the existing full-cycle results and their eligibility."""
    results = {row.cycle: row for row in run.an.cycles if row.complete}
    for cycle in cycles:
        row = results.get(cycle)
        output = PolarisationResult(label or rec.label, cycle, analysis, dataset_id=rec.dataset_id)
        if not row:
            yield replace(output, status="No complete cycle")
            continue
        charge, discharge = row.average_charge_voltage_V, row.average_discharge_voltage_V
        output = _voltages(output, charge, discharge)
        difference = row.average_voltage_hysteresis_V
        value = row.energy_efficiency_pct
        available = {"energy": value is not None, "average_voltage": charge is not None and discharge is not None,
                     "hysteresis": difference is not None}
        status = VALID if available.get(analysis, difference is not None) else "Full-cycle result withheld"
        yield replace(output, difference_V=difference, difference_mV=difference * 1000 if difference is not None else None,
                      energy_efficiency_pct=value, status=status)


def _peak_rows(rec, run, config, cycles, base):
    if not config.peak_pairs:
        return
    peaks = {peak.id: peak for peak in rec.peak_tracking.peaks}
    fits = {(key, row.cycle): row for key, row in track(rec.label, run.dqde_curves(cycles), cycles, peaks.values())}
    for definition in config.peak_pairs:
        charge_peak, discharge_peak = peaks.get(definition.charge_id), peaks.get(definition.discharge_id)
        if any(peak is None or peak.branch != side for peak, side in ((charge_peak, "charge"), (discharge_peak, "discharge"))):
            for cycle in cycles:
                yield base(cycle, definition.name, definition.id, status="Pair refers to an unavailable peak")
            continue
        for cycle in cycles:
            charge, discharge = fits[definition.charge_id, cycle], fits[definition.discharge_id, cycle]
            status = (VALID if charge.potential_V is not None and discharge.potential_V is not None else
                      f"Charge: {charge.status}. Discharge: {discharge.status}.")
            yield _voltages(base(cycle, definition.name, definition.id), charge.potential_V, discharge.potential_V, status)


def analyze(rec, run, config, cycles, mode, label, regions=None):
    """Return numerical rows, plus exact common knots when field data are curves."""
    def base(cycle, name="", key="", **fields):
        return PolarisationResult(label, cycle, mode, name=name, dataset_id=rec.dataset_id, definition_id=key, **fields)

    if mode in {"average_voltage", "hysteresis", "energy"}:
        return tuple(cycle_rows(rec, run, cycles, mode, label)), {}
    if mode == "peaks":
        return tuple(_peak_rows(rec, run, config, cycles, base)), {}
    regions = rec.capacity_regions.regions if regions is None else regions
    if (mode == "positions" and not config.positions) or (mode == "regions" and not regions):
        return (), {}

    rows, exact = [], {}
    mass = run.settings.active_mass_mg
    prerequisite = (
        "Configure the coulometric composition anchor in Profiles" if rec.composition is None else
        "Common coordinates require a confirmed positive active mass" if mass is None or not isfinite(mass) or mass <= 0
        else "")
    entries = {} if prerequisite else chronology(run.tab, run.seg, run.settings, rec.composition, cycles)
    pairs = {p.index: p for p in run.seg.pairs}
    for cycle in cycles:
        pair = pairs.get(cycle)
        profiles = {}

        def profile(axis):
            if axis not in profiles:
                if prerequisite or pair is None:
                    c, d, status = (), (), prerequisite or "Missing paired cycle"
                else:
                    c, d, status = aligned_profiles(run, pair, entries, axis)
                profiles[axis] = c, d, tuple(paired_spans(c, d)), status
            return profiles[axis]

        if mode == "curve":
            _, _, shared, status = profile(config.axis)
            if not shared:
                rows.append(base(cycle, coordinate_unit=UNITS[config.axis],
                                 status=status if status != VALID else "No overlapping measured coordinate range"))
                continue
            exact[cycle] = shared
            for x, charge, discharge in _sample(shared, config.grid_points):
                rows.extend(_voltages(base(cycle, coordinate=float(v), coordinate_unit=UNITS[config.axis]), float(vc), float(vd))
                            for v, vc, vd in zip(x, charge, discharge))
        elif mode == "positions":
            for pos in config.positions:
                charge, discharge, _, status = profile(pos.axis)
                vc, vd = potential_at(charge, pos.value), potential_at(discharge, pos.value)
                if status == VALID and (vc is None or vd is None):
                    status = "Position outside unique measured support of both branches"
                rows.append(_voltages(base(cycle, pos.name, pos.id, coordinate=pos.value, coordinate_unit=UNITS[pos.axis]),
                                      vc, vd, status))
        elif mode == "regions":
            for region in regions:
                row = base(cycle, region.name, region.id, lower=region.lower, upper=region.upper,
                           coordinate_unit="x" if region.axis == "composition" else "V")
                if region.axis != "composition" or region.branch != "both":
                    rows.append(replace(row, status="Region must use common composition limits and both branches"))
                    continue
                _, _, shared, status = profile("composition")
                vc, vd = region_average(shared, region.lower, region.upper)
                if vc is None and status == VALID:
                    status = "Incomplete region: limits span an unsupported gap or exceed overlap"
                rows.append(_voltages(row, vc, vd, status))
    return tuple(rows), exact


def _axis_signature(material, axis):
    if material is None:
        return ()
    anchor = (material.reference, material.reference_cycle if material.reference == "continuous" else None,
              material.start_branch)
    if axis == "common_capacity":
        return (*anchor, tuple(sorted(cycle for cycle, _ in material.overrides)))
    # Explicit x offsets are meaningful parts of a composition calibration.
    return (*anchor, material.ion.casefold(), material.formula.casefold(), material.slope, material.x0,
            tuple(sorted(material.overrides)))


def _spanned_values(spans, grid, value):
    values = np.full(len(grid), np.nan)
    occupied = np.zeros(len(grid), dtype=bool)
    for x, c, d in spans:
        lo, hi = np.searchsorted(grid, [x[0], x[-1]], side="left")
        if hi < len(grid) and grid[hi] == x[-1]:
            hi += 1
        sampled = np.interp(grid[lo:hi], x, value(c, d))
        values[lo:hi] = np.where(occupied[lo:hi], np.nan, sampled)
        occupied[lo:hi] = True
    return values


def _profile_statistics(traces, profiles, points, value, group, warnings):
    unique = {}
    for trace in traces:
        unique.setdefault(trace.sha256, trace)
    if len(unique) < len(traces):
        warnings.append(f"{group}: identical source files contribute once per cycle.")
    spans = [profiles[trace.dataset_id, trace.cycle] for trace in unique.values()]
    boundaries = np.unique([end for cell in spans for x, _, _ in cell for end in (x[0], x[-1])])
    grid = np.unique(np.r_[np.linspace(boundaries[0], boundaries[-1], points), boundaries,
                           boundaries[:-1] + np.diff(boundaries) / 2])
    values = [_spanned_values(cell, grid, value) for cell in spans]
    return grid, tuple(zip(*(summarize(point) for point in zip(*values))))


def comparison_data(records, options):
    from ..workflow import parse_cycles
    from .comparison import ComparisonData, LINE_STYLES, Series, _potential_conflict, group_color
    from .views import ref_text

    config = options.polarisation
    mode = "curve" if config.mode == "overview" else config.mode
    is_profile = mode == "curve"
    quantity = config.quantity if mode in {"curve", "positions"} else "difference"
    scale = 1000 if quantity == "difference" and config.unit == "mV" else 1
    unit = "%" if mode == "energy" else "V" if mode == "average_voltage" or quantity != "difference" else config.unit
    ylabel = {
        "energy": "Energy efficiency", "average_voltage": "Average potential",
        "hysteresis": "Full-cycle average voltage hysteresis", "regions": "Region-average voltage hysteresis",
        "peaks": "Charge–discharge peak separation",
    }.get(mode, "Voltage hysteresis" if quantity == "difference" else QUANTITIES[quantity])
    xlabel, xunit = (AXES[config.axis], UNITS[config.axis]) if is_profile else ("Cycle", "")
    rows, series, warnings, profiles = [], [], [], {}
    signatures = defaultdict(lambda: defaultdict(list))
    scales = set()
    axis_scales = set()
    cleaning = {}
    multiple = sum(member.enabled for member in options.members.values()) > 1

    def value(c, d):
        return (c - d) * scale if quantity == "difference" else c if quantity == "charge" else d

    for rec in records:
        member = options.members.get(rec.dataset_id)
        if member is None or not member.enabled:
            continue
        label = member.label.strip() or rec.label
        run = rec.valid_run()
        if run is None:
            warnings.append(f"{label}: current analysis unavailable.")
            continue
        reference = run.settings.reference
        reference_scale = run.settings.terminal_voltage, "" if run.settings.terminal_voltage else ref_text(reference or "")
        if not (run.settings.charge and (reference or run.settings.terminal_voltage)):
            warnings.append(f"{label}: confirm the cycling convention, cell configuration and voltage reference.")
            continue
        if problem := _potential_conflict(run):
            warnings.append(f"{label}: {problem}.")
            continue
        missing = []
        cycles = sorted(run.all_cycles if options.complete_history else
                        parse_cycles(member.cycles, run.all_cycles, missing, report_ranges=True))
        if missing:
            warnings.append(f"{label}: missing cycles or invalid entries: " + ", ".join(map(str, missing[:12])) + ".")
        if not cycles:
            warnings.append(f"{label}: no available cycles match the selection.")
            continue
        definitions = options.polarisation_definitions.get(rec.dataset_id, rec.polarisation)
        regions = options.region_definitions.get(rec.dataset_id, rec.capacity_regions).regions
        found, exact = analyze(rec, run, definitions.model_copy(update={
            "axis": config.axis, "grid_points": config.grid_points}), cycles, mode, label, regions)
        if not found:
            warnings.append(f"{label}: define positions or peak pairs in Polarisation, or regions in dQ/dV Evolution.")
            continue
        rows.extend(found)
        if run.tab.excluded_voltage_rows:
            cleaning[rec.dataset_id] = sorted(row + 1 for row in run.tab.excluded_voltage_rows)
        by_track = defaultdict(list)
        for row in found:
            by_track[row.definition_id].append(row)
        group = member.group.strip()
        scales.add(reference_scale)
        material = rec.composition

        def add(x, y, *, name="", key="", side="", color="", cycle=None, style="-", signature=()):
            if not np.isfinite(y).any() and (is_profile or not group or not options.replicate_statistics):
                return
            trace = Series(
                rec.dataset_id, f"{label} · {name}" if name and multiple else name or label,
                color or member.color or rec.display_color, rec.source_name, rec.source_fingerprint or rec.dataset_id,
                cycle, side, x, y, style=style, plot="polarisation", point_numbers=np.full(len(x), -1),
                excluded=np.zeros(len(x), dtype=bool), group=group, track_id=f"{mode}:{quantity}:{key}:{side}",
                default_symbol="none" if is_profile else "circle")
            series.append(trace)
            if group:
                signatures[group, name.strip().casefold(), side, cycle][(reference_scale, signature)].append(trace)

        if is_profile:
            axis_signature = _axis_signature(material, config.axis)
            if exact:
                axis_scales.add(axis_signature)
            for index, (cycle, spans) in enumerate(exact.items()):
                sampled = _sample(spans, config.grid_points)
                x = np.concatenate([np.r_[part, np.nan] for part, _, _ in sampled])[:-1]
                y = np.concatenate([np.r_[value(c, d), np.nan] for _, c, d in sampled])[:-1]
                profiles[rec.dataset_id, cycle] = spans
                add(x, y, cycle=cycle, signature=axis_signature, style=LINE_STYLES[index % len(LINE_STYLES)])
            continue

        positions = {item.id: item for item in definitions.positions}
        region_defs = {item.id: item for item in regions}
        peak_pairs = {item.id: item for item in definitions.peak_pairs}
        peaks = {item.id: item for item in rec.peak_tracking.peaks}
        for key, points in by_track.items():
            row = points[0]
            signature, color = (), ""
            if mode == "positions":
                position = positions[key]
                signature = position.axis, position.value, _axis_signature(material, position.axis)
                color = position.color
            elif mode == "regions":
                region = region_defs[key]
                signature = region.axis, region.lower, region.upper, region.branch, _axis_signature(material, region.axis)
                color = region.color
            elif mode == "peaks":
                pair = peak_pairs[key]
                signature = tuple((peak.label.casefold(), peak.minimum_V, peak.maximum_V) if peak else ()
                                  for peak in (peaks.get(pair.charge_id), peaks.get(pair.discharge_id)))
                color = pair.color
            x = np.array([point.cycle for point in points])
            fields = (("charge", "charge_V"), ("discharge", "discharge_V")) if mode == "average_voltage" else ((
                "", "energy_efficiency_pct" if mode == "energy" else f"{quantity}_V"),)
            for side, field in fields:
                y = np.asarray([getattr(point, field) for point in points], dtype=float)
                add(x, y * scale if field == "difference_V" else y, name=row.name, key=key, side=side, color=color,
                    signature=signature, style="--" if side == "discharge" else "-")

    if len(scales) > 1:
        warnings.append("Incompatible voltage reference scales or cell configurations. Enable compatible cells to overlay them.")
        series.clear()
    elif len(axis_scales) > 1:
        warnings.append("Incompatible coordinate calibrations. Select cells with matching composition and anchor settings.")
        series.clear()
    elif options.replicate_statistics:
        for (group, name, side, cycle), variants in signatures.items():
            if len(variants) != 1:
                warnings.append(f"{group} · {name or side or ylabel}: incompatible definitions. Mean unavailable.")
                continue
            tracks = next(iter(variants.values()))
            if is_profile:
                x, (mean, sd, counts) = _profile_statistics(tracks, profiles, config.grid_points, value, group, warnings)
            else:
                values = replicate_points(tracks, {trace.dataset_id: group for trace in tracks}, warnings)[group, side]
                cycles = np.array(sorted(values))
                # One missing point breaks each gap, even for sparse native cycle numbers.
                x = np.sort(np.r_[cycles, cycles[:-1][np.diff(cycles) > 1] + 1])
                mean, sd, counts = zip(*(values.get(int(c), (None, None, 0)) for c in x))
            if any(counts):
                style = options.group_styles.get(group, CurveOptions())
                template = tracks[0]
                name = next((row.name for row in rows if row.name.strip().casefold() == name), name)
                group_label = style.label or group
                series.append(replace(template, dataset_id=f"group:{group}", label=f"{group_label} · {name} mean" if name
                                      else f"{group_label} mean", color=group_color(group, options), source="", sha256="",
                                      x=x, y=np.asarray(mean, dtype=float), sd=np.asarray(sd, dtype=float),
                                      contributors=counts, point_numbers=np.full(len(x), -1), excluded=np.zeros(len(x), dtype=bool)))

    unavailable = dict.fromkeys(row.status for row in rows if row.status != VALID)
    if unavailable:
        warnings.extend(f"{status.rstrip('.')}. See Polarisation results." for status in list(unavailable)[:4])
    return ComparisonData("polarisation", xlabel, xunit, ylabel, unit,
                          tuple(trace for trace in series if np.isfinite(trace.y).any()),
                          tuple(dict.fromkeys(warnings)), options.appearance.get(options.appearance_key, PlotAppearance()),
                          scientific_voltage_exclusions=cleaning, polarisation_results=tuple(rows))
