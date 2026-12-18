"""Focused cleaning, drawing and interaction checks."""
from dataclasses import replace
from types import SimpleNamespace

import matplotlib.pyplot as plt
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QPoint, QPointF, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialogButtonBox, QDoubleSpinBox, QPushButton

import plateau_cell
from electrochem import workflow
from electrochem.cleaning import retained_voltage_points
from electrochem.cycling import Settings, cumulative_charge
from electrochem.plotting import capacity_basis
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect
from electrochem.studio.differential_controls import edit_differential
from electrochem.studio.model import DifferentialSettings
from electrochem.studio.plot_interaction import PlotInteraction
from electrochem.studio.views import ProfilesView
from test_studio import app, pump, win


def drag_rectangle(view, start, end):
    viewport = view.graph.viewport()
    QTest.mouseMove(viewport, start)
    QTest.mousePress(viewport, Qt.LeftButton, pos=start)
    QTest.qWait(30)
    QTest.mouseMove(viewport, (start + end) / 2)
    QTest.qWait(30)
    QTest.mouseMove(viewport, end)
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=end)


def test_retained_profile_preserves_real_interruptions():
    voltage = np.array([2., np.nan, 4., 5., np.nan, 7., 8.])
    # Row 1 is intentionally excluded. Row 4 was already absent in the source.
    tab = SimpleNamespace(n=len(voltage), e=voltage, paused=np.arange(len(voltage)) == 3,
                          excluded_voltage_rows=frozenset({1}))
    seg = SimpleNamespace(edges=SimpleNamespace(supported=np.ones(len(voltage) - 1, dtype=bool)))
    branch = SimpleNamespace(start=0, end=len(voltage) - 1)
    capacity = np.arange(len(voltage)) * .5
    x, y, rows = retained_voltage_points(tab, seg, capacity, branch)
    np.testing.assert_array_equal(rows, [0, 2, -1, 3, 4, 5, 6])
    np.testing.assert_array_equal(y, [2., 4., np.nan, 5., np.nan, 7., 8.])
    np.testing.assert_array_equal(x[rows >= 0], capacity[rows[rows >= 0]])

    # A real interruption remains even if its next voltage is removed.
    tab.paused[:] = False
    seg.edges.supported[0] = False
    _, y, rows = retained_voltage_points(tab, seg, capacity, branch)
    np.testing.assert_array_equal(rows[:3], [0, -1, 2])
    assert np.isnan(y[1]) and np.isnan(tab.e[1])


def test_differential_voltage_reversal_tolerance_accepts_decimals(app):
    def edit():
        dialog = app.activeModalWidget()
        try:
            method = next(box for box in dialog.findChildren(QComboBox) if box.findData("qv") >= 0)
            method.setCurrentIndex(method.findData("qv"))
            auto = next(box for box in dialog.findChildren(QCheckBox) if box.text().startswith("Review short"))
            auto.setChecked(True)
            field = next(spin for spin in dialog.findChildren(QDoubleSpinBox) if spin.minimum() == .01)
            assert field.isEnabled() and field.value() == .5
            field.setValue(.725)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, edit)
    settings = edit_differential(None, DifferentialSettings())
    assert settings.auto_clean and settings.tolerance_mV == .725


def test_automatic_cleaning_and_rectangle_preserve_manual_state(win, app, tmp_path, monkeypatch):
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 2)
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    source = plateau_cell.write(tmp_path / "noise-review.mpt")
    plain = workflow.analyse_file(workflow.open_file(source), Settings(charge="ox", terminal_voltage=True))
    charge = plain.seg.pairs[0].charge
    flagged = (charge.start + charge.end) // 2
    manual = flagged + 12
    lines = source.read_text().splitlines()
    header = int(lines[1].split(":")[1])
    fields = lines[header + flagged].split("\t")
    fields[plateau_cell.COLS.index("Ewe/V")] = "7.000000"
    lines[header + flagged] = "\t".join(fields)
    source.write_text("\n".join(lines) + "\n")
    before = source.read_bytes()

    try:
        win.open_paths([source])
        pump(app)
        win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.})
        pump(app)
        rec = win.rec
        win.set_differential_settings(rec.dataset_id, DifferentialSettings(method="qv", auto_clean=True))
        pump(app)
        run = rec.valid_run()
        assert any(p.row == flagged and p.excluded for p in run.ica_voltage_review())
        view = win.cleaning
        win.show_view(win.stack.indexOf(view))
        pump(app)
        assert not any("Compare dQ/dV" in button.text() for button in view.findChildren(QPushButton))

        assert view.auto_exclude.isChecked() and rec.draft_automatic_voltage_exclusions == {flagged}
        view.edit({manual}, True)
        assert rec.draft_voltage_exclusions == {manual, flagged}
        assert rec.draft_automatic_voltage_exclusions == {flagged}
        assert view.model.mask[manual] and view.model.mask[flagged]
        view.auto_exclude.click()
        assert rec.draft_voltage_exclusions == {manual} and not view.model.mask[flagged]
        win.undo.undo()
        assert view.auto_exclude.isChecked() and rec.draft_automatic_voltage_exclusions == {flagged}

        x, y = view._axes()
        chosen = flagged - 5
        view.graph.setXRange(x[chosen - 10], x[chosen + 10], padding=0)
        view.graph.setYRange(y[chosen] - .1, y[chosen] + .1, padding=0)
        pump(app)
        center = view.graph.mapFromScene(view.plot_box.mapViewToScene(QPointF(x[chosen], y[chosen])))
        corner, opposite = QPoint(25, -25), QPoint(-25, 25)
        view.rectangle_tool.click()
        assert view.rectangle is None and view.rectangle_tool.isChecked()
        drag_rectangle(view, center + corner, center + opposite)
        assert view.rectangle is not None
        assert chosen in view.selected and len(view.rectangle.getHandles()) == 4
        initial = view.selected.copy()
        drag_rectangle(view, center, center + QPoint(40, 0))
        assert view.selected != initial
        rect = view.rectangle
        size = tuple(rect.size())
        handle = view.graph.mapFromScene(rect.getHandles()[0].scenePos())
        drag_rectangle(view, handle, handle + QPoint(22, -15))
        assert tuple(rect.size()) != size
        assert {int(view.model.ids[index.row()]) for index in view.table.selectionModel().selectedRows()} == view.selected
        assert rec.draft_voltage_exclusions == {manual, flagged}
        view.graph.setFocus()
        QTest.keyClick(view.graph, Qt.Key_Escape)
        assert view.rectangle is None and not view.selected and not view.rectangle_tool.isChecked()
        view.rectangle_tool.click()
        next(button for button in view.findChildren(QPushButton) if button.text() == "Clear selection").click()
        assert view.rectangle is None and not view.selected and not view.rectangle_tool.isChecked()

        view.tolerance.setValue(.725)
        view.tolerance.editingFinished.emit()
        pump(app)
        assert rec.differential.tolerance_mV == .725 and rec.valid_run().interpolation.tolerance_mV == .725
        view.apply.click()
        pump(app)
        clean = rec.valid_run()
        assert rec.automatic_voltage_exclusions == {flagged}
        assert rec.voltage_exclusions == {manual, flagged}
        assert clean.interpolation.auto_clean is False and clean.ica_voltage_review() == ()
        assert clean.an.cycles[0].charge_capacity_mAh == run.an.cycles[0].charge_capacity_mAh
        assert source.read_bytes() == before

        branch = clean.seg.pairs[0].charge
        ids = np.arange(branch.start, branch.end + 1)
        retained = ~np.isin(ids, [manual, flagged])
        original_q = capacity_basis(cumulative_charge(clean.tab, clean.seg, branch, clean.settings.use_instrument_dq), clean.settings)
        expected_x, expected_y = original_q[retained], clean.tab.e[ids[retained]]
        plot = next(view for view in win.views if isinstance(view, ProfilesView))
        win.show_view(win.stack.indexOf(plot))
        pump(app)
        assert any(np.array_equal(trace.x, expected_x) and np.array_equal(trace.y, expected_y)
                   for trace in plot.plot_tools.entries(plot.plot))

        options = ComparisonSettings({rec.dataset_id: Member(cycles="1", branch="charge")}, normalization="specific")
        options.extraction_value, options.extraction_mode = (original_q[manual - branch.start], "voltage_at_capacity")
        data = collect(win.records, options)
        np.testing.assert_array_equal(data.series[0].point_numbers, ids[retained])
        assert data.extraction[0]["value"] is None
        for fig in (build_figure(data, "nature"), workflow.figure_builders(clean, workflow.ExportOptions())["potential_capacity"]()):
            try:
                assert any(np.array_equal(line.get_xdata(), expected_x) and np.array_equal(line.get_ydata(), expected_y)
                           for line in fig.axes[0].lines)
            finally:
                plt.close(fig)

        project = tmp_path / "cleaning-review.cyclara"
        assert win.project.save(project) and win.project.open(project)
        pump(app)
        restored = win.rec
        assert restored.differential.tolerance_mV == .725
        assert restored.automatic_voltage_exclusions == {flagged}
        assert restored.valid_run().interpolation.auto_clean is False
        win.show_view(win.stack.indexOf(view))
        view.auto_exclude.click()
        assert restored.draft_voltage_exclusions == {manual}
        assert restored.voltage_exclusions == {manual, flagged}  # clearing the draft waits for Apply
    finally:
        win.project.enabled = False


def test_magnetic_crosshair_uses_visible_rendered_points(app):
    plot = pg.PlotWidget()
    plot.show()
    view = plot.getViewBox()
    view.invertX(True)
    plot.setLogMode(x=True)
    plot.plot([10., 100., 1000.], [2., 4., 8.], pen="b")
    hidden = plot.plot([75.], [4.1], symbol="o")
    hidden.hide()
    excluded = plot.plot([80.], [4.], symbol="x")
    excluded._cyclara_snap = False
    view.setRange(xRange=(.5, 3.5), yRange=(0., 9.), padding=0)
    pump(app)
    interaction = PlotInteraction(plot)
    interaction.register(plot)
    interaction.set_guides(True)
    interaction._move(plot, view.mapViewToScene(QPointF(1.9, 4.)))
    guides = interaction._plots[plot.viewport()][1]
    assert all(line.isVisible() for line in guides)
    np.testing.assert_allclose([line.value() for line in guides], [2., 4.])
    interaction.eventFilter(plot.viewport(), QEvent(QEvent.Leave))
    assert all(not line.isVisible() for line in guides)
    plot.close()
