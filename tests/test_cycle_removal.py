import hashlib
import json
from zipfile import ZipFile

import numpy as np
from PySide6.QtWidgets import QInputDialog, QMessageBox

import plateau_cell
from electrochem.studio.comparison import ComparisonSettings, Member, collect
from electrochem.studio.quantitative import retention_reference
from test_projects import workspace
from test_studio import app, pump, win


def test_delete_cycle_rows_persists_without_embedding_original(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    control.new()
    raw = plateau_cell.write(tmp_path / "cell.mpt")
    original = raw.read_bytes()
    win.open_paths([raw])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 4.0})
    pump(app)
    rec = win.rec
    run = rec.run
    original_retention = run.an.cycles[-1].capacity_retention_pct
    path = tmp_path / "reduced.cyclara"
    assert control.save(path), messages
    original_size = path.stat().st_size
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("2:4", True))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: QMessageBox.Cancel)
    win.delete_cycles_dialog(rec)
    assert rec.run is run

    monkeypatch.setattr(QMessageBox, "warning", lambda *args: QMessageBox.Yes)
    win.delete_cycles_dialog(rec)
    pump(app)
    assert raw.read_bytes() == original
    assert rec.available_cycles() == [1, 5]
    np.testing.assert_array_equal(rec.run.tab.t, np.r_[run.tab.t[:run.seg.pairs[1].charge.start],
                                                     run.tab.t[run.seg.pairs[-1].charge.start:]])
    assert rec.run.an.cycles[-1].capacity_retention_pct == original_retention
    data = collect([rec], ComparisonSettings({rec.dataset_id: Member(cycles="1,2,5")}))
    assert {trace.cycle for trace in data.series} == {1, 5}
    timeline = collect([rec], ComparisonSettings({rec.dataset_id: Member()}, plot="current_time"))
    assert np.count_nonzero(np.isnan(timeline.series[0].x)) == 1
    assert control.save(path), messages
    assert path.stat().st_size < original_size
    with ZipFile(path) as archive:
        entry = json.loads(archive.read("project.json"))["datasets"][0]
        assert entry["reduced"] and entry["sidecar"] is None
        assert f"data/{hashlib.sha256(original).hexdigest()}" not in archive.namelist()
    raw.unlink()
    assert control.open(path), messages
    pump(app)
    rec = win.rec
    assert rec.available_cycles() == [1, 5]
    assert len(rec.loaded.tab.t) < len(run.loaded.tab.t)
    assert rec.loaded.tab.source_rows[rec.run.seg.pairs[-1].charge.start] == run.seg.pairs[-1].charge.start
    assert rec.run.an.cycles[-1].capacity_retention_pct == original_retention
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("1", True))
    win.delete_cycles_dialog(rec)
    pump(app)
    assert rec.available_cycles() == [5]
    assert rec.run.settings.reference_cycle == 1
    assert rec.run.an.cycles[0].capacity_retention_pct is None
    assert retention_reference(rec.run, "first")[:2] == (1, None)
    assert any("Retention reference cycle 1 is unavailable" in warning for warning in rec.run.warnings)
