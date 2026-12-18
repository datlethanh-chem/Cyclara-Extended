"""Differential capacity dQ/dE, its peaks, peak pairing and plateau descriptors.

Method: within one branch, the cumulative capacity Q is interpolated onto a
uniform potential grid of spacing `bin_mV` (after sorting by potential), and
dQ/dE is the central finite difference on that grid. The bin width is the
only smoothing and is recorded with every output. Constant-voltage stages are
excluded because dE is zero there. Sign convention: charge branches positive,
discharge branches negative.

Peaks are located with scipy.signal.find_peaks on |dQ/dE| with a prominence
threshold expressed as a fraction of the branch maximum. Peak potentials are
descriptors of the measured curve at the applied rate, not equilibrium redox
potentials; they shift with rate, temperature and electrode polarisation.

Plateau descriptors (section "dQ/dE peaks, pairing and plateau descriptors" of
M01) are pure functions of the curves and peaks above:

- charge under a peak: the capacity between the two grid points that bound the
  peak (`peak_windows`), on the branch's capacity basis;
- pairing: each charge peak with the nearest discharge peak of the same cycle
  within `window_mV`, greedy by smallest separation, no peak used twice
  (`pair_peaks`); the mid-point of a pair is an apparent descriptor, not a
  formal potential;
- presence across cycles: peaks of one direction are linked from cycle to cycle
  (`track_peaks`), and each peak is described by the cycles its track covers.

Nothing here concludes that a process is reversible or irreversible. The words
used in the tables state what the curve shows: "no counterpart within 200 mV in
the discharge of the same cycle", "present in the first cycle only".

The evolution grid (`evolution_grid`) resamples each branch's dQ/dE onto one
potential grid shared by all cycles, for the colour map, the 3D surface, the
app's Evolution view and dqde_map.csv. Peak tables never use it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
from scipy.signal import find_peaks

from .cycling import capacity_basis, cumulative_charge
from .voltage_noise import NoisePoint, near_repeats, proposed_excursions
from .voltage_smoothing import SMOOTHING_COLUMNS, VoltageSmoothing, local_voltage_profile

PEAK_PAIR_WINDOW_MV = 200.0          # default pairing and tracking window
MIN_PROMINENCE_FRACTION = 0.05       # of the branch maximum of |dQ/dE|
MAX_PEAKS = 6                        # per branch, the most prominent kept

CAPACITY_UNIT_OF_BASIS = {"mAh/V": "mAh", "mAh/(g V)": "mAh/g", "mAh/(cm2 V)": "mAh/cm2"}


@dataclass(frozen=True)
class Interpolation:
    """Opt-in time-ordered Q(V) processing. The existing bin width supplies the grid."""
    max_gap_mV: float = 0.0
    max_excluded: int = 3

    def __post_init__(self):
        if not np.isfinite(self.max_gap_mV) or not 0 <= self.max_gap_mV <= 1000:
            raise ValueError("Maximum cleaning gap must be between 0 and 1000 mV")
        if type(self.max_excluded) is not int or not 1 <= self.max_excluded <= 1000:
            raise ValueError("Maximum excluded rows must be an integer between 1 and 1000")


@dataclass(frozen=True)
class OriginInterpolation:
    """Linear Q(V) resampling with automatic or manually clipped limits."""
    spacing: str = "points"
    points: int = 200
    minimum_V: float | None = None
    maximum_V: float | None = None

    def __post_init__(self):
        if self.spacing not in {"points", "interval"} or type(self.points) is not int or not 3 <= self.points <= 100_001:
            raise ValueError("Select points or interval and a point count from 3 to 100,001")
        for limit in (self.minimum_V, self.maximum_V):
            if limit is not None and not np.isfinite(limit):
                raise ValueError("Voltage limits must be finite")
        if self.minimum_V is not None and self.maximum_V is not None and self.minimum_V >= self.maximum_V:
            raise ValueError("Minimum voltage must be less than maximum voltage")


@dataclass(frozen=True)
class LinearInterpolation(OriginInterpolation):
    """Sorted XY interpolation, with optional acquisition-order noise review."""

    auto_clean: bool = False
    tolerance_mV: float = 0.5
    conservative: bool = False
    max_gap_mV: float = 20.0
    max_excluded: int = 3
    keep_rows: tuple[int, ...] = ()
    smoothing: VoltageSmoothing | None = field(default=None, repr=False)

    def __post_init__(self):
        super().__post_init__()
        Interpolation(self.max_gap_mV, self.max_excluded)
        if not np.isfinite(self.tolerance_mV) or not 0.01 <= self.tolerance_mV <= 100:
            raise ValueError("Voltage-noise tolerance must be between 0.01 and 100 mV")
        if any(type(row) is not int or row < 0 for row in self.keep_rows):
            raise ValueError("ICA override rows must be nonnegative measurement indices")
        object.__setattr__(self, "keep_rows", tuple(sorted(set(self.keep_rows))))


@dataclass
class DqdvCurve:
    cycle: int
    branch: int
    direction: str
    voltage_V: np.ndarray
    dqdv: np.ndarray              # mAh/V, or per g / per cm2 depending on `basis`
    basis: str
    bin_mV: float
    capacity: np.ndarray | None = None
    """Capacity interpolated on the grid (the function differentiated), on the capacity basis of `basis`."""

    reconstructed: np.ndarray | None = None
    """True where the derivative stencil used estimated capacity across a cleaning gap."""

    diagnostics: tuple[str, ...] = ()
    origin_style: bool = False
    voltage_noise: tuple[NoisePoint, ...] = ()
    eligible_voltage_rows: int = 0
    smoothing: VoltageSmoothing | None = None

    @property
    def capacity_unit(self) -> str:
        return CAPACITY_UNIT_OF_BASIS.get(self.basis, self.basis.replace("/V", "").replace(" V)", ")"))

    def grid_capacity(self) -> np.ndarray:
        """Capacity on the grid, zero at the lowest potential. When the curve was built without it, the
        cumulative trapezoid of |dQ/dE| stands in (exact for a curve given only as dQ/dE)."""
        if self.capacity is not None and len(self.capacity) == len(self.voltage_V):
            return np.asarray(self.capacity, float)
        y = np.abs(np.asarray(self.dqdv, float))
        v = np.asarray(self.voltage_V, float)
        return np.concatenate(([0.0], np.cumsum(0.5 * (y[1:] + y[:-1]) * np.diff(v))))


@dataclass
class DqdvPeak:
    cycle: int
    branch: int
    direction: str
    peak: int
    voltage_V: float
    dqdv: float
    prominence: float
    width_V: float
    basis: str
    bin_mV: float


def _branch_capacity(tab, seg, s, branch):
    q = cumulative_charge(tab, seg, branch, s.use_instrument_dq) / 3.6   # mAh
    basis = "mAh/V"
    kind = capacity_basis(s)                  # the same decision as every other capacity
    if kind == "specific":
        q = q / (s.active_mass_mg * 1e-3); basis = "mAh/(g V)"
    elif kind == "areal":
        q = q / s.area_cm2; basis = "mAh/(cm2 V)"
    return q, basis


def curve(tab, seg, s, branch, cycle, bin_mV=10.0, *, interpolation=None, voltage_cache=None) -> DqdvCurve | None:
    """The branch's dQ/dE on a grid of bin_mV (M01 section 9.3), or None. A branch with a curve break (an
    interval where the time goes back, as at a tester's restart, or the current is missing, or the instrument
    flagged an error: segment.CURVE_BREAKS) or a pause the instrument marked inside it has none: its potential
    after the break need not continue the curve before it (a cell left without current relaxes), and the
    sorted, interpolated Q(E) then folds back on itself and shows false peaks. A zero-duration interval (a time
    printed coarsely, or a programmed discontinuity) loses no time and does not count; nor does reaching the
    end of the data."""
    if getattr(branch, "curve_breaks", 0) or getattr(branch, "pauses", 0):
        return None
    q, basis = _branch_capacity(tab, seg, s, branch)
    e = tab.e[branch.rows]
    if isinstance(interpolation, LinearInterpolation) and not interpolation.conservative:
        return _sorted_xy_curve(tab, seg, branch, cycle, bin_mV, basis, e, q, interpolation, voltage_cache)
    if interpolation is not None:
        return _ordered_curve(tab, seg, branch, cycle, bin_mV, basis, e, q, interpolation)
    if tab.excluded_voltage_rows and any(branch.start <= row <= branch.end for row in tab.excluded_voltage_rows):
        mode = tab.mode[branch.rows] if tab.mode is not None else None
        return _curve_with_voltage_gaps(e, q, mode, cycle, branch, bin_mV, basis)
    if tab.mode is not None:
        keep = tab.mode[branch.rows] != 2
        q, e = q[keep], e[keep]
    keep = np.isfinite(e)
    q, e = q[keep], e[keep]
    if len(e) < 4:
        return None
    step = bin_mV / 1000.0
    # the grid stays inside the measured range: a point beyond the last measured
    # potential would hold a clamped (flat) capacity and a fabricated dQ/dE near zero
    lo, hi = float(np.min(e)), float(np.max(e))
    grid = lo + step * np.arange(int(np.floor((hi - lo) / step + 1e-9)) + 1)
    if grid.size < 3:
        return None
    order = np.argsort(e, kind="stable")
    qi = np.interp(grid, e[order], q[order])
    d = np.gradient(qi, grid)
    return DqdvCurve(cycle, branch.index, branch.direction, grid, d, basis, bin_mV, qi)


def _finite_sections(valid):
    edges = np.flatnonzero(np.diff(np.r_[False, valid, False]))
    return zip(edges[::2], edges[1::2])


def _curve_with_voltage_gaps(e, q, mode, cycle, branch, bin_mV, basis):
    """Use each time-contiguous stretch independently on a common potential grid.

    A bin supported by multiple stretches is ambiguous. A bin between stretches
    and a join with no spare grid bin are withheld so no derivative crosses a gap.
    """
    stretches = []
    for start, stop in _finite_sections(np.isfinite(e)):
        potential, charge = e[start:stop], q[start:stop]
        if mode is not None:
            keep = mode[start:stop] != 2
            potential, charge = potential[keep], charge[keep]
        if len(potential) >= 4 and np.ptp(potential) > 0:
            order = np.argsort(potential, kind="stable")
            stretches.append((potential[order], charge[order]))
    if not stretches:
        return None
    step = bin_mV / 1000.0
    lo = min(v[0] for v, _ in stretches)
    hi = max(v[-1] for v, _ in stretches)
    grid = lo + step * np.arange(int(np.floor((hi - lo) / step + 1e-9)) + 1)
    owner = np.zeros(len(grid), dtype=int)
    charge_at_grid = np.full(len(grid), np.nan)
    for index, (potential, charge) in enumerate(stretches, 1):
        start = np.searchsorted(grid, potential[0])
        stop = np.searchsorted(grid, potential[-1], side="right")
        domain = slice(start, stop)
        claim = owner[domain] == 0
        owner[domain] = np.where(claim, index, -1)
        charge_at_grid[domain] = np.where(claim, np.interp(grid[domain], potential, charge), np.nan)
    joined = (owner[1:] > 0) & (owner[:-1] > 0) & (owner[1:] != owner[:-1])
    charge_at_grid[np.flatnonzero(joined) + 1] = np.nan
    derivative = np.full(len(grid), np.nan)
    for start, stop in _finite_sections(np.isfinite(charge_at_grid)):
        if stop - start >= 3:
            derivative[start:stop] = np.gradient(charge_at_grid[start:stop], grid[start:stop])
        else:
            charge_at_grid[start:stop] = np.nan
    if not np.isfinite(derivative).any():
        return None
    return DqdvCurve(cycle, branch.index, branch.direction, grid, derivative, basis, bin_mV, charge_at_grid)


def _acquisition_breaks(tab, seg, branch):
    boundaries = [("An unsupported acquisition interval", ~seg.edges.supported[branch.start:branch.end])]
    for column, name in ((tab.ns, "A native step boundary"), (tab.mode, "An acquisition mode change")):
        if column is not None:
            values = column[branch.rows]
            boundaries.append((name, values[:-1] != values[1:]))
    return boundaries


def _voltage_trend(voltage, links):
    width = min(5, max(1, len(voltage) // 4))
    change = np.median(voltage[-width:]) - np.median(voltage[:width])
    return np.median(np.diff(voltage)[links]) if change == 0 and links.any() else change


def _review_noise(voltage, charge, rows, links, offset, sign, options, diagnostics):
    """Run the existing local detector on acquisition-order stretches before sorting."""
    if not options.auto_clean:
        return ()
    noise = []
    shifts = np.diff(voltage[rows])[links] * sign
    distinct = shifts[np.abs(shifts) > 0.0001]
    if sign == 0 or (len(distinct) and np.count_nonzero(distinct > 0) < 0.6 * len(distinct)):
        diagnostics.append("Voltage direction is ambiguous. Automatic exclusions were withheld.")
    else:
        keep = set(options.keep_rows)
        for start, stop in _finite_sections(links):
            section = rows[start:stop + 1]
            proposals = proposed_excursions(voltage[section], charge[section], sign, options.tolerance_mV / 1000)
            for index, reason in proposals.items():
                row = offset + int(section[index])
                noise.append(NoisePoint(row, reason, row not in keep))
    count = sum(point.excluded for point in noise)
    diagnostics.append(f"Automatic ICA exclusions: {count}/{len(rows)} measurements ({count / len(rows):.2%}).")
    return tuple(noise)


def _voltage_grid(lo, hi, bin_mV, options, diagnostics):
    if not np.isfinite(bin_mV) or bin_mV <= 0:
        raise ValueError("Voltage interval must be finite and positive")
    step = bin_mV / 1000
    lo, hi = float(lo), float(hi)
    origin = isinstance(options, OriginInterpolation)
    if origin:
        requested_lo = options.minimum_V if options.minimum_V is not None else lo
        requested_hi = options.maximum_V if options.maximum_V is not None else hi
        if requested_lo < lo or requested_hi > hi:
            diagnostics.append("Voltage limits were clipped to the retained range.")
        lo, hi = max(lo, requested_lo), min(hi, requested_hi)
    if hi <= lo:
        return None, bin_mV, lo, hi
    if origin and options.spacing == "points":
        grid = np.linspace(lo, hi, options.points)
        bin_mV = (hi - lo) * 1000 / (options.points - 1)
    else:
        span = (hi - lo) / step
        if not np.isfinite(span) or span > 100_000:
            return None, bin_mV, lo, hi  # the voltage interval is too fine for this branch
        grid = lo + step * np.arange(int(np.floor(span + 1e-9)) + 1)
        if origin:
            grid[-1] = min(grid[-1], hi)  # eliminate endpoint overshoot from floating-point rounding
    return grid, bin_mV, lo, hi


def sorted_xy_interruption(tab, seg, branch, rows):
    """The simple interpolation can use one continuous acquisition step at a time."""
    if len(rows) >= 2:
        for reason, broken in _acquisition_breaks(tab, seg, branch):
            if broken[rows[0]:rows[-1]].any():
                return reason
    return None


def _prepare_voltage_review(tab, seg, branch, voltage, charge, options):
    valid = np.isfinite(voltage) & np.isfinite(charge)
    if tab.mode is not None:
        valid &= ~np.isin(tab.mode[branch.rows], (2, 3))
    rows = np.flatnonzero(valid)
    if rows.size < 2 or sorted_xy_interruption(tab, seg, branch, rows):
        return None
    links = np.diff(rows) == 1
    diagnostics = []
    sign = int(np.sign(_voltage_trend(voltage[rows], links)))
    noise = _review_noise(voltage, charge, rows, links, branch.start, sign, options, diagnostics)
    return rows, sign, noise, diagnostics


def detect_branch_voltage_noise(tab, seg, settings, branch, options):
    """The sorted-XY method's acquisition-order review, without building a derivative grid."""
    if branch.curve_breaks or branch.pauses:
        return ()
    charge, _ = _branch_capacity(tab, seg, settings, branch)
    prepared = _prepare_voltage_review(tab, seg, branch, tab.e[branch.rows], charge, options)
    return prepared[2] if prepared is not None else ()


def branch_voltage_profile(tab, seg, settings, branch, options, cache=None):
    """Build the same voltage profile used by sorted XY differentiation."""
    voltage = tab.e[branch.rows]
    charge, _ = _branch_capacity(tab, seg, settings, branch)
    return _smoothing_profile(tab, seg, branch, voltage, charge, options, cache)


def _smoothing_profile(tab, seg, branch, voltage, charge, options, cache, rows=None):
    key = (branch.index, options.smoothing, options.auto_clean, options.tolerance_mV, options.keep_rows)
    if cache is not None and key in cache:
        return cache[key]
    valid = np.isfinite(voltage) & np.isfinite(charge)
    if tab.mode is not None:
        valid &= ~np.isin(tab.mode[branch.rows], (2, 3))
    if rows is not None:
        valid[:] = False
        valid[rows] = True
    elif options.auto_clean:
        review = _prepare_voltage_review(tab, seg, branch, voltage, charge, options)
        if review is not None:
            valid[[point.row - branch.start for point in review[2] if point.excluded]] = False
    breaks = np.logical_or.reduce([broken for _, broken in _acquisition_breaks(tab, seg, branch)])
    result = local_voltage_profile(charge, voltage, valid, breaks, branch.start, options.smoothing)
    if cache is not None and len(voltage) <= 16_384 and len(cache) < 32:
        cache.setdefault(key, result)
    return result


def effective_smoothing(options, cycle, branch):
    if isinstance(options, LinearInterpolation) and not options.conservative:
        config = options.smoothing
        if config is not None and config.method != "none" and config.includes(cycle, branch):
            return config
    return None


def _sorted_xy_curve(tab, seg, branch, cycle, bin_mV, basis, voltage, charge, options, voltage_cache):
    """Prepare paired observations, then interpolate Q(V) and differentiate the full grid."""
    prepared = _prepare_voltage_review(tab, seg, branch, voltage, charge, options)
    if prepared is None:
        return None
    rows, sign, noise, diagnostics = prepared
    eligible = len(rows)
    rejected = [point.row - branch.start for point in noise if point.excluded]
    if rejected:
        rows = rows[~np.isin(rows, rejected)]

    smoothing = effective_smoothing(options, cycle, branch)
    if smoothing is not None:
        profile = _smoothing_profile(tab, seg, branch, voltage, charge, options, voltage_cache, rows)
        changed = np.count_nonzero(profile.voltage[rows] != voltage[rows])
        if changed:
            voltage = profile.voltage
            diagnostics.append(f"Voltage smoothing changed {changed} retained rows for dQ/dE.")
        else:
            diagnostics.append("No retained rows met the smoothing settings.")
            smoothing = None
    v, q = voltage[rows], charge[rows]
    missing = len(voltage) - eligible
    if missing:
        diagnostics.append(f"{missing} rows without a usable constant-current voltage–capacity pair were skipped.")
    if sign == 0 or np.any(sign * np.diff(v) < -options.tolerance_mV / 1000):
        diagnostics.append("Retained voltage reverses direction. Sorted XY interpolation is an approximation.")
    order = np.argsort(v, kind="stable")
    v_sorted, q_sorted = v[order], q[order]
    first = np.r_[0, np.flatnonzero(v_sorted[1:] != v_sorted[:-1]) + 1]
    if first.size < 2:
        return None
    potential = v_sorted[first]
    last = np.r_[first[1:] - 1, len(q_sorted) - 1]
    # Midpoint capacity for interior exact ties, outer acquisition values at endpoint ties.
    capacity = q_sorted[first] + (q_sorted[last] - q_sorted[first]) / 2
    if sign < 0:
        capacity[[0, -1]] = q_sorted[[last[0], first[-1]]]
    else:
        capacity[[0, -1]] = q_sorted[[first[0], last[-1]]]
    if len(v) != len(potential):
        diagnostics.append("Exact voltage ties share one Q(V) node using midpoint capacity inside the range "
                           "and outer acquisition capacity at the endpoints.")

    grid, bin_mV, _, _ = _voltage_grid(potential[0], potential[-1], bin_mV, options, diagnostics)
    if grid is None or len(grid) < 3 or np.any(np.diff(grid) <= 0):
        return None
    qi = np.interp(grid, potential, capacity)
    return DqdvCurve(cycle, branch.index, branch.direction, grid, np.gradient(qi, grid), basis, bin_mV, qi,
                     np.zeros(len(grid), dtype=bool), tuple(diagnostics), True, noise, eligible, smoothing)


def _ordered_curve(tab, seg, branch, cycle, bin_mV, basis, voltage, charge, options):
    """Interpolate monotone stretches in acquisition order and withhold ambiguous bins."""
    mode = tab.mode[branch.rows] if tab.mode is not None else None
    valid = np.isfinite(voltage) & np.isfinite(charge)
    if mode is not None:
        valid &= ~np.isin(mode, (2, 3))  # CV and rest
    rows = np.flatnonzero(valid)
    if rows.size < 3:
        return None
    origin = isinstance(options, OriginInterpolation)
    linear = isinstance(options, LinearInterpolation)
    boundaries = _acquisition_breaks(tab, seg, branch)
    compatible = ~np.logical_or.reduce([broken for _, broken in boundaries])
    prefix = np.r_[0, np.cumsum(~compatible)]
    n_eligible = len(rows)
    excluded = np.zeros(len(voltage), dtype=bool)
    for row in tab.excluded_voltage_rows:
        if branch.start <= row <= branch.end:
            excluded[row - branch.start] = True

    def links(indices, removed, conservative):
        gaps = np.diff(indices) - 1
        widths = abs(np.diff(voltage[indices])) * 1000
        bridged = np.diff(np.r_[0, np.cumsum(removed)][indices]) == gaps
        if conservative:
            bridged &= (gaps <= options.max_excluded) & (widths <= options.max_gap_mV + 1e-9)
        return (np.diff(prefix[indices]) == 0) & ((gaps == 0) | bridged)

    noise = []
    diagnostics = []
    if linear:
        original_links = links(rows, excluded, options.conservative)
        change = _voltage_trend(voltage[rows], original_links)
        if change == 0:
            return None
        ascending = change > 0
        sign = 1 if ascending else -1
        tolerance = options.tolerance_mV / 1000
        noise = _review_noise(voltage, charge, rows, original_links, branch.start, sign, options, diagnostics)
        for point in noise:
            if point.excluded:
                excluded[point.row - branch.start] = True
        rows = rows[~excluded[rows]]
    else:
        if voltage[rows[-1]] == voltage[rows[0]]:
            return None
        ascending = voltage[rows[-1]] > voltage[rows[0]]

    v, q = voltage[rows], charge[rows]
    dv = np.diff(v)
    n_excluded = np.diff(rows) - 1
    missing = (n_excluded > 0) & (np.diff(np.r_[0, np.cumsum(excluded)][rows]) != n_excluded)
    supported = links(rows, excluded, options.conservative if linear else not origin)
    if linear:
        same_point = near_repeats(v, supported, sign, min(tolerance, 0.0002))
        if same_point.any():
            diagnostics.append("Repeated or near-equal voltages share one Q(V) node. "
                               "Interior nodes use midpoint capacity; branch endpoints retain endpoint capacity.")
    else:
        same_point = (dv == 0) & (np.diff(q) == 0) if origin else np.zeros(len(dv), dtype=bool)
    monotone = (dv > 0 if ascending else dv < 0) | same_point
    if linear:
        # Unsupported joins and an overturned step remain separate even at the same potential.
        monotone |= (dv == 0) & ~supported
    withheld_gap = (n_excluded > 0) & ~supported & ~missing
    supported &= monotone
    grid_support = v[~np.r_[False, same_point]] if linear else v
    grid, bin_mV, lo, hi = _voltage_grid(np.min(grid_support), np.max(grid_support), bin_mV, options, diagnostics)
    if grid is None:
        return None
    if origin:
        in_range = (np.maximum(v[:-1], v[1:]) >= lo) & (np.minimum(v[:-1], v[1:]) <= hi)
        gap = (n_excluded > 0) & supported & in_range
        if np.any(gap & ((abs(dv) >= .05) | (n_excluded >= 10))):
            diagnostics.append("Large cleaning gap reconstructed (at least 50 mV or 10 excluded rows). Peak estimates may be sensitive.")
        for reason, changed in boundaries:
            if np.any((np.diff(np.r_[0, np.cumsum(changed)][rows]) > 0) & in_range):
                diagnostics.append(f"{reason} interrupts this voltage range.")
        if np.any(missing & in_range):
            diagnostics.append("A row missing usable voltage or capacity before cleaning interrupts this range.")
        if linear and options.conservative and np.any(withheld_gap & in_range):
            diagnostics.append("The configured conservative limits leave one or more cleaning gaps unbridged.")
        if np.any((dv == 0) & ~monotone & in_range):
            diagnostics.append("Repeated voltage splits Q(V) at a plateau.")
        reversals = np.flatnonzero(~monotone & (dv != 0) & in_range)
        if reversals.size:
            diagnostics.append("A voltage reversal makes part of Q(V) ambiguous.")
            if linear:
                ranges = ", ".join(f"{min(v[i], v[i+1]):.6f}–{max(v[i], v[i+1]):.6f} V" for i in reversals[:6])
                suffix = f" and {len(reversals) - 6} more" if len(reversals) > 6 else ""
                diagnostics.append(f"Unresolved reverse intervals: {ranges}{suffix}.")
    qi = np.full(len(grid), np.nan)
    owner = np.zeros(len(grid), dtype=int)
    estimated = np.zeros(len(grid), dtype=bool)
    # Refuse the voltage domains swept in reverse, including isolated
    # reversals too short to produce a competing interpolated stretch.
    reversed_edges = np.flatnonzero(~monotone)
    lows = np.minimum(v[reversed_edges], v[reversed_edges + 1])
    highs = np.maximum(v[reversed_edges], v[reversed_edges + 1])
    occupancy = np.zeros(len(grid) + 1, dtype=int)
    np.add.at(occupancy, np.searchsorted(grid, lows), 1)
    np.add.at(occupancy, np.searchsorted(grid, highs, side="right"), -1)
    ambiguous = np.cumsum(occupancy[:-1]) > 0

    for index, (start, stop) in enumerate(_finite_sections(supported), 1):
        potential, capacity = v[start:stop + 1], q[start:stop + 1]
        if linear and np.any(same_point[start:stop]):
            first = np.r_[0, np.flatnonzero(~same_point[start:stop]) + 1]
            last = np.r_[first[1:] - 1, len(potential) - 1]
            capacity = (capacity[first] + capacity[last]) / 2
            capacity[[0, -1]] = q[[start, stop]]
            potential = potential[first]
        if not ascending:
            potential, capacity = potential[::-1], capacity[::-1]
        if origin and not linear:
            # Within a compatible stretch these repeats have exactly the same Q.
            unique = np.r_[True, np.diff(potential) != 0]
            potential, capacity = potential[unique], capacity[unique]
        a = np.searchsorted(grid, potential[0])
        b = np.searchsorted(grid, potential[-1], side="right")
        domain = slice(a, b)
        free = owner[domain] == 0
        owner[domain] = np.where(free, index, -1)
        qi[domain] = np.where(free, np.interp(grid[domain], potential, capacity), np.nan)
        for edge in np.flatnonzero(n_excluded[start:stop]) + start:
            low, high = sorted(v[edge:edge + 2])
            if linear and (high < lo or low > hi):
                continue
            a, b = np.searchsorted(grid, [low, high])
            estimated[max(0, a - 1):min(len(grid), b + 1)] = True

    # Adjacent stretches cannot share a difference stencil, even when the grid
    # is too coarse to contain a point in the gap.
    joined = (owner[1:] > 0) & (owner[:-1] > 0) & (owner[1:] != owner[:-1])
    qi[np.flatnonzero(joined) + 1] = np.nan
    qi[ambiguous] = np.nan
    d = np.full(len(grid), np.nan)
    for start, stop in _finite_sections(np.isfinite(qi)):
        if stop - start >= 3:
            d[start:stop] = np.gradient(qi[start:stop], grid[start:stop])
        else:
            qi[start:stop] = np.nan
    if not np.isfinite(d).any():
        return None
    return DqdvCurve(cycle, branch.index, branch.direction, grid, d, basis, bin_mV, qi,
                     estimated & np.isfinite(d), tuple(diagnostics), origin, tuple(noise), n_eligible if linear else 0)


def resampled_rows(curve, settings, interval_mV):
    """The uniform Q(V) input to finite differences, with unsupported nodes left blank."""
    metadata = smoothing_metadata(curve, settings)
    for i, (v, q, d) in enumerate(zip(curve.voltage_V, curve.grid_capacity(), curve.dqdv)):
        yield {
            "voltage_V": v, "capacity": q if np.isfinite(q) else "", "capacity_unit": curve.capacity_unit,
            "dqde": d if np.isfinite(d) else "", "dqde_unit": curve.basis, "cycle": curve.cycle,
            "branch": curve.branch, "direction": curve.direction, "grid_points": len(curve.voltage_V),
            "actual_interval_mV": curve.bin_mV, "grid_mode": settings.spacing,
            "requested_points": settings.points if settings.spacing == "points" else "",
            "requested_interval_mV": interval_mV if settings.spacing == "interval" else "",
            "requested_minimum_V": settings.minimum_V, "requested_maximum_V": settings.maximum_V,
            "interpolated_gap": bool(curve.reconstructed[i]), "diagnostics": " ".join(curve.diagnostics),
            **metadata,
        }


def smoothing_metadata(curve, settings):
    if getattr(settings, "smoothing", None) is None:
        return {}
    return curve.smoothing.metadata() if curve.smoothing is not None else dict.fromkeys(SMOOTHING_COLUMNS, "")


def _find(c: DqdvCurve, min_prominence_fraction, *, min_height=0., separation_mV=0., polarity=None):
    y = np.abs(c.dqdv) if polarity is None else np.maximum(polarity * c.dqdv, 0.)
    if y.size < 5 or not np.isfinite(y).any() or np.nanmax(y) <= 0:
        return np.array([], int), {"prominences": np.array([]), "widths": np.array([])}
    spacing = abs(c.voltage_V[1] - c.voltage_V[0]) * 1000
    criteria = {"prominence": min_prominence_fraction * np.nanmax(y), "width": 1}
    if min_height:
        criteria["height"] = min_height
    if separation_mV and spacing > 0:
        criteria["distance"] = max(1, separation_mV / spacing)
    if np.isfinite(y).all():
        return find_peaks(y, **criteria)
    indices, heights, widths = [], [], []
    for lo, hi in _finite_sections(np.isfinite(y)):
        found, props = find_peaks(y[lo:hi], **criteria)
        indices.extend(found + lo)
        heights.extend(props["prominences"])
        widths.extend(props["widths"])
    return np.asarray(indices, dtype=int), {"prominences": np.asarray(heights), "widths": np.asarray(widths)}


def peak_search(c: DqdvCurve, min_prominence_fraction=MIN_PROMINENCE_FRACTION, max_peaks=MAX_PEAKS, **criteria):
    """(peaks, number found before the cap): the `max_peaks` most prominent of the peaks found, in order of
    potential. The number found tells a table whether the cap removed any."""
    idx, props = _find(c, min_prominence_fraction, **criteria)
    order = np.argsort(props["prominences"])[::-1][:max_peaks]
    out = []
    dv = c.voltage_V[1] - c.voltage_V[0] if len(c.voltage_V) > 1 else 0.0
    for rank, k in enumerate(sorted(order, key=lambda j: c.voltage_V[idx[j]])):
        out.append(DqdvPeak(c.cycle, c.branch, c.direction, rank + 1, float(c.voltage_V[idx[k]]),
                            float(c.dqdv[idx[k]]), float(props["prominences"][k]),
                            float(props["widths"][k] * dv), c.basis, c.bin_mV))
    return out, int(len(idx))


def peaks(c: DqdvCurve, min_prominence_fraction=0.05, max_peaks=6) -> list[DqdvPeak]:
    return peak_search(c, min_prominence_fraction, max_peaks)[0]


# ------------------------------------------------------------------ charge under a peak

def _argmin(y, a, b, prefer_last):
    """Index of the smallest y on [a, b]; ties go to the first index, or the last with prefer_last."""
    seg = y[a:b + 1]
    if prefer_last:
        return a + (len(seg) - 1 - int(np.argmin(seg[::-1])))
    return a + int(np.argmin(seg))


def peak_windows(c: DqdvCurve, found: list[DqdvPeak]) -> list[tuple[int, int]]:
    """Grid-index bounds (lo, hi) of the charge window of each peak, peaks in order of potential.

    Boundary rule: between two neighbouring reported peaks, the grid point of lowest |dQ/dE| between them
    (the first such point when several are equal), shared by both peaks so the windows neither overlap nor
    leave a gap; outside the outermost peaks, the grid point of lowest |dQ/dE| between the peak and the curve
    end (the one nearest the peak when several are equal). Capacity outside every window, before the first
    boundary or after the last, belongs to no peak and is not reported as one.
    """
    if not found:
        return []
    y = np.abs(np.asarray(c.dqdv, float))
    v = np.asarray(c.voltage_V, float)
    idx = [int(np.argmin(np.abs(v - p.voltage_V))) for p in sorted(found, key=lambda p: p.voltage_V)]
    out = []
    for start, stop in _finite_sections(np.isfinite(y)):
        group = [p for p in idx if start <= p < stop]
        for k, p in enumerate(group):
            lo = _argmin(y, group[k - 1], p, False) if k else _argmin(y, start, p, True)
            hi = _argmin(y, p, group[k + 1], False) if k + 1 < len(group) else _argmin(y, p, stop - 1, False)
            out.append((lo, hi))
    return out


def peak_charges(c: DqdvCurve, found: list[DqdvPeak]) -> list[tuple[float, float, float]]:
    """(charge, window low V, window high V) for each peak in order of potential.

    charge = |Q(E_hi) - Q(E_lo)|, with Q the capacity interpolated on the grid, on the curve's capacity basis
    (mAh, mAh/g or mAh/cm2)."""
    q = c.grid_capacity()
    v = np.asarray(c.voltage_V, float)
    return [(float(abs(q[hi] - q[lo])), float(v[lo]), float(v[hi])) for lo, hi in peak_windows(c, found)]


def curve_capacity(c: DqdvCurve) -> float:
    """Capacity spanned by the dQ/dE curve: the branch capacity with constant-voltage stages excluded."""
    q = c.grid_capacity()
    return float(sum(abs(q[hi - 1] - q[lo]) for lo, hi in _finite_sections(np.isfinite(q))))


# ------------------------------------------------------------------ pairing within a cycle

def pair_peaks(charge: list[DqdvPeak], discharge: list[DqdvPeak],
               window_mV: float = PEAK_PAIR_WINDOW_MV) -> list[tuple[DqdvPeak, DqdvPeak]]:
    """Pairs (charge peak, discharge peak) of one cycle.

    All combinations with |E_charge - E_discharge| <= window are taken in order of increasing separation
    (ties: lower charge potential first, then lower discharge potential); a combination is kept when neither
    peak is already used. A convention of proximity: it does not establish that two peaks belong to one
    process."""
    w = window_mV / 1000.0 + 1e-9
    cand = sorted((abs(c.voltage_V - d.voltage_V), c.voltage_V, d.voltage_V, i, j)
                  for i, c in enumerate(charge) for j, d in enumerate(discharge)
                  if abs(c.voltage_V - d.voltage_V) <= w)
    used_c, used_d, out = set(), set(), []
    for _, _, _, i, j in cand:
        if i in used_c or j in used_d:
            continue
        used_c.add(i); used_d.add(j)
        out.append((charge[i], discharge[j]))
    return sorted(out, key=lambda p: p[0].voltage_V)


# ------------------------------------------------------------------ presence across cycles

@dataclass
class Track:
    direction: str
    track: int
    cycles: list = field(default_factory=list)
    voltages_V: list = field(default_factory=list)


def track_peaks(peaks_by_cycle: dict, cycles: list[int], window_mV: float = PEAK_PAIR_WINDOW_MV):
    """Link peaks of one direction from cycle to cycle.

    peaks_by_cycle: {(cycle, direction): [DqdvPeak]}. Cycles are visited in increasing order. A peak joins
    the track whose most recent potential is nearest, within the window, greedy by smallest shift, one peak
    per track per cycle; a peak that joins none starts a new track. Tracks survive cycles in which they have
    no peak. Returns (tracks, {id(peak): track}).
    """
    w = window_mV / 1000.0 + 1e-9
    tracks: list[Track] = []
    member = {}
    present = {d for _, d in peaks_by_cycle}
    for direction in [d for d in ("charge", "discharge") if d in present] + sorted(present - {"charge", "discharge"}):
        mine: list[Track] = []
        for c in sorted(cycles):
            pk = peaks_by_cycle.get((c, direction), [])
            cand = sorted((abs(p.voltage_V - t.voltages_V[-1]), p.voltage_V, ti, pi)
                          for pi, p in enumerate(pk) for ti, t in enumerate(mine)
                          if abs(p.voltage_V - t.voltages_V[-1]) <= w)
            used_t, used_p = set(), set()
            for _, _, ti, pi in cand:
                if ti in used_t or pi in used_p:
                    continue
                used_t.add(ti); used_p.add(pi)
                mine[ti].cycles.append(c); mine[ti].voltages_V.append(pk[pi].voltage_V)
                member[id(pk[pi])] = mine[ti]
            for pi, p in enumerate(pk):
                if pi not in used_p:
                    t = Track(direction, len(tracks) + len(mine) + 1, [c], [p.voltage_V])
                    mine.append(t)
                    member[id(p)] = t
        tracks.extend(mine)
    for k, t in enumerate(sorted(tracks, key=lambda t: (t.direction != "charge", t.cycles[0], t.voltages_V[0]))):
        t.track = k + 1
    return tracks, member


def cycle_ranges(cycles, analysed) -> str:
    """'1-5, 7, 9-10' over the analysed cycles: a range runs through consecutive analysed cycles."""
    pos = {c: k for k, c in enumerate(sorted(analysed))}
    ks = sorted(pos[c] for c in cycles if c in pos)
    order = sorted(analysed)
    parts, start = [], None
    for k in ks:
        if start is None:
            start = prev = k
        elif k == prev + 1:
            prev = k
        else:
            parts.append((start, prev)); start = prev = k
    if start is not None:
        parts.append((start, prev))
    return ", ".join(str(order[a]) if a == b else f"{order[a]}-{order[b]}" for a, b in parts)


def evolution_text(t: Track, analysed: list[int], over: list[int] | None = None) -> str:
    """The track's presence, judged over the analysed cycles of its direction; the cycles it is seen in are
    written as ranges over `over` (the cycles of the analysis; analysed when not given)."""
    first = min(analysed)
    if len(analysed) < 2:
        return "one cycle analysed"
    if t.cycles == [first]:
        return "first cycle only"
    if t.cycles[0] > first:
        return f"appears from cycle {t.cycles[0]}"
    return f"seen in cycles {cycle_ranges(t.cycles, over if over is not None else analysed)}"


# ------------------------------------------------------------------ the report

@dataclass
class PlateauPeak:
    """One row of dqde_peaks.csv. The first ten columns are those of DqdvPeak."""
    cycle: int
    branch: int
    direction: str
    peak: int
    voltage_V: float
    dqdv: float
    prominence: float
    width_V: float
    basis: str
    bin_mV: float
    charge: float                    # capacity under the peak, on charge_unit
    charge_unit: str
    share_of_branch_pct: float       # of curve_capacity
    curve_capacity: float            # branch capacity spanned by the dQ/dE curve (constant-voltage stages excluded)
    window_low_V: float
    window_high_V: float
    partner_voltage_V: float | None
    separation_mV: float | None      # charge minus discharge
    midpoint_V: float | None         # apparent mid-point of the pair, not a formal potential
    pairing: str                     # "paired" or "unpaired"
    pairing_note: str
    pair_window_mV: float
    track: int
    cycles_seen: str
    evolution: str                   # "seen in cycles a-b", "first cycle only", "appears from cycle k"
    peaks_found: int                 # in this branch, before the cap
    peaks_reported: int
    capped: bool
    peaks_note: str
    no_curve_cycles: str = ""        # cycles whose branch of this direction exists but has no dQ/dE curve


@dataclass
class PeakPair:
    """One row of dqde_pairs.csv."""
    cycle: int
    pair: int
    charge_peak: int
    discharge_peak: int
    charge_voltage_V: float
    discharge_voltage_V: float
    separation_mV: float             # charge minus discharge
    midpoint_V: float                # apparent mid-point, not a formal potential
    charge_capacity: float           # under the charge peak
    discharge_capacity: float        # under the discharge peak
    capacity_unit: str
    pair_window_mV: float
    bin_mV: float


@dataclass
class PlateauReport:
    peaks: list
    pairs: list
    cycles: list
    window_mV: float
    min_prominence_fraction: float
    max_peaks: int
    bin_mV: float | None
    notes: list = field(default_factory=list)

    def peak_rows(self) -> list[dict]:
        return [asdict(p) for p in self.peaks]

    def pair_rows(self) -> list[dict]:
        return [asdict(p) for p in self.pairs]

    def summary(self, reference_cycle: int = 1) -> dict:
        """The short `plateaus` block of summary.json, for the reference cycle (or the first analysed cycle
        when the reference cycle has no dQ/dE curve)."""
        if not self.cycles:
            return {"cycle": None, "note": "no dQ/dE curve: no peaks"}
        cyc = reference_cycle if reference_cycle in self.cycles else min(self.cycles)
        mine = [p for p in self.peaks if p.cycle == cyc]
        pairs = [p for p in self.pairs if p.cycle == cyc]
        out = {
            "cycle": cyc,
            "pair_window_mV": self.window_mV, "bin_mV": self.bin_mV,
            "pairs": len(pairs),
            "pair_potentials_V": [{"charge": round(p.charge_voltage_V, 6), "discharge": round(p.discharge_voltage_V, 6),
                                   "separation_mV": round(p.separation_mV, 3), "midpoint": round(p.midpoint_V, 6)}
                                  for p in pairs],
            "unpaired_peaks": [{"direction": p.direction, "voltage_V": round(p.voltage_V, 6), "note": p.pairing_note}
                               for p in mine if p.pairing == "unpaired"],
            # in the first analysed cycle of its direction only (a direction whose first branch has no curve
            # starts later, so each entry names its cycle)
            "first_cycle_only_peaks": [{"direction": p.direction, "cycle": p.cycle, "voltage_V": round(p.voltage_V, 6)}
                                       for p in self.peaks if p.evolution == "first cycle only"],
            # each track that starts after the first analysed cycle, at the cycle it appears
            "peaks_appearing_later": [{"direction": p.direction, "from_cycle": p.cycle, "voltage_V": round(p.voltage_V, 6)}
                                      for p in self.peaks if p.evolution == f"appears from cycle {p.cycle}"],
            "capped_branches": sorted({f"cycle {p.cycle} {p.direction}" for p in mine if p.capped}),
            "note": ("Peak potentials, separations and mid-points describe the measured curve at the applied rate; "
                     "pairing by proximity is a convention and does not establish that two peaks are one process."),
        }
        if self.notes:
            out["notes"] = list(self.notes)
        if cyc != reference_cycle:
            out["note"] = f"reference cycle {reference_cycle} has no dQ/dE curve; cycle {cyc} is shown. " + out["note"]
        return out


OPPOSITE = {"charge": "discharge", "discharge": "charge"}


def plateau_analysis(curves, window_mV: float = PEAK_PAIR_WINDOW_MV,
                     min_prominence_fraction: float = MIN_PROMINENCE_FRACTION,
                     max_peaks: int = MAX_PEAKS, withheld=frozenset()) -> PlateauReport:
    """Peaks, charge under each peak, pairs and presence across cycles for (cycle, DqdvCurve) items.

    Only branches named charge or discharge take part in pairing and tracking (a file whose charging
    direction is not stated has no cycles, so no curves reach here). withheld: (cycle, direction) of the
    branches that exist but have no curve (Run.dqde_curves leaves them out), so that a peak without a
    partner says so rather than that the branch is absent. Presence across cycles ("first cycle only",
    "appears from cycle k") is judged, for each direction, over the cycles in which that direction has a
    curve; the cycles a peak is seen in are written as ranges over every cycle of the analysis, so a cycle
    without a curve in that direction breaks a range, and no_curve_cycles names those whose branch exists."""
    window_mV = float(window_mV)
    by_branch = {}
    found = {}
    for c, cv in curves:
        pk, n = peak_search(cv, min_prominence_fraction, max_peaks)
        by_branch[(c, cv.direction)] = (cv, pk, n)
        found[(c, cv.direction)] = pk
    cycles = sorted({c for c, _ in curves})
    analysed = {}                                      # direction -> the cycles in which it has a curve
    for c, d in by_branch:
        analysed.setdefault(d, []).append(c)
    analysed = {d: sorted(v) for d, v in analysed.items()}
    known = sorted(set(cycles) | {c for c, _ in withheld})
    gaps = {d: cycle_ranges(sorted(c for c, dd in withheld if dd == d), known) for d in analysed}
    tracks, member = track_peaks(found, cycles, window_mV)
    rows, pair_rows = [], []
    for c in cycles:
        ch = by_branch.get((c, "charge"))
        di = by_branch.get((c, "discharge"))
        pairs = pair_peaks(ch[1] if ch else [], di[1] if di else [], window_mV)
        partner = {}
        for k, (a, b) in enumerate(pairs):
            partner[id(a)] = b; partner[id(b)] = a
        charges = {}
        for key in ((c, "charge"), (c, "discharge")):
            if key in by_branch:
                cv, pk, _ = by_branch[key]
                for p, (q, lo, hi) in zip(sorted(pk, key=lambda p: p.voltage_V), peak_charges(cv, pk)):
                    charges[id(p)] = (q, lo, hi)
        for k, (a, b) in enumerate(pairs):
            pair_rows.append(PeakPair(
                cycle=c, pair=k + 1, charge_peak=a.peak, discharge_peak=b.peak,
                charge_voltage_V=a.voltage_V, discharge_voltage_V=b.voltage_V,
                separation_mV=(a.voltage_V - b.voltage_V) * 1000.0, midpoint_V=(a.voltage_V + b.voltage_V) / 2.0,
                charge_capacity=charges[id(a)][0], discharge_capacity=charges[id(b)][0],
                capacity_unit=by_branch[(c, "charge")][0].capacity_unit, pair_window_mV=window_mV,
                bin_mV=by_branch[(c, "charge")][0].bin_mV))
        for key in ((c, "charge"), (c, "discharge")):
            if key not in by_branch:
                continue
            cv, pk, n = by_branch[key]
            total = curve_capacity(cv)
            other = OPPOSITE.get(cv.direction, "other")
            has_other = (c, other) in by_branch
            note = (f"{n} peaks found; the {max_peaks} most prominent are reported (max_peaks = {max_peaks})"
                    if n > len(pk) else "")
            for p in pk:
                q, lo, hi = charges[id(p)]
                b = partner.get(id(p))
                if b is not None:
                    sep = (p.voltage_V - b.voltage_V) if cv.direction == "charge" else (b.voltage_V - p.voltage_V)
                    status, why = "paired", f"paired with the {other} peak at {b.voltage_V:.4f} V"
                else:
                    sep = None
                    status = "unpaired"
                    why = (f"no counterpart within {window_mV:g} mV in the {other} of the same cycle" if has_other
                           else f"the {other} branch of this cycle has no dQ/dE curve" if (c, other) in withheld
                           else f"no {other} branch in this cycle")
                t = member[id(p)]
                peak_note = note
                if cv.reconstructed is not None and np.any(cv.reconstructed & (cv.voltage_V >= lo) & (cv.voltage_V <= hi)):
                    peak_note = " ".join(filter(None, (note, "Peak window includes reconstructed derivative bins.")))
                rows.append(PlateauPeak(
                    cycle=c, branch=p.branch, direction=p.direction, peak=p.peak, voltage_V=p.voltage_V, dqdv=p.dqdv,
                    prominence=p.prominence, width_V=p.width_V, basis=p.basis, bin_mV=p.bin_mV,
                    charge=q, charge_unit=cv.capacity_unit, share_of_branch_pct=100.0 * q / total if total > 0 else float("nan"),
                    curve_capacity=total, window_low_V=lo, window_high_V=hi,
                    partner_voltage_V=b.voltage_V if b is not None else None,
                    separation_mV=sep * 1000.0 if sep is not None else None,
                    midpoint_V=(p.voltage_V + b.voltage_V) / 2.0 if b is not None else None,
                    pairing=status, pairing_note=why, pair_window_mV=window_mV, track=t.track,
                    cycles_seen=cycle_ranges(t.cycles, known),
                    evolution=evolution_text(t, analysed[cv.direction], known),
                    peaks_found=n, peaks_reported=len(pk), capped=n > len(pk), peaks_note=peak_note,
                    no_curve_cycles=gaps[cv.direction]))
    notes = []
    if cycles and not pair_rows and any(by_branch.get((c, "charge")) and by_branch.get((c, "discharge")) for c in cycles):
        notes.append(f"no charge peak has a discharge peak within {window_mV:g} mV in any analysed cycle")
    capped = sorted({f"{r.cycle} {r.direction}" for r in rows if r.capped})
    if capped:
        notes.append(f"peaks were capped at {max_peaks} per branch in {len(capped)} branch"
                     f"{'es' if len(capped) != 1 else ''}")
    bins = {cv.bin_mV for _, cv in curves}
    return PlateauReport(rows, pair_rows, cycles, window_mV, min_prominence_fraction, max_peaks,
                         bins.pop() if len(bins) == 1 else None, notes)


def presence_words(p: PlateauPeak) -> str:
    """The peak's evolution in words. 'first cycle only' means the first analysed cycle with a curve in the peak's
    direction, which is not cycle 1 when that branch has none: then the words name the cycle."""
    if p.evolution != "first cycle only":
        return p.evolution
    if p.cycle == 1:
        return "present in the first cycle only"
    return f"present only in cycle {p.cycle}, the first analysed cycle with a {p.direction} dQ/dE curve"


def describe_peak(p: PlateauPeak) -> str:
    """One factual sentence for the inspector or a tooltip."""
    s = f"Cycle {p.cycle} {p.direction} peak at {p.voltage_V:.4f} V: {p.charge:.4g} {p.charge_unit} under the peak " \
        f"({p.share_of_branch_pct:.1f} % of the branch capacity outside constant-voltage stages); {p.pairing_note}"
    if p.separation_mV is not None:
        s += f", separation {p.separation_mV:.0f} mV, apparent mid-point {p.midpoint_V:.4f} V"
    s += "; " + presence_words(p)
    if p.no_curve_cycles:
        s += f" (no {p.direction} dQ/dE curve in cycle{'s' if any(x in p.no_curve_cycles for x in ',-') else ''} " \
             f"{p.no_curve_cycles})"
    return s + "."


# ------------------------------------------------------------------ evolution grid (map, surface, view)

@dataclass
class DqdeGrid:
    """dQ/dE of one direction on one potential grid shared by all cycles.

    dqde[k, j] is the value of cycle cycles[k] at voltage_V[j], signed (charge positive, discharge negative),
    in real units of `basis`; NaN outside that branch's measured range or for a cycle without the branch."""
    direction: str
    cycles: np.ndarray
    voltage_V: np.ndarray
    dqde: np.ndarray
    basis: str
    bin_mV: float

    reconstructed: np.ndarray | None = None

    def filled(self, first: int | None = None, last: int | None = None) -> "DqdeGrid":
        """Every integer cycle from the first to the last, NaN rows where a cycle has no curve: rows then sit at
        their cycle numbers, so a missing or unselected cycle shows as a gap, never as a neighbour's data.
        first and last widen the range (never narrow it), so two directions can share one set of rows."""
        if len(self.cycles) == 0:
            return self
        lo, hi = int(self.cycles.min()), int(self.cycles.max())
        lo = lo if first is None else min(lo, int(first))
        hi = hi if last is None else max(hi, int(last))
        full = np.arange(lo, hi + 1)
        z = np.full((len(full), len(self.voltage_V)), np.nan)
        indices = np.searchsorted(full, self.cycles)
        z[indices] = self.dqde
        flags = None
        if self.reconstructed is not None:
            flags = np.zeros(z.shape, dtype=bool)
            flags[indices] = self.reconstructed
        return DqdeGrid(self.direction, full, self.voltage_V, z, self.basis, self.bin_mV, flags)

    def value(self, cycle: int, voltage: float):
        """(grid voltage, dQ/dE) of the node nearest `voltage` in `cycle`, or None."""
        k = np.flatnonzero(self.cycles == cycle)
        if not k.size or not len(self.voltage_V):
            return None
        j = int(np.argmin(np.abs(self.voltage_V - voltage)))
        return float(self.voltage_V[j]), float(self.dqde[k[0], j])


def evolution_grid(curves, direction: str) -> DqdeGrid | None:
    """Resample the dQ/dE curves of one direction onto a common grid.

    Nodes are integer multiples of the bin width (E_j = j x bin), from the lowest to the highest potential of
    any curve; each curve is linearly interpolated onto the nodes inside its own measured range and is NaN
    outside it. A curve's own nodes start at its lowest measured potential, so a common grid moves each value
    by less than one bin; that is the only change, and the peak tables, computed on each branch's own grid, do
    not use this grid. One row per cycle, in increasing cycle order."""
    mine = sorted(((c, cv) for c, cv in curves if cv.direction == direction), key=lambda x: x[0])
    if not mine:
        return None
    bins = {cv.bin_mV for _, cv in mine}
    origin = any(cv.origin_style for _, cv in mine)
    if len(bins) != 1 and not origin:
        raise ValueError("the curves use different bin widths; one grid cannot hold them")
    step = min(bins) / 1000.0
    lo = min(float(cv.voltage_V[0]) for _, cv in mine)
    hi = max(float(cv.voltage_V[-1]) for _, cv in mine)
    if origin:
        step = max(step, (hi - lo) / 100_000)
    j0, j1 = int(np.ceil(lo / step - 1e-9)), int(np.floor(hi / step + 1e-9))
    grid = np.round(np.arange(j0, j1 + 1) * step, 12)
    z = np.full((len(mine), len(grid)), np.nan)
    flags = np.zeros(z.shape, dtype=bool) if any(cv.reconstructed is not None for _, cv in mine) else None
    for k, (_, cv) in enumerate(mine):
        v = np.asarray(cv.voltage_V, float)
        inside = (grid >= v[0] - 1e-12) & (grid <= v[-1] + 1e-12)
        z[k, inside] = np.interp(grid[inside], v, np.asarray(cv.dqdv, float))
        if cv.reconstructed is not None:
            flags[k, inside] = (np.interp(grid[inside], v, cv.reconstructed) > 0) & np.isfinite(z[k, inside])
    return DqdeGrid(direction, np.array([c for c, _ in mine], int), grid, z, mine[0][1].basis, step * 1000 if origin else mine[0][1].bin_mV, flags)


def grid_rows(grids, *, reconstruction=False) -> list[list]:
    """dqde_map.csv: a header row (cycle, direction, basis, then one column per potential in V) and one row per
    cycle and direction, signed real units, empty where the branch was not measured."""
    grids = [g for g in grids if g is not None]
    if not grids:
        return []
    volts = sorted({round(float(v), 9) for g in grids for v in g.voltage_V})
    col = {v: k for k, v in enumerate(volts)}
    nd = max(0, -int(np.floor(np.log10(min(g.bin_mV for g in grids) / 1000.0))) + 1)
    out = [["cycle", "direction", "basis"] + [f"{v:.{nd}f}" for v in volts]]
    for g in grids:
        for k, c in enumerate(g.cycles):
            row = [""] * len(volts)
            for j, (v, d) in enumerate(zip(g.voltage_V, g.dqde[k])):
                if np.isfinite(d):
                    row[col[round(float(v), 9)]] = (int(g.reconstructed[k, j]) if reconstruction and g.reconstructed is not None
                                                   else 0 if reconstruction else repr(float(d)))
            out.append([int(c), g.direction, g.basis] + row)
    return out
