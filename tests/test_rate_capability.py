"""Focused rate-stage, uncertainty and Phase 6.4 Studio checks."""
import csv
import json

import matplotlib.pyplot as plt
import numpy as np
import pytest
from PySide6.QtWidgets import QToolButton

import plateau_cell
from electrochem import workflow
from electrochem.origin_export import write_plot_package
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect, write_csv
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.plot_edit import PlotAppearance, StatisticsStyle
from electrochem.studio.project import Study
from electrochem.studio.quantitative import RateStage
from electrochem.studio.rate_plot import RateOptions, band_sections
from test_comparison import records as cycling_records
from test_studio import app, pump, win


@pytest.fixture
def protocols(tmp_path, monkeypatch):
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 15)
    a, b = cycling_records.__wrapped__(tmp_path)
    b.path.write_bytes(b.path.read_bytes().replace(b"Comments : ", b"Comments : Independent B: ", 1))
    b.loaded = workflow.open_file(b.path)
    b.run = workflow.analyse_file(b.loaded, b.run_settings)
    options = ComparisonSettings(plot="rate", normalization="specific", replicate_statistics=True)
    for rec, count in ((a, 3), (b, 5)):
        options.members[rec.dataset_id] = Member(group="Material", stages=[
            RateStage(start=i * count + 1, end=(i + 1) * count, label=label, match_id=key)
            for i, (key, label) in enumerate((("initial", "C/10"), ("fast", "2C"), ("recovery", "C/10")))])
    return (a, b), options


def test_alignment_recovery_and_per_cell_stage_statistics(protocols, tmp_path):
    recs, options = protocols
    actual = collect(recs, options)
    options.rate = RateOptions(mode="aligned")
    aligned = collect(recs, options)
    assert [(stage.start, stage.label) for stage, _ in aligned.stages] == [(1, "C/10"), (2, "2C"), (3, "C/10")]
    for measured, shown, count in zip(actual.series, aligned.series, (3, 3, 5, 5)):
        assert len(shown.x) == 3 * count
        points = shown.rate_points
        np.testing.assert_array_equal([point.cycle for point in points], measured.x[:3 * count])
        np.testing.assert_array_equal(shown.y, measured.y[:3 * count])
        assert [points[i * count].stage_id for i in range(3)] == ["initial", "fast", "recovery"]
        np.testing.assert_allclose(shown.x[:count], .5 + (np.arange(count) + .5) / count)
    assert aligned.series[0].rate_points[0].cycle == 1 and aligned.series[2].rate_points[5].cycle == 6

    options.rate = RateOptions(mode="summary")
    options.appearance["rate"] = PlotAppearance(statistics=StatisticsStyle(mean=False, sd="band", boundaries=True))
    summary = collect(recs, options)
    a, _, b, _, mean, _ = summary.series
    assert all(trace.branch == "charge" for trace in (a, b, mean))
    np.testing.assert_allclose(mean.y, (a.y + b.y) / 2)
    np.testing.assert_allclose(mean.sd, abs(a.y - b.y) / np.sqrt(2))
    assert mean.contributors == (2, 2, 2)
    fig = build_figure(summary, "nature")
    try:
        assert len(fig.axes[0].collections) == 2
        assert all(line.get_gid() != mean.key for line in fig.axes[0].lines)
        assert summary.series[4].rate_points[2].stage_id == "recovery"
    finally:
        plt.close(fig)
    write_csv(tmp_path / "aligned.csv", aligned)
    with (tmp_path / "aligned.csv").open(encoding="utf-8") as f:
        row = next(csv.DictReader(f))
    assert row["cycle"] == "1" and row["rate_stage_id"] == "initial" and float(row["x"]) == float(row["aligned_position"])
    origin = write_plot_package(tmp_path, (summary,), OriginOptions())
    spec = json.loads((origin / "origin_spec.json").read_text())
    assert spec["graphs"][0]["rate"]["mode"] == "summary"
    assert spec["graphs"][0]["curves"][-1]["band_low"] > spec["graphs"][0]["curves"][-1]["n"]
    compile((origin / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")
    assert Study.model_validate(options.to_dict()).settings() == options


def test_statistical_gaps_and_unmatched_rate_stages(protocols):
    (a, b), options = protocols
    missing = options.members[b.dataset_id].stages
    missing[1] = missing[1].model_copy(update={"label": "3C"})
    options.rate = RateOptions(mode="summary", metric="final")
    data = collect((a, b), options)
    assert any("incompatible rate" in warning for warning in data.warnings)
    trace = next(trace for trace in data.series if trace.sd is not None)
    assert trace.contributors == (2, 1, 2)
    assert np.isnan(trace.sd[1])
    assert band_sections(trace, trace.x, trace.y - trace.sd, trace.y + trace.sd) == ()
    assert all(row["end_cycle"] in (3, 6, 9) for row in data.stage_summary if row["dataset_id"] == a.dataset_id)


def test_rate_gui_selects_stage_mode_and_sends_it_to_figures(win, app, protocols):
    recs, options = protocols
    win.records[:] = recs
    win.rec = recs[0]
    win._refresh_files()
    win.comparison.set_settings(options)
    win.resize(1024, 600)
    win.show_view(win.stack.indexOf(win.comparison))
    win.comparison.rate_picker.setCurrentIndex(win.comparison.rate_picker.findData("aligned"))
    pump(app)
    assert win.comparison.rate_picker.isVisible()
    assert isinstance(win.comparison.note, QToolButton)
    assert win.comparison.data().rate.mode == "aligned"
    win._comparison_figure()
    pump(app)
    assert win.studio.editable_page().panels[0].rate.mode == "aligned"

    from pyqtgraph import FillBetweenItem

    win.show_view(win.stack.indexOf(win.comparison))
    win.comparison.rate_picker.setCurrentIndex(win.comparison.rate_picker.findData("summary"))
    win.comparison._change_appearance(statistics=StatisticsStyle(mean=False, sd="band"))
    pump(app)
    assert sum(isinstance(item, FillBetweenItem) for item in win.comparison.plot.items()) == 2
    assert all(not win.comparison._items[trace.key].isVisible()
               for trace in win.comparison.data().series if trace.sd is not None)


def test_compact_properties_preview_keeps_unrelated_values(app):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QLineEdit, QListWidget, QTabWidget

    from electrochem.studio.plot_edit import AxisOptions, CurveOptions
    from electrochem.studio.plot_properties import DataObject, edit_appearance, edit_axes, edit_data

    seen = {}

    def exercise(key, interaction):
        dialog = QApplication.activeModalWidget()
        buttons = dialog.findChild(QDialogButtonBox)
        try:
            interaction(dialog)
            buttons.button(QDialogButtonBox.Apply).click()
            seen[key] = dialog.isVisible()
        finally:
            buttons.button(QDialogButtonBox.Cancel).click()

    def change_label(dialog):
        assert dialog.findChild(QListWidget).count() == 2
        tabs = dialog.findChild(QTabWidget)
        assert {tabs.tabText(i) for i in range(tabs.count())} >= {"Scale", "Tick labels", "Title"}
        next(entry for entry in dialog.findChildren(QLineEdit) if entry.text() == "Voltage (V)").setText("Potential (V)")

    horizontal = AxisOptions(low=1, high=3, width=1.25)
    updates = []
    QTimer.singleShot(0, lambda: exercise("axis", change_label))
    edit_axes(None, {"x": horizontal, "y": AxisOptions()}, {"x": {"label": "Voltage (V)"}}, preview=updates.append)
    assert updates == [{"x": horizontal.model_copy(update={"label": "Potential (V)"})}]

    def change_title(dialog):
        next(entry for entry in dialog.findChildren(QLineEdit) if entry.text() == "Previous title").setText("New title")

    appearance = PlotAppearance(title="Previous title", background="#eeeeee", x=horizontal)
    updates = []
    QTimer.singleShot(0, lambda: exercise("appearance", change_title))
    edit_appearance(None, appearance, preview=updates.append)
    assert updates == [appearance.model_copy(update={"title": "New title"})]

    def choose_band(dialog):
        selector = next(box for box in dialog.findChildren(QComboBox) if box.findData("band") >= 0)
        selector.setCurrentIndex(selector.findData("band"))

    style = CurveOptions(color="#335599")
    obj = DataObject("cell/charge", "Cell", None, "charge", "Charge", style, style.model_dump())
    changes = []
    QTimer.singleShot(0, lambda: exercise("data", choose_band))
    edit_data(None, [obj], statistics=StatisticsStyle(), preview=lambda *values: changes.append(values))
    assert changes == [({}, StatisticsStyle(sd="band"))]
    assert seen == {"axis": True, "appearance": True, "data": True}
