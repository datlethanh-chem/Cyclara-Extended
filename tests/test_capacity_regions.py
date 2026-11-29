"""Measured capacity windows, their uncertainty, and the Evolution workflow."""
import csv
import json
from types import SimpleNamespace

import matplotlib.pyplot as plt
import numpy as np
import pytest
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox

import plateau_cell
from electrochem.composition import Composition, chronology, profile_coordinates
from electrochem.cycling import Settings
from electrochem.differential import LinearInterpolation
from electrochem.origin_export import write_plot_package
from electrochem.studio.capacity_regions import (CapacityRegion, RegionSettings, analyse_regions, measured_profile,
                                                region_capacity, stacks)
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect, write_tables
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.region_controls import RegionDialog
from electrochem.studio.views import EvolutionView
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def record(name, scale):
    """Two continuous branches per cycle, with exactly scale and 2*scale mAh/V."""
    voltage = np.tile([2., 3., 4., 4., 3., 2.], 2)
    steps = np.repeat([scale, scale, 2 * scale, 2 * scale], 3)
    table = SimpleNamespace(e=voltage, t=np.arange(12.), i=np.ones(12), dq=3.6 * steps, paused=None,
                            labels={"potential": "voltage"}, mode=None, potentials={})
    branches = []
    for i, side in enumerate(["charge", "discharge"] * 2):
        start = 3*i
        branches.append(SimpleNamespace(index=i+1, start=start, end=start+2, rows=slice(start, start+3),
                                        direction=side, complete=True, curve_breaks=0, pauses=0))
    pairs = [SimpleNamespace(index=i+1, charge=branches[2*i], discharge=branches[2*i + 1],
                             complete=True, native_cycle=i+1) for i in range(2)]
    run = SimpleNamespace(tab=table, seg=SimpleNamespace(pairs=pairs, branches=branches,
                          edges=SimpleNamespace(supported=np.ones(11, dtype=bool), reason={})),
                          settings=Settings(charge="ox", terminal_voltage=True, active_mass_mg=10.),
                          interpolation=None, all_cycles=[1, 2])
    reg = CapacityRegion(name="Main window", lower=2.5, upper=3.5)
    return SimpleNamespace(dataset_id=name, label=name, source_name=name + ".mpt", source_fingerprint=name,
                           composition=None, capacity_regions=RegionSettings(regions=[reg], reference_cycle=1),
                           valid_run=lambda: run)


def test_boundary_interpolation_gaps_reversals_and_plateaux():
    def window(x, lower=2.5, upper=3.5, linked=(True, True, True)):
        return region_capacity((np.array(x), np.arange(4.), np.array(linked)), lower, upper, "Voltage")

    assert window([2., 3., 3., 4.]) == (2., "Valid")  # the plateau inside the window passes real charge
    assert window([4., 3., 3., 2.]) == (2., "Valid")
    assert "plateau" in window([2., 3., 3., 4.], lower=3.)[1]
    assert "Multiple" in window([2., 4., 3., 4.])[1]
    assert "Incomplete" in window([2., 2.2, 3., 4.], lower=1.9)[1]
    assert "unsupported" in window([2., 2.7, 3.3, 4.], linked=(True, False, True))[1]
    assert window([2., np.nan, 3.3, 4.])[0] is None


def test_region_capacity_normalization_retention_composition_and_replicates(monkeypatch):
    a, b = record("A", 1.), record("B", 2.)
    run = a.valid_run()
    values = list(analyse_regions(a, run, a.capacity_regions, [1, 2], "both", "specific"))
    assert [(r.branch, r.capacity, r.contribution_pct, r.retention_pct) for r in values] == [
        ("charge", 100., 50., 100.), ("charge", 200., 50., 200.),
        ("discharge", 100., 50., 100.), ("discharge", 200., 50., 200.)]
    run.tab.paused = np.array([1])
    partial = next(analyse_regions(a, run, a.capacity_regions, [1], "charge", "absolute"))
    assert partial.capacity is None
    run.tab.paused = None
    run.tab.e[1] = np.nan
    assert next(analyse_regions(a, run, a.capacity_regions, [1], "charge", "absolute")).capacity is None
    run.tab.e[1] = 3.
    a.composition = Composition(ion="Li", formula="LiX", molar_mass=50., x0=1., charge_reaction="extraction")
    branch = run.seg.pairs[0].charge
    entry = chronology(run.tab, run.seg, run.settings, a.composition, [1])[branch.index]
    x = profile_coordinates(run.tab, run.seg, run.settings, branch, entry)[1]
    lo, hi = sorted((float((x[0] + x[1]) / 2), float((x[1] + x[2]) / 2)))
    region = CapacityRegion(name="Lithium window", axis="composition", lower=lo, upper=hi, branch="charge")
    config = replace_region(a.capacity_regions, [region])
    run.tab.e[1] = np.nan  # voltage-only exclusions do not remove coulometric coordinate observations
    composition, = analyse_regions(a, run, config, [1], "charge", "absolute")
    assert composition.capacity == pytest.approx(1.)
    assert composition.limit_unit == "x"
    assert measured_profile(run, branch, "composition", entry)[0][1] == x[1]
    run.tab.e[1] = 3.

    from electrochem.studio import capacity_regions
    run.interpolation = LinearInterpolation(auto_clean=True)
    monkeypatch.setattr(capacity_regions, "detect_branch_voltage_noise",
                        lambda *args: (SimpleNamespace(row=1, excluded=True),) if args[3].index == 1 else ())
    first = list(analyse_regions(a, run, a.capacity_regions, [1, 2], "charge", "absolute",
                                 reference_override="first"))
    assert first[0].capacity is None and first[1].reference_cycle == 2 and first[1].retention_pct == 100.
    assert run.tab.e[1] == 3.
    run.interpolation = None

    settings = ComparisonSettings({r.dataset_id: Member(group="Replicates") for r in (a, b)},
                                  plot="capacity_regions", replicate_statistics=True)
    data = collect((a, b), settings)
    mean = next(t for t in data.series if t.sd is not None and t.branch == "charge")
    np.testing.assert_allclose(mean.y, [1.5, 3.])
    np.testing.assert_allclose(mean.sd, np.array([1., 2.]) / np.sqrt(2))
    assert mean.contributors == (2, 2)
    settings.region_metric = "retention"
    mean = next(t for t in collect((a, b), settings).series if t.sd is not None)
    np.testing.assert_allclose(mean.y, [100., 200.])
    b.capacity_regions = replace_region(b.capacity_regions, [
        b.capacity_regions.regions[0].model_copy(update={"upper": 3.6})])
    mismatch = collect((a, b), settings)
    assert not mismatch.statistics_available and any("incompatible" in w for w in mismatch.warnings)
    a.capacity_regions = replace_region(a.capacity_regions, [a.capacity_regions.regions[0],
                         CapacityRegion(name="Overlapping", lower=3., upper=3.7)])
    b.capacity_regions = replace_region(b.capacity_regions, [b.capacity_regions.regions[0],
                         CapacityRegion(name="Upper region", lower=3.7, upper=3.9)])
    settings.region_metric = "stacked"
    data = collect((a, b), settings)
    assert any("double-count" in w for w in data.warnings)
    assert set(stacks(data)).isdisjoint({t.key for t in data.series if t.dataset_id == "A"})
    segments = stacks(data)
    base, top = [segments[t.key] for t in data.series if t.dataset_id == "B" and t.branch == "charge"]
    np.testing.assert_allclose(base[1], [0., 0.])
    np.testing.assert_allclose(top[1], base[2])
    np.testing.assert_allclose(top[2], [.4, .8])


def replace_region(settings, definitions):
    return settings.model_copy(update={"regions": definitions})


def test_evolution_regions_project_and_exports(win, app, workspace, tmp_path, monkeypatch):
    controller, errors = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    rec, = load_cells(win, app, tmp_path)
    run = rec.valid_run()
    view = next(view for view in win.views if isinstance(view, EvolutionView))
    win.show_view(win.stack.indexOf(view))
    pump(app)

    def configure():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, RegionDialog)
        dialog.add()
        dialog.duplicate()
        assert len(dialog.regions) == 2 and dialog.regions[0].id != dialog.regions[1].id
        dialog.delete()
        def choose_limits():
            panel = QApplication.activeModalWidget()
            plot = panel.findChild(pg.PlotWidget)
            boundary = next(item for item in plot.getPlotItem().items if isinstance(item, pg.LinearRegionItem))
            boundary.setRegion((3.15, 3.45))
            panel.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        nested_issues, pick = with_timeout(choose_limits)
        QTimer.singleShot(0, pick)
        dialog.graphical()
        if nested_issues:
            raise nested_issues[0]
        dialog.history.setChecked(True)
        dialog.basis.setCurrentIndex(dialog.basis.findData("specific"))
        dialog.reference.setValue(1)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()

    def with_timeout(fn):
        issues = []
        def guarded():
            try:
                fn()
            except Exception as exc:
                issues.append(exc)
                QApplication.activeModalWidget().reject()
        return issues, guarded

    monkeypatch.setattr(RegionDialog, "edit_fields", lambda dialog, initial: CapacityRegion(
        name="Charge window", lower=3.15, upper=3.45, branch="charge"))
    issues, guarded = with_timeout(configure)
    QTimer.singleShot(0, guarded)
    view.regions.configure()
    if issues:
        raise issues[0]
    controls = view.regions
    controls.secondary.setCurrentIndex(controls.secondary.findData("regions"))
    pump(app)
    assert controls.view.isVisible() and not view.tracking.plot.isVisible()
    data = controls.update_results()
    assert len(data.region_results) == 3
    first = data.region_results[0]
    assert first.capacity > 0 and first.retention_pct == 100.
    assert win.results.regions.model_.rows[0]["region"] == "Charge window"
    win.results.regions.selectAll()
    win.results.regions.copy()
    assert "Charge window" in QApplication.clipboard().text()
    controls.metric.setCurrentIndex(controls.metric.findData("stacked"))
    pump(app)
    data = controls.update_results()
    assert data.stack_regions and len(stacks(data)) == 1
    x, bottom, height, _ = next(iter(stacks(data).values()))
    viewbox = controls.view.plot.getViewBox()
    center = viewbox.mapViewToScene(QPointF(x[0], bottom[0] + height[0] / 2))
    track, point = controls.view._nearest(center)
    assert track.y[point] == first.capacity
    win.open_native_publication("capacity_regions")
    assert win.studio.editable_page().panels[0].region_results == data.region_results
    fig = build_figure(data, "nature")
    try:
        assert sum(len(c) for c in fig.axes[0].containers) == 3
        fig.savefig(tmp_path / "region-capacity.svg")
    finally:
        plt.close(fig)
    write_tables(tmp_path, data, "region")
    with (tmp_path / "region_capacity_regions.csv").open(newline="") as file:
        assert float(next(csv.DictReader(file))["capacity"]) == first.capacity
    folder = write_plot_package(tmp_path, (data,), OriginOptions())
    manifest = json.loads((folder / "origin_spec.json").read_text())
    assert not manifest["graphs"][0]["make_graph"]
    assert manifest["result_tables"][0]["worksheet"] == "capacity_regions.csv"
    assert "capacity_regions.csv" in (folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig")
    compile((folder / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")
    assert rec.valid_run() is run
    path = tmp_path / "regions.cyclara"
    assert controller.save(path) and controller.open(path)
    pump(app)
    assert not errors and win.rec.capacity_regions == rec.capacity_regions
    win.show_view(win.stack.indexOf(view))
    assert view.regions.update_results().region_results == data.region_results
