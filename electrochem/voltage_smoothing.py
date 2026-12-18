"""Optional local voltage estimates for differential capacity."""
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.ndimage import median_filter
from scipy.signal import savgol_filter


@dataclass(frozen=True)
class VoltageSmoothing:
    method: str = "none"
    scope: str = "noise"
    window: int = 11
    order: int = 2
    tolerance_mV: float = .5
    cycles: tuple[int, ...] = ()
    directions: tuple[str, ...] = ("charge", "discharge")
    rows: tuple[int, ...] = ()

    def __post_init__(self):
        if self.method not in {"none", "median", "polynomial"} or self.scope not in {"branch", "noise", "manual"}:
            raise ValueError("Choose a supported smoothing method and region.")
        if type(self.window) is not int or not 5 <= self.window <= 501 or self.window % 2 == 0:
            raise ValueError("The fitting window must be an odd number from 5 to 501.")
        if type(self.order) is not int or not 1 <= self.order <= min(5, self.window - 2):
            raise ValueError("Polynomial order must be 1–5 and at least two below the window size.")
        if not np.isfinite(self.tolerance_mV) or not .001 <= self.tolerance_mV <= 100:
            raise ValueError("Residual tolerance must be between 0.001 and 100 mV.")
        if not self.directions or set(self.directions) - {"charge", "discharge"}:
            raise ValueError("Select charge, discharge or both.")
        if any(type(n) is not int or n < 1 for n in self.cycles) or any(type(n) is not int or n < 0 for n in self.rows):
            raise ValueError("Invalid cycle or measurement indices.")
        for field in ("cycles", "directions", "rows"):
            object.__setattr__(self, field, tuple(sorted(set(getattr(self, field)))))

    def includes(self, cycle, branch):
        return cycle in self.cycles and branch.direction in self.directions

    def metadata(self):
        return {"smoothing_method": self.method, "smoothing_scope": self.scope,
                "smoothing_window_points": self.window, "smoothing_polynomial_order": self.order,
                "smoothing_tolerance_mV": self.tolerance_mV}


NOISE_LABELS = {1: "Local voltage outlier", 2: "Noisy voltage region"}
SMOOTHING_COLUMNS = tuple(VoltageSmoothing().metadata())


@dataclass(frozen=True)
class VoltageProfile:
    capacity: np.ndarray
    measured: np.ndarray
    voltage: np.ndarray
    noise: np.ndarray


def _local_estimate(q, e, window, order):
    steps = np.diff(q)
    if steps[0] > 0 and np.allclose(steps, steps[0], rtol=1e-4, atol=0):
        return savgol_filter(e, window, order)
    half = window // 2
    fitted = e.copy()
    # Use actual capacity coordinates. Skip degenerate windows with too few
    # distinct capacities or an ill-conditioned polynomial basis.
    for i, start in enumerate(np.clip(np.arange(len(q)) - half, 0, len(q) - window)):
        domain = q[start:start + window] - q[i]
        span = np.max(abs(domain))
        if span:
            design = np.polynomial.polynomial.polyvander(domain / span, order)
            coef, _, rank, _ = np.linalg.lstsq(design, e[start:start + window] - e[i], rcond=1e-8)
            if rank == order + 1:
                fitted[i] += coef[0]
    return fitted


def _flags(residual, window, tolerance):
    half = window // 2
    marks = np.zeros(len(residual), dtype=np.uint8)
    # Bound temporary window storage for long acquisitions and custom windows.
    windows = sliding_window_view(residual, window)
    for start in range(0, len(windows), 2048):
        block = windows[start:start + 2048]
        centered = block - np.median(block, axis=1, keepdims=True)
        amplitude = abs(centered)
        mad = 1.4826 * np.median(amplitude, axis=1)
        delta = np.diff(block, axis=1)
        turning = ((delta[:, :-1] * delta[:, 1:] < 0)
                   & (np.minimum(abs(delta[:, :-1]), abs(delta[:, 1:])) > tolerance))
        variation = np.maximum(mad, np.median(abs(delta), axis=1) / np.sqrt(2))
        noisy = (variation > tolerance) & (turning.sum(axis=1) >= max(2, (window - 2) // 3))
        isolated = amplitude[:, half] > np.maximum(tolerance, 3 * mad)
        marks[start + half:start + half + len(block)] = np.where(noisy, 2, isolated)
    return marks


def _weights(mask, half, *, isolated=False):
    weights = np.zeros(len(mask))
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    for first, last in zip(edges[::2], edges[1::2]):
        if isolated and last - first <= 2:
            weights[first:last] = 1
            continue
        edge = min(half, max(1, (last - first) // 3))
        distance = np.minimum(np.arange(1, last - first + 1), np.arange(last - first, 0, -1))
        weights[first:last] = .5 * (1 - np.cos(np.pi * np.minimum(1, distance / (edge + 1))))
    weights[[0, -1]] = 0  # keep measured segment endpoints
    return weights


def local_voltage_profile(q, voltage, usable, breaks, first_row, config):
    """Fit contiguous retained constant-current rows while keeping capacity fixed."""
    filtered = voltage.copy()
    marks = np.zeros(len(q), dtype=np.uint8)
    indices = np.flatnonzero(usable & np.isfinite(q) & np.isfinite(voltage))
    split = np.flatnonzero((np.diff(indices) != 1) | breaks[indices[:-1]]) + 1
    for part in np.split(indices, split):
        if len(part) < config.window:
            continue
        v = voltage[part]
        estimate = _local_estimate(q[part], v, config.window, config.order)
        # Prevent fitted overshoot from inventing an extremum between measured rows,
        # particularly where the capacity step abruptly changes.
        neighbors = sliding_window_view(v, 3)
        estimate[1:-1] = np.clip(estimate[1:-1], neighbors.min(axis=1), neighbors.max(axis=1))
        flags = _flags(v - estimate, config.window, config.tolerance_mV / 1000)
        marks[part] = flags
        if config.method == "none":
            continue
        if config.method == "median":
            estimate = median_filter(v, size=config.window, mode="nearest")
        if config.scope == "noise":
            region = flags > 0
        elif config.scope == "manual":
            region = np.isin(first_row + part, config.rows)
        else:
            region = np.ones(len(part), dtype=bool)
        filtered[part] = v + _weights(region, config.window // 2, isolated=config.scope == "noise") * (estimate - v)
    return VoltageProfile(q, voltage, filtered, marks)
