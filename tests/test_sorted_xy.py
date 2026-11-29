"""Sorted Q(V) numerics and a Profiles-workbook test through the Studio export actions."""
import csv
import json
import os
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialogButtonBox, QFileDialog, QPushButton, QSpinBox

from electrochem import workflow
from electrochem.cycling import cumulative_charge
from electrochem.differential import LinearInterpolation, _ordered_curve, _sorted_xy_curve
from electrochem.origin_export import write_plot_package
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.views import DifferentialView
from test_studio import app, pump, win


def sample(voltage, capacity, options, *, supported=None, step=None, mode=None):
    n = len(voltage)
    edges = np.ones(n - 1, dtype=bool) if supported is None else supported
    table = SimpleNamespace(mode=mode, ns=step, excluded_voltage_rows=frozenset())
    seg = SimpleNamespace(edges=SimpleNamespace(supported=edges))
    branch = SimpleNamespace(rows=slice(n), start=0, end=n-1, index=1, direction="charge")
    fn = _ordered_curve if options.conservative else _sorted_xy_curve
    return fn(table, seg, branch, 1, 2., "mAh/V", np.asarray(voltage, float), np.asarray(capacity, float), options)


@pytest.mark.parametrize("sign", [1, -1])
def test_sorted_qv_preserves_endpoint_charge_and_signed_gradient(sign):
    voltage = sign * np.array([3., 3., 3.02, 3.025, np.nan, 3.025, 3.05, 3.04, 3.06, 3.06])
    capacity = np.arange(len(voltage), dtype=float)
    opt = LinearInterpolation(points=100)
    result = sample(voltage, capacity, opt)
    expected_v = [3., 3.02, 3.025, 3.04, 3.05, 3.06]
    expected_q = [0., 2., 4., 7., 6., 9.]
    v = np.linspace(voltage[np.isfinite(voltage)].min(), voltage[np.isfinite(voltage)].max(), 100)
    q = np.interp(v, np.sort(sign * np.array(expected_v)), expected_q[::sign])
    np.testing.assert_array_equal(result.voltage_V, v)
    np.testing.assert_array_equal(result.capacity, q)
    np.testing.assert_array_equal(result.dqdv, np.gradient(q, v))
    assert np.isfinite(result.dqdv).all()
    assert abs(np.diff(result.capacity[[0, -1]])[0]) == capacity[-1]
    assert any("approximation" in note for note in result.diagnostics)
    clipped = sample(voltage, capacity, replace(opt, spacing="interval", minimum_V=v[0] - 1, maximum_V=v[-1] + 1))
    assert np.isfinite(clipped.dqdv).all()
    assert v[0] <= clipped.voltage_V[0] < clipped.voltage_V[-1] <= v[-1]


def test_sorted_qv_uses_review_decisions_without_conservative_masks():
    voltage = 3. + np.arange(41) * .005
    q = np.arange(len(voltage), dtype=float)
    voltage[11] += .075
    voltage[28:32] = np.nan
    opt = LinearInterpolation(points=100, auto_clean=True, max_gap_mV=.01, max_excluded=1)
    cleaned = sample(voltage, q, opt)
    assert [(point.row, point.excluded) for point in cleaned.voltage_noise] == [(11, True)]
    np.testing.assert_allclose(cleaned.dqdv, 200.)
    assert np.isfinite(sample(voltage, q, replace(opt, keep_rows=(11,))).dqdv).all()
    previous = sample(voltage, q, replace(opt, conservative=True))
    assert np.isnan(previous.dqdv).any()

    electrical_break = np.ones(len(voltage)-1, dtype=bool)
    electrical_break[19] = False
    assert sample(voltage, q, opt, supported=electrical_break) is None
    assert sample(voltage, q, opt, step=(q >= 20).astype(int)) is None
    mode = np.ones(len(voltage), dtype=int)
    mode[19] = 3
    assert sample(voltage, q, opt, mode=mode) is None


def _write_profiles_fixture(path, profiles):
    # A Profiles sheet exports capacity and voltage only. For Studio import,
    # assign synthetic monotone time and current signs and use 1 g for the
    # numeric conversion from measured specific-capacity increments to mAh.
    header = ["EC-Lab ASCII FILE", "Nb header lines : 5", "",
              "Galvanostatic Cycling with Potential Limitation",
              "mode\tox/red\terror\tNs\ttime/s\tEwe/V\tI/mA\tdq/mA.h\thalf cycle\tcycle number"]
    with path.open("w", encoding="ascii") as handle:
        handle.write("\n".join(header) + "\n")
        i = 0
        for half, (q, v) in enumerate(profiles):
            sign = 1 if half == 0 else -1
            for voltage, dq in zip(v, np.diff(q, prepend=q[0])):
                value = format(voltage, ".17f") if np.isfinite(voltage) else ""
                handle.write(f"1\t{1 - half}\t0\t{half + 1}\t{i}\t{value}\t{sign}\t{sign * dq:.17f}\t{half}\t0\n")
                i += 1


def test_workbook_sorted_xy_in_studio_and_exports(win, app, tmp_path, monkeypatch):
    supplied = os.environ.get("CYCLARA_ICA_WORKBOOK")
    if not supplied:
        pytest.skip("requires the privately supplied Profiles workbook")
    from openpyxl import load_workbook

    book = load_workbook(supplied, read_only=True, data_only=True, keep_links=False)
    rows = list(book["Profiles"].values)[1:]
    profiles = [np.array([r[start:start + 2] for r in rows if r[start] is not None], float).T for start in (4, 6)]
    book.close()
    original_q, original_v = profiles[0]
    assert np.flatnonzero(~np.isfinite(original_v)).tolist() == [787, 788, 789, 790]
    source = tmp_path / "profiles-review.mpt"
    _write_profiles_fixture(source, profiles)
    win.open_paths([source])
    pump(app)
    assert win.rec and win.rec.loaded and win.rec.loaded.tab is not None
    win._answer({"charge": "ox", "configuration": "half", "reference": "Na/Na+", "mass_mg": 1000.})
    pump(app)
    record = win.rec
    native = next(view for view in win.views if isinstance(view, DifferentialView))
    comparison = win.comparison
    win.show_view(win.stack.indexOf(comparison))
    comparison.plot_picker.setCurrentIndex(comparison.plot_picker.findData("differential"))
    comparison.settings.members[record.dataset_id].branch = "charge"
    pump(app)

    # Reproduce the former gaps using the same imported, ordered measurement pairs.
    old_settings = replace(record.differential, method="origin", points=100)
    win.set_differential_settings(record.dataset_id, old_settings)
    pump(app)
    old = next(cv for _, cv in record.valid_run().dqde_curves([1]) if cv.direction == "charge")
    gap = (old.voltage_V >= 4.313) & (old.voltage_V <= 4.380)
    assert np.isnan(old.dqdv[gap]).any()

    export_directory = os.environ.get("CYCLARA_ICA_VERIFICATION")
    for n in (100, 200):
        win.show_view(win.stack.indexOf(native))

        def configure(points=n):
            dialog = app.activeModalWidget()
            try:
                compatibility = next(box for box in dialog.findChildren(QCheckBox) if "previous interpolation" in box.text())
                if compatibility.isVisible():
                    compatibility.setChecked(False)
                next(box for box in dialog.findChildren(QComboBox) if box.findData("qv") >= 0).setCurrentIndex(1)
                next(box for box in dialog.findChildren(QSpinBox) if box.maximum() == 100_001).setValue(points)
                next(box for box in dialog.findChildren(QCheckBox) if box.text().startswith("Review short")).setChecked(True)
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, configure)
        next(button for button in native.findChildren(QPushButton) if button.text() == "dQ/dV processing…").click()
        pump(app)
        run = record.valid_run()
        assert run and run.interpolation.points == n and run.interpolation.auto_clean
        assert run.interpolation.conservative is False
        branch = run.seg.pairs[0].charge
        voltage = run.tab.e[branch.rows]
        capacity = cumulative_charge(run.tab, run.seg, branch, run.settings.use_instrument_dq) / 3.6
        np.testing.assert_allclose(voltage, original_v)
        np.testing.assert_allclose(capacity, original_q)
        cv = next(cv for _, cv in run.dqde_curves([1]) if cv.direction == "charge")
        assert sum(p.excluded for p in cv.voltage_noise) == 46
        retained = np.isfinite(voltage)
        retained[[p.row - branch.start for p in cv.voltage_noise if p.excluded]] = False
        order = np.argsort(voltage[retained])
        v, q = voltage[retained][order], capacity[retained][order]
        assert np.all(np.diff(v) > 0)
        expected_v = np.linspace(v[0], v[-1], n)
        expected_q = np.interp(expected_v, v, q)
        expected = np.column_stack((expected_v, expected_q, np.gradient(expected_q, expected_v)))
        np.testing.assert_array_equal(np.column_stack((cv.voltage_V, cv.capacity, cv.dqdv)), expected)
        assert expected.shape == (n, 3) and np.isfinite(expected).all()
        assert any(np.array_equal(x, cv.dqdv) and np.array_equal(y, cv.voltage_V) for _, x, y, _ in native._points)
        assert np.isfinite(next(g for g in run.evolution_grids([1]) if g.direction == "charge").dqde).all()
        assert run.plateaus([1]).peak_rows()

        win.show_view(win.stack.indexOf(comparison))
        pump(app)
        assert len(comparison.data().series) == 1
        trace = comparison.data().series[0]
        np.testing.assert_array_equal(np.column_stack((trace.x, trace.capacity, trace.y)), expected)
        assert any(np.array_equal(item.xData, cv.voltage_V) and np.array_equal(item.yData, cv.dqdv)
                   for item in comparison.plot.listDataItems())
        next(action for action in comparison.findChildren(QAction) if action.text() == "Copy visible curves as XY columns").trigger()
        pasted = np.array(list(csv.reader(StringIO(app.clipboard().text()), delimiter="\t"))[1:], dtype=float)
        np.testing.assert_array_equal(pasted, expected[:, (0, 2)])

        destination = tmp_path / f"comparison_{n}.csv"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), ""))
        comparison.csv.click()
        with destination.open(encoding="utf-8") as handle:
            export_values = np.array([[float(row[key]) for key in ("x", "resampled_capacity", "y")]
                                      for row in csv.DictReader(handle)])
        np.testing.assert_array_equal(export_values, expected)

        package = write_plot_package(tmp_path / f"origin_{n}", (comparison.data(),), OriginOptions(scope="visible"))
        spec = json.loads((package / "origin_spec.json").read_text(encoding="utf-8"))["graphs"][0]
        curve = spec["curves"][0]
        with (package / spec["worksheet"]).open(encoding="utf-8-sig") as handle:
            origin_xy = np.array([[float(row[curve[key]]) for key in ("x", "y")] for row in list(csv.reader(handle))[3:]])
        np.testing.assert_array_equal(origin_xy, expected[:, (0, 2)])
        comparison.figure.click()
        pump(app)
        shown = win.studio.editable_page().panels[0].series[0]
        np.testing.assert_array_equal(shown.y, cv.dqdv)
        if export_directory:
            np.savetxt(Path(export_directory) / f"DLcellA58-cycle1-charge-{n}-points.csv", export_values,
                       delimiter=",", header="voltage_V,capacity_mAh_per_g,dQdV_mAh_per_g_per_V", comments="", fmt="%.17g")
