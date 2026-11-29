"""Explicit metadata transfer, formula masses and small-window combo behavior."""
import numpy as np
import pytest
from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialogButtonBox, QLineEdit,
                               QListWidget, QPushButton, QToolButton)

import plateau_cell
from electrochem.formula import molar_mass
from electrochem.origin_export import _origin_reference
from electrochem.plotting import reference_label
from electrochem.reference import PRESETS, reference_text
from electrochem.studio.composition_controls import _material, _material_values
from electrochem.studio.model import Answers, metadata_values
from electrochem.studio.plot_edit import AxisOptions, PlotAppearance
from electrochem.studio.views import potential_text
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def test_battery_formula_masses_and_manual_override():
    formulas = {
        "LiFePO4": 157.755, "NaFePO₄": 173.805, "Na₃V₂(PO₄)₃": 455.764,
        "Na4Fe3(PO4)2(P2O7)": 623.376, "LiNi₀.₈Mn₀.₁Co₀.₁O₂": 97.2795,
        "Na₂⁄₃Fe₁/₂Mn₁/₂O₂": 102.7161667,
    }
    for formula, expected in formulas.items():
        assert molar_mass(formula) == pytest.approx(expected, rel=1e-8)
    for invalid in ("", "XxO2", "LiFe(PO4", "Na()2", "Na2/0", "Fe0", "2Li", "CuSO4·5H2O"):
        with pytest.raises(ValueError):
            molar_mass(invalid)
    initial = _material_values(None, None) | {"formula": "LiFePO₄", "charge_reaction": "extraction"}
    assert _material(initial).molar_mass == pytest.approx(157.755)
    manual = _material(initial | {"molar_mass_mode": "manual", "formula": "NaFePO4", "molar_mass": 168.})
    assert manual.molar_mass == 168. and manual.molar_mass_mode == "manual"
    with pytest.raises(ValueError, match="Unknown element"):
        _material(initial | {"formula": "XxO2"})


def test_reference_renderers_and_transfer_whitelist():
    assert reference_text("Mg/Mg2+") == reference_text("Mg²⁺/Mg") == "Mg²⁺/Mg"
    assert reference_label("Mg²⁺/Mg") == "Mg$^{2+}$/Mg"
    assert _origin_reference("Mg²⁺/Mg") == r"Mg\+(2+)/Mg"
    custom = "Ag/AgCl (3 M KCl)"
    assert reference_text(custom) == reference_label(custom) == _origin_reference(custom) == custom
    a = Answers(mass_mg=5., no_mass=True, charge="ox", configuration="half", reference=custom,
                molar_mass_g_mol=157.755, electrons=1., area_cm2=1.13)
    assert metadata_values(a, "mass_mg") == metadata_values(a, "no_mass") == metadata_values(a, "charge") == {}
    assert metadata_values(a, "theoretical_capacity") == {"molar_mass_g_mol": 157.755, "electrons": 1.}
    assert metadata_values(a, "reference") == {"reference": custom}


def test_cell_metadata_and_dropdown_workflow(win, app, workspace, tmp_path, monkeypatch):
    controller, messages = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    a, b, c = load_cells(win, app, tmp_path, 3)
    win.resize(1024, 600)
    win.files.setCurrentRow(1)
    win._answer({"mass_mg": 3., "area_cm2": 2., "configuration": "half", "reference": "Ag/AgCl"})
    b.voltage_exclusions = frozenset({7})
    b.cycles_spec = "2"
    win.request_analysis(b)
    win.files.setCurrentRow(0)
    win._answer({"mass_mg": 2.85, "area_cm2": 1.13, "active_material": "NFSP",
                 "molar_mass_g_mol": 157.755, "electrons": 1.})
    pump(app)
    voltage = a.run.tab.e.copy()
    a.plot_appearance["profiles"] = PlotAppearance(y=AxisOptions(label="Custom potential"))
    edit = win.inspector.findChild(QLineEdit, "q_reference")
    combo = edit.parentWidget()
    assert isinstance(combo, QComboBox) and combo.count() == len(PRESETS) + 2
    index = combo.findText("Mg²⁺/Mg")
    combo.setCurrentIndex(index)
    combo.activated.emit(index)
    pump(app)
    assert a.answers.reference == "Mg2+/Mg"
    assert potential_text(a.run.tab, a.run.settings) == "Potential vs. Mg²⁺/Mg (V)"
    np.testing.assert_array_equal(a.run.tab.e, voltage)
    assert a.plot_appearance["profiles"].y.label == "Custom potential"

    errors = []
    def configure():
        dialog = QApplication.activeModalWidget()
        try:
            dialog.findChild(QCheckBox, "area_cm2").setChecked(True)
            dialog.findChild(QCheckBox, "theoretical_capacity").setChecked(True)
            dialog.findChild(QCheckBox, "active_material").setChecked(True)
            files = dialog.findChild(QListWidget)
            assert files.count() == 2
            files.item(1).setCheckState(Qt.Unchecked)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Apply).click()
        except Exception as exc:
            errors.append(exc)
            dialog.reject()

    assert win.inspector.findChild(QPushButton, "share_metadata").isEnabled()
    QTimer.singleShot(0, configure)
    win.inspector.findChild(QPushButton, "share_metadata").click()
    pump(app)
    assert not errors
    assert (a.answers.mass_mg, b.answers.mass_mg, c.answers.mass_mg) == (2.85, 3., 5.)
    assert (b.answers.area_cm2, c.answers.area_cm2) == (1.13, None)
    assert b.answers.active_material == "NFSP" and c.answers.active_material == ""
    assert b.run.settings.theoretical_capacity_mAh_g == a.run.settings.theoretical_capacity_mAh_g
    assert b.run.settings.active_mass_mg == 3. and b.run.settings.area_cm2 == 1.13
    row = next(cycle for cycle in b.run.an.cycles if cycle.complete)
    assert row.discharge_specific_mAh_g == pytest.approx(row.discharge_capacity_mAh / .003)
    discharge = next(branch for branch in b.run.an.branches if branch.branch == row.discharge_branch)
    assert discharge.areal_capacity_mAh_cm2 == pytest.approx(row.discharge_capacity_mAh / 1.13)
    assert b.voltage_exclusions == frozenset({7}) and b.cycles_spec == "2" and b.answers.reference == "Ag/AgCl"
    win.undo.undo()
    pump(app)
    assert b.answers.area_cm2 == 2. and b.answers.mass_mg == 3.
    win.undo.redo()
    pump(app)
    assert b.answers.area_cm2 == 1.13 and b.answers.mass_mg == 3.

    win.files.setCurrentRow(0)
    share = next(button for button in win.inspector.findChildren(QToolButton)
                 if button.property("share_field") == "reference")
    share.click()
    pump(app)
    assert b.answers.reference == "Mg2+/Mg" and c.answers.configuration == "full"
    win.files.setCurrentRow(1)
    edit = win.inspector.findChild(QLineEdit, "q_reference")
    edit.setText("Ag/AgCl (3 M KCl)")
    edit.editingFinished.emit()
    pump(app)

    def configure_composition():
        dialog = QApplication.activeModalWidget()
        try:
            formula = dialog.findChild(QLineEdit, "formula")
            mass = dialog.findChild(QLineEdit, "molar_mass")
            mode = dialog.findChild(QComboBox, "molar_mass_mode")
            mode.setCurrentIndex(mode.findData("automatic"))
            formula.setText("Na₃V₂(PO₄)₃")
            assert mass.isReadOnly() and float(mass.text()) == pytest.approx(455.764)
            mode.setCurrentIndex(mode.findData("manual"))
            mass.setText("440")
            formula.setText("Na₄Fe₃(PO₄)₂(P₂O₇)")
            assert not mass.isReadOnly() and mass.text() == "440"
            charge = dialog.findChild(QComboBox, "charge_reaction")
            charge.setCurrentIndex(charge.findData("extraction"))
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        except Exception as exc:
            errors.append(exc)
            dialog.reject()

    QTimer.singleShot(0, configure_composition)
    win._edit_composition(b)
    assert not errors
    assert b.composition.molar_mass == 440. and b.composition.molar_mass_mode == "manual"
    saved = tmp_path / "cell metadata.cyclara"
    assert controller.save(saved) and controller.open(saved)
    pump(app)
    restored = win.record_by_id(b.dataset_id)
    assert restored.answers.reference == "Ag/AgCl (3 M KCl)" and restored.answers.active_material == "NFSP"
    assert restored.composition == b.composition and not messages

    # An ordinary combo (including one with graphical icons) uses the same sizing as dialogs.
    dropdown = QComboBox(win)
    dropdown.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    dropdown.setFixedWidth(125)
    icon = win.windowIcon()
    for i in range(17):
        dropdown.addItem(icon, f"Option {i}" if i < 16 else "Longest reference electrode description")
    room = win.screen().availableGeometry()
    dropdown.move(win.mapFromGlobal(QPoint(room.left() + 60, room.bottom() - 75)))
    dropdown.show()
    dropdown.showPopup()
    app.processEvents()
    view = dropdown.view()
    popup = view.window()
    assert room.contains(popup.geometry())
    assert popup.geometry().bottom() < dropdown.mapToGlobal(QPoint(0, 0)).y()
    assert view.viewport().height() >= sum(view.sizeHintForRow(i) for i in range(dropdown.count()))
    assert popup.width() >= view.sizeHintForColumn(0) and not view.verticalScrollBar().isVisible()
    dropdown.hidePopup()
    dropdown.addItems([f"Extra option {i}" for i in range(50)])
    dropdown.showPopup()
    app.processEvents()
    assert room.contains(popup.geometry()) and view.verticalScrollBar().isVisible()
    dropdown.hidePopup()
    dropdown.hide()
