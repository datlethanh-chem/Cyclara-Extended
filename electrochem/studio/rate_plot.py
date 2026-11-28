"""Display measured cycling results on a common rate-stage coordinate."""
from dataclasses import dataclass, replace
from typing import Literal

import numpy as np

from .plot_edit import CurveOptions, Options
from .quantitative import stage_group_rows


class RateOptions(Options):
    mode: Literal["actual", "aligned", "summary"] = "actual"
    metric: Literal["mean", "final"] = "mean"


@dataclass(frozen=True)
class RatePoint:
    cycle: int | None
    stage: int | None
    stage_id: str
    label: str
    aligned_x: float | None
    start: int | None
    end: int | None


def stage_matches(inputs, warnings):
    """Match either explicit IDs or protocol positions, and require rate labels to agree."""
    def key(index, stage):
        return ("id", stage.match_id.casefold()) if stage.match_id else ("position", index)

    reference = next(((label, member.stages) for _, member, label, *_ in inputs if member.stages), None)
    if reference is None:
        warnings.append("Use Configure rate stages to define the protocol for stage alignment or the stage summary.")
        return {}, ()
    name, stages = reference
    reference_keys = {key(i, stage): (i, stage) for i, stage in enumerate(stages, 1)}
    matched = {}
    for rec, member, label, *_ in inputs:
        present = set()
        for i, stage in enumerate(member.stages, 1):
            proposed = reference_keys.get(key(i, stage))
            if proposed is None:
                warnings.append(f"{label}: unmatched stage {i} ({stage.label}) against {name}.")
            elif stage.label.strip().casefold() != proposed[1].label.strip().casefold():
                warnings.append(f"{label}: incompatible rate at stage {i} ({stage.label}); {name} has {proposed[1].label}.")
            else:
                slot = proposed[0]
                matched[rec.dataset_id, i] = slot
                present.add(slot)
        if len(present) != len(stages):
            absent = ", ".join(str(i) for i in range(1, len(stages) + 1) if i not in present)
            warnings.append(f"{label}: no matched data for reference stage(s) {absent}.")
    return matched, tuple(stages)


def _points(trace, stages, matched):
    point = []
    for cycle in map(int, trace.x):
        i, stage = next(((i, stage) for i, stage in enumerate(stages, 1)
                         if stage.start <= cycle <= stage.end), (None, None))
        if stage is None:
            point.append(RatePoint(cycle, None, "", "", None, None, None))
            continue
        slot = matched.get((trace.dataset_id, i))
        progress = (cycle - stage.start + .5) / (stage.end - stage.start + 1)
        x = slot - .5 + progress if slot else None
        point.append(RatePoint(cycle, i, stage.match_id or str(i), stage.label, x, stage.start, stage.end))
    return tuple(point)


def rate_series(series, inputs, summaries, options, warnings):
    from .comparison import Series, group_color

    mode = options.rate.mode
    matched, stages = {}, ()
    if mode != "actual" or any(member.stages for _, member, *_ in inputs):
        matched, stages = stage_matches(inputs, warnings)
    by_dataset = {rec.dataset_id: member.stages for rec, member, *_ in inputs}
    summaries = [dict(row, aligned_stage=matched.get((row["dataset_id"], row["stage"]))) for row in summaries]
    cells = {}
    traces = []
    for trace in series:
        cells[trace.dataset_id] = trace
        points = _points(trace, by_dataset.get(trace.dataset_id, ()), matched)
        if mode == "actual":
            traces.append(replace(trace, rate_points=points))
        elif mode == "aligned":
            keep = np.array([p.aligned_x is not None for p in points], dtype=bool)
            if keep.any():
                indices = np.flatnonzero(keep)
                # Explicit IDs may match even if a cell ran its stages in another order.
                indices = sorted(indices, key=lambda i: points[i].aligned_x)
                traces.append(replace(trace, x=np.array([points[i].aligned_x for i in indices]),
                                      y=trace.y[indices], excluded=trace.excluded[indices],
                                      point_numbers=trace.point_numbers[indices],
                                      rate_points=tuple(points[i] for i in indices)))
    if options.replicate_statistics:
        summaries.extend(stage_group_rows(summaries, aligned=True))
    if mode == "summary":
        rows = {}
        for row in summaries:
            if row["aligned_stage"] is not None:
                identity = row["dataset_id"] or f"group:{row['group']}"
                rows.setdefault((identity, row["branch"]), []).append(row)
        metric = "mean_capacity" if options.rate.metric == "mean" else "final_cycle_capacity"
        for (identity, branch), entries in rows.items():
            values = sorted(entries, key=lambda row: row["aligned_stage"])
            y = np.array([row[metric] for row in values], dtype=float)
            if not np.isfinite(y).any():
                continue
            xs = np.array([row["aligned_stage"] for row in values], dtype=float)
            source = cells.get(identity)
            mean = source is None
            sd = np.array([row[f"{metric}_sd"] for row in values], dtype=float) if mean else None
            count = "n_cells" if options.rate.metric == "mean" else "n_final_cells"
            group = values[0]["group"]
            style = options.group_styles.get(group, CurveOptions()) if mean else CurveOptions()
            label = (style.label or f"{group} mean") if mean else source.label
            color = group_color(group, options) if mean else source.color
            points = tuple(RatePoint(row["end_cycle"] if not mean and options.rate.metric == "final" else None,
                                     row["stage"], stages[row["aligned_stage"] - 1].match_id or str(row["aligned_stage"]),
                                     row["rate"], float(row["aligned_stage"]), row["start_cycle"], row["end_cycle"])
                           for row in values)
            traces.append(Series(identity, label, color, "" if mean else source.source, "" if mean else source.sha256,
                                 None, branch, xs, y, plot="rate", excluded=np.zeros(len(xs), dtype=bool),
                                 point_numbers=np.full(len(xs), -1), group=group, sd=sd, rate_points=points, rate_summary=True,
                                 contributors=tuple(row[count] for row in values) if mean else (),
                                 default_symbol=style.symbol))
    regions = tuple((stage.model_copy(update={"start": index, "end": index}), stage.label)
                    for index, stage in enumerate(stages, 1))
    return traces, summaries, regions


def connections(trace):
    """A plotted line must break at stage boundaries and unmeasured cycling intervals."""
    if not trace.rate_points:
        return None
    return np.array([
        (a.stage == b.stage and a.cycle is not None and b.cycle is not None and b.cycle - a.cycle == 1)
        if not trace.rate_summary and a.cycle is not None and b.cycle is not None else
        (a.aligned_x is not None and b.aligned_x is not None and b.aligned_x - a.aligned_x == 1)
        for a, b in zip(trace.rate_points, trace.rate_points[1:])
    ] + [False], dtype=bool)


def connected_xy(x, y, connect):
    """Insert rendering breaks only. Exported observations keep their original row counts."""
    if connect is None:
        return x, y
    gaps = np.flatnonzero(~connect[:-1]) + 1
    return np.insert(x.astype(float), gaps, np.nan), np.insert(y.astype(float), gaps, np.nan)


def band_sections(trace, x, low, high):
    finite = np.isfinite(x) & np.isfinite(low) & np.isfinite(high)
    good = np.flatnonzero(finite)
    if not len(good):
        return ()
    connect = connections(trace)
    split = (np.diff(good) > 1)
    if connect is not None:
        split |= ~connect[good[:-1]]
    return tuple(idx for idx in np.split(good, np.flatnonzero(split) + 1) if len(idx) >= 2)
