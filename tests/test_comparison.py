"""Compare the exact series seen by Studio, CSV and publication rendering."""

import csv
import json
from dataclasses import replace

import numpy as np
import pytest

from test_studio import app, pump, win

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog

import plateau_cell
from electrochem import plotting, workflow
from electrochem.cycling import cumulative_charge
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect, write_csv
from electrochem.studio.model import Answers, Record


@pytest.fixture
def records(tmp_path):
    records = []
    for index, mass in enumerate((4.0, 8.0)):
        path = plateau_cell.write(tmp_path / f"cell-{index}.mpt")
        rec = Record(path, loaded=workflow.open_file(path),
                     answers=Answers(charge="ox", configuration="full", mass_mg=mass, area_cm2=2.0 + index))
        rec.run_settings = rec.effective_settings()
        rec.run = workflow.analyse_file(rec.loaded, rec.run_settings)
        records.append(rec)
    return records


def test_independent_cycles_branches_and_existing_curves(records):
    a, b = records
    settings = ComparisonSettings({
        a.dataset_id: Member(cycles="1,3,888", branch="charge"),
        b.dataset_id: Member(cycles="2,5", branch="discharge"),
    }, normalization="areal")
    data = collect(records, settings)
    assert [(line.dataset_id, line.cycle, line.branch) for line in data.series] == [
        (a.dataset_id, 1, "charge"), (a.dataset_id, 3, "charge"),
        (b.dataset_id, 2, "discharge"), (b.dataset_id, 5, "discharge"),
    ]
    assert any("888" in warning for warning in data.warnings)
    for line in data.series:
        rec = a if line.dataset_id == a.dataset_id else b
        pair = next(pair for pair in rec.run.seg.pairs if pair.index == line.cycle)
        branch = getattr(pair, line.branch)
        q = cumulative_charge(rec.run.tab, rec.run.seg, branch, rec.run.settings.use_instrument_dq)
        np.testing.assert_allclose(line.x[np.isfinite(line.x)], q / (3.6 * rec.answers.area_cm2))
        np.testing.assert_array_equal(line.y[np.isfinite(line.y)], rec.run.tab.e[branch.rows])
    assert a.run.settings.active_mass_mg == 4 and b.run.settings.active_mass_mg == 8
    assert ComparisonSettings.from_dict(json.loads(json.dumps(settings.to_dict()))) == settings

    settings.plot = "differential"
    dqdv = collect(records, settings).series[0]
    existing = next(cv for _, cv in a.run.dqde_curves([1]) if cv.direction == "charge")
    np.testing.assert_array_equal(dqdv.x, existing.voltage_V)
    np.testing.assert_allclose(dqdv.y, existing.dqdv * 0.004 / 2.0)
    assert dqdv.bin_mV == a.run.dqde_mv

    a.run.seg.pairs[0].charge.pauses = 1
    withheld = collect(records, settings)
    assert any("withheld: 1 charge" in warning for warning in withheld.warnings)
    assert not any(line.dataset_id == a.dataset_id and line.cycle == 1 for line in withheld.series)


def test_compatibility_and_unavailable_data(records):
    a, b = records
    settings = ComparisonSettings({r.dataset_id: Member(cycles="1:99") for r in records}, normalization="areal")
    b.answers.area_cm2 = None
    b.run_settings = b.effective_settings()
    b.run = workflow.analyse_file(b.loaded, b.run_settings)
    data = collect(records, settings)
    assert all(line.dataset_id == a.dataset_id for line in data.series)
    assert any("electrode area" in warning for warning in data.warnings)
    assert any("1:99" in warning for warning in data.warnings)
    missing = []
    assert workflow.parse_cycles("1:5:0, 1:5:2", [1, 2, 5], missing, report_ranges=True) == [1, 5]
    assert missing == ["1:5:0", "1:5:2"]
    settings.normalization = "absolute"
    b.answers.configuration = "half"
    b.answers.reference = "Li+/Li"
    stale = collect(records, settings)
    assert any("stale" in warning for warning in stale.warnings)
    b.run_settings = b.effective_settings()
    b.run = workflow.analyse_file(b.loaded, b.run_settings)
    mixed = collect(records, settings)
    assert not mixed.series and any("configurations" in warning for warning in mixed.warnings)

    a.answers.configuration, a.answers.reference = "half", "Na+/Na"
    a.run_settings = a.effective_settings()
    a.run = workflow.analyse_file(a.loaded, a.run_settings)
    refs = collect(records, settings)
    assert not refs.series and any("reference scales" in warning for warning in refs.warnings)
    settings.plot = "retention"
    b.answers.reference_cycle = 2
    b.run_settings = b.effective_settings()
    b.run = workflow.analyse_file(b.loaded, b.run_settings)
    retention = collect(records, settings)
    assert not retention.series and any("retention baselines" in warning for warning in retention.warnings)


def test_performance_values_match_csv_and_publication(records, tmp_path):
    a, b = records
    settings = ComparisonSettings({a.dataset_id: Member(cycles="1,3", branch="charge"),
                                   b.dataset_id: Member(cycles="2", branch="discharge")},
                                  plot="capacity", complete_history=False)
    for metric in ("capacity", "efficiency", "retention"):
        settings.plot = metric
        data = collect(records, settings)
        assert len(data.series) == 2
        np.testing.assert_array_equal(data.series[0].x, [1, 3])
        np.testing.assert_array_equal(data.series[1].x, [2])
        row = a.run.an.cycles[0]
        assert data.series[0].y[0] == getattr(row, {"capacity": "charge_capacity_mAh",
                                                   "efficiency": "coulombic_efficiency_pct",
                                                   "retention": "capacity_retention_pct"}[metric])
        filename = tmp_path / "same.csv"
        write_csv(filename, data)
        with filename.open(encoding="utf-8") as handle:
            records_csv = list(csv.DictReader(handle))
        assert records_csv[0]["dataset_id"] == a.dataset_id
        assert records_csv[0]["y_unit"] == data.y_unit
        fig = build_figure(data, "nature")
        try:
            for trace, line in zip(data.series, fig.axes[0].lines):
                np.testing.assert_array_equal(trace.x, line.get_xdata())
                np.testing.assert_array_equal(trace.y, line.get_ydata())
            assert float(records_csv[0]["y"]) == fig.axes[0].lines[0].get_ydata()[0]
        finally:
            plotting.plt.close(fig)
    settings.complete_history = True
    np.testing.assert_array_equal(collect(records, settings).series[0].x, a.run.all_cycles)


def test_qt_comparison_is_independent_and_exports_matching_series(win, app, tmp_path, monkeypatch):
    paths = [plateau_cell.write(tmp_path / f"cell-{k}.mpt") for k in range(2)]
    win.open_paths(paths)
    pump(app)
    a, b = win.open_records()
    for row in range(2):
        win.files.setCurrentRow(row)
        win._answer({"charge": "ox", "configuration": "full", "mass_mg": float(4 + row)})
        pump(app)
        win.set_cycles_spec("1,2")
        win.set_focus_cycle(2)
    incoming = [(r.run, r.cycles_spec, r.focus_cycle) for r in (a, b)]
    view = win.comparison
    win.show_view(win.stack.indexOf(view))
    app.processEvents()
    view.table.item(0, 4).setText("1,3")
    view.table.item(0, 1).setText("Experiment A")
    view.table.cellWidget(0, 5).setCurrentIndex(1)
    view.table.item(1, 4).setText("2")
    view.table.cellWidget(1, 5).setCurrentIndex(2)
    app.processEvents()
    data = view.data()
    assert [(s.cycle, s.branch) for s in data.series] == [(1, "charge"), (3, "charge"), (2, "discharge")]
    assert data.series[0].label == "Experiment A"
    for trace, graph in zip(data.series, view.plot.listDataItems()):
        np.testing.assert_array_equal(trace.x, graph.xData)
        np.testing.assert_array_equal(trace.y, graph.yData)
    assert win.rec is b and incoming == [(r.run, r.cycles_spec, r.focus_cycle) for r in (a, b)]
    view.table.item(1, 0).setCheckState(Qt.Unchecked)
    app.processEvents()
    assert {s.dataset_id for s in view.data().series} == {a.dataset_id}
    view.table.item(1, 0).setCheckState(Qt.Checked)
    app.processEvents()
    view.figure.click()
    assert win.studio.comparison is view.data() and win.rec is b
    figure_text = win.studio.journal.currentData()
    win.studio.journal.setCurrentIndex(1)
    assert view.settings.journal == win.studio.journal.currentData() != figure_text
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    win.export(replace(win.studio.options(), formats=("pdf", "svg", "png")))
    pump(app)
    export = tmp_path / "comparison_analysis"
    assert all((export / f"comparison.{ext}").stat().st_size > 0 for ext in ("pdf", "svg", "png"))
    assert (export / "comparison_notes.txt").is_file()
    with (export / "comparison.csv").open(encoding="utf-8") as handle:
        first = next(csv.DictReader(handle))
    assert float(first["y"]) == data.series[0].y[0] and first["dataset_id"] == a.dataset_id
    win.show_view(1)
    assert win.studio.comparison is None and win.rec is b
    assert incoming == [(r.run, r.cycles_spec, r.focus_cycle) for r in (a, b)]
    win.show_view(win.stack.indexOf(view))
    view.shared_cycles.setText("4:5")
    view.shared_cycles.returnPressed.emit()
    app.processEvents()
    assert {member.cycles for member in view.settings.members.values()} == {"4:5"}
    assert incoming == [(r.run, r.cycles_spec, r.focus_cycle) for r in (a, b)]
