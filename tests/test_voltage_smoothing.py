"""Focused algorithm and Studio checks for optional voltage smoothing."""
from dataclasses import replace

import numpy as np
from PySide6.QtWidgets import QDialogButtonBox

from electrochem import differential, workflow
from electrochem.cycling import Settings
from electrochem.studio.smoothing_controls import SmoothingDialog
from electrochem.voltage_smoothing import VoltageSmoothing, local_voltage_profile
from test_projects import workspace
from test_studio import app, pump, win


def test_nonuniform_noise_and_manual_boundaries():
    q = np.cumsum(np.resize([.75, 1.15, .95, 1.2], 170))
    e = 2.5 + .004 * q
    e[23] += .002
    e[55:110] += np.resize([-.0014, .0014], 55)
    assert np.all(np.diff(e) > 0)  # all noise is invisible to reversal detection
    valid = np.ones(len(q), dtype=bool)
    valid[124] = False
    breaks = np.zeros(len(q) - 1, dtype=bool)
    breaks[129] = True
    e[130:] += .25
    config = VoltageSmoothing("polynomial", tolerance_mV=.5, cycles=(1,))

    profile = local_voltage_profile(q, e, valid, breaks, 0, config)
    assert profile.noise[23] == 1
    assert np.count_nonzero(profile.noise[60:105] == 2) > 30
    assert not profile.noise[123:139].any()
    np.testing.assert_array_equal(profile.measured, e)
    np.testing.assert_array_equal(profile.capacity, q)
    assert np.std((profile.voltage - .004 * q)[60:105]) < .5 * np.std((e - .004 * q)[60:105])

    manual = local_voltage_profile(q, e, valid, breaks, 0, replace(
        config, scope="manual", rows=tuple(range(70, 95))))
    np.testing.assert_array_equal(manual.voltage[:70], e[:70])
    np.testing.assert_array_equal(manual.voltage[95:], e[95:])
    assert np.any(manual.voltage[72:93] != e[72:93])
    full = local_voltage_profile(q, e, valid, breaks, 0, replace(config, scope="branch"))
    np.testing.assert_array_equal(full.voltage[[123, 124, 125, 129, 130]], e[[123, 124, 125, 129, 130]])


def test_real_arbin_smoothing_through_cleaning_and_project(win, app, workspace, tmp_path):
    from pathlib import Path
    from electrochem import origin_export
    from electrochem.studio.comparison import ComparisonSettings, Member, collect, write_csv
    from electrochem.studio.origin_options import OriginOptions

    project, messages = workspace
    source = Path(__file__).resolve().parents[1] / "data/public/arbin/arbin_example.csv"
    win.open_paths([source])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full"})
    pump(app)
    record = win.rec
    original = record.valid_run()
    assert original.interpolation.points == 100
    view = win.cleaning
    win.show_view(win.stack.indexOf(view))
    pump(app)
    win.cleaning.noise_button.click()
    dialog = win.findChild(SmoothingDialog)
    dialog.cycles.setText("2")
    dialog.directions.setCurrentIndex(2)
    dialog.method.setCurrentIndex(dialog.method.findData("median"))
    dialog.preview.click()
    pump(app)
    assert dialog.flags and set(dialog.results) == {(2, "discharge")}, dialog.note.text()
    branch, _, profile, baseline, after = dialog.results[2, "discharge"]
    flagged = profile.noise[1:-1] > 0
    rough = lambda voltage: np.sqrt(np.mean(np.diff(voltage, n=2)[flagged] ** 2))
    assert rough(profile.voltage) < .8 * rough(profile.measured)
    peak = lambda cv: np.argmax(abs(cv.dqdv[1:-1])) + 1
    p0, p1 = peak(baseline), peak(after)
    assert abs(baseline.voltage_V[p0] - after.voltage_V[p1]) < .001
    np.testing.assert_allclose(baseline.dqdv[p0], after.dqdv[p1], rtol=.01)
    assert view.model.noise == dialog.flags
    dialog.select.click()
    assert view.selected == set(dialog.flags)
    assert record.voltage_exclusions == original.tab.excluded_voltage_rows

    dialog.buttons.button(QDialogButtonBox.Apply).click()
    pump(app)
    run = record.valid_run()
    assert dialog.isVisible() and record.differential.smoothing.method == "median"
    assert run.an is original.an
    np.testing.assert_array_equal(run.tab.e, original.tab.e)
    np.testing.assert_array_equal(run.tab.i, original.tab.i)
    curves = dict((cv.direction, cv) for _, cv in run.dqde_curves([2]))
    np.testing.assert_array_equal(curves["discharge"].dqdv, after.dqdv)
    assert curves["charge"].smoothing is None
    assert run.dqde_curves([2])[1][1] is curves["discharge"]
    win.undo.undo()
    pump(app)
    assert record.differential.smoothing is None
    win.undo.redo()
    pump(app)
    dialog.reset.click()
    pump(app)
    assert record.differential.smoothing is None
    win.undo.undo()
    pump(app)
    dialog.close()

    options = ComparisonSettings({record.dataset_id: Member(cycles="2", branch="discharge")}, plot="differential")
    data = collect([record], options)
    out = tmp_path / "curves.csv"
    write_csv(out, data)
    assert "smoothing_window_points" in out.read_text() and ",median,noise,11,2,0.5" in out.read_text()
    origin_export.write_plot_package(tmp_path, [data], OriginOptions(graphs=False))
    assert any("smoothing_window_points" in sheet.read_text() for sheet in (tmp_path / "origin").glob("*.csv"))
    project_path = tmp_path / "smoothed.cyclara"
    assert project.save(project_path) and project.open(project_path), messages
    pump(app)
    record = win.rec
    assert record.differential.smoothing == VoltageSmoothing("median", cycles=(2,), directions=("discharge",))
    restored = next(cv for _, cv in record.valid_run().dqde_curves([2]) if cv.direction == "discharge")
    np.testing.assert_array_equal(restored.dqdv, after.dqdv)
