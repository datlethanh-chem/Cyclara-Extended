"""Voltage-only scientific exclusions in source row coordinates."""
from dataclasses import replace

import numpy as np

from .segment import REMOVED_CYCLES


def retained_time_points(seg, x, y):
    rows = np.arange(len(x))
    gaps = ([row + 1 for row, reason in seg.edges.reason.items() if reason == REMOVED_CYCLES]
            if seg and seg.convention.get("removed_cycles") else [])
    if not gaps:
        return x, y, rows
    return np.insert(x, gaps, np.nan), np.insert(y, gaps, np.nan), np.insert(rows, gaps, -1)


def exclude_voltage(table, rows):
    rows = frozenset(rows)
    if not rows:
        return table
    if table.e is None:
        raise ValueError("This dataset has no voltage or potential column to clean.")
    if any(type(row) is not int or not 0 <= row < table.n for row in rows):
        raise ValueError("A cleaning row is outside the original measurement table.")
    potential = np.array(table.e, dtype=float, copy=True)
    potential[list(rows)] = np.nan
    return replace(table, e=potential, excluded_voltage_rows=rows)


def retained_voltage_points(table, seg, x, branch=None):
    """Plot original retained pairs with a break only at real interruptions.

    A branch's x array is branch-local, while returned row IDs are original
    dataset coordinates. In a full time trace, skip voltage exclusions only
    inside a single branch. Source NaNs remain gaps.
    """
    start, end = (branch.start, branch.end + 1) if branch is not None else (0, table.n)
    rows = np.arange(start, end)
    voltage = table.e[start:end]
    if branch is None and not table.excluded_voltage_rows:
        return retained_time_points(seg, x, voltage)

    masked = np.isin(rows, np.fromiter(table.excluded_voltage_rows, dtype=int)) if table.excluded_voltage_rows else None
    if masked is not None:
        if branch is None:
            inside = np.zeros(len(rows), dtype=bool)
            for item in seg.branches:
                inside[item.rows] = True
            masked &= inside
        rows, x, voltage = rows[~masked], x[~masked], voltage[~masked]

    breaks = ~seg.edges.supported[start:end - 1]
    if table.paused is not None:
        paused = np.asarray(table.paused, dtype=int)
        breaks[paused[(paused > start) & (paused < end)] - start - 1] = True
    if breaks.any():
        prefix = np.r_[0, np.cumsum(breaks)]
        separated = np.diff(prefix[rows - start]) > 0
    else:
        separated = np.zeros(max(0, len(rows) - 1), dtype=bool)
    if branch is None:
        # Never bridge a removed point across a branch boundary.
        joins = np.diff(rows) > 1
        if joins.any():
            in_branch = np.full(table.n, -1)
            for index, item in enumerate(seg.branches):
                in_branch[item.rows] = index
            a, b = in_branch[rows[:-1]], in_branch[rows[1:]]
            separated |= joins & ((a != b) | (a < 0))

    gaps = np.flatnonzero(separated) + 1
    if gaps.size:
        x, voltage = np.insert(x.astype(float), gaps, np.nan), np.insert(voltage.astype(float), gaps, np.nan)
        rows = np.insert(rows, gaps, -1)
    return x, voltage, rows
