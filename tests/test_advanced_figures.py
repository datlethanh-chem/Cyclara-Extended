"""Exercise the shared publication renderer and portable appearance settings."""
from dataclasses import replace

import numpy as np
from matplotlib import pyplot as plt
from PIL import Image
from PySide6.QtWidgets import QInputDialog

import plateau_cell
from test_comparison import records
from test_projects import workspace
from test_studio import app, pump, win

from electrochem.studio import project
from electrochem.studio.comparison import ComparisonSettings, Member, collect, write_csv
from electrochem.studio.plot_edit import Annotation, AxisOptions, CurveOptions, Typography
from electrochem.studio.publication import GridOptions, Page, PageOptions, StylePreset, build_page, click_targets, export_page


def test_publication_style_layout_and_export_use_the_same_scientific_data(records, tmp_path):
    a, b = records
    profiles = collect(records, ComparisonSettings({a.dataset_id: Member(cycles="1", branch="charge")}))
    other = collect(records, ComparisonSettings({b.dataset_id: Member(cycles="2", branch="charge")}))
    curve = profiles.series[0]
    appearance = profiles.appearance.model_copy(update={
        "curves": {curve.key: CurveOptions(color="#af2453")},
        "y": AxisOptions(label="Voltage (V)", low=2., high=5., interval=.5, minor=True, minor_interval=.25),
    })
    preset = StylePreset.from_plot(replace(profiles, appearance=appearance))
    styled = replace(other, appearance=preset.for_plot(other))
    assert styled.appearance.y.low is None
    assert styled.appearance.y.interval == .5
    assert styled.appearance.curves[other.series[0].key].color == "#af2453"

    page = Page((replace(profiles, appearance=appearance), styled), ("(a)", "(b)"),
                GridOptions(share_x=True, share_y=True, shared_legend=True))
    fig = build_page(page, "nature")
    try:
        first, second = fig.axes
        assert first.get_shared_x_axes().joined(first, second)
        assert not first.get_shared_y_axes().joined(first, second)
        assert first.get_ylim() == (2., 5.)
        assert first.get_ylabel() == "Voltage (V)"
        assert second.lines[0].get_color() == "#af2453"
        np.testing.assert_array_equal(second.lines[0].get_xdata(), other.series[0].x)
        np.testing.assert_array_equal(second.lines[0].get_ydata(), other.series[0].y)
        fig.canvas.draw()
        assert click_targets(fig)[1][2][0][0] == other.series[0].key
    finally:
        plt.close(fig)
    export_page(page, tmp_path, "nature", ("svg", "pdf", "png"), "", (85, 60), PageOptions(dpi=144))
    assert (tmp_path / "figure.svg").exists() and (tmp_path / "figure.pdf").exists()
    assert 143 < Image.open(tmp_path / "figure.png").info["dpi"][0] < 145
    reference = tmp_path / "comparison.csv"
    write_csv(reference, other)
    assert (tmp_path / "panel_2.csv").read_bytes() == reference.read_bytes()


def test_figure_transfer_and_preset_grid_project_roundtrip(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    control.new()
    win.open_paths([plateau_cell.write(tmp_path / "synthetic.mpt")])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 4.0})
    pump(app)
    rec = win.rec
    run = rec.run
    control.save_comparison("Cell profile")
    win._comparison_figure()
    base = win.studio.comparison
    trace = base.series[0]
    style = base.appearance.model_copy(update={"curves": {trace.key: CurveOptions(color="#af2453")}})
    win.studio.editor.apply(0, style)
    assert rec.run is run and base.appearance != win.studio.editable_page().panels[0].appearance
    control.save_figure("Overlay")
    assert win.studio.comparison.appearance == base.appearance
    assert win.studio.editable_page().panels[0].appearance == style
    assert win.studio.comparison_settings.to_dict()["appearance"] == win.comparison.settings.to_dict()["appearance"]
    control.publication_presets["Journal"] = StylePreset.from_plot(win.studio.editable_page().panels[0])

    sources = control.figure_sources()
    panel_a = sources["Figure · Overlay"]
    panel_b = project.FigurePanel(study=control.comparisons["Cell profile"])
    grid = project.FigureGrid(panels=[panel_a, panel_b], options=GridOptions(share_x=True))
    control.figures["Two profiles"] = project.Figure(layout=grid)
    control.open_figure("Two profiles")
    win.studio.editor.change(1, y=AxisOptions(label="Panel B", text_style=Typography(italic=True)),
                             panel_label="(b) LiFePO<sub>4</sub>",
                             annotations=[Annotation(kind="text", x=.1, y=3., text="Sample", visible=False)])
    pump(app)
    assert win.studio.editor.targets
    path = tmp_path / "advanced.cyclara"
    assert control.save(path) and control.open(path), messages
    pump(app)
    assert control.active_figure == "Two profiles"
    page = win.studio.editable_page()
    assert page.grid.share_x and len(page.panels) == 2
    assert page.panels[0].appearance.curves[trace.key].color == "#af2453"
    assert page.panels[1].appearance.y.label == "Panel B"
    assert page.panels[1].appearance.y.text_style.italic
    assert page.panels[1].appearance.panel_label == "(b) LiFePO<sub>4</sub>"
    assert not page.panels[1].appearance.annotations[0].visible
    assert "Journal" in control.publication_presets
    assert control.apply_publication_preset(control.publication_presets["Journal"]) == 2
    assert control.figures["Overlay"].appearance.publication_styles["comparison:0"].curves[trace.key].color == "#af2453"
    np.testing.assert_array_equal(page.panels[0].series[0].y, trace.y)
    control.rename("figure", "Overlay", "Other cycles", duplicate=True)
    control.open_figure("Other cycles")
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("2", True))
    win.studio.editor.cycles(0)
    assert [curve.cycle for curve in win.studio.comparison.series] == [2, 2]
    assert control.figures["Overlay"].comparison.members[rec.dataset_id].cycles == "1"
    assert win.comparison.settings.members[rec.dataset_id].cycles == "1"
