"""Focused GUI checks for Capacity inspection and publication annotations."""
import json

import numpy as np
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit

import plateau_cell
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_edit import Annotation, AxisOptions, CurveOptions
from electrochem.studio.publication import PageOptions, export_page
from electrochem.studio.views import CapacityView
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def test_capacity_hover_snaps_to_visible_symbols_and_secondary_line(win, app, tmp_path, monkeypatch):
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    record, = load_cells(win, app, tmp_path)
    view = next(item for item in win.views if isinstance(item, CapacityView))
    win.show_view(win.stack.indexOf(view))
    pump(app)
    trend = view.flexible
    plot = trend.plot
    view.interaction.set_mode("inspect")
    view.interaction.set_guides(True)

    def hover(label):
        trace = next(trace for trace in view.plot_tools.entries(plot) if trace.label == label)
        x, y = trace.item.getData()
        index = np.flatnonzero(np.isfinite(y))[0]
        scene = trace.item.getViewBox().mapViewToScene(QPointF(x[index], y[index]))
        point = plot.mapFromScene(scene)
        QTest.mouseMove(plot.viewport(), point + QPoint(3, 0))
        QTest.mouseMove(plot.viewport(), point)
        text = view.readout.text()
        assert record.label in text and f"Cycle {int(x[index])}" in text
        assert "Charge capacity" in text and "Discharge capacity" in text and "Coulombic efficiency" in text
        guides = view.interaction._plots[plot.viewport()][1]
        main = plot.getViewBox().mapSceneToView(scene)
        np.testing.assert_allclose([guide.value() for guide in guides], [main.x(), main.y()])
        return trace, text

    hover("Discharge")
    ce = next(trace for trace in view.plot_tools.entries(plot) if trace.kind == "efficiency")
    view.plot_tools.save("efficiency", curves={ce.key: CurveOptions(draw="line", label="Efficiency line")})
    pump(app)
    ce, text = hover("Coulombic efficiency (%)")
    assert ce.item.getViewBox() is trend.right and ce.item.opts["symbol"] is None
    assert "Efficiency line" in text
    trend.boxes["secondary"].setChecked(False)
    pump(app)
    assert not ce.item.isVisible() or ce.item not in trend.right.addedItems
    hover("Charge")


def test_figure_annotations_apply_drag_and_survive_reopening(win, app, workspace, tmp_path, monkeypatch):
    project, messages = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 2)
    load_cells(win, app, tmp_path)
    win._comparison_figure()
    pump(app)
    studio = win.studio
    editor = studio.editor
    notes = [
        Annotation(kind="horizontal", y=3.1, color="#dd22aa", width=2.5, line=":"),
        Annotation(kind="vertical", x=1.6),
        Annotation(kind="arrow", x=.6, y=3.5, end=1.1, end_y=3.8, text="Peak arrow"),
        Annotation(kind="text", x=.5, y=2.9, text="Sample label"),
    ]
    editor.change(0, x=AxisOptions(low=.1, high=2.), y=AxisOptions(low=2.5, high=4.5),
                  legend="hidden", annotations=notes)
    pump(app)

    def dialog_fields():
        dialog = studio.findChild(QDialog, "figure-annotation")
        return dialog, dialog.findChild(QDialogButtonBox)

    editor.annotate(0, 0)
    dialog, buttons = dialog_fields()
    value = dialog.findChild(QLineEdit, "y")
    assert float(value.text()) == 3.1
    assert dialog.findChild(QLineEdit, "color").text() == "#dd22aa"
    assert float(dialog.findChild(QLineEdit, "width").text()) == 2.5
    value.setText("3.2")
    buttons.button(QDialogButtonBox.Apply).click()
    assert dialog.isVisible() and studio.editable_page().panels[0].appearance.annotations[0].y == 3.2
    pump(app)

    def drag(slot, move):
        targets = editor.targets[0][3]
        _, _, (left, bottom, right, top), style = next(
            item for item in reversed(targets) if item[:2] == ("annotation", slot))
        x, y = np.mean(style["segment"], axis=0) if "segment" in style else ((left + right) / 2, (bottom + top) / 2)
        start = QPoint(round(x * (studio.sheet.width() - 2) + 1), round((1 - y) * (studio.sheet.height() - 2) + 1))
        QTest.mousePress(studio.sheet, Qt.LeftButton, pos=start)
        QTest.mouseMove(studio.sheet, start + move)
        QTest.mouseRelease(studio.sheet, Qt.LeftButton, pos=start + move)
        pump(app)

    drag(0, QPoint(19, -20))
    changed = studio.editable_page().panels[0].appearance.annotations[0]
    assert changed.x == notes[0].x and changed.y > 3.2 and float(value.text()) == changed.y
    assert (changed.color, changed.width, changed.line) == ("#dd22aa", 2.5, ":")
    value.setText("4.1")
    buttons.button(QDialogButtonBox.Cancel).click()
    assert studio.editable_page().panels[0].appearance.annotations[0] == changed

    drag(1, QPoint(-20, 12))
    drag(2, QPoint(16, 13))
    drag(3, QPoint(14, -17))
    page = studio.editable_page()
    _, line, arrow, text = page.panels[0].appearance.annotations
    assert line.x < notes[1].x and line.y == notes[1].y
    assert arrow.x > notes[2].x and arrow.y < notes[2].y
    np.testing.assert_allclose((arrow.end - arrow.x, arrow.end_y - arrow.y), (.5, .3))
    assert text.x > notes[3].x and text.y > notes[3].y
    assert editor.axis_values(0, "x")["limits"] == (.1, 2.) and editor.axis_values(0, "y")["limits"] == (2.5, 4.5)

    project.save_figure("Annotated cycles")
    path = tmp_path / "annotations.cyclara"
    assert project.save(path) and project.open(path), messages
    project.open_figure("Annotated cycles")
    pump(app)
    reopened = studio.editable_page()
    assert reopened.panels[0].appearance.annotations == page.panels[0].appearance.annotations
    out = tmp_path / "annotation-export"
    out.mkdir()
    export_page(reopened, out, "nature", ("svg",), "", (89, 76.54), PageOptions(), OriginOptions())
    assert "Sample label" in (out / "figure.svg").read_text()
    spec = json.loads((out / "origin" / "origin_spec.json").read_text())
    horizontal, vertical, exported_arrow, _ = spec["graphs"][0]["annotations"]
    assert horizontal["y"] == changed.y and vertical["x"] == line.x
    assert len(exported_arrow["segments"]) > 1
