"""Exercise the shared publication renderer and portable appearance settings."""
from dataclasses import replace

import numpy as np
from matplotlib import pyplot as plt
from PIL import Image
from PySide6.QtCore import QPointF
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


def test_differential_orientation_guides_and_journal(workspace, win, app, tmp_path):
    import csv

    from electrochem import plotting
    from electrochem.studio.figures import _publication_figure
    from electrochem.studio.plot_clipboard import figure_columns
    from electrochem.studio.publication import origin_appearance
    from electrochem.studio.views import DifferentialView

    control, messages = workspace
    control.new()
    win.open_paths([plateau_cell.write(tmp_path / "synthetic.mpt")])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 4.0})
    pump(app)
    run = win.rec.run
    view = next(v for v in win.views if isinstance(v, DifferentialView))
    view.show_record(win.rec, [1], 1)
    before = [(t.x.copy(), t.y.copy()) for t in view.plot_tools.entries(view.plot)]
    assert before

    view.plot_tools.set_differential_orientation("horizontal")
    for (x, y), trace in zip(before, view.plot_tools.entries(view.plot)):
        np.testing.assert_array_equal(trace.x, y)
        np.testing.assert_array_equal(trace.y, x)
    assert win.rec.run is run

    studio = win.studio
    studio.journal.setCurrentIndex(studio.journal.findData("elsevier"))
    win.open_native_publication("differential")
    pump(app)
    page = studio.editable_page()
    source = page.panels[0]
    assert studio.journal.currentData() == "nature"
    assert source.appearance.potential_axis == "horizontal"
    editor = studio.editor
    editor.set_differential_orientation(0, "vertical")
    pump(app)
    current = studio.editable_page().panels[0]
    for old, new in zip(source.series, current.series):
        np.testing.assert_array_equal(old.x, new.y)
        np.testing.assert_array_equal(old.y, new.x)
    header = next(csv.reader(figure_columns(studio.editable_page(), (0,)).splitlines(), delimiter="\t"))
    assert header[0].endswith(current.xlabel) and header[1].endswith(current.ylabel)
    guides = editor.axis_values(0, "differential_guides")
    assert guides["charge_arrow"].x < guides["charge_arrow"].end
    editor.move_differential_guide(0, "discharge_arrow", QPointF(10, 10), QPointF(30, 20))
    moved = studio.editable_page().panels[0].appearance.differential_guides["discharge_arrow"]
    assert moved.x > guides["discharge_arrow"].x and moved.y < guides["discharge_arrow"].y
    assert np.isclose(moved.end - moved.x, guides["discharge_arrow"].end - guides["discharge_arrow"].x)
    editor.save_differential_guide(0, current, "charge_label", guides["charge_label"].model_copy(
        update={"text": "Oxidation", "style": Typography(size=9, color="#123456"), "x": .71}))
    editor.save_differential_guide(0, studio.editable_page().panels[0], "charge_arrow",
                                   guides["charge_arrow"].model_copy(update={"visible": False}))
    key = current.series[0].key
    editor.change(0, curves={key: CurveOptions(label="Custom curve", visible=False, width=3.)},
                  title="Custom title", x=AxisOptions(label="Custom derivative axis", interval=.5))
    studio.journal.setCurrentIndex(studio.journal.findData("elsevier"))
    studio._apply_journal_preset(studio.journal.currentIndex())
    pump(app)
    source_page, styled_page = studio.export_pages({"dqde"})["dqde"]
    options = replace(studio.options(), publication_source=source_page, publication_page=styled_page)
    figure = _publication_figure(run, options, "dqde")
    try:
        axis = figure.axes[0]
        assert np.isclose(figure.get_figwidth(), plotting.col_width("single", "elsevier"))
        assert axis.get_xlabel() == "Custom derivative axis"
        assert axis.get_title() == "Custom title"
        line = next(line for line in axis.lines if line.get_gid() == key)
        assert not line.get_visible() and line.get_label() == "Custom curve" and line.get_linewidth() == 1.
        charge = next(label for label in axis.texts if label.get_gid() == "differential-guide:charge_label")
        assert charge.get_position()[0] == .71
        assert charge.get_text() == "Oxidation" and charge.get_fontsize() == 9
        assert not any(arrow.get_gid() == "differential-guide:charge_arrow" for arrow in axis.patches)
        assert axis.get_legend().get_texts()[0].get_fontsize() == 7.
        exported = origin_appearance(figure)[0][0]["differential_guides"]
        assert any(note.get("text") == "Oxidation" for note in exported)
        arrows = [note for note in exported if note["kind"] == "arrow"]
        assert len(arrows) == 1 and len(arrows[0]["segments"]) > 1
    finally:
        plt.close(figure)
    control.save_figure("Differential")
    path = tmp_path / "differential.cyclara"
    assert control.save(path) and control.open(path), messages
    pump(app)
    appearance = studio.editable_page().panels[0].appearance
    assert studio.journal.currentData() == "elsevier"
    assert appearance.potential_axis == "vertical"
    assert appearance.differential_guides["charge_label"].text == "Oxidation"
    assert not appearance.differential_guides["charge_arrow"].visible
