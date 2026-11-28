"""Origin-ready tab-separated columns from plotted scientific series."""
import csv
from io import StringIO
from itertools import zip_longest

import numpy as np


def _cell(value):
    if isinstance(value, str):
        return value
    return format(value, ".17g") if value is not None and np.isfinite(value) else ""


def _tabular(columns):
    if not columns:
        return ""
    header, values = zip(*columns)
    output = StringIO()
    writer = csv.writer(output, delimiter="\t", lineterminator="\n")
    writer.writerow(header)
    writer.writerows(map(_cell, row) for row in zip_longest(*values))
    return output.getvalue()


def xy_columns(curves, xlabel, ylabel):
    """Each curve has its own X/Y column pair with its identity and units."""
    return _tabular([(f"{label} · {axis}", values)
                     for label, x, y in curves for axis, values in ((xlabel, x), (ylabel, y))])


def comparison_columns(data, traces):
    columns = []
    sd_label = f"Sample SD ({data.y_unit})" if data.y_unit else "Sample SD"
    for trace in traces:
        values = [(data.xlabel, trace.x)]
        if trace.sd is None:
            values.append((data.ylabel, trace.plotted_y))
        else:
            values.extend(((f"Mean {data.ylabel}", trace.plotted_y), (sd_label, trace.sd),
                           ("Contributing cells (n)", trace.contributors)))
        if trace.rate_points:
            fields = [("Rate stage ID", "stage_id")]
            if data.rate.mode != "actual":
                fields.append(("Original cycle", "cycle"))
            if trace.rate_summary:
                fields.extend((("Stage start cycle", "start"), ("Stage end cycle", "end")))
            for label, attr in fields:
                items = [getattr(point, attr) for point in trace.rate_points]
                if any(item is not None and item != "" for item in items):
                    values.append((label, items))
        columns.extend((f"{trace.legend} · {label}", items) for label, items in values)
    return _tabular(columns)
