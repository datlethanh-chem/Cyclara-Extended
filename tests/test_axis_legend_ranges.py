"""Comparison-to-Figures range and legend regressions."""
import json
from dataclasses import replace

from matplotlib import pyplot as plt
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QLineEdit, QTreeWidget, QWidget

import plateau_cell
from electrochem.composition import Composition, ProfileAxes
from electrochem.studio.figures import _graph_bytes
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_clipboard import figure_columns
from electrochem.studio.plot_edit import AxisOptions, CurveOptions, legend_groups
from electrochem.studio.plot_properties import edit_legend_entries
from electrochem.studio.publication import Page, PageOptions, build_page, export_page
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def test_comparison_figure_axis_dialog_legend_and_project(win, app, workspace, tmp_path, monkeypatch):
    project, messages = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    cells = load_cells(win, app, tmp_path, 3)
    view = win.comparison
    win.show_view(win.stack.indexOf(view))
    for cell in cells:
        cell.composition = Composition(molar_mass=173.8, charge_reaction="extraction")
        view.settings.members[cell.dataset_id].cycles = "1:3"
    view.settings.profile_axes = ProfileAxes(mode="capacity_bottom", low=.01, high=25.)
    view.redraw()
    comparison_hidden = legend_groups(view.data())[-1][0]
    comparison_style = view.data().appearance
    view._change_appearance(legend_layout=comparison_style.legend_layout.model_copy(update={"hidden": [comparison_hidden]}))
    win._comparison_figure()
    pump(app)
    studio = win.studio
    editor = studio.editor

    def set_ranges(dialog):
        for side, low, high in (("x", .2, 15.), ("y", 2.6, 4.2), ("top", .92, .99)):
            form = dialog.findChild(QWidget, f"axis-properties-{side}")
            lower, upper = [form.findChild(QLineEdit, key) for key in ("low", "high")]
            if side == "x":
                assert float(lower.text()) == .01 and float(upper.text()) == 25.
            mode = form.findChild(QComboBox, "automatic")
            mode.setCurrentIndex(mode.findData(False))
            lower.setText(str(low))
            upper.setText(str(high))
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        return QDialog.Accepted

    with monkeypatch.context() as ui:
        ui.setattr(QDialog, "exec", set_ranges)
        editor.axis("x", 0)
    pump(app)
    panel, = studio.editable_page().panels
    assert (panel.appearance.x.low, panel.appearance.x.high) == (.2, 15.)
    assert (panel.appearance.top.low, panel.appearance.top.high) == (.92, .99)

    groups = {label: [trace.key for trace in group] for label, group in legend_groups(panel)}
    hidden_entry, hidden_curve = list(groups)[:2]

    def select_legend(dialog):
        from PySide6.QtCore import Qt
        tree = dialog.findChild(QTreeWidget)
        tree.topLevelItem(0).setCheckState(2, Qt.Unchecked)
        tree.topLevelItem(1).setCheckState(1, Qt.Unchecked)
        tree.topLevelItem(2).setCheckState(2, Qt.Unchecked)
        return QDialog.Accepted

    with monkeypatch.context() as ui:
        ui.setattr(QDialog, "exec", select_legend)
        appearance = edit_legend_entries(studio, panel.appearance, groups)
    key = groups[hidden_entry][0]
    curves = appearance.curves | {key: CurveOptions(color="#cc0088")}
    editor.apply(0, appearance.model_copy(update={"curves": curves, "x": appearance.x.model_copy(
        update={"logarithmic": True, "reversed": True})}))
    project.save_figure("Independent ranges")
    project.save_comparison("Original comparison")
    path = tmp_path / "axis-legend.cyclara"
    assert project.save(path) and project.open(path), messages
    project.open_figure("Independent ranges")
    pump(app)
    page = studio.editable_page()
    panel, = page.panels
    assert panel.appearance.legend_layout.hidden == sorted([comparison_hidden, hidden_entry, list(groups)[2]])
    saved_comparison = project.comparisons["Original comparison"].settings()
    assert saved_comparison.appearance[saved_comparison.appearance_key].legend_layout.hidden == [comparison_hidden]
    assert editor.axis_values(0, "x")["limits"] == (15., .2)
    assert editor.axis_values(0, "y")["limits"] == (2.6, 4.2)
    assert editor.axis_values(0, "x")["scale"] == "log"
    header = figure_columns(page, [0]).splitlines()[0]
    assert next(trace.legend for trace in panel.series if trace.key == key) in header
    assert not any(trace.legend in header for trace in panel.series if trace.key in groups[hidden_curve])
    assert _graph_bytes(*studio.displayed_figure, "svg").startswith(b"<?xml")

    out = tmp_path / "export"
    out.mkdir()
    export_page(page, out, "nature", ("svg",), "", (89, 76.54), PageOptions(), OriginOptions(scope="visible"))
    graph, = json.loads((out / "origin" / "origin_spec.json").read_text())["graphs"]
    assert graph["x"]["limits"] == [15., .2] and graph["x"]["scale"] == "log"
    assert graph["y"]["limits"] == [2.6, 4.2]
    assert graph["top"]["tick_limits"] == [.92, .99]
    curves = {curve["id"]: curve for curve in graph["curves"]}
    assert all(curves[trace]["legend_group"] is None for trace in groups[hidden_entry])
    assert all(trace not in curves for trace in groups[hidden_curve])
    assert (out / "figure.svg").is_file()

    # A true right-hand data axis can have a separate range, scale and direction.
    right = replace(panel, profile_axes=ProfileAxes(), secondary=None, appearance=panel.appearance.model_copy(
        update={"y": AxisOptions(low=1., high=20., logarithmic=True, reversed=True)}))
    figure = build_page(Page((panel, right), dual_ce=True), "nature")
    try:
        assert figure.axes[0].get_xlim() == figure.axes[1].get_xlim() == (15., .2)
        assert figure.axes[0].get_ylim() == (2.6, 4.2)
        assert figure.axes[1].get_ylim() == (20., 1.)
        assert figure.axes[1].get_yscale() == "log"
    finally:
        plt.close(figure)

    def reset_x(dialog):
        x = dialog.findChild(QWidget, "axis-properties-x")
        mode = x.findChild(QComboBox, "automatic")
        mode.setCurrentIndex(mode.findData(True))
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        return QDialog.Accepted

    with monkeypatch.context() as ui:
        ui.setattr(QDialog, "exec", reset_x)
        editor.axis("x", 0)
    pump(app)
    assert editor.axis_values(0, "x")["limits"] not in ((15., .2), (25., .01))
    assert editor.axis_values(0, "y")["limits"] == (2.6, 4.2)
