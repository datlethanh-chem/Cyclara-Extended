from zipfile import ZipFile

import numpy as np
from PySide6.QtWidgets import QApplication, QFileDialog
from openpyxl import load_workbook

from electrochem.studio.figures import _graph_bytes
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.publication import PageOptions, export_page
from test_gitt import measurements, parameters
from test_projects import workspace
from test_studio import app, pump, win


def test_gitt_workspace_project_and_publication(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    control.new()
    sample = measurements()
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
