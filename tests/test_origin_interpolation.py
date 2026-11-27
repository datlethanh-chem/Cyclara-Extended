"""Uniform Q(V) resampling and its application to the differential workflow."""
import csv
from dataclasses import replace

import numpy as np

import plateau_cell
from electrochem import workflow
from electrochem.cycling import Settings, cumulative_charge
from electrochem.differential import OriginInterpolation
from electrochem.studio.comparison import ComparisonSettings, Member, collect, write_csv
from electrochem.studio.model import DifferentialSettings
from test_studio import app, pump, win


def test_fixed_points_match_numpy_without_rejoining_step_boundaries(tmp_path):
    loaded = workflow.open_file(plateau_cell.write(tmp_path / "synthetic.mpt"))
    settings = Settings(charge="ox", terminal_voltage=True, active_mass_mg=5)
    original = workflow.analyse_file(loaded, settings)
    branch = original.seg.pairs[0].charge
    voltage = loaded.tab.e.copy()
    voltage[branch.rows] = np.linspace(2, 4.3, branch.end - branch.start + 1)
    loaded = replace(loaded, tab=replace(loaded.tab, e=voltage))
    excluded = frozenset(range(branch.start + 400, branch.start + 450)) | {branch.start + 200, branch.start + 600}
    clean = workflow.analyse_file(loaded, settings, excluded_voltage_rows=excluded)
    q = cumulative_charge(clean.tab, clean.seg, branch, settings.use_instrument_dq) / (3.6 * .005)
    keep = np.isfinite(clean.tab.e[branch.rows])

    def process(options, source=loaded, interval=5):
        run = workflow.analyse_file(source, settings, interpolation=options, dqde_mv=interval,
                                    excluded_voltage_rows=excluded, previous_run=clean)
        return run, next(cv for _, cv in run.dqde_curves([1]) if cv.direction == "charge")

    for n in (100, 200):
        run, result = process(OriginInterpolation(points=n))
        grid = np.linspace(2, 4.3, n)
        ref = np.interp(grid, voltage[branch.rows][keep], q[keep])
        np.testing.assert_array_equal(result.voltage_V, grid)
        np.testing.assert_allclose(result.capacity, ref)
        np.testing.assert_allclose(result.dqdv, np.gradient(ref, grid), atol=1e-10)
        assert result.reconstructed.any() and any("Large cleaning gap" in d for d in result.diagnostics)
        assert run.an.cycles[0] == clean.an.cycles[0]
        assert run.tab.i is loaded.tab.i and np.isfinite(loaded.tab.e).all()
        assert len(run.evolution_grids()) == 2  # other branches have different actual intervals

    _, interval = process(OriginInterpolation("interval", minimum_V=2.1, maximum_V=5))
    assert interval.voltage_V[0] == 2.1 and interval.voltage_V[-1] <= 4.3
    np.testing.assert_allclose(np.diff(interval.voltage_V), .005)
    assert any("clipped" in d for d in interval.diagnostics)
    ns = loaded.tab.ns.copy()
    ns[branch.start + 420:] += 100
    _, stepped = process(OriginInterpolation(), replace(loaded, tab=replace(loaded.tab, ns=ns)))
    assert np.isnan(stepped.dqdv).any()
    assert any("step boundary" in d for d in stepped.diagnostics)


def test_project_restores_origin_settings_and_exports_qv(win, app, tmp_path):
    path = plateau_cell.write(tmp_path / "sample.mpt")
    try:
        win.open_paths([path])
        pump(app)
        rec = win.records[0]
        win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.0})
        pump(app)
        branch = rec.run.seg.pairs[0].charge
        row = (branch.start + branch.end) // 2
        rec.draft_voltage_exclusions = frozenset({row})
        win._apply_cleaning(rec)
        win.set_differential_settings(rec.dataset_id, DifferentialSettings(
            method="origin", points=100, minimum_V=2.6, maximum_V=4.1))
        pump(app)
        from PySide6.QtWidgets import QDialog, QVBoxLayout
        from electrochem.studio.differential_preview import add_preview
        preview = QDialog(win)
        pair = rec.run.seg.pairs[0]
        tabs = add_preview(QVBoxLayout(preview), rec.run, pair, rec.run.dqde_mv, rec.run.interpolation)
        assert tabs.count() == 2 and len(tabs.widget(0).listDataItems()) == 6
        preview.deleteLater()
        options = workflow.ExportOptions(plots={"dqde"}, formats=("png",), origin=False)
        out = tmp_path / "export"
        workflow.export(rec.run, out, options)
        with (out / "interpolated_voltage_capacity.csv").open() as file:
            first = next(csv.DictReader(file))
        assert (first["grid_points"], first["grid_mode"], first["capacity_unit"]) == ("100", "points", "mAh/g")
        data = collect([rec], ComparisonSettings({rec.dataset_id: Member(cycles="1")},
                                                 plot="differential", normalization="specific"))
        csv_path = tmp_path / "comparison.csv"
        write_csv(csv_path, data)
        with csv_path.open() as file:
            assert next(csv.DictReader(file))["resampled_capacity_unit"] == "mAh g⁻¹"
        project = tmp_path / "origin.cyclara"
        assert win.project.save(project)
        assert win.project.open(project)
        restored = win.records[0]
        assert restored.differential == rec.differential and restored.voltage_exclusions == {row}
        expected = rec.run.dqde_curves([1])[0][1]
        actual = restored.run.dqde_curves([1])[0][1]
        np.testing.assert_array_equal(actual.grid_capacity(), expected.grid_capacity())
        np.testing.assert_array_equal(actual.dqdv, expected.dqdv)
    finally:
        win.project.enabled = False
        if win.project.staging:
            win.project.staging.cleanup()


def test_identical_points_can_join_but_capacity_plateaus_and_step_changes_cannot():
    from types import SimpleNamespace

    from electrochem.differential import _ordered_curve

    v = np.array([0., .25, .5, .5, .75, 1.])
    tab = SimpleNamespace(mode=None, ns=None, excluded_voltage_rows=frozenset())
    seg = SimpleNamespace(edges=SimpleNamespace(supported=np.ones(5, dtype=bool)))
    branch = SimpleNamespace(rows=slice(None), start=0, end=5, index=1, direction="charge")

    def process(q):
        return _ordered_curve(tab, seg, branch, 1, 10, "mAh/V", v, q, OriginInterpolation(points=101))

    identical = process(v)
    np.testing.assert_allclose(identical.dqdv, 1)
    assert not identical.diagnostics

    plateau = process(v + np.array([0., 0., 0., .1, .1, .1]))
    assert np.isnan(plateau.dqdv[50])
    assert any("Repeated voltage" in explanation for explanation in plateau.diagnostics)

    tab.ns = np.array([1, 1, 1, 2, 2, 2])
    assert np.isnan(process(v).dqdv[50])
