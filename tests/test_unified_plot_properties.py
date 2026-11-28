import json

import matplotlib.pyplot as plt
import numpy as np
from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QTreeWidget

from electrochem.palettes import custom_colors
from electrochem.studio.plot_edit import Annotation, AxisOptions, CurveOptions, PlotAppearance
from electrochem.studio.plot_properties import DataObject, axis_delta, edit_data
from electrochem.studio.project import Appearance
from electrochem.studio.reference_lines import draw_pg_annotations
from electrochem.studio.views import CapacityView, EvolutionView, VoltageView
from test_comparison import records
from test_plot_ergonomics import load_cells
from test_studio import app, pump, win


def test_group_edits_keep_mixed_styles_and_palettes_are_portable(app):
    a = CurveOptions(color="#325bc0", width=2.4)
    b = CurveOptions(line=":", width=.9)
    objects = [DataObject(f"cell/profiles/1/{side}", "Cell A", 1, side, side, style, style.model_dump())
               for side, style in zip(("charge", "discharge"), (a, b))]
    seen = {}

    def change_shape():
        dialog = QApplication.activeModalWidget()
        tree = dialog.findChild(QTreeWidget)
        seen["hierarchy"] = tree.topLevelItem(0).child(0).childCount()
        combos = dialog.findChildren(QComboBox)
        marker = next(c for c in combos if c.findData("star") >= 0)
        marker.setCurrentIndex(marker.findData("star"))
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()

    QTimer.singleShot(0, change_shape)
    assert edit_data(None, objects, (objects[0].key,)) == {
        obj.key: obj.style.model_copy(update={"symbol": "star"}) for obj in objects}
    assert seen == {"hierarchy": 2}
    choices = ("#ffaa00", "#6524ab", "#102030")
    palette = "custom:" + ",".join(choices)
    assert custom_colors(Appearance.model_validate_json(Appearance(palette=palette).model_dump_json()).palette) == choices
    axis = AxisOptions(low=2., high=8., width=1.5)
    updated = axis_delta(axis, {}, {"show_spine": False, "title_size": 16, "tick_text": "5=Formed"})
    assert updated.low == 2. and updated.high == 8. and updated.width == 1.5
    assert updated.text_style.size == 16 and updated.tick_labels == {"5.0": "Formed"}
    assert axis_delta(axis, {"low": 3., "high": 4.}, {"automatic": True}).low is None


def test_combined_plots_switch_axes_and_columns_without_analysis(win, app, tmp_path):
    rec, = load_cells(win, app, tmp_path)
    run = rec.run
    for kind, target in ((CapacityView, "efficiency"), (VoltageView, "hysteresis")):
        view = next(v for v in win.views if isinstance(v, kind))
        win.show_view(win.stack.indexOf(view))
        tr = view.flexible
        assert len(view.plots) == 1 and tr.plot.getAxis("right").isVisible()
        traces = view.plot_tools.entries(tr.plot)
        secondary = next(trace for trace in traces if trace.kind == target)
        values = secondary.y.copy()
        view.plot_tools.save(target, curves={secondary.key: CurveOptions(draw="column", color="#4d2178")})
        secondary = next(trace for trace in view.plot_tools.entries(tr.plot) if trace.kind == target)
        assert secondary.item._cyclara_bar is not None
        np.testing.assert_equal(secondary.y, values)
        tr.boxes["secondary"].setChecked(False)
        assert not tr.plot.getAxis("right").isVisible()
        tr.boxes["primary"].setChecked(False)
        tr.boxes["secondary"].setChecked(True)
        assert not tr.plot.getAxis("right").isVisible()
        assert tr.plot.getAxis("left").labelText
        assert rec.run is run


def test_guides_and_reference_lines_preserve_ranges_and_clear_on_leave(win, app, tmp_path):
    rec, = load_cells(win, app, tmp_path)
    view = win.comparison
    win.show_view(win.stack.indexOf(view))
    pump(app)
    vb = view.plot.getViewBox()
    vb.setRange(xRange=(0.01, .02), yRange=(2.7, 3.2), padding=0)
    bounds = vb.viewRange()
    tools = view.interaction
    tools.toggle("select")
    assert tools.mode == "select"
    tools.toggle("select")
    assert tools.mode is None
    tools.set_guides(True)
    tools._move(view.plot, vb.sceneBoundingRect().center())
    guides = tools._plots[view.plot.viewport()][1]
    assert all(guide.isVisible() for guide in guides) and vb.viewRange() == bounds
    tools.eventFilter(view.plot.viewport(), QEvent(QEvent.Leave))
    assert all(not guide.isVisible() for guide in guides)
    tools.clear()
    assert not tools.guides and tools.mode is None
    app_style = PlotAppearance(annotations=[Annotation(kind="vertical", x=40., text="Limit", width=2., color="#be7420")])
    changed = []
    draw_pg_annotations(view.plot, app_style, changed.append)
    line, = view.plot._cyclara_annotations
    line.setValue(.012)
    line.sigPositionChangeFinished.emit(line)
    assert changed[0][0].x == .012 and changed[0][0].color == "#be7420"
    assert vb.viewRange() == bounds
    win.resize(1024, 600)
    evolution = next(v for v in win.views if isinstance(v, EvolutionView))
    win.show_view(win.stack.indexOf(evolution))
    evolution.mode.showPopup()
    popup = evolution.mode.view().window()
    assert popup.width() >= evolution.mode.view().sizeHintForColumn(0)
    evolution.mode.hidePopup()


def test_reference_line_and_column_survive_the_publication_and_origin_spec(records, tmp_path):
    from dataclasses import replace
    from electrochem.origin_export import write_plot_package
    from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect
    from electrochem.studio.origin_options import OriginOptions

    rec = records[0]
    data = collect(records, ComparisonSettings({rec.dataset_id: Member()}, plot="hysteresis"))
    trace = data.series[0]
    line = Annotation(kind="horizontal", y=99., text="Upper bound", line=":", width=2.2, color="#8521ab")
    appearance = PlotAppearance(annotations=[line], curves={trace.key: CurveOptions(draw="column")})
    restored = PlotAppearance.model_validate_json(appearance.model_dump_json())
    figure = build_figure(replace(data, appearance=restored), "nature")
    try:
        axis = figure.axes[0]
        assert axis.get_ylim()[1] < 99.
        assert any(artist.get_color() == "#8521ab" for artist in axis.lines)
        assert len(axis.containers) == 1
        out = write_plot_package(tmp_path, (replace(data, appearance=restored),), OriginOptions())
        spec = json.loads((out / "origin_spec.json").read_text())["graphs"][0]
        assert spec["annotations"][0]["line"] == ":" and spec["annotations"][0]["y"] == 99.
        assert spec["curves"][0]["style"]["draw"] == "column"
        compile((out / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")
    finally:
        plt.close(figure)
