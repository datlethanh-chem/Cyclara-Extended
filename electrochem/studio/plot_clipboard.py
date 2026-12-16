"""Origin-ready tab-separated columns from plotted scientific series."""
import csv
from io import StringIO
from itertools import zip_longest

import numpy as np

from .plot_edit import legend_groups, visible_curve, visible_uncertainty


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
    return _tabular(_curve_columns(data, traces))


def figure_columns(page, panels):
    columns = []
    for index in panels:
        data = page.panels[index]
        prefix = ""
        if len(page.panels) > 1:
            label = data.appearance.panel_label
            if label is None:
                label = page.labels[index] if index < len(page.labels) else ""
            prefix = f"{label or f'Panel {index + 1}'} · "
        traces = [trace for trace in data.series if visible_curve(data, trace) or visible_uncertainty(data, trace)]
        labels = {}
        for label, group in legend_groups(data):
            alias = data.appearance.legend_labels.get(label)
            if alias is not None:
                labels.update({trace.key: f"{alias} · {trace.branch}" if len(group) > 1 and trace.branch else alias
                               for trace in group})
        for trace in traces:
            style = data.appearance.curves.get(trace.key)
            if style and style.label:
                labels.setdefault(trace.key, style.label)
        columns.extend(_curve_columns(data, traces, prefix=prefix, labels=labels))
    return _tabular(columns)


def _curve_columns(data, traces, *, prefix="", labels=None):
    columns = []
    labels = labels or {}
    for trace in traces:
        values = [(data.xlabel, trace.x)]
        if trace.sd is None:
            values.append((data.ylabel, trace.plotted_y))
        else:
            unit = trace.sd_unit(data.y_unit)
            sd_label = f"Sample SD ({unit})" if unit else "Sample SD"
            mean = {"log10": "Geometric mean", "arithmetic": "Arithmetic mean"}.get(trace.statistics_domain, "Mean")
            values.extend(((f"{mean} {data.ylabel}", trace.plotted_y), (sd_label, trace.sd),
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
        label = labels.get(trace.key, trace.legend)
        columns.extend((f"{prefix}{label} · {quantity}", items) for quantity, items in values)
    return columns
