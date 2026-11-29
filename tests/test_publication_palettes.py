"""An authored palette follows the actual traces into a portable project and export."""
import json

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import to_hex
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QDialogButtonBox, QPushButton

from electrochem import origin_export, plotting, workflow
from electrochem.palettes import CATEGORICAL, DIVERGING, PRESETS, categorical_size
from electrochem.studio.comparison import ComparisonSettings, Member
from electrochem.studio.origin_options import OriginOptions
from electrochem.studio.palette_controls import PaletteCombo
from electrochem.studio.plot_edit import CurveOptions, curve_presentation
from electrochem.studio.plot_properties import DataObject, palette_assignments
from electrochem.studio.project import Appearance
from electrochem.studio.publication import build_page, click_targets
from electrochem.studio.views import EvolutionView
import plateau_cell
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def test_palette_picker_assignment_project_and_figure_transfer(win, app, workspace, tmp_path, monkeypatch):
    controller, errors = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    a, b = load_cells(win, app, tmp_path, count=2)
    runs = {rec.dataset_id: rec.valid_run() for rec in (a, b)}
    options = ComparisonSettings({rec.dataset_id: Member(cycles="1:3") for rec in (a, b)}, plot="profiles")
    view = win.comparison
    win.show_view(win.stack.indexOf(view))
    view.set_settings(options)
    before = view.data()
    assert {t.dataset_id for t in before.series} == runs.keys()
    assert len(plotting.cycle_colors(8, "okabe-ito")) == 8
    assert categorical_size("tableau20") == 20 and PRESETS["brewer:Paired"].category == CATEGORICAL
    assert PRESETS["mpl:RdBu"].category == DIVERGING
    assert plotting.cycle_colors(7, "mpl:viridis|reverse") == plotting.cycle_colors(7, "mpl:viridis")[::-1]
    assert plotting.cycle_colors(3, "custom:#ffffff|contrast") == ["#909090"] * 3

    modal_errors = []
    key = "tol-bright|reverse"

    def choose_in_color_editor():
        dialog = QApplication.activeModalWidget()
        try:
            filters = next(box for box in dialog.findChildren(QComboBox) if box.findText(CATEGORICAL) >= 0)
            filters.setCurrentText(CATEGORICAL)
            picker = dialog.findChild(PaletteCombo)
            assert picker.findData("mpl:viridis") == -1
            picker.select("tol-bright")
            assert not picker.itemIcon(picker.currentIndex()).isNull()
            reverse = next(box for box in dialog.findChildren(QCheckBox) if box.text() == "Reverse")
            reverse.setChecked(True)
            next(button for button in dialog.findChildren(QPushButton) if button.text() == "Copy HEX").click()
            copied = QApplication.clipboard().text().splitlines()
            assert copied == [to_hex(c) for c in plotting.cycle_colors(2, key)]
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        except BaseException as exc:
            modal_errors.append(exc)
            dialog.reject()

    def apply_palette():
        dialog = QApplication.activeModalWidget()
        try:
            QTimer.singleShot(0, choose_in_color_editor)
            dialog.findChild(PaletteCombo).customize()
            assert dialog.findChild(PaletteCombo).currentData() == key
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        except BaseException as exc:
            modal_errors.append(exc)
            dialog.reject()

    QTimer.singleShot(0, apply_palette)
    view._edit_curve(*before.series)
    if modal_errors:
        raise modal_errors[0]
    pump(app)
    colored = view.data()
    palette_colors = dict(zip(runs, map(to_hex, plotting.cycle_colors(2, key))))
    for prior, trace in zip(before.series, colored.series, strict=True):
        assert colored.appearance.curves[trace.key].palette == key
        assert curve_presentation(colored, trace)[1] == palette_colors[trace.dataset_id]
        assert view._items[trace.key].opts["pen"].color().name() == palette_colors[trace.dataset_id]
        np.testing.assert_array_equal(trace.y, prior.y)
    view._set_visibility({colored.series[0].key: False})
    assert curve_presentation(view.data(), colored.series[0])[1] == palette_colors[a.dataset_id]
    view._set_visibility({colored.series[0].key: True})

    win._comparison_figure()
    page = win.studio.editable_page()
    fig = build_page(page, "nature")
    try:
        effective = [target[4] for target in click_targets(fig)]
        folder = origin_export.write_plot_package(tmp_path, page.panels, OriginOptions(), axes=effective)
        graph, = json.loads((folder / "origin_spec.json").read_text())["graphs"]
        assert {t["style"]["color"] for t in graph["curves"]} == set(palette_colors.values())
        script = (folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig")
        for shade in palette_colors.values():
            rgb = ",".join(str(int(shade[i:i + 2], 16)) for i in (1, 3, 5))
            assert f"color({rgb})" in script
        assert {to_hex(line.get_color()) for line in fig.axes[0].lines if line.get_gid()} == set(palette_colors.values())
    finally:
        plt.close(fig)

    evo = next(v for v in win.views if isinstance(v, EvolutionView))
    win.show_view(win.stack.indexOf(evo))
    evo.mode.setCurrentIndex(evo.mode.findData("map"))
    evo.map_palette.select("mpl:RdBu|reverse")
    assert evo.rec.plot_appearance["dqde_map"].map_palette == "mpl:RdBu|reverse"
    mappable = workflow.figure_builders(win.rec.run, workflow.ExportOptions(studio_plot_record=win.rec))["dqde_map"]()
    try:
        cmap = mappable.axes[0].collections[0].get_cmap()
        assert evo._cmap().getLookupTable(nPts=2)[0].tolist()[:3] == list(bytes.fromhex(to_hex(cmap(0.))[1:]))
    finally:
        plt.close(mappable)

    # The original single-cell scripts also carry the colors of their rendered cycle curves.
    run = win.rec.valid_run()
    palette = "tol-high-contrast"
    old_origin = tmp_path / "single-cell"
    old_origin.mkdir()
    legacy = origin_export.write(old_origin, run.tab, run.seg, run.an, run.settings, run.selected,
                                 run.dqde_curves(), palette=palette)
    metadata = json.loads((legacy / "origin_spec.json").read_text())
    builders = workflow.figure_builders(run, workflow.ExportOptions(palette=palette))
    for plot, name in (("profiles", "potential_capacity"), ("differential", "dqde")):
        fig = builders[name]()
        try:
            assert [style["color"] for style in metadata["cycle_curve_styles"][plot]] == [
                to_hex(line.get_color()) for line in fig.axes[0].lines if (line.get_gid() or "").startswith(plot + "/")]
        finally:
            plt.close(fig)
    compile((legacy / "build_origin_project.py").read_text(), "build_origin_project.py", "exec")

    assert all(rec.valid_run() is runs[rec.dataset_id] for rec in (a, b))
    path = tmp_path / "palettes.cyclara"
    assert controller.save(path) and controller.open(path)
    pump(app)
    assert not errors
    assert win.rec.plot_appearance["dqde_map"].map_palette == "mpl:RdBu|reverse"
    assert view.data().appearance.curves == colored.appearance.curves

    default = CurveOptions()
    objects = [DataObject(f"cell{i}/capacity/0/discharge", f"Cell {i}", None, "discharge",
                          "Discharge", default, {}) for i in range(4)]
    wraps = palette_assignments(objects, "tol-high-contrast")
    assert wraps[objects[0].key]["color"] == wraps[objects[3].key]["color"]
    assert set(wraps[objects[3].key]) == {"color", "palette"}
    assert Appearance.model_validate_json('{"palette":"custom:#123456,#ddeeff"}').palette == "custom:#123456,#ddeeff"
