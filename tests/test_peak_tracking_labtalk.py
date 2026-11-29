"""Peak windows use the unshifted Run. Both Origin builders reuse the package tables."""
import csv
import json
from dataclasses import replace

import numpy as np
from PySide6.QtCore import QPointF, Qt

import plateau_cell
from electrochem.differential import DqdvCurve
from electrochem.origin_export import write_plot_package
from electrochem.studio.comparison import ComparisonData, Series, collect, write_tables
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.peak_tracking import PeakDefinition, track
from electrochem.studio.plot_edit import PlotAppearance, StatisticsStyle
from electrochem.studio.views import EvolutionView
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def curve(cycle, direction, *centres):
    e = np.linspace(3.0, 4.0, 501)
    sign = 1 if direction == "charge" else -1
    y = sign * (2 + sum(40 * np.exp(-.5 * ((e - v) / .016) ** 2) for v in centres))
    return cycle, DqdvCurve(cycle, 1, direction, e, y, "mAh/V", 2.0)


def test_peak_windows_signed_width_missing_ambiguous_and_manual():
    charge = PeakDefinition(label="Ox", minimum_V=3.23, maximum_V=3.40)
    discharge = PeakDefinition(label="Red", branch="discharge", minimum_V=3.18, maximum_V=3.30)
    curves = [curve(1, "charge", 3.30), curve(2, "charge", 3.33),
              curve(3, "charge", 3.27, 3.37), curve(4, "charge", 3.60),
              curve(1, "discharge", 3.24)]
    rows = [row for _, row in track("Synthetic", curves, [1, 2, 3, 4], [charge, discharge])]
    assert np.isclose(rows[0].potential_V, 3.30) and np.isclose(rows[1].potential_V, 3.33)
    assert rows[0].signed_height == 42 and rows[4].signed_height == -42
    assert np.isclose(rows[0].fwhm_mV, 2.355 * 16, atol=.15)
    assert rows[0].area > 0 and rows[0].area_start_V < 3.30 < rows[0].area_end_V
    assert [rows[i].status for i in [2, 3, 5]] == ["Ambiguous window", "No detected peak in window", "No branch curve"]
    assert all(rows[i].potential_V is None for i in [2, 3, 5])
    review = charge.model_copy(update={"corrections": {"3": 3.27, "4": None}})
    corrected = [row for _, row in track("Synthetic", curves, [3, 4], [review])]
    assert np.isclose(corrected[0].potential_V, 3.27) and corrected[0].status == "Manual peak"
    assert corrected[1].status == "Rejected manually"
    overlapping = charge.model_copy(update={"id": "other", "label": "Second"})
    assert all(row.status == "Peak claimed by overlapping windows"
               for _, row in track("Synthetic", curves, [1], [charge, overlapping]))


def test_labtalk_uses_saved_xy_sd_columns_and_preserves_missing_values(tmp_path):
    trace = Series("synthetic", "Replicate A", "#0072B2", "", "", None, "discharge",
                   np.array([1, 2, 3]), np.array([50., 48., np.nan]), plot="capacity",
                   sd=np.array([2., np.nan, np.nan]), contributors=(3, 1, 0))
    capacity = ComparisonData("capacity", "Cycle", "", "Capacity", "mAh/g", (trace,),
                              appearance=PlotAppearance(statistics=StatisticsStyle(sd="band")))
    ce_trace = replace(trace, label="Efficiency", plot="efficiency", y=np.array([95., 96., np.nan]),
                       sd=None, contributors=())
    efficiency = ComparisonData("efficiency", "Cycle", "", "Efficiency", "%", (ce_trace,))
    folder = write_plot_package(tmp_path, (capacity, efficiency), OriginOptions(), dual_ce=True)
    manifest = json.loads((folder / "origin_spec.json").read_text())
    graph, = manifest["graphs"]
    mean, ce = graph["curves"]
    script = (folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig")
    assert script.startswith("[Main]\n") and "originpro" not in script
    assert f'({mean["x"] + 1},{mean["y"] + 1})' in script
    assert f'wks.col{mean["error"] + 1}.type=2;' in script
    assert "layer -n Y;" in script
    assert "-pfv 8;" not in script  # one finite SD point does not form a band
    assert 'option:=lname sheet:=1 chkname:=0' in script
    assert 'options.FileStruct.NumSep:=1' in script
    assert '.unit$="%";' in script
    assert 'label -yr "Efficiency (%)";' in script and f'({ce["x"] + 1},{ce["y"] + 1})' in script
    with (folder / graph["worksheet"]).open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[3][mean["error"]] == "2.0" and rows[4][mean["error"]] == ""
    assert rows[4][mean["n"]] == "1" and rows[5][mean["y"]] == ""
    assert rows[3][mean["band_low"]] == "48.0"
    python_script = (folder / "build_origin_project.py").read_text(encoding="utf-8")
    compile(python_script, "build_origin_project.py", "exec")


def test_evolution_workflow_persists_and_exports_peak_results(win, app, workspace, tmp_path, monkeypatch):
    controller, errors = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    controller.new()
    rec, = load_cells(win, app, tmp_path)
    view = next(v for v in win.views if isinstance(v, EvolutionView))
    win.show_view(win.stack.indexOf(view))
    pump(app)
    assert view.mode.currentData() == "waterfall"
    assert "Polarisation" in [b.text() for b in win.view_buttons.buttons()]
    # Click a plotted point and confirm it seeds the unshifted voltage in the window editor.
    scene = view.plot.getViewBox()
    trace = view.tracking.waterfall.series[0]
    point = np.flatnonzero(np.isfinite(trace.x) & np.isfinite(trace.y))[len(trace.x) // 2]
    pos = scene.mapViewToScene(QPointF(trace.x[point], trace.y[point]))
    picked = []
    monkeypatch.setattr(view.tracking, "_edit_window", lambda definition: picked.append(definition))
    event = type("PointClick", (), {"button": lambda self: Qt.LeftButton,
                                    "scenePos": lambda self: pos, "accept": lambda self: None})()
    view.tracking.pick.setChecked(True)
    assert view.tracking.pick_waterfall(event)
    assert np.isclose(next(iter(picked[0].corrections.values())), trace.x[point])
    view.tracking.detect()
    view.tracking.shown.setChecked(True)
    rows = win.results.peaks.model_.rows
    assert any(row["status"] == "Detected" for row in rows)
    i, row = next((i, row) for i, row in enumerate(rows) if row["cycle"] == 2 and row["potential_V"] is not None)
    view.mode.setCurrentIndex(view.mode.findData("map"))
    win.results.show_peak(row)
    win.results.peaks.rowActivated.emit(row)
    assert view.tracking.selection == (2, row["branch"], row["peak"])
    assert view.mode.currentData() == "waterfall"
    assert win.rec.focus_cycle == 2 and view.tracking.plot.isVisible()
    view.tracking.correct(row, "reject")
    assert win.results.peaks.model_.rows[i]["status"] == "Rejected manually"
    initial = collect((rec,), view.peak_settings())
    view.auto_spacing.setChecked(False)
    view.spacing.setValue(.8)
    view.orientation.setCurrentIndex(1)
    updated = collect((rec,), view.peak_settings())
    assert updated.peak_results == initial.peak_results
    win.open_native_publication("peak_tracking")
    assert win.studio.editable_page().panels[0].peak_results == initial.peak_results
    folder = write_plot_package(tmp_path, (updated,), OriginOptions())
    assert (folder / "peak_tracking.csv").is_file()
    script = (folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig")
    assert 'cyFile$=cyRoot$+"peak_tracking.csv";' in script
    write_tables(tmp_path, updated, "peaks")
    with (tmp_path / "peaks_peak_tracking.csv").open(newline="", encoding="utf-8-sig") as fh:
        assert any(row["status"] == "Rejected manually" for row in csv.DictReader(fh))
    path = tmp_path / "tracking.cyclara"
    assert controller.save(path)
    assert controller.open(path)
    pump(app)
    assert not errors
    assert win.rec.peak_tracking == rec.peak_tracking
    assert win.rec.evolution_mode == "waterfall"
    win.show_view(win.stack.indexOf(view))
    pump(app)
    assert collect((win.rec,), view.peak_settings()).peak_results == initial.peak_results
