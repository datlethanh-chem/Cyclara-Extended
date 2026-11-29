"""Numerical ICA noise review, Q(V) support, and release compatibility."""
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QPushButton, QTableWidget, QVBoxLayout

import numpy as np
import pytest

from electrochem import workflow
from electrochem.cycling import Settings
from electrochem.differential import LinearInterpolation, OriginInterpolation, _ordered_curve
from electrochem.studio.differential_preview import add_preview
from electrochem.studio.model import DifferentialSettings
from electrochem.studio.project import Processing
from test_studio import app


def ordered(v, q, options, *, edges=None, steps=None, mask=(), direction="charge"):
    v = np.array(v, dtype=float, copy=True)
    n = len(v)
    v[list(mask)] = np.nan
    tab = SimpleNamespace(mode=None, ns=steps, excluded_voltage_rows=frozenset(mask))
    seg = SimpleNamespace(edges=SimpleNamespace(supported=np.ones(n - 1, dtype=bool) if edges is None else edges))
    branch = SimpleNamespace(start=0, end=n - 1, rows=slice(0, n), direction=direction, index=1)
    return _ordered_curve(tab, seg, branch, 1, 2, "mAh/V", v, np.asarray(q, dtype=float), options)


@pytest.mark.parametrize(("sign", "direction"), [(1, "charge"), (-1, "discharge"), (-1, "charge")])
def test_isolated_spike_and_dip_preserve_following_rows_and_transferred_capacity(sign, direction):
    good = 3 + np.arange(64) * .005
    noisy = good.copy()
    noisy[8] += .050
    noisy[22] -= .040
    noisy[30:33] -= .025
    opts = LinearInterpolation(points=200, auto_clean=True)
    q = np.arange(len(good)) * .06
    clean = ordered(sign * noisy, q, opts, direction=direction)
    before = ordered(sign * noisy, q, replace(opts, auto_clean=False), direction=direction)
    assert {p.row for p in clean.voltage_noise if p.excluded} == {8, 22, 30, 31, 32}
    assert all(np.isfinite(clean.dqdv)) and np.isnan(before.dqdv).any()
    np.testing.assert_allclose(clean.dqdv, sign * 12.)
    assert abs(clean.capacity[-1] - clean.capacity[0]) == pytest.approx(q[-1])
    assert np.trapezoid(clean.dqdv, clean.voltage_V) == pytest.approx(sign * q[-1])
    overridden = ordered(sign * noisy, q, replace(opts, keep_rows=(8,)), direction=direction)
    assert next(p for p in overridden.voltage_noise if p.row == 8).excluded is False
    assert np.isnan(overridden.dqdv).any()


def test_plateau_repeats_and_endpoint_jitter_are_retained_on_supported_grids():
    v = np.array([2.5, 2.4999, 2.51, 2.52, 2.52, 2.52, 2.53, 2.54, 2.53985])
    q = np.arange(len(v), dtype=float)
    options = LinearInterpolation(points=200, auto_clean=True)
    for sign in (1, -1):
        cv = ordered(sign * v, q, options)
        assert cv.voltage_noise == ()
        assert all(np.isfinite(cv.dqdv))
        assert abs(np.diff(cv.capacity[[0, -1]])[0]) == q[-1]
        assert any("midpoint" in text for text in cv.diagnostics)
        interval = ordered(sign * v, q, replace(options, spacing="interval", minimum_V=-100, maximum_V=100))
        assert all(np.isfinite(interval.dqdv))
        assert np.all(interval.voltage_V >= min(sign * v)) and np.all(interval.voltage_V <= max(sign * v))
        np.testing.assert_allclose(np.diff(interval.voltage_V), .002)


def test_sustained_reversals_missing_voltage_and_step_changes_remain_unsupported():
    ascending = 3 + np.arange(41, dtype=float) * .005
    q = np.arange(41, dtype=float)
    opts = LinearInterpolation(points=200, auto_clean=True)
    reversed_v = ascending.copy()
    reversed_v[16:22] = ascending[12:6:-1]
    cv = ordered(reversed_v, q, opts)
    assert cv.voltage_noise == ()
    assert np.isnan(cv.dqdv).any() and any("ambiguous" in msg for msg in cv.diagnostics)

    without_measurement = ascending.copy()
    without_measurement[18] = np.nan
    missing = ordered(without_measurement, q, opts)
    assert np.isnan(missing.dqdv).any()
    assert any("missing usable voltage" in msg for msg in missing.diagnostics)
    edges = np.ones(len(ascending) - 1, dtype=bool)
    edges[19] = False
    broken = ordered(ascending, q, opts, edges=edges)
    assert np.isnan(broken.dqdv).any() and any("unsupported acquisition" in msg for msg in broken.diagnostics)
    steps = np.arange(len(ascending)) >= 20
    stepped = ordered(ascending, q, opts, steps=steps, mask=(18, 19))
    assert np.isnan(stepped.dqdv).any() and any("native step" in msg for msg in stepped.diagnostics)

    bridged = ordered(ascending, q, opts, mask=(18, 19))
    assert all(np.isfinite(bridged.dqdv)) and not bridged.voltage_noise and bridged.reconstructed.any()
    conservative = ordered(ascending, q, replace(opts, conservative=True, max_gap_mV=10), mask=(18, 19))
    assert np.isnan(conservative.dqdv).any()
    assert any("conservative limits" in msg for msg in conservative.diagnostics)


def test_differential_processing_uses_existing_run_and_restores_settings(tmp_path):
    import plateau_cell

    path = plateau_cell.write(tmp_path / "synthetic.mpt")
    loaded = workflow.open_file(path)
    settings = Settings(charge="ox", terminal_voltage=True)
    method = DifferentialSettings(method="qv", auto_clean=True, keep_rows=(1,))
    stored = Processing.model_validate_json(Processing(method="qv", bin_mV=10., peak_pair_window_mV=200.,
                                                       auto_clean=True, keep_rows=(1,)).model_dump_json())
    assert DifferentialSettings(**stored.model_dump()) == method
    assert DifferentialSettings(method="origin").interpolation == OriginInterpolation()
    assert DifferentialSettings().interpolation is None
    initial = workflow.analyse_file(loaded, settings, interpolation=method.interpolation)
    overrides = replace(method, keep_rows=(2,))
    next_run = workflow.analyse_file(loaded, settings, interpolation=overrides.interpolation, previous_run=initial)
    assert next_run.tab is initial.tab and next_run.seg is initial.seg and next_run.an is initial.an
    first = {(c, cv.branch): cv for c, cv in initial.dqde_curves()}
    second = next_run.dqde_curves()
    assert any(cv is first[c, cv.branch] for c, cv in second)
    assert all(next_run.tab.e == loaded.tab.e)
    assert not next_run.tab.excluded_voltage_rows
    workflow.export_ica_review(tmp_path / "review.zip", next_run, second[:2], overrides.interpolation, 10.)


def test_processing_preview_can_keep_a_flagged_measurement(app, tmp_path):
    import plateau_cell

    source = workflow.open_file(plateau_cell.write(tmp_path / "preview.mpt"))
    settings = Settings(charge="ox", terminal_voltage=True)
    original = workflow.analyse_file(source, settings)
    branch = original.seg.pairs[0].charge
    row = (branch.start + branch.end) // 2
    voltage = source.tab.e.copy()
    voltage[row] = 7.
    noisy = replace(source, tab=replace(source.tab, e=voltage))
    run = workflow.analyse_file(noisy, settings)
    options = LinearInterpolation(points=100, auto_clean=True)
    dialog = QDialog()
    decisions = []
    add_preview(QVBoxLayout(dialog), run, run.seg.pairs[0], 10., options, on_review=decisions.append)
    table = dialog.findChild(QTableWidget)
    slot = next(i for i in range(table.rowCount()) if table.item(i, 0).text() == str(row + 1))
    assert table.item(slot, 3).text() == "Isolated voltage spike"
    assert table.item(slot, 4).checkState() == Qt.Unchecked
    table.item(slot, 4).setCheckState(Qt.Checked)
    next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Use reviewed decisions").click()
    assert decisions[0][row] is True
    analysed = workflow.analyse_file(noisy, settings, interpolation=replace(options, keep_rows=(row,)), previous_run=run)
    assert analysed.an is run.an and analysed.tab.e[row] == 7 and not analysed.tab.excluded_voltage_rows
    assert any(point.row == row and not point.excluded for point in analysed.ica_voltage_review())
    destination = tmp_path / "preview.zip"
    workflow.export_ica_review(destination, analysed, analysed.dqde_curves([1]), options, 10.)
    with ZipFile(destination) as archive:
        assert archive.testzip() is None and b"retained by override" in archive.read("ica_voltage_review.csv")


def test_profile_workbook_regression():
    supplied = os.environ.get("CYCLARA_ICA_WORKBOOK")
    if not supplied:
        pytest.skip("requires the externally supplied Profiles/dQdV workbook")
    from openpyxl import load_workbook

    book = load_workbook(Path(supplied), read_only=True, data_only=True, keep_links=False)
    q, v = np.array([(r[4], r[5]) for r in list(book["Profiles"].values)[1:] if r[4] is not None],
                    dtype=float).T
    paired = np.isfinite(v)
    old = list(book["dQdV"].values)[1:]
    previous = ordered(v[paired], q[paired], OriginInterpolation(points=100))
    assert np.isnan(previous.dqdv).sum() == 16
    np.testing.assert_array_equal(np.isnan(previous.dqdv), [r[4] is None for r in old])
    np.testing.assert_allclose(previous.voltage_V, [r[5] for r in old])
    assert np.flatnonzero(~paired).tolist() == [787, 788, 789, 790]
    for n, missing in ((100, 4.28656941), (200, 4.28100462)):
        options = LinearInterpolation(points=n, auto_clean=True)
        cv = ordered(v, q, options)
        assert len(cv.dqdv) == n and np.count_nonzero(np.isfinite(cv.dqdv)) == n - 1
        np.testing.assert_allclose(cv.voltage_V[~np.isfinite(cv.dqdv)], [missing], atol=1e-8)
        assert np.isfinite(cv.dqdv[(cv.voltage_V >= 4.313) & (cv.voltage_V <= 4.380)]).all()
        assert len(cv.voltage_noise) == 46
        assert cv.capacity[[0, -1]] == pytest.approx(q[[0, -1]])
        supported = ordered(v[paired], q[paired], options)
        assert np.count_nonzero(np.isfinite(supported.dqdv)) == n
    book.close()
