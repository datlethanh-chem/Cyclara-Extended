"""Named peak windows on the existing, unshifted differential-capacity curves."""
from collections import defaultdict
from dataclasses import dataclass, replace
from uuid import uuid4
from typing import Literal

import numpy as np
from pydantic import Field, model_validator

from ..differential import peak_charges, peak_search
from .plot_edit import Color, Number, Options, PlotAppearance


METRICS = {"potential_V": "Peak potential", "signed_height": "Signed peak height", "fwhm_mV": "FWHM",
           "area": "Peak-window capacity"}


class PeakDefinition(Options):
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    label: str = Field(min_length=1, max_length=80)
    color: Color = "#0072B2"
    branch: Literal["charge", "discharge"] = "charge"
    reference_cycle: int = Field(default=1, ge=1)
    minimum_V: Number
    maximum_V: Number
    prominence: float = Field(default=.05, gt=0, le=1)
    min_height: float = Field(default=0., ge=0, allow_inf_nan=False)
    separation_mV: float = Field(default=5., ge=0, allow_inf_nan=False)
    corrections: dict[str, Number | None] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_window(self):
        if self.minimum_V >= self.maximum_V or not self.label.strip():
            raise ValueError("Enter a peak name and an increasing voltage window.")
        if any(not cycle.isascii() or not cycle.isdecimal() or int(cycle) < 1 for cycle in self.corrections):
            raise ValueError("Corrections must refer to positive cycle numbers.")
        return self


class TrackingSettings(Options):
    peaks: list[PeakDefinition] = Field(default_factory=list)
    metric: Literal["potential_V", "signed_height", "fwhm_mV", "area"] = "potential_V"
    shown: bool = False

    @model_validator(mode="after")
    def unique_tracks(self):
        if len({peak.id for peak in self.peaks}) != len(self.peaks):
            raise ValueError("Duplicate peak identifier.")
        if len({(peak.branch, peak.label) for peak in self.peaks}) != len(self.peaks):
            raise ValueError("Peak names must be unique within a branch.")
        return self


@dataclass(frozen=True)
class PeakResult:
    dataset: str
    cycle: int
    branch: str
    peak: str
    potential_V: float | None = None
    signed_height: float | None = None
    height_unit: str = ""
    fwhm_mV: float | None = None
    area: float | None = None
    area_unit: str = ""
    area_start_V: float | None = None
    area_end_V: float | None = None
    status: str = "No branch curve"
    reference_cycle: int | None = None
    dataset_id: str = ""


def candidates(cv, prominence=.05, min_height=0., separation_mV=5.):
    polarity = 1 if cv.direction == "charge" else -1
    return peak_search(cv, prominence, max_peaks=None, min_height=min_height,
                       separation_mV=separation_mV, polarity=polarity)[0]


def track(dataset, curves, cycles, definitions, *, dataset_id=""):
    """A track needs one candidate inside its window, or an explicit correction."""
    by_branch = {(cycle, curve.direction): curve for cycle, curve in curves}
    results = []
    catalog = {}
    claims = defaultdict(list)
    for definition in definitions:
        for cycle in cycles:
            row = PeakResult(dataset, cycle, definition.branch, definition.label,
                             reference_cycle=definition.reference_cycle, dataset_id=dataset_id)
            curve = by_branch.get((cycle, definition.branch))
            correction = definition.corrections.get(str(cycle), False)
            if correction is None:
                row = replace(row, status="Rejected manually")
            elif curve is not None:
                row = replace(row, height_unit=curve.basis, area_unit=curve.capacity_unit)
                key = (cycle, definition.branch, definition.prominence, definition.min_height, definition.separation_mV)
                if key not in catalog:
                    found = candidates(curve, *key[2:])
                    catalog[key] = [(p, a) for p, a in zip(found, peak_charges(curve, found))]
                found = [(p, a) for p, a in catalog[key] if definition.minimum_V <= p.voltage_V <= definition.maximum_V]
                if correction is not False:
                    usable = np.flatnonzero(np.isfinite(curve.dqdv) & (curve.voltage_V >= definition.minimum_V)
                                            & (curve.voltage_V <= definition.maximum_V))
                    if usable.size and definition.minimum_V <= correction <= definition.maximum_V:
                        i = usable[np.argmin(abs(curve.voltage_V[usable] - correction))]
                        if abs(curve.voltage_V[i] - correction) <= curve.bin_mV / 2000 + 1e-9:
                            v = float(curve.voltage_V[i])
                            metrics = next(((p, a) for p, a in found if p.voltage_V == v), None)
                            row = replace(row, potential_V=v, signed_height=float(curve.dqdv[i]),
                                          status="Manual peak" if metrics else "Manual point · width and area unavailable")
                            if metrics:
                                row = _metrics(row, *metrics)
                    if row.potential_V is None:
                        row = replace(row, status="Manual correction outside supported voltage")
                elif len(found) == 1:
                    row = replace(_metrics(row, *found[0]), status="Detected")
                else:
                    row = replace(row, status="Ambiguous window" if found else "No detected peak in window")
            if row.potential_V is not None:
                claims[(cycle, definition.branch, row.potential_V)].append(len(results))
            results.append((definition.id, row))

    for indices in claims.values():
        if len(indices) <= 1:
            continue
        # One explicit correction takes precedence over automatic assignments.
        manual = [i for i in indices if results[i][1].status.startswith("Manual")]
        for i in indices:
            if manual == [i]:
                continue
            key, row = results[i]
            results[i] = (key, replace(row, potential_V=None, signed_height=None, fwhm_mV=None, area=None,
                                       area_start_V=None, area_end_V=None, status="Peak claimed by overlapping windows"))
    return tuple(results)


def _metrics(row, peak, area):
    charge, lo, hi = area
    if not np.isfinite(charge):
        charge = lo = hi = None
    return replace(row, potential_V=peak.voltage_V, signed_height=peak.dqdv, fwhm_mV=peak.width_V * 1000,
                   area=charge, area_start_V=lo, area_end_V=hi)


def comparison_data(records, options):
    from .comparison import ComparisonData, Series, _potential_conflict, ref_text
    from ..workflow import parse_cycles

    series, rows, warnings, units, references = [], [], [], set(), set()
    multiple = sum(member.enabled for member in options.members.values()) > 1
    metric = options.peak_tracking.metric if options.peak_tracking else "potential_V"
    for rec in records:
        member = options.members.get(rec.dataset_id)
        run = rec.valid_run()
        if member is None or not member.enabled:
            continue
        if run is None:
            warnings.append(f"{rec.label}: current scientific results unavailable.")
            continue
        if problem := _potential_conflict(run):
            warnings.append(f"{rec.label}: {problem}.")
            continue
        config = options.peak_tracking or rec.peak_tracking
        definitions = [p for p in config.peaks if member.branch in ("both", p.branch)]
        cycles = run.all_cycles if options.complete_history else parse_cycles(member.cycles, run.all_cycles)
        if not definitions:
            continue
        label = member.label.strip() or rec.label
        found = track(label, run.dqde_curves(cycles), cycles, definitions, dataset_id=rec.dataset_id)
        references.add((run.settings.terminal_voltage, ref_text(run.settings.reference or "")))
        rows.extend(row for _, row in found)
        for definition in definitions:
            points = [row for key, row in found if key == definition.id]
            if not points:
                continue
            x = np.asarray([p.cycle for p in points])
            y = np.asarray([getattr(p, metric) for p in points], dtype=float)
            units.update(u for p in points for u in [p.height_unit if metric == "signed_height" else
                                                   p.area_unit if metric == "area" else "mV" if metric == "fwhm_mV" else "V"] if u)
            series.append(Series(rec.dataset_id, f"{label} · {definition.label}" if multiple else definition.label, definition.color,
                                 rec.source_name, rec.source_fingerprint or "", None, definition.branch, x, y,
                                 plot="peak_tracking", point_numbers=x, excluded=np.zeros(len(x), dtype=bool),
                                 default_symbol="circle", track_id=definition.id))
    if len(references) > 1:
        warnings.append("Peak tracks use incompatible cell configurations or voltage references.")
        series.clear()
    if len(units) > 1:
        warnings.append("Peak metrics have incompatible units. Choose datasets on the same capacity basis.")
        series.clear()
    if any(p.status not in {"Detected", "Manual peak"} for p in rows):
        warnings.append("The Peak tracking table lists missing, ambiguous and manually reviewed peaks.")
    return ComparisonData("peak_tracking", "Cycle", "", METRICS[metric], next(iter(units), "") if len(units) == 1 else "",
                          tuple(series), tuple(warnings), options.appearance.get("peak_tracking", PlotAppearance()),
                          peak_results=tuple(rows))
