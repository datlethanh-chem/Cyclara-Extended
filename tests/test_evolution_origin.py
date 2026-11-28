import csv
import json
from dataclasses import replace

import matplotlib.pyplot as plt
import numpy as np

from electrochem import workflow
from electrochem.studio import views
from electrochem.studio.batch_export import Entry, export_batch
from electrochem.studio.comparison import ComparisonSettings, Member, collect
from electrochem.studio.native_publication import apply_overrides, single_panels
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_controls import clicked_axis, pg_axis_values
from electrochem.studio.plot_edit import PlotAppearance
from electrochem.studio.publication import Page
from electrochem.studio.waterfall import Waterfall
from test_comparison import records
from test_plot_ergonomics import load_cells
from test_studio import app, pump, win


def test_native_style_edit_keeps_the_original_artists_and_secondary_axis(records):
    rec = records[0]
    run = rec.valid_run()
    opts = workflow.ExportOptions(studio_plot_record=rec)
    kind = "capacity_efficiency"
    base = single_panels(run, opts, kind)
    cap, _ = base.panels
    edit = cap.appearance.model_copy(update={"title": "Cycle stability", "x": cap.appearance.x.model_copy(
        update={"show_major": False})})
    page = replace(base, panels=(replace(cap, appearance=edit), base.panels[1]))
    fig = workflow.figure_builders(run, opts)[kind]()
    try:
        ax, ce = fig.axes
        snapshot = [((line.get_color(), line.get_linestyle(), line.get_marker(), line.get_linewidth()), line.get_ydata().copy())
                    for axis in fig.axes for line in axis.lines]
        limits = ax.get_xlim(), ax.get_ylim(), ce.get_ylim()
        legend = ax.get_legend()
        apply_overrides(fig, base, page)
        fig.canvas.draw()
        assert fig.axes == [ax, ce] and ax.get_title() == "Cycle stability"
        assert ax.get_legend() is legend and limits == (ax.get_xlim(), ax.get_ylim(), ce.get_ylim())
        assert not ax.xaxis.majorTicks[0].tick1line.get_visible()
        for line, (style, data) in zip([line for axis in fig.axes for line in axis.lines], snapshot):
            assert (line.get_color(), line.get_linestyle(), line.get_marker(), line.get_linewidth()) == style
            np.testing.assert_array_equal(line.get_ydata(), data)
    finally:
        plt.close(fig)
    no_ce = workflow.figure_builders(run, replace(opts, show_ce=False))[kind]()
    try:
        assert len(no_ce.axes) == 1
        assert [label.get_text() for label in no_ce.axes[0].get_legend().get_texts()] == ["Charge", "Discharge"]
    finally:
        plt.close(no_ce)


def test_waterfall_detached_and_figures_share_branch_spacing_and_values(win, app, tmp_path):
    rec, = load_cells(win, app, tmp_path)
    win.set_cycles_spec("1,2,3")
    view = next(view for view in win.views if isinstance(view, views.EvolutionView))
    assert "Timeline" not in {button.text() for button in win.view_buttons.buttons()}
    win.resize(1024, 600)
    win.show_view(win.stack.indexOf(view))
    view.mode.setCurrentIndex(view.mode.findData("waterfall"))
    view.direction.setCurrentIndex(view.direction.findData("discharge"))
    view.auto_spacing.setChecked(False)
    view.spacing.setValue(.2)
    view.orientation.setCurrentIndex(1)
    view.reverse_stack.setChecked(True)
    pump(app)
    expected = collect((rec,), view.waterfall_settings())
    pop = win.open_plot_window()
    pop.view.redraw()
    assert [trace.cycle for trace in expected.series] == [3, 2, 1]
    assert [(trace.branch, trace.offset) for trace in pop.view.data().series] == [("discharge", 0), ("discharge", .2), ("discharge", .4)]
    assert pop.view.data().waterfall == expected.waterfall
    for source, detached in zip(expected.series, pop.view.data().series):
        np.testing.assert_array_equal(detached.x, np.abs(source.raw_differential) + source.offset)
    inside = pop.view.plot.getViewBox().sceneBoundingRect().center()
    assert clicked_axis(pop.view.plot, inside) is None
    current = PlotAppearance().x
    values = pg_axis_values(pop.view.plot, "x", current)
    assert values["low"] < values["high"] and values["title_size"] > 0 and values["tick_size"] > 0
    assert current.low is None
    win.open_native_publication("waterfall")
    assert win.studio.comparison.waterfall == expected.waterfall
    assert [trace.key for trace in win.studio.editable_page().panels[0].series] == [trace.key for trace in expected.series]
    assert win.studio.processing_btn.isVisible() and win.studio.ce.isHidden() and win.studio.profile_axes_button.isHidden()
    pop.close()


def test_batch_origin_data_mode_and_waterfall_worksheet(records, tmp_path):
    a = records[0]
    settings = ComparisonSettings({a.dataset_id: Member(cycles="1,2")}, plot="waterfall",
                                  waterfall=Waterfall(branch="discharge", spacing=.3, reverse=True))
    data = collect(records, settings)
    (tmp_path / "Waterfall").mkdir()
    entry = Entry("Waterfall", Page((data,)), "nature")
    selection = OriginOptions(graphs=False, scope="individual", curve_ids=frozenset({data.series[-1].key}))
    complete, errors = export_batch([entry, entry], tmp_path, (), selection)
    assert not errors
    assert [p.name for p in complete] == ["Waterfall-2", "Waterfall-3"]
    folder = complete[0] / "origin"
    spec = json.loads((folder / "origin_spec.json").read_text())
    graph, = spec["graphs"]
    curve, = graph["curves"]
    assert graph["waterfall"]["spacing"] == .3 and not graph["make_graph"]
    assert curve["branch"] == "discharge" and curve["offset"] == .3
    assert graph["designations"][:3] == "xyn"
    with (folder / graph["worksheet"]).open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    trace = data.series[-1]
    first = next(i for i, v in enumerate(trace.raw_differential) if np.isfinite(v))
    assert float(rows[first + 3][curve["raw"]]) == trace.raw_differential[first]
    assert float(rows[first + 3][curve["y"]]) == trace.y[first]
    compile((folder / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")
