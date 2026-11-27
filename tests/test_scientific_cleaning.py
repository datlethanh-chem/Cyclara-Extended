import csv
from dataclasses import replace

import numpy as np
from PySide6.QtCore import QItemSelectionModel, Qt

import plateau_cell
from electrochem import workflow
from electrochem.cycling import Settings
from electrochem.differential import peak_windows, peaks
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect
from test_studio import app, pump, win


def test_voltage_outlier_is_removed_without_losing_charge_or_crossing_gap(tmp_path):
    path = plateau_cell.write(tmp_path / "synthetic.mpt")
    loaded = workflow.open_file(path)
    settings = Settings(charge="ox", terminal_voltage=True, active_mass_mg=5)
    reference = workflow.analyse_file(loaded, settings)
    branch = reference.seg.pairs[0].charge
    row = (branch.start + branch.end) // 2
    voltage = loaded.tab.e.copy()
    voltage[row] = 7.0
    noisy = replace(loaded, tab=replace(loaded.tab, e=voltage))
    before = workflow.analyse_file(noisy, settings)
    after = workflow.analyse_file(noisy, settings, excluded_voltage_rows=frozenset({row}))
    result = next(cv for _, cv in after.dqde_curves([1]) if cv.direction == "charge")
    clean = next(cv for _, cv in reference.dqde_curves([1]) if cv.direction == "charge")
    dirty = next(cv for _, cv in before.dqde_curves([1]) if cv.direction == "charge")
    assert dirty.voltage_V[-1] > 6.9
    assert result.voltage_V[-1] == clean.voltage_V[-1]
    assert np.isnan(result.dqdv).any()
    assert all(np.isfinite(result.dqdv[lo:hi + 1]).all()
               for lo, hi in peak_windows(result, peaks(result)))
    assert after.seg.pairs == before.seg.pairs
    assert after.an.cycles[0].charge_capacity_mAh == before.an.cycles[0].charge_capacity_mAh
    assert after.an.cycles[0].coulombic_efficiency_pct == before.an.cycles[0].coulombic_efficiency_pct
    assert before.an.cycles[0].charge_energy_mWh is not None
    assert after.an.cycles[0].charge_energy_mWh is None
    assert after.tab.i is before.tab.i and after.tab.t is before.tab.t
    assert noisy.tab.e[row] == 7 and np.isnan(after.tab.e[row])
    assert after.evolution_grids([1])
    restored = workflow.analyse_file(noisy, settings)
    np.testing.assert_array_equal(restored.dqde_curves([1])[0][1].dqdv, dirty.dqdv)


def test_original_row_ids_survive_sort_filter_apply_and_project_reopen(win, app, tmp_path, monkeypatch):
    try:
        paths = [plateau_cell.write(tmp_path / f"cell-{i}.mpt") for i in range(2)]
        original = paths[0].read_bytes()
        win.open_paths(paths)
        pump(app)
        for index in range(2):
            win.files.setCurrentRow(index)
            win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.0})
        pump(app)
        a, b = win.records
        win.files.setCurrentRow(0)
        view = win.cleaning
        win.show_view(win.stack.indexOf(view))
        prior = a.run
        view.branch.setCurrentIndex(1)
        view.table.sortByColumn(6, Qt.DescendingOrder)
        model = view.model
        chosen = int(model.ids[model.rowCount() // 2])
        index = model.index(model.lookup[chosen], 6)
        view.table.selectionModel().select(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        assert view.selected == {chosen}
        np.testing.assert_array_equal(view.highlight.getData()[1], [a.loaded.tab.e[chosen]])
        view.select_rows({chosen})
        assert int(model.ids[view.table.selectionModel().selectedRows()[0].row()]) == chosen
        x, y = view._axes()
        # The graphical rectangular/range selector shares the original row IDs.
        view._select_limits(x[chosen], x[chosen], y[chosen], y[chosen])
        assert view.selected == {chosen}
        assert model.setData(model.index(model.lookup[chosen], 0), Qt.Unchecked, Qt.CheckStateRole)
        assert a.draft_voltage_exclusions == {chosen} and a.run is prior
        view.visibility.setCurrentIndex(2)
        assert list(model.ids) == [chosen]
        win.undo.undo()
        assert not a.draft_voltage_exclusions
        win.undo.redo()
        assert a.draft_voltage_exclusions == {chosen}
        view.apply.click()
        assert a.voltage_exclusions == {chosen} and not a.current
        pump(app)
        assert a.current and np.isnan(a.run.tab.e[chosen]) and b.current and not b.voltage_exclusions
        assert paths[0].read_bytes() == original

        study = ComparisonSettings({a.dataset_id: Member(cycles="1:5"), b.dataset_id: Member(cycles="1:5")})
        data = collect(win.records, study)
        assert data.scientific_voltage_exclusions == {a.dataset_id: [chosen + 1]}
        fig = build_figure(data, "nature")
        try:
            for trace, line in zip(data.series, fig.axes[0].lines):
                np.testing.assert_array_equal(trace.y, line.get_ydata())
        finally:
            from matplotlib import pyplot as plt
            plt.close(fig)

        export = tmp_path / "csv"
        export.mkdir()
        view.export_measurements(export)
        with (export / "cleaned_measurements.csv").open() as f:
            cleaned = next(r for r in csv.DictReader(f) if int(r["Original row ID"]) == chosen + 1)
        assert cleaned["Potential / voltage (V)"] == "" and cleaned["Current (mA)"]

        project = tmp_path / "cleaned.cyclara"
        errors = []
        monkeypatch.setattr(win.project, "_fail", lambda *args: errors.append(args))
        assert win.project.save(project), errors
        for path in paths:
            path.unlink()
        assert win.project.open(project), errors
        restored = win.records[0]
        assert restored.dataset_id == a.dataset_id and restored.voltage_exclusions == {chosen}
        assert restored.draft_voltage_exclusions == {chosen} and restored.current
        assert np.isnan(restored.run.tab.e[chosen])
        view.edit({chosen}, False)
        view.apply.click()
        pump(app)
        assert restored.current and not restored.voltage_exclusions
        np.testing.assert_array_equal(restored.run.tab.e, restored.loaded.tab.e)
    finally:
        win.project.enabled = False
        if win.project.staging:
            win.project.staging.cleanup()
