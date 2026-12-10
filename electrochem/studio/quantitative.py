"""Scientific summaries of already analysed comparison series."""
from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..cycling import cycle_capacity, ended_at_once


class RateStage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    start: int = Field(ge=1, le=999_999_999)
    end: int = Field(ge=1, le=999_999_999)
    label: str = Field(min_length=1, max_length=80)
    shade: bool = True
    boundaries: bool = True
    position: Literal["top", "bottom"] = "top"
    color: str = Field(default="", pattern=r"^(#[0-9a-fA-F]{6})?$")
    match_id: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9_.-]*$")
    label_fraction: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_range(self):
        if self.end < self.start or not self.label.strip():
            raise ValueError("A stage needs a label and increasing cycle bounds.")
        return self


def validate_stages(stages):
    if any(a.end >= b.start for a, b in zip(stages, stages[1:])):
        raise ValueError("Rate stages must be in cycle order with no overlapping cycles.")
    ids = [stage.match_id.casefold() for stage in stages if stage.match_id]
    if len(ids) != len(set(ids)):
        raise ValueError("Each explicit stage ID must be unique within a cell.")
    return stages


def retention_reference(run, choice):
    """Use the engine's complete/non-degenerate discharge eligibility."""
    branches = {branch.branch: branch for branch in run.an.branches}
    pairs = {pair.index: pair for pair in run.seg.pairs}
    capacities = {
        row.cycle: row.discharge_capacity_mAh for row in run.an.cycles
        if row.complete and row.discharge_capacity_mAh is not None
        and np.isfinite(row.discharge_capacity_mAh) and row.discharge_capacity_mAh > 0
        and ended_at_once(pairs[row.cycle], branches) != "discharge"
    }
    requested = (min(capacities, default=None) if choice == "first" else
                 run.settings.reference_cycle if choice == "default" else int(choice))
    if choice == "first" and "cycle_removal" in run.loaded.meta:
        requested = run.loaded.meta["cycle_removal"]["first_retention"]
    return requested, capacities.get(requested), capacities


def summarize(values):
    valid = [value for value in values if value is not None and np.isfinite(value)]
    total = len(valid)
    return (float(np.mean(valid)) if total else None,
            float(np.std(valid, ddof=1)) if total > 1 else None, total)


def replicate_points(series, groups, warnings):
    """Return statistics indexed by group/branch and cycle using one value per source."""
    observations = defaultdict(lambda: defaultdict(dict))
    identities = defaultdict(dict)
    duplicates = set()
    for trace in series:
        group = groups.get(trace.dataset_id)
        if not group:
            continue
        group_key = group, trace.branch
        first = identities[group_key].setdefault(trace.sha256, trace.dataset_id)
        if first != trace.dataset_id:
            duplicates.add(group)
            continue
        cycles = observations[group_key]
        for x, y in zip(trace.x, trace.y):
            cycles[int(x)][trace.dataset_id] = float(y)
    for group in sorted(duplicates):
        warnings.append(f"{group}: identical source files contribute once per branch.")
    return {key: {cycle: summarize(values.values()) for cycle, values in cycles.items()}
            for key, cycles in observations.items()}


def stage_rows(run, settings, label, dataset_id, group, stages, branches, unit, *, cycles=None):
    rows = {row.cycle: row for row in run.an.cycles if cycles is None or row.cycle in cycles}
    for index, stage in enumerate(stages, 1):
        for branch in branches:
            def capacity(row):
                return cycle_capacity(row, branch, settings) if row is not None and row.complete else None

            observed = {cycle: capacity(row) for cycle, row in rows.items() if stage.start <= cycle <= stage.end}
            values = list(observed.values())
            mean, _, n = summarize(values)
            final = capacity(rows.get(stage.end))
            yield {"dataset": label, "dataset_id": dataset_id, "source_sha256": run.tab.source_sha256,
                   "group": group, "stage": index, "start_cycle": stage.start, "end_cycle": stage.end,
                   "rate": stage.label, "stage_id": stage.match_id, "branch": branch, "unit": unit,
                   "contributing_cycles": " ".join(str(cycle) for cycle, value in sorted(observed.items())
                                                   if value is not None and np.isfinite(value)),
                   "mean_capacity": mean, "final_cycle_capacity": final, "n_cycles": n,
                   "n_cells": None, "mean_capacity_sd": None, "final_cycle_capacity_sd": None,
                   "n_final_cells": None}


def stage_group_rows(rows, *, aligned=False):
    groups = defaultdict(dict)
    for row in rows:
        if row["group"] and (not aligned or row.get("aligned_stage") is not None):
            fields = ("group", "aligned_stage", "branch", "unit") if aligned else (
                "group", "start_cycle", "end_cycle", "rate", "branch", "unit")
            key = tuple(row[k] for k in fields)
            groups[key].setdefault(row["source_sha256"], row)
    for group in groups.values():
        sample = next(iter(group.values()))
        mean, sd, n = summarize(row["mean_capacity"] for row in group.values())
        final, final_sd, final_n = summarize(row["final_cycle_capacity"] for row in group.values())
        stage_numbers = {row["stage"] for row in group.values()}
        yield dict(sample, dataset="Group", dataset_id="", source_sha256="",
                   stage=sample["stage"] if len(stage_numbers) == 1 else None, mean_capacity=mean,
                   final_cycle_capacity=final, n_cycles=None, n_cells=n, mean_capacity_sd=sd,
                   final_cycle_capacity_sd=final_sd, n_final_cells=final_n,
                   **({"start_cycle": None, "end_cycle": None, "contributing_cycles": ""} if aligned else {}))


def crossings(x, y, target, *, connected=None):
    """Interpolate crossing edges only when both adjacent observations are valid."""
    finite = np.isfinite(x) & np.isfinite(y)
    exact = finite & (x == target)
    left, right = x[:-1], x[1:]
    active = finite[:-1] & finite[1:]
    if connected is not None:
        active &= connected
    flat = bool(np.any(active & exact[:-1] & exact[1:] & (y[:-1] != y[1:])))
    idx = np.flatnonzero(active & (((left < target) & (target < right)) | ((right < target) & (target < left))))
    # A repeated identical observation on the target is one crossing, while
    # separate returns to the same coordinate retain their individual identity.
    same = active & exact[:-1] & exact[1:] & (y[:-1] == y[1:])
    samples = np.flatnonzero(exact & ~np.r_[False, same])
    values = y[idx] + (target - x[idx]) / (x[idx + 1] - x[idx]) * (y[idx + 1] - y[idx])
    order = np.argsort(np.r_[samples * 2, idx * 2 + 1])
    return np.r_[y[samples], values][order].tolist(), flat


def extract(series, mode, target, x_unit, y_unit):
    if target is None:
        return ()
    out = []
    for trace in series:
        xx, yy, input_unit, result_unit = ((trace.x, trace.y, x_unit, y_unit) if mode == "voltage_at_capacity"
                                           else (trace.y, trace.x, y_unit, x_unit))
        # Lines may join around masked voltages for display; crossing measurements still require adjacent raw rows.
        adjacent = np.diff(trace.point_numbers) == 1 if trace.point_scope == "row:" else None
        values, plateau = crossings(xx, yy, target, connected=adjacent)
        warning = ("Non-unique plateau at this coordinate" if plateau else
                   "Multiple crossings" if len(values) > 1 else
                   "No supported crossing (gap or out of range)" if not values else "")
        for index, value in enumerate(values if not plateau and values else [None], 1):
            out.append({"dataset": trace.label, "dataset_id": trace.dataset_id, "cycle": trace.cycle,
                        "branch": trace.branch, "quantity": mode, "coordinate": target, "coordinate_unit": input_unit,
                        "crossing": index if value is not None else None, "value": value, "unit": result_unit,
                        "warning": warning})
    return tuple(out)


def write_rows(path: Path, rows):
    if rows:
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
