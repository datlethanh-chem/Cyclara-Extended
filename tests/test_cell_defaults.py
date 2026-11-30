from pathlib import Path
from shutil import copyfile

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QComboBox, QDialogButtonBox, QLabel, QLineEdit, QPushButton

import plateau_cell
from electrochem.metadata import mps_active_mass
from electrochem.studio.model import questions
from test_studio import app, pump, win


def test_mps_matches_a_single_local_file_and_reads_decimal_mass(tmp_path):
    run = tmp_path / "DL-cellA29-L06-NFSP-0p5@C-A20-RATE_CD2.mpr"
    base = tmp_path / "DL-cellA29-L06-NFSP-0p5@C-A20-RATE.mps"
    base.write_bytes("Description : électrode\r\nMass of active material : 7,008 mg\r\n".encode("cp1252"))
    assert mps_active_mass(run) == (7.008, base.name)
    assert mps_active_mass(run.with_name(base.stem + "_CE4.MPR")) == (7.008, base.name)

    exact = run.with_suffix(".MPS")
    exact.write_text("Mass of active material : 8.125 mg", encoding="utf-16")
    assert mps_active_mass(run) == (8.125, exact.name)
    exact.write_text("Mass of active material : 8,125.1 mg", encoding="utf-8")
    assert mps_active_mass(run) is None
    exact.unlink()

    short = tmp_path / "test.mps"
    long = tmp_path / "test_RATE.mps"
    short.write_text("Mass of active material : 2.5 mg")
    long.write_text("Mass of active material : 6,4 mg", encoding="utf-8-sig")
    assert mps_active_mass(tmp_path / "test_RATE_discharge_C01.mpr") == (6.4, long.name)
    assert mps_active_mass(tmp_path / "test2_RATE_CD1.mpr") is None
    assert mps_active_mass(run.with_suffix(".mpt")) is None
    nested = tmp_path / "nested"
    nested.mkdir()
    assert mps_active_mass(nested / run.name) is None
    long.write_text("Mass of active material : 6.4 mg\nMass of active material : 8 mg")
    assert mps_active_mass(tmp_path / "test_RATE.mpr") is None


def test_cell_defaults_persist_and_do_not_change_existing_cells(win, app, tmp_path, monkeypatch):
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 2)
    first = plateau_cell.write(tmp_path / "first.mpt")
    second = plateau_cell.write(tmp_path / "second.mpt")
    second.write_bytes(second.read_bytes() + b"\n")
    win.open_paths([first])
    pump(app)
    existing = win.rec
    assert existing.answers.charge is None

    def accept_defaults(reset=False):
        dialog = app.activeModalWidget()
        charge, config, reference = dialog.findChildren(QComboBox)
        buttons = dialog.findChild(QDialogButtonBox)
        if reset:
            buttons.button(QDialogButtonBox.Reset).click()
        else:
            charge.setCurrentIndex(charge.findData("red"))
            config.setCurrentIndex(config.findData("half"))
            reference.setCurrentIndex(reference.findData("Na+/Na"))
        buttons.button(QDialogButtonBox.Ok).click()

    button = win.inspector.inner.findChild(QPushButton, "default_cell_information")
    QTimer.singleShot(0, accept_defaults)
    button.click()
    defaults = {"charge": "red", "configuration": "half", "reference": "Na+/Na"}
    win.settings.sync()
    win.settings = QSettings(win.settings.organizationName(), win.settings.applicationName())
    assert win._cell_defaults() == defaults
    assert existing.answers.configuration is None and existing.answers.charge is None

    win.open_paths([second])
    pump(app)
    current = win.rec
    assert {key: getattr(current.answers, key) for key in defaults} == defaults
    assert not any(q.key in {"charge", "configuration"} and not q.answered
                   for q in questions(current.answers, current.loaded, current.run))
    win._answer({"charge": "ox", "configuration": "full"})
    pump(app)
    assert win._cell_defaults() == defaults
    QTimer.singleShot(0, lambda: accept_defaults(reset=True))
    win.act["cell_defaults"].trigger()
    assert win._cell_defaults() == {"charge": None, "configuration": None, "reference": ""}
    assert (current.answers.charge, current.answers.configuration) == ("ox", "full")


def test_mpr_bulk_detects_each_mass_and_remembers_manual_override(win, app, tmp_path):
    fixture = Path(__file__).parents[1] / "data" / "public" / "mpr" / "020-formation_CB5.mpr"
    first, second = (tmp_path / name for name in ("cell-first_CD2.mpr", "cell-second.mpr"))
    for source in (first, second):
        copyfile(fixture, source)
    sidecar = first.with_name("cell-first.mps")
    sidecar.write_text("Mass of active material : 7,008 mg")
    second.with_suffix(".mps").write_text("Mass of active material : 3.25 mg")
    win.open_paths([first, second])
    pump(app)
    a, b = win.records
    assert (a.answers.mass_mg, b.answers.mass_mg) == (7.008, 3.25)
    assert a.answers.mass_mps_source == "cell-first.mps"
    assert any("Automatically detected from cell-first.mps" in label.text()
               for label in win.inspector.inner.findChildren(QLabel))

    field = win.inspector.inner.findChild(QLineEdit, "q_mass")
    field.setText("9,1")
    field.editingFinished.emit()
    pump(app)
    assert (a.answers.mass_mg, a.answers.mass_mps_source) == (9.1, "")
    assert b.answers.mass_mg == 3.25
    win.close_record()
    sidecar.write_text("Mass of active material : 12 mg")
    win.open_paths([first])
    pump(app)
    assert (win.rec.answers.mass_mg, win.rec.answers.mass_mps_source) == (9.1, "")

    third = tmp_path / "cell-third.mpr"
    copyfile(fixture, third)
    win.open_paths([third])
    pump(app)
    assert win.rec.answers.mass_mg is None
    assert win.inspector.inner.findChild(QLineEdit, "q_mass").text() == ""
