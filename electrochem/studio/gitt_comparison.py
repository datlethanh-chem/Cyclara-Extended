"""Multi-cell GITT overlays and statistics from cached pulse analyses."""
from collections import Counter, defaultdict
from typing import Literal

import numpy as np
from pydantic import Field, FiniteFloat, model_validator

from .. import gitt
from ..workflow import parse_cycles
from .gitt_data import (DIFFUSION_LABELS, LEGACY_DIFFUSION_LABELS, METRICS, PLOTS, dataset_analysis, effective_parameters,
                        trend_axes, trend_methods)
from .plot_edit import AxisOptions, CurveOptions, Options, PlotAppearance, StatisticsStyle
from .quantitative import summarize


PLOT = "gitt_comparison"
METRIC_LABELS = {key: PLOTS[key] for key in (*METRICS, "sqrt_time")}
AXIS_LABELS = {"step": "Pulse number", "capacity": "Specific capacity",
               "equilibrium": "Equilibrium potential", "alkali": "Alkali content"}
STATISTICS_LABELS = {"arithmetic": "Arithmetic (physical units)", "log10": "Log₁₀ domain (geometric mean, SD in decades)"}
GRID_AXES = {"equilibrium", "alkali"}


class GittComparison(Options):
    metric: Literal["equilibrium", "diffusion", "instantaneous", "polarisation", "slope", "sqrt_time"] = "equilibrium"
    axis: Literal["step", "capacity", "equilibrium", "alkali"] = "step"
    diffusion_method: Literal["original", "sqrt_time", "both"] = "original"
    diffusivity_statistics: Literal["arithmetic", "log10"] = "arithmetic"
    grid_points: int | None = Field(default=None, ge=2, le=10000)
    grid_start: FiniteFloat | None = None
    grid_end: FiniteFloat | None = None

    @model_validator(mode="after")
    def ordered_grid(self):
        if self.grid_start is not None and self.grid_end is not None and self.grid_end <= self.grid_start:
            raise ValueError("The grid maximum must be greater than its minimum.")
        return self

    @property
    def horizontal(self):
        if self.metric == "sqrt_time":
            return "sqrt_time"
        if self.metric == self.axis == "equilibrium":
            return "step"
        return self.axis

    @property
    def appearance_key(self):
        return f"{PLOT}:{self.metric}:{self.horizontal}"

    def default_appearance(self):
        return PlotAppearance(y=AxisOptions(logarithmic=self.metric == "diffusion"), statistics=StatisticsStyle(sd="band"))


def pulses_for(record):
    return [pulse.summary.step for pulse in dataset_analysis(record)[1].pulses]


def _data_runs(trace, positive):
    valid = np.isfinite(trace.x) & np.isfinite(trace.y)
    if positive:
        valid &= trace.y > 0
    rows = np.flatnonzero(valid)
    for section in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):
        if len(section):
            yield trace.x[section], trace.y[section]


def _sample(traces, grid, interpolate, positive):
    """Sample independent contiguous runs. An overlapping value within a cell is ambiguous."""
    values = np.full(len(grid), np.nan)
    visits = np.zeros(len(grid), dtype=int)
    support = np.zeros(max(0, len(grid) - 1), dtype=bool)
    nonmonotone = False
    for trace in traces:
        for x, y in _data_runs(trace, positive):
            if interpolate and len(x) > 1:
                delta = np.diff(x)
                increasing, decreasing = (delta > 0).all(), (delta < 0).all()
                if increasing or decreasing:
                    if decreasing:
                        x, y = x[::-1], y[::-1]
                    left, right = grid.searchsorted(x[0]), grid.searchsorted(x[-1], side="right")
                    values[left:right] = np.interp(grid[left:right], x, y)
                    visits[left:right] += 1
                    if right - left > 1:
                        support[left:right - 1] = True
                    continue
                nonmonotone = True
            # Single points and non-monotone runs contribute distinct exact observations only.
            indices = grid.searchsorted(x)
            exact = (indices < len(grid)) & (grid[np.minimum(indices, len(grid) - 1)] == x)
            values[indices[exact]] = y[exact]
            np.add.at(visits, indices[exact], 1)
            neighbors = exact[1:] & exact[:-1] & (np.abs(np.diff(indices)) == 1)
            support[np.minimum(indices[1:], indices[:-1])[neighbors]] = True
    unique = visits == 1
    values[~unique] = np.nan
    return values, support & unique[:-1] & unique[1:], (visits > 1).any(), nonmonotone


def _group_means(variants, settings, warnings, *, legacy=False):
    from .comparison import Series, group_color

    view = settings.gitt_comparison
    domain = view.diffusivity_statistics if view.metric == "diffusion" else ""
    logarithmic = domain == "log10"
    interpolate = view.horizontal in GRID_AXES and view.grid_points is not None
    common_grid = None
    if interpolate:
        finite_x = [x for traces in variants.values() for trace in traces for x, _ in _data_runs(trace, logarithmic)]
        if not finite_x:
            return
        start = view.grid_start if view.grid_start is not None else min(float(x.min()) for x in finite_x)
        end = view.grid_end if view.grid_end is not None else max(float(x.max()) for x in finite_x)
        if end <= start:
            warnings.append("Set an increasing grid range or select a wider supported coordinate range.")
            return
        with np.errstate(over="ignore", invalid="ignore"):
            common_grid = np.linspace(start, end, view.grid_points)
        if not np.isfinite(common_grid).all() or np.any(np.diff(common_grid) <= 0):
            warnings.append("Grid coordinates are indistinguishable at this resolution.")
            return
    duplicates, overlapping, nonmonotone = set(), set(), set()
    for (group, branch, method, pulse), traces in variants.items():
        by_cell = defaultdict(list)
        identities = {}
        for trace in traces:
            if identities.setdefault(trace.sha256, trace.dataset_id) == trace.dataset_id:
                by_cell[trace.dataset_id].append(trace)
            else:
                duplicates.add(group)
        grid = common_grid
        if grid is None:
            measured_x = [x for cell in by_cell.values() for trace in cell for x, _ in _data_runs(trace, logarithmic)]
            if not measured_x:
                continue
            grid = np.unique(np.concatenate(measured_x))
        sampled = []
        edges = np.zeros(len(grid) - 1, dtype=int)
        for cell in by_cell.values():
            values, support, ambiguous, reversed_run = _sample(cell, grid, interpolate, logarithmic)
            if ambiguous:
                overlapping.add(group)
            if reversed_run:
                nonmonotone.add(group)
            if logarithmic:
                np.log10(values, out=values, where=values > 0)
            sampled.append(values)
            edges += support
        summaries = [summarize(values) for values in np.asarray(sampled).T]
        mean, deviation, counts = zip(*summaries)
        means, sd, n = np.asarray(mean, dtype=float), np.asarray(deviation, dtype=float), np.asarray(counts)
        if not n.any():
            continue
        if logarithmic:
            means = np.power(10., means)
        # Keep a visible break even if a coarse grid skips over an unsupported interval.
        gaps = np.flatnonzero((n[:-1] > 0) & (n[1:] > 0) & (edges == 0)) + 1
        x, y, sd, n = (np.insert(grid, gaps, np.nan), np.insert(means, gaps, np.nan),
                       np.insert(sd, gaps, np.nan), np.insert(n, gaps, 0))
        style = settings.group_styles.get(group, CurveOptions())
        label = f"{style.label or group} " + ("geometric mean (log₁₀ SD)" if logarithmic else
                                             "arithmetic mean" if domain else "mean")
        if method:
            label += " · " + (LEGACY_DIFFUSION_LABELS if legacy else DIFFUSION_LABELS)[method]
        if pulse is not None:
            label += f" · pulse {pulse}"
        yield Series(f"group:{group}", label, group_color(group, settings), "", "", None, branch, x, y,
                     style="--" if branch == "discharge" else "-", plot=PLOT, track_id=f"{branch}:{method}:{pulse or 0}",
                     point_numbers=np.full(len(x), -1), excluded=np.zeros(len(x), dtype=bool), group=group, sd=sd,
                     contributors=tuple(map(int, n)), default_symbol=style.symbol, statistics_domain=domain,
                     gitt_pulse=pulse)
    for group in sorted(duplicates):
        warnings.append(f"{group}: identical source files contribute once per branch.")
    for group in sorted(overlapping):
        warnings.append(f"{group}: overlapping coordinates within a dataset were withheld. Narrow the pulse selection.")
    for group in sorted(nonmonotone):
        warnings.append(f"{group}: non-monotone coordinate runs contribute only exact, unambiguous observations.")


def collect_gitt(records, options):
    from .comparison import BRANCHES, ComparisonData, Series, _describe, ref_text

    view = options.gitt_comparison
    axis = view.horizontal
    potential_axis = axis == "equilibrium" or view.metric in {"equilibrium", "sqrt_time"}
    appearance = options.appearance.get(view.appearance_key) or view.default_appearance()
    labels = Counter(member.label.strip() or rec.label for rec in records
                     if (member := options.members.get(rec.dataset_id)) is not None and member.enabled)
    warnings, inputs, series, exclusions = [], [], [], {}
    for rec in records:
        member = options.members.get(rec.dataset_id)
        if member is None or not member.enabled:
            continue
        label = member.label.strip() or rec.label
        if labels[label] > 1:
            label += f" [{rec.dataset_id[:8]}]"
        table, analysis = dataset_analysis(rec)
        if not analysis.pulses:
            warnings.extend(f"{label}: {note}" for note in analysis.warnings or ("No GITT results available.",))
            continue
        settings = rec.effective_settings()
        if not settings.charge:
            warnings.append(f"{label}: set the charge-current convention to compare charge and discharge pulses.")
            continue
        if potential_axis and not (settings.terminal_voltage or settings.reference):
            warnings.append(f"{label}: confirm the cell configuration or the potential reference.")
            continue
        available = [pulse.summary.step for pulse in analysis.pulses]
        expression = member.gitt_pulses.strip()
        missing = []
        selected = set(available if expression.casefold() == "all" else
                       parse_cycles(expression, available, missing, report_ranges=True))
        if missing:
            warnings.append(f"{label}: missing pulses, clipped ranges or invalid entries: {_describe(missing)}.")
        if not selected:
            warnings.append(f"{label}: select available GITT pulses.")
            continue
        inputs.append((rec, member, label, table, analysis, settings, selected))

    configurations = {settings.terminal_voltage for _, _, _, _, _, settings, _ in inputs}
    references = {ref_text(settings.reference) for _, _, _, _, _, settings, _ in inputs
                  if not settings.terminal_voltage and settings.reference}
    ions = {effective_parameters(rec).ion for rec, *_ in inputs} if axis == "alkali" else set()
    versions = {rec.gitt_parameters.diffusion_version for rec, *_ in inputs}
    legacy = view.metric == "diffusion" and "legacy" in versions
    blocked = False
    if legacy:
        warnings.append(gitt.LEGACY_WARNING)
        if len(versions) > 1:
            warnings.append("Select datasets with the same diffusivity equations or recalculate the legacy datasets.")
            blocked = True
    if len(configurations) > 1:
        warnings.append("Incompatible cell configurations. Enable only half-cells or only full cells.")
        blocked = True
    if potential_axis and len(references) > 1:
        warnings.append("Incompatible potential reference scales: " + ", ".join(sorted(references)) + ".")
        blocked = True
    if len(ions) > 1:
        warnings.append("Alkali content requires datasets with the same alkali ion.")
        blocked = True
    voltage = ("Cell voltage" if configurations == {True} else
               "Potential vs. " + next(iter(references)) if len(references) == 1 else "Potential")
    kinetic = view.metric in {"instantaneous", "polarisation"}
    if view.metric == "sqrt_time":
        x_name, x_unit, y_name, y_unit = "√t from pulse start", "√s", voltage, "V"
    else:
        x_name, x_unit, get_x = trend_axes(next(iter(ions)) if len(ions) == 1 else "Alkali", kinetic)[axis]
        y_name, y_unit, _ = METRICS[view.metric]
        if axis == "step":
            x_name = "GITT pulse number"
        elif axis == "equilibrium":
            x_name = f"Equilibrium {voltage[0].lower()}{voltage[1:]}"
        if view.metric == "equilibrium":
            y_name = f"Equilibrium {voltage[0].lower()}{voltage[1:]}"
        elif legacy:
            y_name = "Legacy diffusivity"
    if blocked:
        return ComparisonData(PLOT, x_name, x_unit, y_name, y_unit, warnings=tuple(warnings), appearance=appearance)

    variants = defaultdict(list)
    for rec, member, label, table, analysis, _, selected in inputs:
        color = member.color or rec.display_color
        if table.excluded_voltage_rows:
            exclusions[rec.dataset_id] = [gitt.original_row(table, row) for row in sorted(table.excluded_voltage_rows)]

        def add(branch, track, title, x, y, point_numbers, *, method="", pulse=None, scope=""):
            x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
            if not (np.isfinite(x) & np.isfinite(y)).any():
                return
            mask = np.array([scope + str(row) in rec.plot_masks for row in point_numbers]) if scope else np.zeros(len(x), dtype=bool)
            trace = Series(rec.dataset_id, title, color, rec.source_name, rec.source_fingerprint, None, branch, x, y,
                           style="none" if pulse else "--" if method == "sqrt_time" or branch == "discharge" else "-",
                           plot=PLOT, point_scope=scope, point_numbers=np.asarray(point_numbers), excluded=mask,
                           default_symbol="square" if method == "sqrt_time" else "circle", track_id=track, gitt_pulse=pulse)
            series.append(trace)
            if options.replicate_statistics and (group := member.group.strip()):
                variants[group, branch, method, pulse].append(trace)

        initial = len(series)
        branches = BRANCHES[member.branch]
        if view.metric == "sqrt_time":
            for pulse in analysis.pulses:
                row = pulse.summary
                if row.step not in selected or row.direction not in branches or row.excluded or table.e is None:
                    continue
                indices = np.arange(pulse.start, pulse.end + 1)
                add(row.direction, f"pulse:{row.step}", f"{label} · pulse {row.step}",
                    np.sqrt(table.t[indices] - table.t[pulse.start]), table.e[indices], indices, pulse=row.step, scope="row:")
        else:
            segments = defaultdict(list)
            for pulse in analysis.pulses:
                if pulse.summary.direction in branches:
                    segments[pulse.summary.segment].append(pulse)
            methods, _ = trend_methods(rec, view.metric, view.diffusion_method, selected, rec.gitt_display)
            segment_counts = Counter(pulses[0].summary.direction for pulses in segments.values())
            for segment, pulses in segments.items():
                indices = [index for index, pulse in enumerate(pulses) if pulse.summary.step in selected]
                if not indices:
                    continue
                pulses = pulses[indices[0]:indices[-1] + 1]
                for method, getter in methods:
                    direction = pulses[0].summary.direction
                    title = label + (f" · segment {segment}" if segment_counts[direction] > 1 else "")
                    if method:
                        title += " · " + (LEGACY_DIFFUSION_LABELS if legacy else DIFFUSION_LABELS)[method]
                    add(direction, f"{segment}:{method}", title, [get_x(p.summary) for p in pulses],
                        [getter(p) if p.summary.step in selected and not p.summary.excluded else None for p in pulses],
                        [p.summary.step for p in pulses])
        if len(series) == initial:
            warnings.append(f"{label}: no supported values for these pulses, branches and axes.")

    if options.replicate_statistics:
        if variants:
            series.extend(_group_means(variants, options, warnings, legacy=legacy))
        if not any(trace.sd is not None for trace in series):
            warnings.append("No replicate statistics available for the selected groups and coordinates.")
        if view.metric == "diffusion" and view.diffusivity_statistics == "log10":
            warnings.append("Replicate diffusivity uses positive D only. The geometric mean is in cm²/s and sample SD is in log₁₀ decades.")
    return ComparisonData(PLOT, x_name, x_unit, y_name, y_unit, tuple(series), tuple(dict.fromkeys(warnings)),
                          appearance, exclusions)
