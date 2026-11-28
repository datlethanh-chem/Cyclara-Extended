"""The Comparison clipboard keeps the same scientific columns as other exports."""
import csv
import json
from dataclasses import replace
from io import StringIO

import numpy as np
from PySide6.QtGui import QAction, QUndoStack

from electrochem.origin_export import write_plot_package
from electrochem.studio.comparison import ComparisonData, Series, write_csv
from electrochem.studio.comparison_view import ComparisonView
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_edit import PlotAppearance, StatisticsStyle
from electrochem.studio.rate_plot import RateOptions, RatePoint
from test_studio import app


def test_visible_replicate_clipboard_columns(app, monkeypatch, tmp_path):
    def series(dataset, label, branch, y, **fields):
        return Series(dataset, label, "#257b74", "", "", None, branch, np.arange(1, 4), np.array(y),
                      plot="rate", point_numbers=np.full(3, -1), excluded=np.zeros(3, dtype=bool), **fields)

    stages = tuple(RatePoint(None, stage, key, rate, float(stage), None, None)
                   for stage, key, rate in ((1, "initial", "C/10"), (2, "fast", "2C"), (3, "recovery", "C/10")))
    charge = series("group:A", "Material A", "charge", [120., 110., np.nan], group="Material A",
                    sd=np.array([3.25, np.nan, np.nan]), contributors=(3, 1, 0),
                    rate_points=stages, rate_summary=True)
    discharge = replace(charge, branch="discharge", y=np.array([112., 101., np.nan]),
                        sd=np.array([4.5, np.nan, np.nan]), contributors=(2, 1, 0))
    individual = series("cell-A", "Hidden cell", "charge", [115., 110., 103.])
    data = ComparisonData("rate", "C-rate stage", "", "Capacity", "mAh/g", (individual, charge, discharge),
                          appearance=PlotAppearance(statistics=StatisticsStyle(individuals=False, mean=False, sd="band")),
                          rate=RateOptions(mode="summary"))
    view = ComparisonView(lambda: (), QUndoStack(), lambda: None)
    monkeypatch.setattr(view, "data", lambda: data)
    action = next(action for action in view.findChildren(QAction)
                  if action.text() == "Copy visible curves as XY columns")

    def copy():
        action.trigger()
        return list(csv.reader(StringIO(app.clipboard().text()), delimiter="\t"))

    header, *rows = copy()
    assert header == [f"Material A · {branch} · {field}" for branch in ("charge", "discharge") for field in
                      ("C-rate stage", "Mean Capacity (mAh/g)", "Sample SD (mAh/g)", "Contributing cells (n)", "Rate stage ID")]
    assert rows == [
        ["1", "120", "3.25", "3", "initial", "1", "112", "4.5", "2", "initial"],
        ["2", "110", "", "1", "fast", "2", "101", "", "1", "fast"],
        ["3", "", "", "0", "recovery", "3", "", "", "0", "recovery"],
    ]

    path = tmp_path / "comparison.csv"
    write_csv(path, data)
    with path.open(encoding="utf-8") as handle:
        csv_rows = list(csv.DictReader(handle))
    package = write_plot_package(tmp_path, (data,), OriginOptions(scope="visible"))
    graph = json.loads((package / "origin_spec.json").read_text(encoding="utf-8"))["graphs"][0]
    assert len(graph["curves"]) == 2
    with (package / graph["worksheet"]).open(encoding="utf-8-sig") as handle:
        worksheet = list(csv.reader(handle))[3:]
    for index, curve in enumerate(graph["curves"]):
        assert {"band_low", "band_high"} <= curve.keys()
        for row, origin, long in zip(rows, worksheet, csv_rows[3 * index:3 * index + 3], strict=True):
            for offset, (csv_key, origin_key) in enumerate(zip(
                    ("x", "y", "sample_sd", "n_cells", "rate_stage_id"), ("x", "y", "error", "n", "stage_id"), strict=True)):
                value = row[5 * index + offset]
                if value and csv_key != "rate_stage_id":
                    assert float(value) == float(long[csv_key]) == float(origin[curve[origin_key]])
                else:
                    assert value == long[csv_key] == origin[curve[origin_key]]

    data.appearance.statistics = StatisticsStyle(individuals=False, sd="bars")
    assert copy() == [header, *rows]

    for plot, quantity, unit in (("capacity", "Capacity", "mAh/g"), ("efficiency", "Coulombic efficiency", "%"),
                                 ("retention", "Capacity retention", "%")):
        data = replace(data, plot=plot, x_quantity="Cycle", y_quantity=quantity, y_unit=unit, rate=None,
                       series=(replace(charge, plot=plot, rate_points=(), rate_summary=False),))
        assert copy()[0] == [f"Material A · charge · {field}" for field in
                             ("Cycle", f"Mean {quantity} ({unit})", f"Sample SD ({unit})", "Contributing cells (n)")]

    aligned = replace(individual, x=np.array([1.75, 2.25, 2.75]), rate_points=(
        RatePoint(3, 2, "fast", "2C", 1.75, 3, 4), RatePoint(4, 2, "fast", "2C", 2.25, 3, 4),
        RatePoint(5, 3, "recovery", "C/10", 2.75, 5, 6)))
    data = replace(data, plot="rate", x_quantity="Stage-aligned cycle position", y_quantity="Capacity", y_unit="mAh/g",
                   series=(aligned,), rate=RateOptions(mode="aligned"))
    assert [field.rsplit(" · ", 1)[-1] for field in copy()[0]] == [
        data.xlabel, data.ylabel, "Rate stage ID", "Original cycle"]
    assert copy()[1] == ["1.75", "115", "fast", "3"]
    data = replace(data, x_quantity="Cycle", rate=RateOptions(), series=(replace(aligned, x=np.arange(3, 6)),))
    assert copy()[1] == ["3", "115", "fast"]
