"""Voltage-only scientific exclusions in source row coordinates."""
from dataclasses import replace

import numpy as np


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
