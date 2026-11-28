"""Walk the Comparison workflow that had been difficult to discover on Windows."""
import json

import numpy as np
from PySide6.QtCore import QItemSelectionModel, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox, QPushButton, QTabWidget
from pyqtgraph import FillBetweenItem

import plateau_cell
from electrochem import workflow
from electrochem.origin_export import write_plot_package
from electrochem.studio.model import Answers, Record
from electrochem.studio.origin_options import OriginOptions
from test_projects import workspace
from test_studio import app, pump, win


def _button(dialog, label):
    return next(button for button in dialog.findChildren(QPushButton) if button.text() == label)


def _modal(open_dialog, interact):
    completed = []

    def inspect():
        dialog = QApplication.activeModalWidget()
        try:
            interact(dialog)
            completed.append(True)
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, inspect)
    open_dialog()
    assert completed


def test_comparison_setup_from_toolbar_through_project_reopen(win, app, workspace, tmp_path, monkeypatch):
    control, errors = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 21)
    base = plateau_cell.write(tmp_path / "base.mpt").read_bytes()

    def record(index, source):
        path = tmp_path / f"cell-{index + 1}.mpt"
        path.write_bytes(source.replace(b"Comments : ", f"Comments : Cell {index + 1} ".encode(), 1))
        rec = Record(path, loaded=workflow.open_file(path),
                     answers=Answers(charge="ox", configuration="full", mass_mg=4. + index))
        rec.run_settings = rec.effective_settings()
        rec.run = workflow.analyse_file(rec.loaded, rec.run_settings)
        return rec

    cells = [record(i, base) for i in range(4)]
    assert len({rec.source_fingerprint for rec in cells}) == 4
    win.records[:] = cells
    win.rec = cells[0]
    win._refresh_files()
    view = win.comparison
    win.resize(1024, 600)
    win.show_view(win.stack.indexOf(view))
    view.basis.setCurrentIndex(view.basis.findData("specific"))

    def show(plot):
        view.plot_picker.setCurrentIndex(view.plot_picker.findData(plot))
        pump(app)

    def mode(key):
        view.rate_picker.setCurrentIndex(view.rate_picker.findData(key))
        pump(app)
        return view.data()

    def groups():
        return [trace for trace in view.data().series if trace.sd is not None]

    def select_rows(table, rows):
        table.clearSelection()
        for row in rows:
            table.selectionModel().select(table.model().index(row, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def configure_groups(dialog):
        for name, rows in (("Material A", (0, 1)), ("Material B", (2, 3))):
            def name_group(popup):
                popup.setTextValue(name)
                popup.accept()

            _modal(_button(dialog, "New…").click, name_group)
            select_rows(dialog.table, rows)
            dialog.assign.click()
            assert "2 independent" in dialog.group.currentText()
        dialog.label.setFocus()
        QTest.keyClicks(dialog.label, "B mean")
        dialog.symbol.setCurrentIndex(dialog.symbol.findData("diamond"))
        dialog.sd.setCurrentIndex(dialog.sd.findData("band"))
        dialog.opacity.setValue(33)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Save).click()

    show("capacity")
    assert view.replicate_button.isVisible()
    assert not view.rate_setup_button.isVisible()
    _modal(view._choose_curve,
           lambda dialog: assert_statistics_tab(dialog.findChild(QTabWidget)))
    assert not groups()
    _modal(view.replicate_button.click, configure_groups)
    assert len(groups()) == 4
    assert all(trace.contributors == (2,) * 21 for trace in groups())
    assert sum(isinstance(item, FillBetweenItem) for item in view.plot.items()) == 4

    show("rate")
    assert view.rate_setup_button.isVisible()
    assert len(mode("actual").series) == 8
    assert not mode("summary").series and view.rate_hint.isVisible()
    assert "Configure rate stages" in view.rate_hint.text()
    assert not mode("aligned").series and view.rate_hint.isVisible()
    mode("summary")

    labels = "C/10, C/5, C/2, 1C, 2C, 5C, C/10 recovery"

    def protocol(dialog, length, check_only=None):
        if check_only is not None:
            for row in range(dialog.datasets.count()):
                item = dialog.datasets.item(row)
                item.setCheckState(Qt.Checked if item.data(Qt.UserRole) == check_only else Qt.Unchecked)
            dialog.datasets.setCurrentRow(dialog.datasets.count() - 1)
        dialog.labels.setText(labels)
        dialog.length.setValue(length)
        _button(dialog, "Generate for checked datasets").click()
        assert dialog.table.rowCount() == 7
        assert dialog.table.item(6, 2).text() == str(7 * length)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Apply).click()
        assert len(groups()) == 4 and not view.rate_hint.isVisible()
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()

    _modal(view.rate_setup_button.click, lambda dialog: protocol(dialog, 3))
    actual = mode("actual")
    aligned = mode("aligned")
    for trace, shifted in zip(actual.series, aligned.series, strict=True):
        assert trace.x.tolist() == [point.cycle for point in shifted.rate_points] == list(range(1, 22))
        np.testing.assert_array_equal(trace.y, shifted.y)
    summary = mode("summary")
    assert len(summary.series) == 12 and all(len(trace.x) == 7 for trace in summary.series)
    assert summary.stages[0][1] == "C/10" and summary.stages[-1][1] == "C/10 recovery"
    assert sum(isinstance(item, FillBetweenItem) for item in view.plot.items()) == 4

    monkeypatch.setattr(plateau_cell, "N_CYCLES", 35)
    large = record(4, plateau_cell.write(tmp_path / "larger.mpt").read_bytes())
    win.records.append(large)
    win._refresh_files()
    view.refresh(True)
    pump(app)

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, message: warnings.append(message))

    def reject_too_long(dialog):
        dialog.labels.setText(labels)
        dialog.length.setValue(5)
        _button(dialog, "Generate for checked datasets").click()
        assert warnings and "within the available cycles" in warnings[-1]
        assert dialog.table.item(6, 2).text() == "21"

    _modal(view.rate_setup_button.click, reject_too_long)
    _modal(view.rate_setup_button.click, lambda dialog: protocol(dialog, 5, large.dataset_id))

    def assign_longer(dialog):
        dialog.group.setCurrentIndex(dialog.group.findData("Material A"))
        select_rows(dialog.table, [4])
        dialog.assign.click()
        assert "3 independent" in dialog.group.currentText()
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Save).click()

    _modal(view.replicate_button.click, assign_longer)
    aligned = mode("aligned")
    assert [len(trace.x) for trace in aligned.series] == [21] * 8 + [35] * 2

    def edit_last_stage(dialog):
        dialog.datasets.setCurrentRow(4)
        dialog.table.item(6, 2).setText("34")
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()

    _modal(view.rate_setup_button.click, edit_last_stage)
    assert view.settings.members[large.dataset_id].stages[-1].end == 34
    assert all(view.settings.members[rec.dataset_id].stages[-1].end == 21 for rec in cells)
    summary = mode("summary")
    for trace in groups():
        size = 3 if trace.group == "Material A" else 2
        assert trace.contributors == (size,) * 7
        cells_in_group = [individual.y for individual in summary.series if individual.sd is None
                          and individual.group == trace.group and individual.branch == trace.branch]
        np.testing.assert_allclose(trace.y, np.mean(cells_in_group, axis=0))
        np.testing.assert_allclose(trace.sd, np.std(cells_in_group, axis=0, ddof=1))
    detached = win.open_plot_window("comparison")
    pump(app)
    assert detached.view.settings.to_dict() == view.settings.to_dict()
    assert sum(isinstance(item, FillBetweenItem) for item in detached.view.plot.items()) == 4
    detached.close()

    view.figure.click()
    pump(app)
    publication = win.studio.editable_page().panels[0]
    assert publication.rate.mode == "summary" and publication.appearance.statistics.sd == "band"
    assert publication.appearance.statistics.opacity == .33
    package = write_plot_package(tmp_path, (publication,), OriginOptions())
    spec = json.loads((package / "origin_spec.json").read_text())
    assert spec["graphs"][0]["statistics"]["sd"] == "band"
    assert any(curve["label"].startswith("B mean") and curve["style"]["marker"] == "D"
               and "band_low" in curve for curve in spec["graphs"][0]["curves"])

    win.show_view(win.stack.indexOf(view))
    saved = view.settings.to_dict()
    path = tmp_path / "rate-workspace.cyclara"
    assert control.save(path), errors
    assert control.open(path), errors
    pump(app)
    assert view.settings.to_dict() == saved
    assert len(groups()) == 4
    assert not errors


def assert_statistics_tab(tabs):
    assert any(tabs.tabText(index) == "Statistics" for index in range(tabs.count()))
