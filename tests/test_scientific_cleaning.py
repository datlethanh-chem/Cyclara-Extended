import csv
from dataclasses import replace

import numpy as np
from PySide6.QtCore import QItemSelectionModel, QTimer, Qt
from PySide6.QtWidgets import QComboBox, QDialogButtonBox, QDoubleSpinBox

import plateau_cell
from electrochem import workflow
from electrochem.cycling import Settings
from electrochem.differential import Interpolation, _finite_sections, peak_windows, peaks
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


def test_ordered_interpolation_respects_cleaning_limits_steps_and_charge(tmp_path):
    loaded = workflow.open_file(plateau_cell.write(tmp_path / "synthetic.mpt"))
    settings = Settings(charge="ox", terminal_voltage=True)
    reference = workflow.analyse_file(loaded, settings)
    branch = reference.seg.pairs[0].charge
    voltage = loaded.tab.e
    # Pick a retained interval next to a narrow peak without changing the source.
    row = int(branch.start + np.argmin(abs(voltage[branch.rows] - 3.03)))
    rows = frozenset({row})
    options = Interpolation(max_gap_mV=10, max_excluded=1)

    def processed(source=loaded, excluded=rows, grid=5, interpolation=options):
        run = workflow.analyse_file(source, settings, dqde_mv=grid, excluded_voltage_rows=excluded,
                                    interpolation=interpolation)
        return run, next(cv for _, cv in run.dqde_curves([1]) if cv.direction == "charge")

    run, bridged = processed()
    near_gap = abs(bridged.voltage_V - voltage[row]) < .015
    assert np.isfinite(bridged.dqdv[near_gap]).all() and bridged.reconstructed.any()
    assert run.an.cycles[0].charge_capacity_mAh == reference.an.cycles[0].charge_capacity_mAh
    assert run.an.cycles[0].charge_energy_mWh is None and np.isfinite(loaded.tab.e[row])
    expected_peaks = [p.voltage_V for p in peaks(bridged)]
    assert any(abs(value - 3.0347) <= .01 for value in expected_peaks)
    for start, end in _finite_sections(np.isfinite(bridged.dqdv)):
        assert np.isclose(np.trapezoid(bridged.dqdv[start:end], bridged.voltage_V[start:end]),
                          bridged.capacity[end - 1] - bridged.capacity[start], atol=1e-9)
    _, fine = processed(grid=2)
    assert len(fine.voltage_V) > 2 * len(bridged.voltage_V)
    assert any(grid.reconstructed.any() for grid in run.evolution_grids([1]))
    changed = workflow.analyse_file(loaded, settings, dqde_mv=5, interpolation=options, previous_run=run)
    old_curves, new_curves = run.dqde_curves([1]), changed.dqde_curves([1])
    assert old_curves[0][1] is not new_curves[0][1] and old_curves[1][1] is new_curves[1][1]
    for args in ({"interpolation": Interpolation()}, {"excluded": frozenset({row, row + 1})},
                 {"interpolation": Interpolation(max_gap_mV=.001)}):
        _, gap = processed(**args)
        assert np.isnan(gap.dqdv).any() and not gap.reconstructed.any()
    step = loaded.tab.ns.copy()
    step[row:] += 1
    _, stepped = processed(source=replace(loaded, tab=replace(loaded.tab, ns=step)))
    assert not stepped.reconstructed.any()
    reversed_voltage = voltage.copy()
    reversed_voltage[row] = voltage[row - 3]
    _, reversal = processed(source=replace(loaded, tab=replace(loaded.tab, e=reversed_voltage)), excluded=frozenset())
    assert np.isnan(reversal.dqdv).any() and not reversal.reconstructed.any()
    flipped = voltage.copy()
    flipped[branch.rows] = 7 - flipped[branch.rows]
    _, falling_charge = processed(source=replace(loaded, tab=replace(loaded.tab, e=flipped)))
    assert falling_charge.reconstructed.any()
    assert np.nanmedian(falling_charge.dqdv) < 0
    restored_run, restored = processed(excluded=frozenset())
    assert not restored.reconstructed.any()
    assert restored_run.dqde_curves([1])[0][1] is restored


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
        first_charge = prior.seg.pairs[0].charge
        chosen = int(first_charge.start + np.argmin(abs(a.loaded.tab.e[first_charge.rows] - 3.03)))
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

        win.set_differential_settings(a.dataset_id, replace(a.differential, method="linear",
                                                           bin_mV=5, max_gap_mV=25, max_excluded=2))
        pump(app)
        assert a.run.interpolation == Interpolation(25, 2)
        options = workflow.ExportOptions(plots={"dqde"}, formats=("png",), origin=False)
        rendered = workflow.figure_builders(a.run, options)["dqde"]()
        from matplotlib import pyplot as plt
        try:
            # Publication plots omit the review markers by default. CSV retains provenance.
            assert all(item.get_label() != "Reconstructed" for item in rendered.axes[0].collections)
        finally:
            plt.close(rendered)
        output = tmp_path / "differential"
        workflow.export(a.run, output, options)
        assert (output / "fig3_dqde.png").is_file()
        assert (output / "dqde_map_interpolated.csv").is_file()
        with (output / "dqde_curves.csv").open() as f:
            assert any(row["interpolated_gap"] == "True" for row in csv.DictReader(f))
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
        assert restored.differential == a.differential
        assert restored.run.interpolation == Interpolation(25, 2)
        for (_, before), (_, after) in zip(a.run.dqde_curves(), restored.run.dqde_curves()):
            np.testing.assert_array_equal(before.dqdv, after.dqdv)
            np.testing.assert_array_equal(before.reconstructed, after.reconstructed)
        view.edit({chosen}, False)
        view.apply.click()
        pump(app)
        assert restored.current and not restored.voltage_exclusions
        np.testing.assert_array_equal(restored.run.tab.e, restored.loaded.tab.e)
    finally:
        win.project.enabled = False
        if win.project.staging:
            win.project.staging.cleanup()


def test_processing_dialog_shares_fixed_point_and_interval_settings(app):
    from PySide6.QtWidgets import QCheckBox
    from electrochem.studio.differential_controls import edit_differential
    from electrochem.studio.model import DifferentialSettings

    shown = []

    def configure():
        dialog = app.activeModalWidget()
        try:
            method, presets, spacing, *_ = dialog.findChildren(QComboBox)
            assert method.count() == 2
            method.setCurrentIndex(method.findData("qv"))
            spacing.setCurrentIndex(spacing.findData("interval"))
            presets.activated.emit(presets.findData(2))
            toggle = next(box for box in dialog.findChildren(QCheckBox) if box.text().startswith("Review short"))
            toggle.setChecked(True)
            shown.append(toggle.isVisible())
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, configure)
    result = edit_differential(None, DifferentialSettings())
    assert shown == [True]
    assert result == DifferentialSettings(bin_mV=2, method="qv", spacing="interval", auto_clean=True)
