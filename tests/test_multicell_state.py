"""Phase 2 integration tests against the actual Studio and its Qt worker pool."""

import os
from threading import Event
from uuid import UUID

import numpy as np
import pytest

from test_studio import DATA, app, pump, win

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QLineEdit

import plateau_cell
from electrochem import workflow
from electrochem.studio.model import DifferentialSettings


def select(win, rec):
    win.files.setCurrentRow(win.records.index(rec))
    assert win.rec is rec


def enter(win, expression):
    win.expr.setFocus()
    win.expr.selectAll()
    QTest.keyClicks(win.expr, expression)
    QTest.keyClick(win.expr, Qt.Key_Return)


def test_three_cells_keep_independent_answers_cycles_and_runs(win, app, tmp_path, monkeypatch):
    a_path = plateau_cell.write(tmp_path / "cell-a.mpt")
    b_path = tmp_path / "cell-b.mpt"
    b_path.write_bytes(a_path.read_bytes())
    c_path = tmp_path / "cell-c.mpt"
    c_path.write_bytes(DATA.read_bytes())
    sources = {path: path.read_bytes() for path in (a_path, b_path, c_path)}
    win.open_paths([a_path, b_path, c_path])
    pump(app)
    cells = win.open_records()
    a, b, c = cells
    assert a.source_fingerprint == b.source_fingerprint != c.source_fingerprint
    ids = tuple(rec.dataset_id for rec in cells)
    assert len({UUID(identity) for identity in ids}) == 3
    assert len({rec.display_color for rec in cells}) == 3
    for i, (rec, mass, expression, selected, focus) in enumerate(zip(
            cells, (5.359, 4.820, 5.120), ("1,3", "2,4", "2"),
            ([1, 3], [2, 4], [2]), (2, 4, 1))):
        select(win, rec)
        win._answer({"charge": "ox", "configuration": "full"})
        field = win.inspector.findChild(QLineEdit, "q_mass")
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, str(mass))
        QTest.keyClick(field, Qt.Key_Return)
        win.set_differential_settings(rec.dataset_id, DifferentialSettings(8 + i, 150 + i * 20))
        pump(app)
        enter(win, expression)
        win.set_focus_cycle(focus)
        assert rec.selected_cycles() == selected
        assert rec.focus_cycle == focus
        assert rec.analysis_status == "valid"
        assert rec.valid_run().settings.active_mass_mg == mass
        assert rec.valid_run().dqde_mv == 8 + i
        assert rec.valid_run().peak_pair_window_mV == 150 + i * 20
        assert rec.valid_run().dqde_curves(selected)
        assert rec.valid_run().tab.labels.get("potential")
    states = [(rec.valid_run(), rec.cycles_spec, rec.focus_cycle, rec.warnings) for rec in cells]
    assert a.run is not b.run and a.run.an is not b.run.an and a.loaded.tab is not b.loaded.tab
    np.testing.assert_array_equal(a.run.tab.e, b.run.tab.e)
    assert a.run.an.cycles[0].discharge_capacity_mAh == b.run.an.cycles[0].discharge_capacity_mAh
    assert a.run.an.cycles[0].discharge_specific_mAh_g != b.run.an.cycles[0].discharge_specific_mAh_g
    for rec in (a, c, b, a, b, c):
        select(win, rec)
        run, expression, focus, warnings = states[cells.index(rec)]
        assert rec.valid_run() is run and rec.warnings == warnings
        assert win.expr.text() == expression and win.strip.focus == focus
        assert any(view.rec is rec for view in win.views)
    assert win.record_by_id(a.dataset_id).valid_run() is states[0][0] and win.rec is c

    def unexpected_analysis(*args):
        pytest.fail("Presentation edits must not start analysis")

    with monkeypatch.context() as patch:
        patch.setattr(win, "request_analysis", unexpected_analysis)
        win.set_dataset_presentation(a.dataset_id, label="Cell A • synthetic", color="#6b3cc9")
        assert win.rec is c
        select(win, a)
        enter(win, "99999")
        assert a.selected_cycles() == [1, 3]
        assert win.title.text() == a.label == "Cell A • synthetic" and a.display_color == "#6b3cc9"
        assert a.valid_run() is states[0][0]
        assert tuple(rec.dataset_id for rec in cells) == ids
    assert all(path.read_bytes() == contents for path, contents in sources.items())
    shot = os.environ.get("CYCLARA_TEST_SCREENSHOT")
    if shot:
        win.show_view(1)
        app.processEvents()
        assert win.grab().save(shot)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    win.export(workflow.ExportOptions(plots={"potential_capacity"}, formats=("png",), origin=False))
    pump(app)
    out = tmp_path / "cell-a_analysis"
    assert (out / "fig1_potential_capacity.png").is_file()
    assert (out / "curves_potential_capacity.csv").is_file()


def test_reopen_is_new_identity_and_undo_targets_live_records(win, app, tmp_path):
    first = plateau_cell.write(tmp_path / "first.mpt")
    second = tmp_path / "second.mpt"
    second.write_bytes(first.read_bytes())
    win.open_paths([first, tmp_path, first])
    pump(app)
    a, b = win.open_records()
    select(win, a)
    win._answer({"mass_mg": 5.0})
    select(win, b)
    win._answer({"mass_mg": 7.0})
    win.undo.undo()
    assert win.rec is b and b.answers.mass_mg is None and a.answers.mass_mg == 5.0
    win.undo.undo()
    assert win.rec is a and a.answers.mass_mg is None
    win.undo.redo()
    win.undo.redo()
    assert win.rec is b and b.answers.mass_mg == 7.0 and a.answers.mass_mg == 5.0
    win.open_paths([first])
    assert win.rec is a and len(win.records) == 2
    win.close_record(b)
    assert win.rec is a and win.record_by_id(b.dataset_id) is None
    win.undo.undo()       # the closed cell's last command is discarded
    assert win.rec is a and a.answers.mass_mg == 5.0
    win.open_paths([second])
    pump(app)
    replacement = win.rec
    assert replacement.dataset_id != b.dataset_id and replacement.answers.mass_mg == 7.0
    assert a.answers.mass_mg == 5.0 and first.is_file() and second.is_file()
    win.close_record()
    assert win.rec is a
    win.act["close_all"].trigger()
    assert win.rec is None and not win.open_records() and not win.undo.canUndo()


def test_worker_results_follow_identity_and_latest_revision(win, app, tmp_path, monkeypatch):
    paths = [plateau_cell.write(tmp_path / f"worker-{k}.mpt") for k in range(2)]
    win.open_paths(paths)
    pump(app)
    a, b = win.open_records()
    real = workflow.analyse_file
    obsolete = Event()
    closing = Event()
    computed = {}

    def gated(loaded, settings, **options):
        if settings.active_mass_mg == 2.0:
            assert obsolete.wait(20)
        if settings.active_mass_mg == 8.0:
            assert closing.wait(20)
        run = real(loaded, settings, **options)
        computed[settings.active_mass_mg] = run
        return run

    monkeypatch.setattr(workflow, "analyse_file", gated)
    win._answer({"mass_mg": 2.0})
    stale_token = (a.dataset_id, a._analysis_job)
    win._answer({"mass_mg": 3.0})
    select(win, b)
    baseline = b.valid_run()
    assert a.analysis_status == "stale" and a.valid_run() is None
    obsolete.set()
    pump(app)
    assert set(computed) == {2.0, 3.0}
    assert win.rec is b and b.valid_run() is baseline
    newest = a.valid_run()
    assert newest.settings.active_mass_mg == 3.0
    win._analysed(stale_token, computed[2.0])
    win._analysis_failed(stale_token, "obsolete failure", "")
    assert a.valid_run() is newest
    select(win, a)
    win._answer({"mass_mg": 8.0})
    win.close_record()
    closing.set()
    pump(app)
    assert computed[8.0].settings.active_mass_mg == 8.0
    assert win.rec is b and b.valid_run() is baseline
    assert a.run is newest and not a.analysing
    assert win.record_by_id(a.dataset_id) is None


def test_open_failure_after_close_does_not_update_workspace(win, app, tmp_path, monkeypatch):
    path = tmp_path / "pending.mpt"
    path.write_bytes(b"invalid")
    release = Event()

    def read(*args, **kwargs):
        assert release.wait(20)
        raise ValueError("delayed read failure")

    monkeypatch.setattr(workflow, "open_file", read)
    win.open_paths([path])
    rec = win.rec
    win.close_all_records()
    release.set()
    pump(app)
    assert rec.error is None and not win.open_records() and win.rec is None
    assert not any("delayed read failure" in line for line in win.results.activity.lines())


def test_import_profiles_are_independent_across_mapped_records(win, app, tmp_path, monkeypatch):
    monkeypatch.setenv("ELECTROCHEM_PROFILES", str(tmp_path / "profiles"))
    paths = [tmp_path / f"mapped-{k}.csv" for k in range(2)]
    text = "Elapsed Time(s),Amps,Volts(V),Cycle Index,Step Index,Md\n" + "\n".join(
        f"{k * 60},0.001,{3.5 + 0.001 * k},1,{1 if k < 60 else 2},{'C' if k < 60 else 'D'}"
        for k in range(120)) + "\n"
    for path in paths:
        path.write_text(text)
    win.open_paths(paths)
    pump(app)
    a, b = win.open_records()
    page = win.mapping
    release = Event()
    real = workflow.open_with_profile

    def gated(*args, **kwargs):
        assert release.wait(20)
        return real(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(workflow, "open_with_profile", gated)
        page.evidence.setText("Late check for Cell A")
        page.instrument.setText("Late cell")
        page.check()
        select(win, b)
        release.set()
        pump(app)
        assert page.rec is b and not page.use_btn.isEnabled()
        assert "passed" not in page.report.text()
    for index, rec in enumerate((a, b)):
        select(win, rec)
        assert page.rec is rec
        page.evidence.setText(f"Cell {index}: C charges and D discharges")
        page.instrument.setText(f"Mapped cell {index}")
        page.check()
        pump(app)
        assert page.use_btn.isEnabled()
        page.use()
        pump(app)
        assert rec.valid_run() is not None and not rec.needs_mapping
    assert a.source_fingerprint == b.source_fingerprint
    assert a.import_mapping["name"] != b.import_mapping["name"]
    assert a.import_mapping["conventions"]["evidence"] != b.import_mapping["conventions"]["evidence"]
    copied = a.import_mapping
    copied["conventions"]["evidence"] = "unrelated edit"
    assert a.import_mapping["conventions"]["evidence"] != copied["conventions"]["evidence"]
    select(win, a)
    assert win.rec.run is a.valid_run() and b.valid_run() is not None
