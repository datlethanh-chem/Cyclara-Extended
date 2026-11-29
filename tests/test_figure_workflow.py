"""Figures and Comparison use the saved plot state in the ordinary Qt workflow."""
import csv
from dataclasses import replace
from io import StringIO

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

import plateau_cell
from electrochem.studio import theme
from electrochem.studio.comparison import ComparisonData, Series
from electrochem.studio.plot_edit import CurveOptions, PlotAppearance, StatisticsStyle
from electrochem.studio.publication import GridOptions, Page
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def test_figure_exports_clipboard_and_comparison_save(win, app, workspace, tmp_path, monkeypatch):
    project, messages = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    rec, = load_cells(win, app, tmp_path)
    win.resize(1024, 600)
    comparison = win.comparison
    win.show_view(win.stack.indexOf(comparison))
    settings = comparison.settings
    member = settings.members[rec.dataset_id]
    member.cycles, member.branch, member.group = "2", "charge", "Material A"
    settings.replicate_statistics = True
    settings.appearance["profiles"] = PlotAppearance(title="Saved view")
    expected = settings.to_dict()
    names = iter(("From toolbar", "From menu"))
    monkeypatch.setattr(project, "_name", lambda *_: next(names))
    assert comparison.save_button.accessibleName() == "Save comparison…"
    assert comparison.save_button.isVisible()
    comparison.save_button.click()
    menu = comparison.more_button.menu()
    menu.aboutToShow.emit()
    actions = {action.text(): action for action in menu.actions()}
    assert {"Plot appearance", "Copy data", "Selection and display exclusions", "Reference lines",
            "View and navigation", "Export"} <= {name for name, action in actions.items() if action.menu()}
    actions["Save comparison…"].trigger()
    assert actions["Create publication figure…"].isEnabled()
    appearance_actions = {action.text(): action for action in actions["Plot appearance"].menu().actions()}
    assert not appearance_actions["dQ/dV processing…"].isVisible()
    assert appearance_actions["Profile horizontal axes…"].isVisible()
    assert project.comparisons["From toolbar"].settings().to_dict() == expected
    assert project.comparisons["From menu"].settings().to_dict() == expected
    symbols = [theme.icon(name, size=16).pixmap(16, 16).toImage() for name in
               ("fit", "figure", "focus", "save", "copy", "export", "detach")]
    assert all(first != second for i, first in enumerate(symbols) for second in symbols[i+1:])

    studio = win.studio
    win.show_view(win.stack.indexOf(studio))
    studio.show_record(rec)
    items = [studio.list.item(i) for i in range(studio.list.count())]
    for item in items:
        if item.flags() & Qt.ItemIsUserCheckable:
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) == "dqde" else Qt.Unchecked)
    studio._pick(next(i for i, item in enumerate(items) if item.data(Qt.UserRole) == "capacity_efficiency"))
    pump(app)
    assert studio.preview_name == "capacity_efficiency"
    exports = []
    studio.exportRequested.disconnect(win.export)
    studio.exportRequested.connect(exports.append)
    studio.export_current_btn.click()
    plot_menu = studio.editor.menu(0)
    entries = {action.text(): action for action in plot_menu.actions()}
    entries["Export selected…"].trigger()
    assert [opts.plots for opts in exports] == [{"capacity_efficiency"}, {"dqde"}]
    next(item for item in items if item.data(Qt.UserRole) == "dqde").setCheckState(Qt.Unchecked)
    assert not studio.export_btn.isEnabled()
    assert studio.export_current_btn.isEnabled() and studio.options().plots == set()
    entries["Copy visible curves as XY columns"].trigger()
    native_headers = QApplication.clipboard().text().splitlines()[0]
    assert "Capacity" in native_headers and "Coulombic efficiency" in native_headers

    mean = Series("mean-id", "Group A", "#005599", "", "", None, "charge", np.array([1, 2]),
                  np.array([5., 7.]), plot="capacity", point_numbers=np.array([1, 2]),
                  excluded=np.array([False, False]), sd=np.array([.5, np.nan]), contributors=(2, 1))
    hidden = replace(mean, dataset_id="individual-id", label="Hidden replicate", sd=None, contributors=())
    stat_style = PlotAppearance(statistics=StatisticsStyle(individuals=False),
                               curves={mean.key: CurveOptions(label="Material A mean · charge")})
    first = ComparisonData("capacity", "Cycle", "", "Capacity", "mAh/g", (mean, hidden),
                           appearance=stat_style)
    voltage = replace(hidden, dataset_id="profile-id", label="Measured cell", cycle=2, x=np.array([.1, .2]),
                      y=np.array([3.2, 3.4]), excluded=np.array([False, True]), plot="profiles")
    second = ComparisonData("profiles", "Capacity", "mAh", "Potential", "V", (voltage,))
    studio.show_grid(Page((first, second), ("Statistics", "Profile"), GridOptions(rows=1, columns=2)))
    pump(app)
    assert studio.preview_page is not None
    # A recalculation can replace the source while the previous pixels remain on the screen.
    studio.grid_page = replace(studio.grid_page, panels=(replace(first, series=()), second))
    plot_menu = studio.editor.menu(0)
    entries = {action.text(): action for action in plot_menu.actions()}
    entries["Copy visible curves as XY columns"].trigger()
    copied = QApplication.clipboard().text()
    rows = list(csv.reader(StringIO(copied), delimiter="\t"))
    assert "Material A mean · charge" in rows[0][0] and "Sample SD (mAh/g)" in rows[0][2]
    assert rows[1:] == [["1", "5", "0.5", "2"], ["2", "7", "", "1"]]
    assert "Hidden replicate" not in copied and "Measured cell" not in copied
    entries["Copy all panels as XY columns"].trigger()
    rows = list(csv.reader(StringIO(QApplication.clipboard().text()), delimiter="\t"))
    assert "Measured cell" in rows[0][4] and "Potential (V)" in rows[0][5]
    assert rows[2][5] == ""
    assert not messages
