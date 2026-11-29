"""Grouped curve appearance is portable independently of the measured values."""
import json

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import to_rgba
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QInputDialog, QLineEdit, QPushButton, QTreeWidget

from electrochem.origin_export import write_plot_package
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure
from electrochem.studio.group_properties import GroupProperties
from electrochem.studio.line_styles import LINES, custom_dash, dash_pattern, mpl_key, origin_line, qt_key
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_controls import LineStylePicker
from electrochem.studio.plot_edit import Annotation, CurveOptions
from electrochem.studio.publication import click_targets
import plateau_cell
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def test_group_editor_assignments_persistence_and_dash_exports(win, app, workspace, tmp_path, monkeypatch):
    controller, errors = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    rec, = load_cells(win, app, tmp_path)
    original_run = rec.valid_run()
    view = win.comparison
    win.show_view(win.stack.indexOf(view))
    view.set_settings(ComparisonSettings({rec.dataset_id: Member(cycles="1:3")}, plot="profiles"))
    before = view.data()
    assert len(before.series) == 6
    kept = before.series[0].key
    view._change_appearance(curves={kept: CurveOptions(width=2.75, line="sparse-dot")})
    assert len({entry[1] for key, entry in LINES.items() if key not in {"-", "none"}}) == len(LINES) - 2
    key = custom_dash("9, 2, 1, 2, 1, 2")
    failures = []

    def in_dialog(fn):
        def go():
            widget = QApplication.activeModalWidget()
            try:
                fn(widget)
            except Exception as exc:
                failures.append(exc)
                if widget is not None:
                    widget.close()
        QTimer.singleShot(0, go)

    def accept(dialog):
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()

    def edit_group(dialog):
        tree = dialog.findChild(QTreeWidget)
        root = tree.topLevelItem(0)
        editor = dialog.findChild(GroupProperties)
        editor.create(editor.keys(root))
        group = editor.current()
        assert group is not None and group.name == "Publication series"
        assert group.members == [trace.key for trace in before.series]
        assert editor.nodes[0].isExpanded()
        editor.controls["color"][0].setCurrentText("Palette")
        editor.apply.click()
        editor.controls["line"][0].setCurrentText("Incremental")
        editor.controls["symbol"][0].setCurrentText("Incremental")
        editor.controls["filled"][0].setCurrentText("By branch")
        editor.controls["opacity"][0].setCurrentText("Incremental")
        editor.update_group(rules={"line": [key, "long-short"], "symbol": ["diamond", "square"],
                                   "opacity": [.55, 1.]})
        # Put cycle 3 first. Both branches of cycle 3 still share each sequence slot.
        for _ in range(4):
            editor.move(group.id, group.members[4], -1)
        accept(dialog)

    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Publication series", True))
    in_dialog(edit_group)
    view._edit_curve(*before.series)
    if failures:
        raise failures[0]
    pump(app)
    data = view.data()
    group, = data.appearance.graphical_groups
    assert group.members[0] == before.series[4].key
    assert data.appearance.curves[kept].width == 2.75
    by_dataset = group.model_copy(update={"increment_by": "dataset"}).assigned_styles()
    assert len({style["color"] for style in by_dataset.values()}) == 1
    independent = group.model_copy(update={"increment_by": "curve", "link_branches": False}).assigned_styles()
    assert independent[before.series[0].key]["color"] != independent[before.series[1].key]["color"]
    for cycle in (1, 2, 3):
        charge, discharge = [trace for trace in data.series if trace.cycle == cycle]
        a, b = (data.appearance.curves[trace.key] for trace in (charge, discharge))
        assert (a.color, a.line, a.symbol, a.opacity) == (b.color, b.line, b.symbol, b.opacity)
        assert (a.filled, b.filled) == (False, True)
        assert qt_key(view._items[charge.key].opts["pen"]) == a.line
    assert data.appearance.curves[before.series[4].key].line == key

    def override_one(dialog):
        link = next(button for button in dialog.findChildren(QPushButton)
                    if button.text() == "Link charge/discharge for selected cycles")
        link.setChecked(False)
        picker = dialog.findChild(LineStylePicker)
        assert picker.value() == "long-short"
        def edit_dash(dash_dialog):
            dash_dialog.findChild(QLineEdit).setText("3, 1, 2, 4")
            accept(dash_dialog)
        in_dialog(edit_dash)
        picker.edit_pattern()
        assert picker.value() == "custom:3,1,2,4"
        accept(dialog)

    in_dialog(override_one)
    view._edit_curve(data.series[0])
    if failures:
        raise failures[0]
    override = "custom:3,1,2,4"
    view._set_visibility({kept: False})
    view._set_visibility({kept: True})
    data = view.data()
    assert data.appearance.curves[kept].line == override
    group, = data.appearance.graphical_groups
    assert "line" in group.overrides[kept] and "line" not in group.assigned_styles()[kept]
    assert rec.valid_run() is original_run
    for original, styled in zip(before.series, data.series, strict=True):
        np.testing.assert_array_equal(original.y, styled.y)
    view._change_appearance(annotations=[Annotation(kind="vertical", x=.1, line="short-dash-dot")])
    data = view.data()

    win._comparison_figure()
    page = win.studio.editable_page()
    assert page.panels[0].appearance.graphical_groups == data.appearance.graphical_groups
    assert page.panels[0].appearance.curves == data.appearance.curves
    fig = build_figure(page.panels[0], "nature")
    try:
        artists = {line.get_gid(): line for line in fig.axes[0].lines}
        first = artists[kept]
        assert mpl_key(first) == override
        assert first._unscaled_dash_pattern[1] == dash_pattern(override)
        assert to_rgba(first.get_markerfacecolor())[3] == 0
        assert mpl_key(artists["annotation:0"]) == "short-dash-dot"
        effective = [target[4] for target in click_targets(fig)]
        for extension in ("pdf", "svg", "png"):
            path = tmp_path / f"styles.{extension}"
            fig.savefig(path, dpi=80)
            assert path.stat().st_size > 200
        folder = write_plot_package(tmp_path, (data,), OriginOptions(), axes=effective)
        graph, = json.loads((folder / "origin_spec.json").read_text())["graphs"]
        style = next(curve["style"] for curve in graph["curves"] if curve["id"] == kept)
        assert style["line"] == override and style["origin_line"] == origin_line(override)
        assert style["filled"] is False and style["width"] == 2.75
        labtalk = (folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig")
        assert f"-d {origin_line(key)};" in labtalk and "-kf 1;" in labtalk and "-kf 0;" in labtalk
        assert "transparency=45;" in labtalk and "draw -n cyNote0 -a 2 -d 7" in labtalk
        compile((folder / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")
    finally:
        plt.close(fig)
    path = tmp_path / "groups.cyclara"
    assert controller.save(path) and controller.open(path)
    pump(app)
    assert not errors
    assert view.data().appearance.graphical_groups == data.appearance.graphical_groups
    assert view.data().appearance.curves == data.appearance.curves
