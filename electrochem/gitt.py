"""GITT pulse analysis with versioned apparent chemical diffusivity."""
from dataclasses import dataclass
from functools import cached_property
from math import isfinite, pi, sqrt
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, PositiveInt, model_validator

# The notebook's Faraday constant, in mAh per mole of electrons.
F_MAH_PER_MOL = 96485.33212 / 3.6
PointName = Literal["e1", "e2", "e3", "e4"]
POINT_NAMES = ("e1", "e2", "e3", "e4")
LEGACY_WARNING = ("Legacy GITT diffusivity uses superseded equations. Open GITT and choose "
                  "Recalculate diffusivity… to apply the scientific correction.")
GEOMETRY_REQUIRED = "D_app requires active-material mass, density and geometric electrode area."


class Point(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    anchor: Literal["start", "end"]
    offset: int = Field(ge=0)

    def row(self, start, end):
        return start + self.offset if self.anchor == "start" else end - self.offset


class QualityThresholds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    duration_tolerance_pct: FiniteFloat = Field(default=5., ge=0)
    min_relaxation_s: FiniteFloat = Field(default=0., ge=0)
    max_tail_slope_mV_h: FiniteFloat = Field(default=10., ge=0)
    min_sqrt_r_squared: FiniteFloat = Field(default=.95, ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    threshold_mA: FiniteFloat = Field(default=.001, ge=0)
    duration_s: FiniteFloat = Field(default=600., gt=0)
    e1: Point = Field(default_factory=lambda: Point(anchor="start", offset=1))
    e2: Point = Field(default_factory=lambda: Point(anchor="end", offset=1))
    e3: Point = Field(default_factory=lambda: Point(anchor="start", offset=0))
    e4: Point = Field(default_factory=lambda: Point(anchor="end", offset=2))
    tail_points: int = Field(default=5, ge=2)
    ignore_last: int = Field(default=1, ge=0)
    mass_mg: FiniteFloat | None = Field(default=None, gt=0)
    molar_mass: FiniteFloat | None = Field(default=None, gt=0)
    reference_molar_mass: FiniteFloat | None = Field(default=None, gt=0)
    molar_volume: FiniteFloat | None = Field(default=None, gt=0)
    area_cm2: FiniteFloat | None = Field(default=None, gt=0)
    density_g_cm3: FiniteFloat | None = Field(default=None, gt=0)
    diffusion_version: Literal["legacy", "corrected"] = "corrected"
    ion: str | None = Field(default=None, min_length=1, max_length=24)
    initial_x: FiniteFloat | None = None
    electrons: FiniteFloat | None = Field(default=None, gt=0)
    charge_decreases_x: bool | None = None
    point_overrides: dict[PositiveInt, dict[PointName, PositiveInt]] = Field(default_factory=dict)
    excluded_pulses: frozenset[PositiveInt] = Field(default_factory=frozenset)
    quality: QualityThresholds = Field(default_factory=QualityThresholds)

    @property
    def diffusion_length_cm(self):
        if self.diffusion_version == "legacy" and all((self.mass_mg, self.molar_volume, self.molar_mass, self.area_cm2)):
            return self.mass_mg / 1000 * self.molar_volume / (self.molar_mass * self.area_cm2)
        if self.diffusion_version == "corrected" and all((self.mass_mg, self.density_g_cm3, self.area_cm2)):
            return self.mass_mg / 1000 / (self.density_g_cm3 * self.area_cm2)
        return None


class FitInterval(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    start_s: FiniteFloat = Field(default=0., ge=0)
    end_s: FiniteFloat | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def increasing(self):
        if self.end_s is not None and self.end_s <= self.start_s:
            raise ValueError("Fit end must be later than fit start.")
        return self


@dataclass(frozen=True)
class Summary:
    step: int
    segment: int
    direction: str
    pulse_start_row: int
    pulse_end_row: int
    relaxation_start_row: int | None
    relaxation_end_row: int | None
    current_mA: float
    programmed_s: float
    detected_s: float | None
    duration_difference_s: float | None
    e1_row: int | None
    e2_row: int | None
    e3_row: int | None
    e4_row: int | None
    e1_V: float | None
    e2_V: float | None
    e3_V: float | None
    e4_V: float | None
    equilibrium_V: float | None
    et_V: float | None
    es_V: float | None
    diffusion_cm2_s: float | None
    increment_mAh_g: float | None
    accumulated_mAh_g: float | None
    alkali_ion: str
    alkali_before_pulse: float | None
    alkali_after_pulse: float | None
    valid: bool
    reason: str
    excluded: bool = False
    quality: str = ""
    e0_row: int | None = None
    e0_V: float | None = None
    e0_step: int | None = None
    pulse_duration_s: float | None = None
    diffusion_length_cm: float | None = None
    diffusion_version: str = "corrected"
    diffusion_status: str = ""
    pulse_duration_source: str = ""


@dataclass(frozen=True)
class Kinetic:
    step: int
    direction: str
    alkali_before_pulse: float | None
    previous_equilibrium_V: float | None
    instantaneous_jump_V: float | None
    polarisation_jump_V: float | None
    instantaneous_ohm: float | None
    polarisation_ohm: float | None
    reason: str


@dataclass(frozen=True)
class Relaxation:
    step: int
    direction: str
    slope_V_s: float | None = None
    slope_mV_h: float | None = None
    absolute_slope_mV_h: float | None = None
    r_squared: float | None = None
    points: int = 0
    first_row: int | None = None
    last_row: int | None = None
    fit_start_s: float | None = None
    fit_end_s: float | None = None
    reason: str = ""


@dataclass(frozen=True)
class Energy:
    segment: int
    direction: str
    steps: int
    specific_capacity_mAh_g: float | None
    average_equilibrium_V: float | None
    specific_energy_Wh_kg: float | None
    reason: str


@dataclass(frozen=True)
class Pulse:
    start: int
    end: int
    stop: int                         # exclusive, including relaxation
    points: tuple[int | None, ...]
    fitted: tuple[tuple[float, float], tuple[float, float]] | None
    summary: Summary
    kinetic: Kinetic
    relaxation: Relaxation
    acquisition: int = 0


@dataclass(frozen=True)
class Analysis:
    pulses: tuple[Pulse, ...] = ()
    energy: tuple[Energy, ...] = ()
    warnings: tuple[str, ...] = ()

    @cached_property
    def legacy_preceding_equilibria(self):
        """Historical √t lookup, used only to reproduce older projects."""
        previous, acquisition = None, None
        references = []
        for pulse in self.pulses:
            if acquisition != pulse.acquisition:
                previous = None
                acquisition = pulse.acquisition
            references.append(previous)
            if pulse.summary.valid and pulse.summary.equilibrium_V is not None:
                previous = pulse.summary
        return tuple(references)


@dataclass(frozen=True)
class SqrtFitSummary:
    step: int
    direction: str
    fit_start_s: float
    fit_end_s: float
    slope_V_sqrt_s: float | None = None
    intercept_V: float | None = None
    r_squared: float | None = None
    points: int = 0
    reference_step: int | None = None
    previous_equilibrium_V: float | None = None
    equilibrium_V: float | None = None
    delta_es_V: float | None = None
    length_cm: float | None = None
    sqrt_diffusion_cm2_s: float | None = None
    conventional_diffusion_cm2_s: float | None = None
    legacy_notebook_diffusion_cm2_s: float | None = None
    fit_status: str = ""
    diffusion_status: str = ""
    e0_row: int | None = None
    pulse_duration_s: float | None = None
    diffusion_version: str = "corrected"


@dataclass(frozen=True)
class SqrtFit:
    summary: SqrtFitSummary
    rows: tuple[int, ...] = ()
    predicted: tuple[float, ...] = ()


@dataclass(frozen=True)
class SqrtFitPoint:
    step: int
    measurement_id: int
    relative_time_s: float
    sqrt_time_sqrt_s: float
    measured_potential_V: float
    fitted_potential_V: float


def sqrt_fit_points(table, pulse, fit):
    time_zero = table.t[pulse.start]
    return tuple(SqrtFitPoint(pulse.summary.step, original_row(table, row), float(table.t[row] - time_zero),
                              float(np.sqrt(table.t[row] - time_zero)), float(table.e[row]), predicted)
                 for row, predicted in zip(fit.rows, fit.predicted))


def _apparent_diffusion(length, duration, delta_es, delta_et):
    if duration is None or not isfinite(duration) or duration <= 0:
        return None, "A measured pulse duration with a supported current interruption is required."
    if delta_es is None:
        return None, "Requires E4 and an initial or immediately preceding valid equilibrium (E0)."
    if not delta_es:
        return None, "The equilibrium potential change E4 − E0 is zero."
    if not delta_et or not isfinite(delta_et):
        return None, "The pulse potential change must be finite and nonzero."
    if length is None or not isfinite(length) or length <= 0:
        return None, GEOMETRY_REQUIRED
    with np.errstate(over="ignore", invalid="ignore"):
        value = float((4 / (pi * duration)) * np.square(length * np.float64(delta_es) / delta_et))
    return (value, "") if isfinite(value) and value > 0 else (None, "The diffusivity is numerically unresolved.")


def fit_sqrt_time(table, pulse, interval, length_cm, preceding=None):
    """Fit E = a + b√t, then use ΔEτ = b√τ for the measured full-pulse duration."""
    row = pulse.summary
    time = table.t[pulse.start:pulse.end + 1] - table.t[pulse.start]
    start, end = interval.start_s, float(time[-1]) if interval.end_s is None else interval.end_s
    legacy = row.diffusion_version == "legacy"
    equilibrium = row.e4_V if not legacy and row.es_V is not None else row.equilibrium_V
    previous = preceding.equilibrium_V if legacy and preceding is not None else row.e0_V
    reference = preceding.step if legacy and preceding is not None else row.e0_step
    delta_es = (equilibrium - previous if equilibrium is not None and previous is not None else None) if legacy else row.es_V
    summary = dict(step=row.step, direction=row.direction, fit_start_s=start, fit_end_s=end,
                   reference_step=reference, previous_equilibrium_V=previous,
                   equilibrium_V=equilibrium, delta_es_V=delta_es, length_cm=length_cm,
                   e0_row=preceding.e4_row if legacy and preceding is not None else row.e0_row,
                   pulse_duration_s=row.pulse_duration_s, diffusion_version=row.diffusion_version,
                   conventional_diffusion_cm2_s=None if legacy else row.diffusion_cm2_s,
                   legacy_notebook_diffusion_cm2_s=row.diffusion_cm2_s if legacy else None)

    if row.excluded:
        return SqrtFit(SqrtFitSummary(**summary, fit_status="Pulse excluded from kinetic analysis.",
                                      diffusion_status="Pulse excluded from kinetic analysis."))
    if table.e is None:
        return SqrtFit(SqrtFitSummary(**summary, fit_status="Measured potential is unavailable.",
                                      diffusion_status="A valid √t fit is required."))
    if end <= start or (end > time[-1] and not np.isclose(end, time[-1], rtol=1e-12, atol=1e-12)):
        return SqrtFit(SqrtFitSummary(**summary, fit_status="The interval lies outside the measured pulse.",
                                      diffusion_status="A valid √t fit is required."))
    voltage = table.e[pulse.start:pulse.end + 1]
    selected = ((time >= start) | np.isclose(time, start, rtol=1e-12, atol=1e-12))
    selected &= ((time <= end) | np.isclose(time, end, rtol=1e-12, atol=1e-12)) & np.isfinite(voltage)
    relative, y = time[selected], voltage[selected]
    if np.count_nonzero(np.diff(relative)) < 2:
        return SqrtFit(SqrtFitSummary(**summary, points=len(y), fit_status="At least three distinct measured times are required.",
                                      diffusion_status="A valid √t fit is required."))
    x = np.sqrt(relative)
    centered_x, centered_y = x - x.mean(), y - y[0]
    centered_y -= centered_y.mean()
    spread = float(np.dot(centered_y, centered_y))
    slope = float(np.dot(centered_x, centered_y) / np.dot(centered_x, centered_x)) if spread else 0.
    intercept = float(y.mean() - slope * x.mean())
    fitted = intercept + slope * x
    residual = centered_y - slope * centered_x
    r_squared = float(1 - np.dot(residual, residual) / spread) if spread else None
    diffusion, reason = None, ""
    if not slope or not isfinite(slope):
        reason = "The fitted slope must be finite and nonzero."
    elif not legacy:
        duration = row.pulse_duration_s
        diffusion, reason = _apparent_diffusion(length_cm, duration, delta_es, slope * sqrt(duration) if duration else None)
    elif delta_es is None:
        reason = "Requires the current and preceding valid step's equilibrium potentials in this acquisition."
    elif not delta_es:
        reason = "The equilibrium potential change is zero."
    elif length_cm is None:
        reason = "Diffusion requires mass, molar mass, molar volume and electrode area."
    else:
        with np.errstate(over="ignore", invalid="ignore"):
            value = float((4 / pi) * np.square(length_cm * np.float64(delta_es) / slope))
        if isfinite(value) and value > 0:
            diffusion = value
        else:
            reason = "The diffusivity is numerically unresolved."
    return SqrtFit(SqrtFitSummary(**summary, slope_V_sqrt_s=slope, intercept_V=intercept, r_squared=r_squared,
                                  points=len(y), sqrt_diffusion_cm2_s=diffusion, diffusion_status=reason),
                   tuple(pulse.start + int(index) for index in np.flatnonzero(selected)), tuple(map(float, fitted)))


def original_row(table, row):
    return int(table.source_rows[row]) + 1 if table.source_rows is not None else row + 1


def point_candidates(table, pulse, name):
    """Finite measured rows within this point's pulse or relaxation region, in order."""
    index = POINT_NAMES.index(name)
    start, stop = ((pulse.start, pulse.end + 1) if index < 2 else (pulse.end + 1, pulse.stop))
    partner = pulse.points[index ^ 1]
    if partner is not None:
        if index % 2:
            start = max(start, partner + 1)
        else:
            stop = min(stop, partner)
    rows = np.arange(start, stop, dtype=int)
    return rows[np.isfinite(table.e[rows])] if table.e is not None else rows[:0]


def _characteristic_points(table, params, start, end_pulse, stop):
    overrides = params.point_overrides.get(original_row(table, start), {})
    points = []
    for index, name in enumerate(POINT_NAMES):
        lo, hi = (start, end_pulse) if index < 2 else (end_pulse, stop)
        row = getattr(params, name).row(lo, hi - 1)
        if name in overrides:
            measurement = overrides[name]
            row = (measurement - 1 if table.source_rows is None
                   else int(np.searchsorted(table.source_rows, measurement - 1)))
            if not (lo <= row < hi and original_row(table, row) == measurement
                    and table.e is not None and isfinite(table.e[row])):
                row = None
        points.append(row if row is not None and lo <= row < hi else None)
    return tuple(points)


def quality_issues(table, pulse, sqrt_fit, thresholds):
    row = pulse.summary
    issues = []
    if row.detected_s is None:
        issues.append("Pulse duration is unavailable.")
    elif abs(row.duration_difference_s) > row.programmed_s * thresholds.duration_tolerance_pct / 100:
        issues.append(f"Detected duration {row.detected_s:g} s differs from the programmed {row.programmed_s:g} s "
                      f"by more than {thresholds.duration_tolerance_pct:g}%.")
    start = pulse.end + 1
    duration = float(table.t[pulse.stop - 1] - table.t[start]) if pulse.stop > start else 0.
    if pulse.relaxation.reason or duration < thresholds.min_relaxation_s:
        issues.append(pulse.relaxation.reason or
                      f"Measured relaxation is {duration:g} s. Minimum is {thresholds.min_relaxation_s:g} s.")
    slope = pulse.relaxation.absolute_slope_mV_h
    if slope is not None and slope > thresholds.max_tail_slope_mV_h:
        issues.append(f"Absolute relaxation-tail slope {slope:.4g} mV/h exceeds "
                      f"{thresholds.max_tail_slope_mV_h:g} mV/h.")
    if not row.excluded:
        r_squared = sqrt_fit.r_squared
        if r_squared is None or r_squared < thresholds.min_sqrt_r_squared:
            issues.append(sqrt_fit.fit_status or ("√t fit R² is unavailable." if r_squared is None else
                          f"√t fit R² {r_squared:.4g} is below {thresholds.min_sqrt_r_squared:g}."))
    if (pulse.end - pulse.start + 1 < 3 or pulse.stop - pulse.end - 1 < 3
            or None in (row.e1_V, row.e2_V, row.e3_V, row.e4_V)) or not (
            row.e1_row < row.e2_row < row.e3_row < row.e4_row):
        issues.append("One or more characteristic potentials are missing, unavailable or out of order.")
    if not row.excluded:
        if row.diffusion_cm2_s is None or row.diffusion_cm2_s <= 0:
            issues.append(row.diffusion_status or "GITT diffusivity is missing or non-positive.")
        if sqrt_fit.sqrt_diffusion_cm2_s is None:
            issues.append(f"√t diffusivity unavailable. {sqrt_fit.diffusion_status}")
    return tuple(issues)


def measurement_breaks(table):
    """Split at known acquisition interruptions, without treating sparse logging as a pause."""
    dt = np.diff(table.t)
    cuts = ~np.isfinite(dt) | (dt < 0)
    if table.i is not None:
        finite = np.isfinite(table.i)
        cuts |= ~(finite[:-1] & finite[1:])
    if table.error is not None:
        flagged = table.error != 0
        cuts |= flagged[:-1] | flagged[1:]
    if table.source_rows is not None:
        cuts |= np.diff(table.source_rows) != 1
    if table.paused is not None:
        paused = np.asarray(table.paused, dtype=int)
        cuts[paused[(paused > 0) & (paused < table.n)] - 1] = True
    return cuts


def _tail(table, start, stop, params, step, direction, interrupted):
    if table.e is None or interrupted:
        return Relaxation(step, direction, reason="Relaxation tail unavailable."), None
    rows = np.arange(start, max(start, stop - params.ignore_last))
    rows = rows[np.isfinite(table.e[rows])][-params.tail_points:]
    if len(rows) < params.tail_points or table.t[rows[0]] == table.t[rows[-1]]:
        return Relaxation(step, direction, reason="Insufficient timed relaxation points for the fit."), None
    time, voltage = table.t[rows], table.e[rows]
    relative = time - time[0]
    slope, intercept = np.polyfit(relative, voltage, 1)
    predicted = slope * relative + intercept
    total = float(np.sum((voltage - voltage.mean()) ** 2))
    residual = float(np.sum((voltage - predicted) ** 2))
    r_squared = 1 - residual / total if total else 1. if residual == 0 else None
    mv_h = float(slope) * 3_600_000.
    return (Relaxation(step, direction, float(slope), mv_h, abs(mv_h), r_squared, len(rows),
                       original_row(table, rows[0]), original_row(table, rows[-1]), float(time[0]), float(time[-1])),
            ((float(time[0]), float(time[-1])), (float(predicted[0]), float(predicted[-1]))))


def _energy(rows):
    first = rows[0]
    capacity = rows[-1].accumulated_mAh_g
    if any(row.excluded for row in rows):
        return Energy(first.segment, first.direction, len(rows), capacity, None, None,
                      "Energy withheld because this segment contains an excluded equilibrium step.")
    if capacity is None or capacity <= 0 or any(row.equilibrium_V is None for row in rows):
        return Energy(first.segment, first.direction, len(rows), capacity, None, None,
                      "Complete equilibrium points and specific capacity are required.")
    q = np.r_[0., [row.accumulated_mAh_g for row in rows]]
    voltage = np.r_[first.equilibrium_V, [row.equilibrium_V for row in rows]]
    energy = float(np.sum(np.diff(q) * (voltage[:-1] + voltage[1:]) / 2))
    return Energy(first.segment, first.direction, len(rows), capacity, energy / capacity, energy, "")


def _pulse_timing(table, start, end, stop):
    """Time the current interruption, allowing independent evidence in the terminal sample."""
    time = table.t[start:end]
    if end >= stop or len(time) < 2:
        return None, ""
    intervals = np.diff(time)
    longest = intervals.max()
    gap = table.t[end] - time[-1]
    elapsed = float(table.t[end] - time[0])
    if 0 <= gap and (gap <= longest or np.isclose(gap, longest)) and elapsed > 0:
        return elapsed, "First zero-current sample"

    # Some cyclers log an extra sample during switching, while averaged current
    # is still nonzero, and then wait for the relaxation logger. Require a short
    # terminal step, a current drop beyond plateau variation, and a voltage
    # rebound that continues into the measured rest. Sparse logging alone is
    # insufficient evidence, and acquisition breaks never reach this branch.
    if table.e is None or len(time) < 4 or not 0 < intervals[-1] <= np.median(intervals) / 4:
        return None, ""
    plateau = np.abs(table.i[end - 4:end - 1])
    drop = plateau[-1] - abs(table.i[end - 1])
    voltage = table.e[end - 2:end + 1]
    if drop >= max(.02 * np.median(plateau), 3 * np.ptp(plateau)) and np.isfinite(voltage).all():
        rebound, continuation = np.diff(voltage)
        if rebound * continuation > 0:
            return float(time[-1] - time[0]), "Terminal current drop and voltage rebound"
    return None, ""


def analyse(table, params, charge_sign=None):
    if table.i is None or not table.n:
        return Analysis(warnings=("Measured current is required to detect GITT pulses.",))
    sign = np.where(np.abs(table.i) > params.threshold_mA / 1000, np.sign(table.i), 0).astype(np.int8)
    invalid = ~np.isfinite(table.t) | ~np.isfinite(table.i)
    if table.error is not None:
        invalid |= table.error != 0
    sign[invalid] = 0
    breaks = measurement_breaks(table)
    # A single interval longer than the programmed pulse cannot establish its duration.
    breaks |= (sign[:-1] != 0) & (sign[:-1] == sign[1:]) & (np.diff(table.t) > params.duration_s)
    boundaries = np.r_[0, np.flatnonzero(breaks) + 1, table.n]
    edges = np.r_[0, np.flatnonzero((sign[:-1] != sign[1:]) | breaks) + 1, table.n]
    candidates = sign[edges[:-1]] != 0
    starts, stops = edges[:-1][candidates], edges[1:][candidates]
    if not len(starts):
        return Analysis(warnings=("No GITT pulses exceed the current threshold.",))
    mass = params.mass_mg / 1000 if params.mass_mg else None
    length = params.diffusion_length_cm
    legacy = params.diffusion_version == "legacy"
    reference_mass = params.reference_molar_mass or params.molar_mass
    ion = params.ion or "Na"
    content = (params.initial_x if all((mass, reference_mass, charge_sign))
               and (table.source_rows is None or table.source_rows[0] == 0) else None)
    pulses, energies, segment_rows = [], [], []
    segment, accumulated = 0, 0.
    previous = None
    for step, (start, end_pulse, next_start) in enumerate(zip(starts, stops, np.r_[starts[1:], table.n]), 1):
        start, end_pulse = int(start), int(end_pulse)
        block = int(np.searchsorted(boundaries, start, side="right") - 1)
        stop = int(min(next_start, boundaries[block + 1]))
        polarity = int(sign[start])
        direction = ("charge" if polarity == charge_sign else "discharge") if charge_sign else (
            "positive" if polarity > 0 else "negative")
        continuous = previous is not None and block == previous[0]
        if not continuous or previous[1].direction != direction:
            if segment_rows:
                energies.append(_energy(segment_rows))
            segment_rows = []
            segment += 1
            accumulated = 0.
            if (previous is not None and not continuous) or (previous is None and block > 0):
                content = None
        time = table.t[start:end_pulse]
        cadence = float(np.median(np.diff(time))) if len(time) > 1 else 0.
        detected = float(time[-1] - time[0] + cadence) if len(time) > 1 else None
        current = float(np.median(table.i[start:end_pulse])) * 1000.
        reasons = []
        if detected is not None and abs(detected - params.duration_s) > max(cadence, .05 * params.duration_s):
            reasons.append("Detected duration differs from programmed duration.")
        too_short = detected is not None and detected < params.duration_s - max(cadence, .05 * params.duration_s)
        clipped = detected is None or end_pulse == boundaries[block + 1] or too_short
        if clipped:
            reasons.append("Pulse timing incomplete or interrupted.")
        if clipped:
            increment = accumulated = None
        else:
            increment = abs(current) * params.duration_s / 3600 / mass if mass else None
            accumulated = accumulated + increment if accumulated is not None and increment is not None else None

        before = content
        if content is not None and increment is not None:
            factor = -1 if (direction == "charge") == (params.charge_decreases_x is not False) else 1
            content += factor * increment * reference_mass / (F_MAH_PER_MOL * (params.electrons or 1.))
        else:
            content = None

        pulse_id = original_row(table, start)
        points = _characteristic_points(table, params, start, end_pulse, stop)
        usable = (None not in points and points[0] < points[1] and points[2] < points[3]
                  and end_pulse - start >= 3 and stop - end_pulse >= 3)
        interrupted_tail = stop == boundaries[block + 1] and stop < table.n
        if not usable:
            reasons.append("Missing relaxation or invalid/overlapping characteristic points.")
        elif interrupted_tail:
            reasons.append("Relaxation truncated by an acquisition interruption.")
        voltage = tuple(float(table.e[row]) if row is not None and table.e is not None and isfinite(table.e[row])
                        else None for row in points)
        point_ids = tuple(original_row(table, row) if row is not None else None for row in points)
        if not usable and pulse_id not in params.point_overrides:
            voltage = point_ids = (None,) * 4
        e1, e2, e3, e4 = voltage
        if usable and None in voltage:
            reasons.append("A characteristic voltage is missing or excluded.")
        excluded = pulse_id in params.excluded_pulses
        if excluded:
            reasons.append("Pulse excluded from kinetic analysis.")
        valid = usable and not clipped and not interrupted_tail and None not in voltage and not excluded
        e0 = e0_row = e0_step = duration = diffusion = None
        diffusion_status = ""
        duration_source = ""
        equilibrium = e4 if usable and not clipped and not interrupted_tail and not excluded else None
        et = e2 - e1 if usable and not excluded and e1 is not None and e2 is not None else None
        if legacy:
            et = -et if et is not None else None
            es = e3 - e4 if usable and not excluded and e3 is not None and e4 is not None else None
            if valid and length is not None and et:
                value = (4 / (pi * params.duration_s)) * length**2 * (es / et)**2
                diffusion = value if isfinite(value) else None
            elif valid and et == 0:
                reasons.append("Diffusion unavailable because E1 equals E2.")
        else:
            duration, duration_source = _pulse_timing(table, start, end_pulse, stop)
            # A measured, uninterrupted E4 remains an equilibrium reference even
            # when pulse timing, E1/E2 or the diffusivity itself are unavailable.
            equilibrium = None
            end_relaxation = points[3]
            if (not excluded and not interrupted_tail and stop - end_pulse >= 3
                    and end_relaxation is not None and table.t[end_relaxation] > table.t[end_pulse]
                    and table.e is not None and isfinite(table.e[end_relaxation])):
                equilibrium = e4 = float(table.e[end_relaxation])
                point_ids = (*point_ids[:3], original_row(table, end_relaxation))
                voltage = (*voltage[:3], e4)
            if continuous and previous[1].equilibrium_V is not None:
                prior = previous[1]
                e0, e0_row, e0_step = prior.equilibrium_V, prior.e4_row, prior.step
            elif (step == 1 and start > boundaries[block] and sign[start - 1] == 0
                  and table.e is not None and isfinite(table.e[start - 1])):
                e0, e0_row = float(table.e[start - 1]), original_row(table, start - 1)
            es = equilibrium - e0 if equilibrium is not None and e0 is not None else None
            if excluded:
                diffusion_status = "Pulse excluded from kinetic analysis."
            else:
                diffusion, diffusion_status = _apparent_diffusion(length, duration, es, et)
        previous_e4 = previous[1].e4_V if continuous and previous[1].valid else None
        if valid and previous_e4 is not None:
            instantaneous, polarisation = e1 - previous_e4, e2 - previous_e4
            kinetic = Kinetic(step, direction, before, previous_e4, instantaneous, polarisation,
                              abs(instantaneous) / (abs(current) / 1000),
                              abs(polarisation) / (abs(current) / 1000), "")
        else:
            kinetic = Kinetic(step, direction, before, previous_e4, None, None, None, None,
                              "Pulse excluded from kinetic analysis." if excluded else
                              "Requires this pulse and the immediately preceding equilibrium in the same acquisition.")
        relaxation, fitted = _tail(table, end_pulse, stop, params, step, direction, interrupted_tail)
        summary = Summary(step, segment, direction, original_row(table, start), original_row(table, end_pulse - 1),
                          original_row(table, end_pulse) if stop > end_pulse else None,
                          original_row(table, stop - 1) if stop > end_pulse else None, current, params.duration_s,
                          detected, detected - params.duration_s if detected is not None else None,
                          *point_ids, *voltage, equilibrium, et, es, diffusion, increment, accumulated,
                          ion, before, content, valid, " ".join(reasons), excluded,
                          e0_row=e0_row, e0_V=e0, e0_step=e0_step, pulse_duration_s=duration,
                          diffusion_length_cm=length, diffusion_version=params.diffusion_version,
                          diffusion_status=diffusion_status, pulse_duration_source=duration_source)
        previous = block, summary
        pulses.append(Pulse(start, end_pulse - 1, stop, points, fitted, summary, kinetic, relaxation, block))
        segment_rows.append(summary)
    energies.append(_energy(segment_rows))
    warnings = []
    if legacy:
        warnings.append(LEGACY_WARNING)
    if not charge_sign:
        warnings.append("Set the charge-current convention in Cell Info to label charge and discharge and calculate alkali content.")
    if length is None:
        warnings.append("Legacy diffusivity requires mass, molar mass, molar volume and electrode area."
                        if legacy else GEOMETRY_REQUIRED)
    if mass is None:
        warnings.append("Specific capacity and energy require the active material mass.")
    if params.initial_x is None or reference_mass is None:
        warnings.append("Alkali content requires an initial composition and reference molar mass.")
    if table.e is None:
        warnings.append("Choose a measured potential or voltage column to calculate voltage-dependent results.")
    if any(not pulse.summary.valid for pulse in pulses):
        warnings.append("Some voltage results are withheld. See GITT summary for the pulse diagnostics.")
    return Analysis(tuple(pulses), tuple(energies), tuple(warnings))
