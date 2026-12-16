import csv
import json
from dataclasses import replace
from io import StringIO

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from electrochem.studio.comparison import ComparisonSettings, Member, Series, collect, write_csv
from electrochem.studio.gitt_comparison import GittComparison, PLOT, _group_means, _sample
from electrochem.studio.gitt_data import dataset_analysis
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_edit import AxisOptions, sd_bounds
from electrochem.studio.project import Study
from electrochem.studio.publication import PageOptions, export_page
from test_gitt import sqrt_measurements
from test_gitt_studio import open_sample
from test_projects import workspace
from test_studio import app, pump, win


def trace(dataset, branch, x, y):
    return Series(dataset, dataset, "#0072B2", "", dataset, None, branch, np.asarray(x, dtype=float),
                  np.asarray(y, dtype=float), plot=PLOT)


def test_common_grid_stays_inside_contiguous_measured_regions():
    grid = np.arange(-1., 7.)
    run = trace("A", "charge", [5, 4, 3, 2, 0], [15, 14, np.nan, 12, 10])
    sampled, edges, ambiguous, reversed_run = _sample([run], grid, True, False)
    np.testing.assert_equal(sampled, [np.nan, 10, 11, 12, np.nan, 14, 15, np.nan])
    np.testing.assert_equal(edges, [False, True, True, False, False, True, False])
    assert not ambiguous and not reversed_run

    reversed_x = trace("A", "charge", [0, 3, 2, 3], [10, 13, 12, 13])
    sampled, _, ambiguous, reversed_run = _sample([reversed_x], grid, True, False)
    np.testing.assert_equal(sampled, [np.nan, 10, np.nan, 12, np.nan, np.nan, np.nan, np.nan])
    assert ambiguous and reversed_run


def test_gitt_replicates_use_one_dataset_per_branch_and_label_log_sd():
    traces = {
        ("Material", "charge", "original", None): [
            trace("A", "charge", [0, 2, 3, 4], [1e-8, 1e-8, np.nan, 1e-8]),
            trace("B", "charge", [1, 3], [1e-6, 1e-6]),
        ],
        ("Material", "discharge", "original", None): [trace("A", "discharge", [0, 4], [1e-4, 1e-4])],
    }
    settings = ComparisonSettings({"A": Member(group="Material"), "B": Member(group="Material")}, plot=PLOT,
                                  gitt_comparison=GittComparison(metric="diffusion", axis="alkali", grid_points=11,
                                                                 grid_start=-1, grid_end=4))
    charge, discharge = _group_means(traces, settings, [])
    i = np.flatnonzero(charge.x == 1.5)[0]
    assert charge.y[i] == pytest.approx((1e-8 + 1e-6) / 2)
    assert charge.sd[i] == pytest.approx(np.sqrt(2) * (1e-6 - charge.y[i]))
    assert charge.contributors[i] == 2
    assert discharge.branch == "discharge" and max(discharge.contributors) == 1
    assert np.isnan(discharge.sd).all()
    assert charge.contributors[0] == 0
    assert charge.contributors[np.flatnonzero(charge.x == 3.5)[0]] == 0

    settings.gitt_comparison = settings.gitt_comparison.model_copy(update={"diffusivity_statistics": "log10"})
    charge, _ = _group_means(traces, settings, [])
    assert charge.y[i] == pytest.approx(1e-7)
    assert charge.sd[i] == pytest.approx(np.sqrt(2))
    assert charge.statistics_domain == "log10"
    lo, hi = sd_bounds(charge)
    assert lo[i] == pytest.approx(1e-7 / 10**np.sqrt(2))
    assert hi[i] == pytest.approx(1e-7 * 10**np.sqrt(2))


def test_gitt_comparison_controls_figures_and_exports(win, app, workspace, tmp_path):
    control, messages = workspace
    control.new()
    sample = sqrt_measurements()
    first_path, second_path = tmp_path / "first", tmp_path / "second"
    first_path.mkdir()
    second_path.mkdir()
    a = open_sample(win, app, first_path, sample)
    b = open_sample(win, app, second_path, replace(sample, e=sample.e + .025))
    cached = [dataset_analysis(rec)[1] for rec in (a, b)]
    comparison = win.comparison
    settings = ComparisonSettings(
        {a.dataset_id: Member(label="Cell A", branch="charge", group="Material", gitt_pulses="1:2"),
         b.dataset_id: Member(label="Cell B", group="Material", gitt_pulses="1:3")},
        plot=PLOT, replicate_statistics=True, gitt_comparison=GittComparison(
            metric="diffusion", axis="equilibrium", grid_points=11, diffusivity_statistics="log10"))
    win.show_view(win.stack.indexOf(comparison))
    comparison.set_settings(settings)
    pump(app)
    assert comparison.table.horizontalHeaderItem(4).text() == "Pulses"
    assert comparison.table.item(0, 4).text() == "1:2"
    assert comparison.table.item(1, 4).text() == "1:3"
    data = comparison.data()
    mean = next(line for line in data.series if line.sd is not None and line.branch == "charge")
    assert max(mean.contributors) == 2
    assert "Geometric mean" in mean.legend or "geometric mean" in mean.legend
    assert "n = 2" in comparison._point_text(mean, mean.contributors.index(2))
    assert [rec._gitt_cache[3] is item for rec, item in zip((a, b), cached)] == [True, True]

    for metric in ("equilibrium", "instantaneous", "polarisation", "slope", "sqrt_time"):
        comparison.gitt_metric.setCurrentIndex(comparison.gitt_metric.findData(metric))
        pump(app)
        assert comparison.data().series
    sqrt_data = comparison.data()
    assert sqrt_data.x_unit == "√s"
    assert {(trace.dataset_id, trace.gitt_pulse) for trace in sqrt_data.series if trace.sd is None} == {
        (a.dataset_id, 1), (a.dataset_id, 2), (b.dataset_id, 1), (b.dataset_id, 2), (b.dataset_id, 3)}
    assert settings.members[a.dataset_id].cycles == "1"

    comparison.gitt_metric.setCurrentIndex(comparison.gitt_metric.findData("diffusion"))
    comparison.gitt_axis.setCurrentIndex(comparison.gitt_axis.findData("equilibrium"))
    pump(app)
    comparison._change_appearance(y=AxisOptions(logarithmic=False))
    pump(app)
    data = comparison.data()
    restored = next(line for line in data.series if line.sd is not None and line.branch == "charge")
    np.testing.assert_equal(restored.y, mean.y)
    assert [rec._gitt_cache[3] is item for rec, item in zip((a, b), cached)] == [True, True]

    comparison._copy_visible()
    clipboard = list(csv.reader(StringIO(QApplication.clipboard().text()), delimiter="\t"))
    assert any("Geometric mean" in column for column in clipboard[0])
    assert any("Sample SD (log₁₀ decades)" in column for column in clipboard[0])
    assert any("Contributing cells (n)" in column for column in clipboard[0])

    csv_path = tmp_path / "gitt.csv"
    write_csv(csv_path, data)
    with csv_path.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    stat = next(row for row in rows if row["group"] and row["n_cells"] == "2")
    assert stat["statistics_domain"] == "log10" and stat["sd_unit"] == "log₁₀ decades"
    assert float(stat["sample_sd"]) == pytest.approx(restored.sd[restored.contributors.index(2)])
    assert any(row["gitt_pulse"] == "1" and row["cycle"] == "" for row in rows)

    win._comparison_figure()
    pump(app)
    page = win.studio.editable_page()
    assert page.panels[0].plot == PLOT
    figure_mean = next(line for line in page.panels[0].series if line.key == restored.key)
    np.testing.assert_equal(figure_mean.y, restored.y)
    export_page(page, tmp_path, "nature", ("pdf",), "", win.studio.size_override, PageOptions(), OriginOptions())
    origin = json.loads((tmp_path / "origin" / "origin_spec.json").read_text(encoding="utf-8"))
    group = next(curve for graph in origin["graphs"] for curve in graph["curves"]
                 if curve.get("statistics_domain") == "log10")
    assert {"error", "n", "band_low", "band_high"} <= group.keys()
    assert (tmp_path / "figure.pdf").is_file()

    assert Study.model_validate(settings.to_dict()).settings().gitt_comparison == settings.gitt_comparison
    control.save_figure("GITT comparison")
    path = tmp_path / "gitt_comparison.cyclara"
    assert control.save(path) and control.open(path), messages
    pump(app)
    assert control.active_figure == "GITT comparison"
    opened = win.studio.editable_page()
    reopened = next(line for line in opened.panels[0].series if line.key == restored.key)
    np.testing.assert_equal(reopened.sd, restored.sd)
    assert reopened.contributors == restored.contributors
    assert len(collect(win.records, win.studio.comparison_settings).series) == len(data.series)
