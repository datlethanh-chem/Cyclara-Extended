"""Non-destructive plot editing across the comparison, project and export paths."""
import csv
import json

import numpy as np

from test_studio import app, pump, win
import plateau_cell
from PySide6.QtCore import Qt
from electrochem.studio.comparison import build_figure, write_csv
from electrochem.studio.plot_edit import Annotation, AxisOptions, CurveOptions, PlotAppearance


def test_plot_edits_preserve_science_and_round_trip_through_project(win, app, tmp_path):
    project = win.project
    try:
        paths = [plateau_cell.write(tmp_path / f"cell-{i}.mpt") for i in (1, 2)]
        originals = [path.read_bytes() for path in paths]
        win.open_paths(paths)
        pump(app)
        for row in range(2):
            win.files.setCurrentRow(row)
            win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.0})
        pump(app)
        a, b = win.records
        runs = [a.run, b.run]
        view = win.comparison
        win.show_view(win.stack.indexOf(view))
        app.processEvents()
        trace = view.data().series[0]
        key = (trace.dataset_id, trace.point_id(5))
        assert key[0] == a.dataset_id and key[1].startswith("row:")
        view.selection.add(key)
        view.mask_selected(True)
        app.processEvents()
        assert key[1] in a.plot_masks and not b.plot_masks
        assert np.isnan(view.data().series[0].plotted_y[5])
        assert np.isfinite(view.data().series[0].y[5])
        assert [a.run, b.run] == runs
        win.undo.undo()
        assert not a.plot_masks
        win.undo.redo()
        assert a.plot_masks == {key[1]}
        view.selection.add(key)
        view.mask_selected(False)
        assert not a.plot_masks
        win.undo.undo()
        assert a.plot_masks == {key[1]}

        class Click:
            def __init__(self, double=False):
                self._double = double

            def accept(self):
                pass

            def button(self):
                return Qt.LeftButton

            def double(self):
                return self._double

        sample, label = view.legend.items[0]
        label.mouseClickEvent(Click())
        view._legend_timer.stop()
        view._legend_toggle()
        view.redraw()
        assert not view._items[trace.key].isVisible()
        assert all(entry.opacity() < 0.5 for entry in view.legend.items[0])
        view.legend.items[0][0].mouseClickEvent(Click(double=True))
        view.redraw()
        assert [item.isVisible() for item in view._items.values()].count(True) == 1
        view.legend.items[0][0].mouseClickEvent(Click(double=True))
        view.redraw()
        assert all(item.isVisible() for item in view._items.values())

        style = CurveOptions(color="#005577", line="--", width=2.5, symbol="diamond",
                             every=3, opacity=0.6, filled=False, edge_color="#222222",
                             edge_width=1.8, label="Edited charge")
        appearance = PlotAppearance(x=AxisOptions(label="Capacity, custom label", low=0.01, high=1.1,
                                                   interval=0.2, minor=True, minor_interval=0.1, precision=2, width=1.5),
                                    y=AxisOptions(low=2.0, high=4.3), legend="upper right", title="Cycle one",
                                    background="#fafafa", font_size=9, grid=False, legend_font_size=11,
                                    frame="left-bottom", curves={trace.key: style},
                                    annotations=[Annotation(kind="vertical", x=0.3)], show_excluded=True)
        view.settings.appearance["profiles"] = appearance
        view.redraw()
        assert view.plot.getAxis("bottom").tick_precision == 2
        np.testing.assert_allclose(view.plot.viewRange()[0], (0.01, 1.1))
        data = view.data()
        chart = build_figure(data, "nature")
        try:
            axis = chart.axes[0]
            line = axis.lines[0]
            assert (line.get_color(), line.get_linestyle(), line.get_linewidth()) == ("#005577", "--", 2.5)
            assert (line.get_marker(), line.get_markevery(), line.get_alpha()) == ("D", 3, 0.6)
            assert line.get_markeredgecolor() == "#222222" and line.get_markeredgewidth() == 1.8
            assert not axis.spines["top"].get_visible()
            assert axis.get_legend().get_texts()[0].get_fontsize() == 11
            assert np.isnan(line.get_ydata()[5]) and axis.get_xlabel() == appearance.x.label
        finally:
            from matplotlib import pyplot as plt
            plt.close(chart)

        filtered, original = tmp_path / "filtered.csv", tmp_path / "original.csv"
        write_csv(filtered, data)
        write_csv(original, data, original=True)
        with filtered.open(encoding="utf-8") as f, original.open(encoding="utf-8") as o:
            masked = next(row for row in csv.DictReader(f) if row["point_id"] == key[1] and row["dataset_id"] == key[0])
            untouched = next(row for row in csv.DictReader(o) if row["point_id"] == key[1] and row["dataset_id"] == key[0])
        assert masked["y"] == "" and masked["excluded"] == "True" and untouched["y"]
        out = tmp_path / "export"
        out.mkdir()
        win._comparison_export_job(data, out, "nature", ("svg", "pdf", "png"))
        assert (out / "comparison_original.csv").is_file()
        assert all((out / f"comparison.{ext}").stat().st_size for ext in ("svg", "pdf", "png"))
        meta = json.loads((out / "comparison_plot_settings.json").read_text())
        assert meta["plot_only_exclusions"][trace.key] == [key[1]]
        assert meta["appearance"]["curves"][trace.key]["color"] == "#005577"

        project.save_comparison("Styled")
        win._comparison_figure()
        project.save_figure("Edited figure")
        assert project.figures["Edited figure"].comparison.appearance["profiles"] == appearance
        project.new_comparison()
        assert view.data().appearance == PlotAppearance()
        assert project.figures["Edited figure"].comparison.appearance["profiles"] == appearance
        archive = tmp_path / "styled.cyclara"
        assert project.save(archive)
        assert [path.read_bytes() for path in paths] == originals
        assert [a.run, b.run] == runs
        for path in paths:
            path.unlink()
        assert project.open(archive)
        project.open_comparison("Styled")
        view.redraw()
        assert view.data().appearance == appearance
        assert np.isnan(view.data().series[0].plotted_y[5])
        assert not win.records[1].plot_masks
    finally:
        project.enabled = False
        if project.staging:
            project.staging.cleanup()
