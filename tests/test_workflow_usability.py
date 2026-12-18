"""Focused import defaults, shared plots and left sidebar behavior."""
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import numpy as np
from PySide6.QtCore import QPointF, QTimer, Qt
from PySide6.QtTest import QTest

import plateau_cell
from electrochem import workflow
from electrochem.cycling import Settings
from electrochem.studio import project
from electrochem.studio.comparison import ComparisonSettings, Member, collect
from electrochem.studio.panels import FilesSidebar
from electrochem.studio.views import EvolutionView
from test_projects import workspace
from test_studio import DATA, app, pump, win


def test_new_import_defaults_stage_cleaning_and_saved_processing_reopens(workspace, win, app, tmp_path):
    control, messages = workspace
    control.new()
    source = plateau_cell.write(tmp_path / "reversal.mpt")
    probe = workflow.analyse_file(workflow.open_file(source), Settings(charge="ox", terminal_voltage=True))
    branch = probe.seg.pairs[0].charge
    flagged = (branch.start + branch.end) // 2
    lines = source.read_text().splitlines()
    header = int(lines[1].split(":")[1])
    measurement = lines[header + flagged].split("\t")
    measurement[plateau_cell.COLS.index("Ewe/V")] = "7.0"
    lines[header + flagged] = "\t".join(measurement)
    source.write_text("\n".join(lines) + "\n")

    win.open_paths([source])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.})
    pump(app)
    record = win.rec
    run = record.valid_run()
    assert (record.differential.method, record.differential.spacing, record.differential.points) == ("qv", "points", 100)
    assert record.differential.tolerance_mV == .1
    assert record.automatic_cleaning_enabled and not record.cleaning_auto_pending
    assert flagged in record.draft_automatic_voltage_exclusions
    assert not record.voltage_exclusions and np.isfinite(run.tab.e[flagged])

    view = win.cleaning
    win.show_view(win.stack.indexOf(view))
    pump(app)
    assert view.auto_exclude.isChecked() and view.tolerance.value() == .1 and view.apply.isEnabled()
    view.edit({flagged}, False)
    assert view.auto_exclude.isChecked() and flagged not in record.draft_voltage_exclusions
    win.undo.undo()
    assert flagged in record.draft_voltage_exclusions
    view.apply.click()
    pump(app)
    assert flagged in record.voltage_exclusions and np.isnan(record.run.tab.e[flagged])

    win.set_cycles_spec("1")
    curve = next(curve for _, curve in record.run.dqde_curves([1]) if curve.direction == "charge")
    assert len(curve.voltage_V) == 100
    study = ComparisonSettings({record.dataset_id: Member(cycles="1", branch="charge")}, plot="differential")
    plotted = collect([record], study)
    np.testing.assert_array_equal(plotted.series[0].x, curve.voltage_V)
    evolution = next(item for item in win.views if isinstance(item, EvolutionView))
    win.show_view(win.stack.indexOf(evolution))
    pump(app)
    assert any(len(trace.raw_differential) == 100 for trace in evolution.tracking.waterfall.series)

    # A project's explicit processing settings and scientific mask survive reopening.
    custom = replace(record.differential, points=73, tolerance_mV=.4)
    win.set_differential_settings(record.dataset_id, custom)
    pump(app)
    path = tmp_path / "processed.cyclara"
    applied = record.voltage_exclusions
    assert control.save(path) and control.open(path), messages
    pump(app)
    assert win.rec.differential == custom
    assert win.rec.voltage_exclusions == applied and win.rec.automatic_cleaning_enabled


def test_cleaning_zoom_draws_and_selects_every_visible_measurement(workspace, win, app):
    win.open_paths([DATA])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full"})
    pump(app)
    view = win.cleaning
    # Lower the display budget to exercise the same stride-two overview path on real public data.
    view.marker_budget = 750
    win.show_view(win.stack.indexOf(view))
    pump(app)
    x, y = view._axes()
    assert len(view.plot_rows) > view.marker_budget
    missing = np.setdiff1d(view.plot_rows, view.rendered_rows)
    row = int(missing[len(missing) // 2])
    nearby = row + 2
    view.edit({nearby}, True)
    view.table.sortByColumn(6, Qt.DescendingOrder)
    view.graph.setXRange(x[row - 5], x[row + 6], padding=0)
    pump(app)
    expected = view.plot_rows[(x[view.plot_rows] >= x[row - 5]) & (x[view.plot_rows] <= x[row + 6])]
    np.testing.assert_array_equal(np.sort(view.rendered_rows), expected)
    assert row in view.rendered_rows
    np.testing.assert_array_equal(view.markers[True].getData()[0], [x[nearby]])

    box = view.graph.getViewBox()
    view.interaction.set_mode("select")
    view._click(SimpleNamespace(scenePos=lambda: box.mapViewToScene(QPointF(x[row], y[row])),
                               button=lambda: Qt.LeftButton, modifiers=lambda: Qt.NoModifier))
    assert view.selected == {row}
    assert int(view.model.value(row, 1)) == row + 1
    selection = view.table.selectionModel().selectedRows()
    assert list(view.model.ids[index.row()] for index in selection) == [row]

    view.rectangle_tool.click()
    assert view.rectangle is not None
    # Range-triggered marker updates keep editing state and select the unsampled overview row.
    view.graph.setXRange(x[row - 3], x[row + 3], padding=0)
    pump(app)
    assert view.rectangle is not None
    view.rectangle.setPos((x[row] - .01, y[row] - .01))
    view.rectangle.setSize((.02, .02))
    view.rectangle_tool.click()
    assert row in view.selected


def test_sidebar_sections_persist_and_saved_entries_keep_their_actions(workspace, win, app):
    control, messages = workspace
    win.open_paths([DATA])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.})
    pump(app)
    record = win.rec
    control.save_comparison("Comparison A", settings=ComparisonSettings({record.dataset_id: Member()}))
    control.figures["Figure A"] = project.Figure(dataset_id=UUID(record.dataset_id), cycles=[1],
                                                appearance=project.Appearance(picked="overview_time"))
    control.changed()
    pump(app)
    sections = win.sidebar.sections
    assert sections["files"].content is win.files
    assert sections["figures"].content is win.saved_figures
    assert sections["comparisons"].content is win.saved_comparisons
    assert [win.saved_figures.item(0).text(), win.saved_comparisons.item(0).text()] == ["Figure A", "Comparison A"]
    win.sidebar.setSizes([280, 100, 160, 0])
    win.sidebar._save_sizes()
    height = win.settings.value("panels/sidebar/figures_height", type=int)
    assert height > sections["figures"].heading.height()
    QTest.mouseClick(sections["figures"].heading, Qt.LeftButton)
    assert sections["figures"].heading.arrowType() == Qt.RightArrow
    assert win.saved_figures.isHidden() and not win.saved_comparisons.isHidden()
    assert sections["figures"].maximumHeight() == sections["figures"].heading.sizeHint().height()
    from PySide6.QtWidgets import QListWidget

    sidebar = FilesSidebar(win.settings, [(key, section.heading.text(), QListWidget(), 100) for key, section in sections.items()])
    assert sidebar.sections["figures"].heading.arrowType() == Qt.RightArrow and sidebar.heights["figures"] == height
    sidebar.close()

    QTest.mouseClick(sections["figures"].heading, Qt.LeftButton)
    assert sections["figures"].heading.arrowType() == Qt.DownArrow
    actions = {}

    def inspect_menu():
        menu = app.activePopupWidget()
        actions.update({action.text(): action for action in menu.actions()})
        actions["Open"].trigger()
        menu.close()

    QTimer.singleShot(0, inspect_menu)
    control.saved_item_menu("figure", win.saved_figures.visualItemRect(win.saved_figures.item(0)).center())
    assert {"Open", "Export…", "Rename…", "Duplicate…", "Delete…"} <= actions.keys()
    assert control.active_figure == "Figure A"
    control.rename("figure", "Figure A", "Figure renamed")
    assert win.saved_figures.item(0).text() == "Figure renamed"
    control.delete("figure", "Figure renamed")
    assert win.saved_figures.count() == 0
    assert not messages
