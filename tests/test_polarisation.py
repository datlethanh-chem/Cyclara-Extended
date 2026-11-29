"""Measured voltage alignment, replicate statistics and the Polarisation workflow."""
import csv
import json
from types import SimpleNamespace

import matplotlib.pyplot as plt
import numpy as np
import pytest
import pyqtgraph as pg
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox

import plateau_cell
from electrochem.composition import Composition, chronology
from electrochem.origin_export import write_plot_package
from electrochem.studio.capacity_regions import CapacityRegion, RegionSettings
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect, write_tables
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.peak_tracking import PeakDefinition, TrackingSettings
from electrochem.studio.plot_clipboard import comparison_columns
from electrochem.studio.polarisation import (PeakPair, PolarisationSettings, Position, aligned_profiles, analyze,
                                            paired_spans, region_average, voltage_spans)
from electrochem.studio.views import VoltageView
from test_capacity_regions import record
from test_peak_tracking_labtalk import curve
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def cell(name, offset=.2):
    rec = record(name, 1.)
    rec.display_color = "#0072B2"
    rec.composition = Composition(formula="LiX", ion="Li", molar_mass=50., charge_reaction="extraction")
    rec.peak_tracking = TrackingSettings()
    rec.polarisation = PolarisationSettings()
    run = rec.valid_run()
    # Charge transfers 2 mAh. Discharge transfers 1 mAh, from the end of charge.
    run.tab.dq[:] = np.tile(3.6 * np.array([1, 1, 1, .5, .5, .5]), 2)
    run.tab.e[:] = np.tile([3., 3.1, 3.2, 3.2-offset, 3.15-offset, 3.1-offset], 2)
    run.tab.excluded_voltage_rows = set()
    return rec


def test_shared_anchor_unequal_branches_and_cleaning():
    rec = cell("A")
    config = PolarisationSettings(axis="common_capacity", grid_points=21, positions=[
        Position(name="Matched", axis="common_capacity", value=150.),
        Position(name="Unmatched", axis="common_capacity", value=50.),
    ])
    run = rec.valid_run()
    rows, _ = analyze(rec, run, config, [1], "curve", rec.label)
    assert len(rows) == 21
    assert (rows[0].coordinate, rows[-1].coordinate) == pytest.approx((100., 200.))
    assert all(row.difference_V == pytest.approx(.2) for row in rows)
    (match, missing), _ = analyze(rec, run, config, [1], "positions", rec.label)
    assert (match.charge_V, match.discharge_V, match.difference_mV) == pytest.approx((3.15, 2.95, 200.))
    assert missing.charge_V == pytest.approx(3.05) and missing.discharge_V is None

    run.tab.e[4] = np.nan
    run.tab.excluded_voltage_rows = {4}
    curves, _ = analyze(rec, run, config, [1], "curve", rec.label)
    assert len(curves) == 1 and curves[0].difference_V is None
    (match, _), _ = analyze(rec, run, config, [1], "positions", rec.label)
    assert match.discharge_V is None and match.status != "Valid"
    run.tab.e[4] = 2.95
    run.tab.paused = np.array([5])
    rows, _ = analyze(rec, run, config, [1], "curve", rec.label)
    assert (rows[0].coordinate, rows[-1].coordinate) == pytest.approx((150., 200.))
    assert all(row.difference_V == pytest.approx(.2) for row in rows)
    spans = voltage_spans(np.array([0., 1., 1., 2.]), np.array([3., 3.1, 3.2, 3.3]), np.ones(3, bool))
    assert len(spans) == 2 and all(len(x) == 1 for x, _ in spans)
    xx = np.arange(5.)
    broken = voltage_spans(xx, np.array([3., 3.1, np.nan, 3.3, 3.4]), np.ones(4, bool))
    shared = tuple(paired_spans(broken, [(xx, 2.8 + xx / 10)]))
    assert len(shared) == 2 and region_average(shared, .5, 3.5) == (None, None)


def test_region_average_and_independent_replicates(tmp_path):
    a, b = cell("A"), cell("B", .3)
    slope = a.composition.slope
    complete = CapacityRegion(name="Region", axis="composition", lower=1 + 190*slope, upper=1 + 110*slope)
    unsupported = CapacityRegion(name="Unsupported", axis="composition", lower=1 + 170*slope, upper=1 + 70*slope)
    for rec in (a, b):
        rec.capacity_regions = RegionSettings(regions=[complete, unsupported])
    a.valid_run().tab.e[3:6] += [0, .05, .1]  # hysteresis is .10... .20 on the overlap.
    options = ComparisonSettings({"A": Member(cycles="1,2", group="Cells"), "B": Member(cycles="1", group="Cells")},
                                 plot="polarisation", complete_history=False, replicate_statistics=True,
                                 polarisation=PolarisationSettings(mode="regions"))
    data = collect([a, b], options)
    assert data.polarisation_results[0].difference_mV == pytest.approx(150.)
    assert all(row.difference_V is None and "Incomplete" in row.status for row in data.polarisation_results
               if row.name == "Unsupported")
    mean, = [trace for trace in data.series if trace.sd is not None]
    assert mean.y == pytest.approx([225., 200.])
    assert mean.sd[0] == pytest.approx(150 / np.sqrt(2)) and np.isnan(mean.sd[1])
    assert mean.contributors == (2, 1)

    options.polarisation = PolarisationSettings(mode="curve", axis="common_capacity", grid_points=31)
    data = collect([a, b], options)
    means = {trace.cycle: trace for trace in data.series if trace.sd is not None}
    assert means[1].contributors == (2,) * 31 and np.allclose(means[1].sd[15], 150 / np.sqrt(2))
    assert means[2].contributors == (1,) * 31 and np.isnan(means[2].sd).all()
    clipboard = list(csv.reader(comparison_columns(data, [means[2]]).splitlines(), delimiter="\t"))
    assert clipboard[1][2:] == ["", "1"]
    write_tables(tmp_path, data, "hysteresis")
    with (tmp_path / "hysteresis_polarisation.csv").open(newline="") as handle:
        assert float(next(csv.DictReader(handle))["coordinate"]) == pytest.approx(100.)

    b.composition = b.composition.model_copy(update={"start_branch": "charge"})
    assert "Incompatible coordinate calibrations" in collect([a, b], options).warnings[0]


def test_manual_peak_pair_retains_ambiguous_cycle_and_reads_existing_energy():
    rec = cell("Cell")
    run = rec.valid_run()
    charge = PeakDefinition(label="Ox", minimum_V=3.23, maximum_V=3.40)
    discharge = PeakDefinition(label="Red", branch="discharge", minimum_V=3.18, maximum_V=3.30)
    rec.peak_tracking = TrackingSettings(peaks=[charge, discharge])
    run.dqde_curves = lambda selected: [curve(1, "charge", 3.30), curve(1, "discharge", 3.24),
                                      curve(2, "charge", 3.27, 3.37), curve(2, "discharge", 3.24)]
    config = PolarisationSettings(peak_pairs=[PeakPair(name="Reaction", charge_id=charge.id, discharge_id=discharge.id)])
    (paired, ambiguous), _ = analyze(rec, run, config, [1, 2], "peaks", rec.label)
    assert paired.difference_mV == pytest.approx(60.)
    assert ambiguous.difference_mV is None and "Ambiguous window" in ambiguous.status
    run.an = SimpleNamespace(cycles=[SimpleNamespace(cycle=1, complete=True, average_charge_voltage_V=3.6,
        average_discharge_voltage_V=3.3, average_voltage_hysteresis_V=.3, energy_efficiency_pct=95.)])
    (first, second), _ = analyze(rec, run, config, [1, 2], "energy", rec.label)
    assert first.energy_efficiency_pct == 95. and second.energy_efficiency_pct is None


def test_polarisation_gui_project_figures_and_origin(win, app, workspace, tmp_path, monkeypatch):
    controller, errors = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    rec, = load_cells(win, app, tmp_path)
    run = rec.valid_run()
    rec.composition = Composition(molar_mass=50., charge_reaction="extraction")
    view = next(view for view in win.views if isinstance(view, VoltageView))
    win._show_record()
    win.show_view(win.stack.indexOf(view))
    controls = view.polarisation
    controls.mode.setCurrentIndex(controls.mode.findData("positions"))
    pump(app)

    pair = next(pair for pair in run.seg.pairs if pair.index == view.focus)
    entries = chronology(run.tab, run.seg, run.settings, rec.composition, [pair.index])
    charge, discharge, _ = aligned_profiles(run, pair, entries, "composition")
    x, _, _ = next(paired_spans(charge, discharge))
    value = float((x[0] + x[-1]) / 2)
    position = Position(name="Midpoint", value=value)
    rec.polarisation = rec.polarisation.model_copy(update={"positions": [position]})
    problems = []

    def pick():
        dialog = QApplication.activeModalWidget()
        try:
            plot = dialog.findChild(pg.PlotWidget)
            line = next(item for item in plot.getPlotItem().items if isinstance(item, pg.InfiniteLine))
            line.setValue(value)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        except Exception as exc:
            problems.append(exc)
            dialog.reject()

    QTimer.singleShot(0, pick)
    assert controls._pick_position(win, position) == pytest.approx(value)
    assert not problems
    view.redraw()
    pump(app)
    assert controls.view.isVisible()
    assert win.results.polarisation.model_.rows[0]["name"] == "Midpoint"
    data = controls.view.data()
    assert data.series and any(row.difference_mV is not None for row in data.polarisation_results)
    assert rec.valid_run() is run
    detached = win.open_plot_window("polarisation")
    assert detached.view.data().polarisation_results == data.polarisation_results
    detached.close()
    win.open_native_publication("polarisation")
    panel = win.studio.editable_page().panels[0]
    assert panel.polarisation_results == data.polarisation_results
    controller.save_figure("Tracked composition")
    fig = build_figure(panel, "nature")
    try:
        fig.savefig(tmp_path / "hysteresis.svg")
        assert (tmp_path / "hysteresis.svg").stat().st_size > 0
    finally:
        plt.close(fig)
    folder = write_plot_package(tmp_path, (data,), OriginOptions())
    spec = json.loads((folder / "origin_spec.json").read_text())
    assert spec["result_tables"][0]["worksheet"] == "polarisation.csv"
    script = (folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig")
    assert "polarisation.csv" in script
    assert (folder / "polarisation.csv").is_file()
    compile((folder / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")

    path = tmp_path / "hysteresis.cyclara"
    assert controller.save(path) and controller.open(path)
    pump(app)
    assert not errors and win.rec.polarisation == rec.polarisation
    assert controller.figures["Tracked composition"].comparison.polarisation.mode == "positions"
    controller.open_figure("Tracked composition")
    assert win.studio.editable_page().panels[0].polarisation_results == data.polarisation_results
    win.show_view(win.stack.indexOf(view))
    assert controls.view.data().polarisation_results == data.polarisation_results
