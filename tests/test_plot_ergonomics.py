"""Panel state and multiple plot windows share the working datasets."""
import csv
from io import StringIO

import matplotlib.pyplot as plt
import numpy as np
from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QApplication

from electrochem import workflow
from electrochem.studio import views
from electrochem.studio.plot_edit import CurveOptions, legend_groups
from test_studio import app, pump, win
from test_projects import workspace
import plateau_cell


def load_cells(win, app, tmp_path, count=1):
    win.open_paths([plateau_cell.write(tmp_path / f"cell-{i}.mpt") for i in range(count)])
    pump(app)
    for row in range(count):
        win.files.setCurrentRow(row)
        win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.0})
        pump(app)
    return win.records


def test_panels_restore_and_two_plot_windows_borrow_live_results(win, app, tmp_path):
    a, b = load_cells(win, app, tmp_path, 2)
    original = win.rec.valid_run()
    win.show_view(win.stack.indexOf(win.comparison))
    win._set_panel("comparison_cells", False)
    win._set_panel("files", True)
    assert win.comparison.table.isHidden() and not win.left_panel.isHidden()
    win.act["focus_plot"].trigger()
    assert win.left_panel.isHidden() and win.inspector.isHidden() and win.comparison.tools_panel.isHidden()
    win.act["focus_plot"].trigger()
    assert not win.left_panel.isHidden() and win.comparison.table.isHidden()
    assert win.settings.value("panels/comparison_cells") == "hide"

    linked = win.open_plot_window("profiles")
    independent = win.open_plot_window("retention")
    independent.set_linked(False)
    linked.view.redraw()
    independent.view.redraw()
    assert len(win.plot_windows) == 2 and linked.isWindow() and independent.isWindow()
    assert {t.dataset_id for t in linked.view.data().series} == {b.dataset_id}
    win.set_cycles_spec("1")
    linked.refresh()
    assert {t.cycle for t in linked.view.data().series} == {1}
    assert independent.view.settings.plot == "retention" and win.rec.valid_run() is original
    independent.view.settings.members[a.dataset_id].enabled = True
    independent.view.redraw()
    assert win.rec is b
    win.close_record(a)
    independent.refresh()
    assert a.dataset_id not in independent.view.settings.members
    assert independent.view.data().series
    linked.close()
    independent.close()
    assert not win.plot_windows and win.rec is b


def test_cycle_menu_styles_native_curves_and_styles_round_trip(win, app, workspace, tmp_path):
    controller, errors = workspace
    rec, = load_cells(win, app, tmp_path)
    win.set_cycles_spec("1,2")
    win.show_view(next(i for i, view in enumerate(win.views) if isinstance(view, views.ProfilesView)))
    view = win.stack.currentWidget()
    tools = view.plot_tools
    original = rec.run
    x = int(win.strip._target_x(1))
    event = QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(x, 12), win.strip.mapToGlobal(QPoint(x, 12)))
    def choose_hide():
        menu = QApplication.activePopupWidget()
        try:
            next(action for action in menu.actions() if action.text() == "Hide cycle curves").trigger()
        finally:
            menu.close()

    QTimer.singleShot(0, choose_hide)
    win.strip.contextMenuEvent(event)
    traces = tools.entries(view.plot)
    pair = [trace for trace in traces if trace.cycle == 1]
    assert len(pair) == 2 and not any(trace.item.isVisible() for trace in pair)
    assert all(trace.item.isVisible() for trace in traces if trace.cycle == 2)
    assert rec.selected_cycles() == [1, 2] and rec.run is original

    charge = next(t for t in pair if t.branch == "charge")
    tools.store("profiles", [charge.key], CurveOptions(color="#349261", symbol="diamond", label="Edited charge"))
    assert charge.item.isVisible() and charge.item.opts["pen"].color().name() == "#349261"
    assert not next(t for t in pair if t.branch == "discharge").item.isVisible()
    tools.copy(view.plot, [charge])
    rows = list(csv.reader(StringIO(QApplication.clipboard().text()), delimiter="\t"))
    assert "cycle 1" in rows[0][0] and float(rows[1][0]) == charge.x[0]

    win.studio.show_record(rec)
    fig = workflow.figure_builders(rec.run, win.studio.options())["potential_capacity"]()
    try:
        line = next(line for line in fig.axes[0].lines if line.get_label() == "Edited charge")
        assert line.get_color() == "#349261" and line.get_marker() == "D"
    finally:
        plt.close(fig)
    path = tmp_path / "styled.cyclara"
    assert controller.save(path), errors
    assert controller.open(path), errors
    assert win.rec.plot_appearance["profiles"].curves[charge.key].color == "#349261"


def test_pair_legends_and_capacity_symbol_keys(win, app, tmp_path):
    rec, = load_cells(win, app, tmp_path)
    view = win.comparison
    win.show_view(win.stack.indexOf(view))
    view.settings.members[rec.dataset_id].cycles = "1"
    view.redraw()
    (_, pair), = legend_groups(view.data())
    assert {trace.branch for trace in pair} == {"charge", "discharge"}
    assert len({trace.style for trace in pair}) == 1
    view._legend_pending = tuple(t.key for t in pair)
    view._legend_toggle()
    view.redraw()
    assert all(not view._items[t.key].isVisible() for t in pair)
    view.settings.plot = "capacity"
    view.redraw()
    assert len(view.legend.items) == 3
    assert {view._items[t.key].opts["symbol"] for t in view.data().series} == {"o"}
    values = [(t.x.copy(), t.y.copy()) for t in view.data().series]
    view._set_visibility({t.key: False for t in view.data().series if t.branch == "charge"})
    for (x, y), trace in zip(values, view.data().series):
        np.testing.assert_array_equal(x, trace.x)
        np.testing.assert_array_equal(y, trace.y)
