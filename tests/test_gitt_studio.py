from zipfile import ZipFile

import numpy as np
from PySide6.QtWidgets import QApplication, QFileDialog
from openpyxl import load_workbook

from electrochem.studio.figures import _graph_bytes
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.publication import PageOptions, export_page
from test_gitt import measurements, parameters, sqrt_measurements
from test_projects import workspace
from test_studio import app, pump, win


def open_sample(win, app, tmp_path, sample):
    source = tmp_path / "synthetic_gitt.mpt"
    header = ["EC-Lab ASCII FILE", "Nb header lines : 4", "Galvanostatic Cycling with Potential Limitation",
              "mode\tNs\ttime/s\tEcell/V\t<I>/mA"]
    lines = ["\t".join(map(str, row)) for row in zip(sample.mode, sample.ns, sample.t, sample.e, sample.i * 1000)]
    source.write_text("\n".join(header + lines) + "\n", encoding="ascii")
    win.open_paths([source])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 10.})
    pump(app)
    rec = win.rec
    rec.gitt_parameters = parameters()
    win.show_view(win.stack.indexOf(win.gitt))
    pump(app)
    return rec


def test_gitt_workspace_project_and_publication(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    control.new()
    sample = measurements()
    rec = open_sample(win, app, tmp_path, sample)
    view = win.gitt
    assert view.data.series and len(view.result.pulses) == 4
    cached = view.result
    view.change(plot="diffusion", axis="alkali")
    assert view.result is cached and view.data.appearance.y.logarithmic
    assert len(win.results.gitt_tables[0].model_.rows) == 4
    workbook = tmp_path / "gitt_results.xlsx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(workbook), "Excel (*.xlsx)"))
    win.results._export_rows(win.results.gitt_tables[0], "gitt_summary.csv", "GITT summary", excel=True)
    book = load_workbook(workbook, read_only=True)
    try:
        rows = list(book.active.values)
        assert len(rows) == 5 and rows[1][rows[0].index("equilibrium_V")] == 3.19
    finally:
        book.close()
    view.inspect(2)
    assert {trace.label for trace in view.data.series} >= {"E1", "E2", "E3", "E4", "Relaxation tail fit"}
    assert view.result is cached
    view.change(plot="raw", current=True)
    assert view.data.auxiliary is not None
    view.copy_xy(view.plot_tools.entries(view.plot))
    assert "Current (mA)" in QApplication.clipboard().text()
    detached = win.open_plot_window("gitt")
    pump(app)
    assert detached.view.result is cached and detached.view.data.auxiliary is not None
    detached.close()
    win.open_gitt_publication(view)
    pump(app)
    studio = win.studio
    page = studio.editable_page()
    assert page.dual_ce and len(page.panels) == 2
    np.testing.assert_array_equal(page.panels[1].series[0].y, sample.i * 1000)
    path = tmp_path / "gitt.cyclara"
    control.save_figure("GITT raw")
    assert control.save(path) and control.open(path), messages
    pump(app)
    assert control.active_figure == "GITT raw"
    assert win.rec.gitt_display.pulse == 2 and win.rec.gitt_display.current
    assert win.rec.gitt_parameters == parameters()
    page = studio.editable_page()
    assert page.dual_ce and page.panels[1].y_unit == "mA"
    assert _graph_bytes(*studio.displayed_figure, "svg").startswith(b"<?xml")
    export_page(page, tmp_path, "nature", ("pdf",), "", studio.size_override, PageOptions(), OriginOptions())
    assert (tmp_path / "figure.pdf").is_file()
    assert (tmp_path / "origin" / "build_origin_project.ogs").is_file()
    with ZipFile(path) as archive:
        assert "project.json" in archive.namelist()


def test_sqrt_time_controls_cache_and_project_reopen(workspace, win, app, tmp_path):
    control, messages = workspace
    control.new()
    rec = open_sample(win, app, tmp_path, sqrt_measurements())
    view = win.gitt
    view.inspect_sqrt(1)
    assert view.fit_region is not None
    previous_fits = {step: entry[1] for step, entry in rec._gitt_cache[4].items()}
    view.fit_region.setRegion((np.sqrt(150.), np.sqrt(450.)))
    pump(app)
    assert np.isclose(view.fit_start.value(), 150.)
    assert rec._gitt_cache[4][1][1] is not previous_fits[1]
    assert all(rec._gitt_cache[4][step][1] is previous_fits[step] for step in (2, 3, 4))

    view.next.click()
    assert view.display.pulse == 2 and view.fit_start.value() == 0.
    view.fit_start.setValue(100.)
    view.edit_interval(shared=True)
    assert view.display.shared_interval.start_s == 100.
    assert np.isclose(next(iter(view.display.pulse_intervals.values())).start_s, 150.)
    assert win.results.gitt_tables[-1].model_.rowCount() == 3
    assert win.results.gitt_tables[-2].model_.rows[1]["reference_step"] == 1

    view.change(plot="diffusion", diffusion_method="both")
    assert any("Original GITT" in trace.label for trace in view.data.series)
    assert any("√t fit" in trace.label for trace in view.data.series)
    view.inspect_sqrt(2)
    view.copy_xy(view.plot_tools.entries(view.plot))
    assert "Linear fit" in QApplication.clipboard().text()
    win.open_gitt_publication(view)
    pump(app)
    studio = win.studio
    page = studio.editable_page()
    assert page.panels[0].gitt_sqrt_fits[0].points == 3
    export_page(page, tmp_path, "nature", ("pdf",), "", studio.size_override, PageOptions())
    assert (tmp_path / "panel_1_gitt_sqrt_fits.csv").exists()
    assert "fitted_potential_V" in (tmp_path / "panel_1_gitt_sqrt_points.csv").read_text()

    path = tmp_path / "gitt_sqrt.cyclara"
    control.save_figure("GITT √t fit")
    assert control.save(path) and control.open(path), messages
    pump(app)
    assert control.active_figure == "GITT √t fit"
    assert win.rec.gitt_display.diffusion_method == "both"
    assert win.rec.gitt_display.shared_interval.start_s == 100.
    reopened = studio.editable_page().panels[0]
    assert reopened.gitt_sqrt_fits == page.panels[0].gitt_sqrt_fits
    assert reopened.gitt_sqrt_points == page.panels[0].gitt_sqrt_points
