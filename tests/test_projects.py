"""Portable project lifecycle, references and failure behavior."""
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from test_studio import app, pump, win
from PySide6.QtWidgets import QMessageBox

import plateau_cell
from electrochem.studio import project
from electrochem.studio.model import DifferentialSettings
from electrochem.studio.quantitative import RateStage


@pytest.fixture
def workspace(win, monkeypatch):
    controller = win.project
    messages = []
    monkeypatch.setattr(controller, "_fail", lambda title, error: messages.append((title, str(error))))
    yield controller, messages
    controller.enabled = False
    if controller.staging:
        controller.staging.cleanup()


def test_moved_project_restores_two_cells_comparisons_and_figures(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    control.new()
    originals = [plateau_cell.write(tmp_path / f"cell-{i}.mpt") for i in range(2)]
    win.open_paths(originals)
    pump(app)
    for row, rec in enumerate(win.records):
        win.files.setCurrentRow(row)
        win._answer({"charge": "ox", "configuration": "full", "mass_mg": 4.0 + row, "area_cm2": 2.0 + row})
        win.set_differential_settings(rec.dataset_id, DifferentialSettings(8 + row, 180 + row))
        win.set_dataset_presentation(rec.dataset_id, label=f"Cell {row}", color="#269181")
        pump(app)
        win.set_cycles_spec("1,3" if row == 0 else "2,5")
        win.set_focus_cycle(3 if row == 0 else 5)
    a, b = win.records
    ids = [a.dataset_id, b.dataset_id]
    states = [(r.answers.to_dict(), r.differential, r.cycles_spec, r.focus_cycle, r.label, r.display_color)
              for r in win.records]
    capacity = [[c.discharge_capacity_mAh for c in r.run.an.cycles] for r in win.records]

    win.comparison.settings.members[a.dataset_id].cycles = "1"
    win.comparison.settings.members[b.dataset_id].cycles = "2"
    options = win.comparison.settings
    options.members[a.dataset_id].group = "Material A"
    options.members[a.dataset_id].retention = "2"
    options.members[a.dataset_id].stages = [RateStage(start=1, end=3, label="C/10", position="bottom")]
    options.replicate_statistics = True
    options.extraction_value = 0.25
    control.save_comparison("First cycles")
    win.comparison.settings.members[a.dataset_id].cycles = "3"
    win.comparison.settings.plot = "retention"
    control.save_comparison("Retention")
    control.open_comparison("First cycles")
    win._comparison_figure()
    pump(app)
    control.save_figure("Overlay", "Synthetic comparison")
    assert control.figures["Overlay"].size_mm is not None
    control.rename("comparison", "First cycles", "Cycle profiles")
    assert control.figures["Overlay"].comparison_name == "Cycle profiles"

    win.show_view(win.stack.indexOf(win.studio))
    win.studio.palette.setCurrentIndex(1)
    control.save_figure("Cell B profiles", "Cycle study")
    control.rename("figure", "Cell B profiles", "Alternate", duplicate=True)
    assert control.figures["Alternate"] is not control.figures["Cell B profiles"]
    control.notes = "Portable study notes"
    original_project = tmp_path / "original.cyclara"
    assert control.save(original_project) and not control.is_dirty()
    with ZipFile(original_project) as archive:
        assert len(archive.namelist()) == 2  # the byte-identical exports share a payload
    moved = tmp_path / "moved"
    moved.mkdir()
    path = original_project.rename(moved / "study.cyclara")
    for original in originals:
        original.unlink()
    # A machine-local answer must never replace the portable answer.
    win.settings.setValue(f"answers/{a.source_fingerprint}", '{"mass_mg":99}')
    assert control.open(path), messages
    assert [r.dataset_id for r in win.records] == ids
    assert [(r.answers.to_dict(), r.differential, r.cycles_spec, r.focus_cycle, r.label, r.display_color)
            for r in win.records] == states
    assert [[c.discharge_capacity_mAh for c in r.run.an.cycles] for r in win.records] == capacity
    assert win.rec.dataset_id == b.dataset_id and win.stack.currentWidget() is win.studio
    assert win.studio.palette.currentData() == "viridis" and win.studio.annotation == "Cycle study"
    assert control.notes == "Portable study notes"
    assert set(control.figures) == {"Overlay", "Cell B profiles", "Alternate"}
    assert control.active_figure == "Cell B profiles"
    assert control.comparisons["Cycle profiles"].members[a.dataset_id].cycles == "1"
    assert control.comparisons["Retention"].members[a.dataset_id].cycles == "3"
    study = control.comparisons["Cycle profiles"]
    assert study.replicate_statistics and study.extraction_value == 0.25
    member = study.members[a.dataset_id]
    assert (member.group, member.retention, member.stages[0].position) == ("Material A", "2", "bottom")
    control.open_comparison("Retention")
    assert win.comparison.settings.plot == "retention"
    control.open_figure("Overlay")
    assert win.studio.comparison.plot == "profiles" and win.comparison.settings.plot == "retention"
    assert win.studio.comparison.extraction_marker == ("voltage_at_capacity", 0.25)
    assert win.studio.comparison.extraction
    win.show_view(win.stack.indexOf(win.comparison))
    pump(app)
    assert win.comparison._stage_labels
    control.open_comparison("Cycle profiles")
    pump(app)
    from pyqtgraph import InfiniteLine
    line, = [item for item in win.comparison.plot.items() if isinstance(item, InfiniteLine) and item.movable]
    line.setValue(0.35)
    line.sigPositionChangeFinished.emit(line)
    assert win.comparison.data().extraction_marker == ("voltage_at_capacity", 0.35)
    assert control.comparisons["Cycle profiles"].extraction_value == 0.25
    control.open_figure("Overlay")
    assert not win.studio.notice.text()
    assert win.studio.size_override == control.figures["Overlay"].size_mm
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: QMessageBox.Cancel)
    win.close_record(win.records[0])
    assert len(win.records) == 2 and "Overlay" in control.figures
    win._apply_answers(win.records[0], {"mass_mg": 8.0})
    assert "Scientific inputs changed" in win.studio.notice.text()
    pump(app)
    assert "Scientific inputs changed" in win.studio.notice.text()
    assert control.is_dirty()
    assert [r.cycles_spec for r in win.records] == [item[2] for item in states]


def test_failed_save_and_corrupt_open_preserve_previous_workspace(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    control.new()
    source = plateau_cell.write(tmp_path / "test.mpt")
    win.open_paths([source])
    pump(app)
    target = tmp_path / "test.cyclara"
    assert control.save(target), messages
    initial = target.read_bytes()
    control.notes = "unsaved edit"
    with monkeypatch.context() as patch:
        def fail(*_):
            raise PermissionError("Cannot replace the project")
        patch.setattr(project.os, "replace", fail)
        assert not control.save()
    assert target.read_bytes() == initial and control.is_dirty()
    assert not list(tmp_path.glob(".*.tmp"))

    bad = tmp_path / "unsafe.cyclara"
    with ZipFile(target) as valid, ZipFile(bad, "w") as invalid:
        for name in valid.namelist():
            invalid.writestr(name, valid.read(name))
        invalid.writestr("../escape", "unexpected")
    rec = win.rec
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: QMessageBox.Discard)
    assert not control.open(bad)
    assert win.rec is rec and control.notes == "unsaved edit" and control.path == target
    assert "unexpected" in messages[-1][1]
    source.write_bytes(b"changed after the import")
    assert not control.save()
    assert target.read_bytes() == initial
    assert "Source bytes changed" in messages[-1][1]


def test_archive_rejects_bad_references_and_restores_sidecar_and_mapping(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    root = Path(__file__).resolve().parents[1] / "data" / "public"
    stem = "020-formation_CB5"
    mpr, mpt = (tmp_path / f"{stem}.{extension}" for extension in ("mpr", "mpt"))
    mpr.write_bytes((root / "mpr" / mpr.name).read_bytes())
    mpt.write_bytes((root / "mpt" / mpt.name).read_bytes())
    win.open_paths([mpr])
    pump(app)
    assert win.rec.loaded.header_source == mpt.name
    native_id = win.rec.dataset_id
    monkeypatch.setenv("ELECTROCHEM_PROFILES", str(tmp_path / "registry"))
    custom = tmp_path / "custom.csv"
    custom.write_text("Elapsed Time(s),Amps,Volts(V),Cycle Index,Step Index,Md\n" + "\n".join(
        f"{k * 60},0.001,{3.5 + 0.001 * k},1,{1 if k < 60 else 2},{'C' if k < 60 else 'D'}"
        for k in range(120)) + "\n")
    win.open_paths([custom])
    pump(app)
    page = win.mapping
    page.evidence.setText("C is charge and D is discharge in this test.")
    page.instrument.setText("Custom cycler")
    page.check()
    pump(app)
    page.use()
    pump(app)
    mapping = win.rec.import_mapping
    assert mapping["name"] == "custom-cycler"
    saved = tmp_path / "native.cyclara"
    assert control.save(saved), messages
    mpr.unlink()
    mpt.unlink()
    custom.unlink()
    assert control.open(saved), messages
    assert win.rec.import_mapping == mapping
    native = win.record_by_id(native_id)
    assert native.loaded.header_source == mpt.name
    assert native.path.with_name(mpt.name).is_file()
    assert native.loaded.declared_mass_mg is not None
    bad = tmp_path / "bad-reference.cyclara"
    with ZipFile(saved) as valid, ZipFile(bad, "w") as invalid:
        for name in valid.namelist():
            data = valid.read(name)
            if name == project.MANIFEST:
                manifest = json.loads(data)
                manifest["comparison"]["members"]["unknown"] = {}
                data = json.dumps(manifest)
            invalid.writestr(name, data)
    active = win.rec
    assert not control.open(bad)
    assert "missing dataset" in messages[-1][1]
    assert win.rec is active
