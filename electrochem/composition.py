"""Apparent alkali content from supported coulometry in voltage profiles."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import isclose, isfinite
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from .cycling import F, cumulative_charge
from .segment import CURVE_BREAKS

MODES = {
    "capacity": "E vs. Q",
    "composition": "E vs. apparent x",
    "capacity_bottom": "Dual axis: signed Q below",
    "composition_bottom": "Dual axis: apparent x below",
}
CAPACITY_REPRESENTATIONS = {
    "conventional": "Conventional capacity (Q)",
    "relative": "Relative capacity (Q − Q₀)",
}
RELATIVE_CAPACITY = "Relative capacity Q − Q₀"


def capacity_origins(tab, seg, settings, last_branch):
    """Signed charge in C at branch starts, relative to the first recorded branch."""
    origins = {}
    charge = 0.
    for branch in seg.branches:
        origins[branch.index] = charge
        if branch.index == last_branch:
            break
        charge += signed_branch_value(branch.direction, cumulative_charge(tab, seg, branch, settings.use_instrument_dq)[-1])
    return origins


def signed_branch_value(direction, value):
    return -value if direction == "discharge" else value


class Composition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    ion: str = Field(default="Na", min_length=1, max_length=24)
    formula: str = Field(default="", max_length=120)
    molar_mass: FiniteFloat = Field(gt=0)
    molar_mass_mode: Literal["automatic", "manual"] = "manual"
    x0: FiniteFloat = 1.0
    electrons: FiniteFloat = Field(default=1., gt=0)
    charge_reaction: Literal["insertion", "extraction"]
    reference: Literal["per_cycle", "continuous"] = "per_cycle"
    reference_cycle: int = Field(default=1, ge=1)
    start_branch: Literal["first", "charge", "discharge"] = "first"
    overrides: list[tuple[int, FiniteFloat]] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_overrides(self):
        cycles = [cycle for cycle, _ in self.overrides]
        if any(cycle < 1 for cycle in cycles) or len(set(cycles)) != len(cycles):
            raise ValueError("Cycle overrides require unique positive cycle numbers.")
        if not isfinite(self.slope) or self.slope == 0:
            raise ValueError("The composition conversion must be finite and nonzero.")
        if not self.ion.strip():
            raise ValueError("Enter an alkali-ion label.")
        return self

    @property
    def slope(self):
        sign = 1 if self.charge_reaction == "insertion" else -1
        return sign * 3.6 * self.molar_mass / (self.electrons * F)

    @property
    def label(self):
        return f"Apparent {self.ion} content x"


class ProfileAxes(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["capacity", "composition", "capacity_bottom", "composition_bottom"] = "capacity"
    reverse: bool = False
    label: str = ""
    top_label: str = ""
    low: FiniteFloat | None = None
    high: FiniteFloat | None = None
    major: FiniteFloat | None = Field(default=None, gt=0)
    minor: FiniteFloat | None = Field(default=None, gt=0)
    top_major: FiniteFloat | None = Field(default=None, gt=0)
    top_minor: FiniteFloat | None = Field(default=None, gt=0)
    precision: int = Field(default=3, ge=0, le=8)
    font_size: int = Field(default=9, ge=6, le=28)
    font_family: str = Field(default="", max_length=120)

    @model_validator(mode="after")
    def valid_limits(self):
        if (self.low is None) != (self.high is None) or (
                self.low is not None and self.low >= self.high):
            raise ValueError("Provide both ascending limits, or leave both automatic.")
        for major, minor in ((self.major, self.minor), (self.top_major, self.top_minor)):
            if major is not None and minor is not None and minor >= major:
                raise ValueError("Minor tick spacing must be smaller than major spacing.")
        return self


@dataclass(frozen=True)
class Transform:
    origin: float
    slope: float
    label: str
    anchor_cycle: int | None = None

    def forward(self, q):
        return self.origin + self.slope * np.asarray(q)

    def inverse(self, x):
        return (np.asarray(x) - self.origin) / self.slope


def common_transform(transforms):
    if not transforms:
        return None
    first = transforms[0]
    if all(t.label == first.label and isclose(t.origin, first.origin, abs_tol=1e-10)
           and isclose(t.slope, first.slope, rel_tol=1e-10) for t in transforms):
        return first
    return None


def chronology(tab, seg, settings, material, cycles=None):
    """Map branch index to its signed charge origin and valid sample count.

    Anchors apply in acquisition order. Unsupported charge edges or missing
    pairs invalidate subsequent composition until another explicit anchor.
    """
    if (settings.active_mass_mg is None or not isfinite(settings.active_mass_mg)
            or settings.active_mass_mg <= 0 or settings.charge is None):
        return {}
    wanted = None if cycles is None else set(cycles)
    if wanted == set():
        return {}
    last_cycle = max(wanted) if wanted is not None else None
    overrides = dict(material.overrides)
    out = {}
    active = None
    previous = None
    positions = {branch.index: i for i, branch in enumerate(seg.branches)}
    last_position = last_end = None
    interruptions = sorted(row for row, reason in seg.edges.reason.items() if reason in CURVE_BREAKS)
    pauses = sorted(tab.paused) if tab.paused is not None else []
    for pair in seg.pairs:
        if last_cycle is not None and pair.index > last_cycle:
            break
        if material.reference == "per_cycle" and wanted is not None and pair.index not in wanted:
            continue
        branches = sorted((b for b in (pair.charge, pair.discharge) if b is not None), key=lambda b: b.start)
        if previous is not None and (pair.index != previous.index + 1 or not previous.complete or (
                pair.native_cycle is not None and previous.native_cycle is not None
                and pair.native_cycle not in {previous.native_cycle, previous.native_cycle + 1})):
            active = None
        previous = pair
        anchor = pair.index in overrides or material.reference == "per_cycle" or pair.index == material.reference_cycle
        if anchor:
            active = None
        for i, branch in enumerate(branches):
            position = positions.get(branch.index)
            if last_position is not None and (
                    position != last_position + 1
                    or bisect_left(interruptions, branch.start) > bisect_left(interruptions, last_end)
                    or bisect_right(pauses, branch.start) > bisect_right(pauses, last_end)):
                active = None
            last_position, last_end = position, branch.end
            if anchor and (material.start_branch == branch.direction or material.start_branch == "first" and i == 0):
                active = (Transform(overrides.get(pair.index, material.x0), material.slope,
                                    material.label, pair.index), 0.)
            if active is None:
                continue
            transform, start = active
            supported = seg.edges.supported[branch.start:branch.end]
            bad = np.flatnonzero(~supported)
            size = int(bad[0] + 1) if bad.size else branch.end - branch.start + 1
            pause = bisect_right(pauses, branch.start)
            if pause < len(pauses):
                size = min(size, pauses[pause] - branch.start)
            q = cumulative_charge(tab, seg, branch, settings.use_instrument_dq) / (3.6 * settings.active_mass_mg * 1e-3)
            direction = 1 if branch.direction == "charge" else -1
            if wanted is None or pair.index in wanted:
                out[branch.index] = (transform, start, direction, size)
            active = None if size < len(q) else (transform, start + direction * q[-1])
    return out


def profile_coordinates(tab, seg, settings, branch, entry):
    """Return signed specific capacity and apparent content on the original rows."""
    transform, start, direction, size = entry
    q = cumulative_charge(tab, seg, branch, settings.use_instrument_dq) / (3.6 * settings.active_mass_mg * 1e-3)
    signed = start + direction * q
    signed[size:] = np.nan
    return signed, transform.forward(signed)


def primary_label(mode, label):
    return "Signed specific capacity (mAh/g)" if mode == "capacity_bottom" else label


def secondary_mapping(transform, mode):
    if mode == "capacity_bottom":
        return transform.label, transform.forward, transform.inverse
    return "Signed specific capacity (mAh/g)", transform.inverse, transform.forward
