"""Figures and Comparison use the saved plot state in the ordinary Qt workflow."""
import csv
from dataclasses import replace
from io import StringIO

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

import plateau_cell
from electrochem.studio import theme
from electrochem.studio.comparison import ComparisonData, Series
from electrochem.studio.plot_edit import CurveOptions, PlotAppearance, StatisticsStyle
from electrochem.studio.publication import GridOptions, Page
from test_plot_ergonomics import load_cells
from test_projects import workspace
from test_studio import app, pump, win


def test_figure_exports_clipboard_and_comparison_save(win, app, workspace, tmp_path, monkeypatch):
    project, messages = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    rec, = load_cells(win, app, tmp_path)
    win.resize(1024, 600)
    comparison = win.comparison
    win.show_view(win.stack.indexOf(comparison))
    settings = comparison.settings
    member = settings.members[rec.dataset_id]
    member.cycles, member.branch, member.group = "2", "charge", "Material A"
    settings.replicate_statistics = True
    settings.appearance["profiles"] = PlotAppearance(title="Saved view")
    expected = settings.to_dict()
    names = iter(("From toolbar", "From menu"))
    monkeypatch.setattr(project, "_name", lambda *_: next(names))
    assert comparison.save_button.accessibleName() == "Save comparison…"
    assert comparison.save_button.isVisible()
    comparison.save_button.click()
    menu = comparison.more_button.menu()
    menu.aboutToShow.emit()
    actions = {action.text(): action for action in menu.actions()}
    assert {"Plot appearance", "Copy data", "Selection and display exclusions", "Reference lines",
            "View and navigation", "Export"} <= {name for name, action in actions.items() if action.menu()}
    actions["Save comparison…"].trigger()
    assert actions["Create publication figure…"].isEnabled()
    appearance_actions = {action.text(): action for action in actions["Plot appearance"].menu().actions()}
    assert not appearance_actions["dQ/dV processing…"].isVisible()
    assert appearance_actions["Profile horizontal axes…"].isVisible()
    assert project.comparisons["From toolbar"].settings().to_dict() == expected
    assert project.comparisons["From menu"].settings().to_dict() == expected
    symbols = [theme.icon(name, size=16).pixmap(16, 16).toImage() for name in
               ("fit", "figure", "focus", "save", "copy", "export", "detach")]
    assert all(first != second for i, first in enumerate(symbols) for second in symbols[i+1:])

    studio = win.studio
    win.show_view(win.stack.indexOf(studio))
    studio.show_record(rec)
    items = [studio.list.item(i) for i in range(studio.list.count())]
    for item in items:
        if item.flags() & Qt.ItemIsUserCheckable:
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) == "dqde" else Qt.Unchecked)
    studio._pick(next(i for i, item in enumerate(items) if item.data(Qt.UserRole) == "capacity_efficiency"))
    pump(app)
    assert studio.preview_name == "capacity_efficiency"
    exports = []
    studio.exportRequested.disconnect(win.export)
    studio.exportRequested.connect(exports.append)
    studio.export_current_btn.click()
    plot_menu = studio.editor.menu(0)
    entries = {action.text(): action for action in plot_menu.actions()}
    entries["Export selected…"].trigger()
    assert [opts.plots for opts in exports] == [{"capacity_efficiency"}, {"dqde"}]
    next(item for item in items if item.data(Qt.UserRole) == "dqde").setCheckState(Qt.Unchecked)
    assert not studio.export_btn.isEnabled()
    assert studio.export_current_btn.isEnabled() and studio.options().plots == set()
    entries["Copy visible curves as XY columns"].trigger()
    native_headers = QApplication.clipboard().text().splitlines()[0]
    assert "Capacity" in native_headers and "Coulombic efficiency" in native_headers

    mean = Series("mean-id", "Group A", "#005599", "", "", None, "charge", np.array([1, 2]),
                  np.array([5., 7.]), plot="capacity", point_numbers=np.array([1, 2]),
                  excluded=np.array([False, False]), sd=np.array([.5, np.nan]), contributors=(2, 1))
    hidden = replace(mean, dataset_id="individual-id", label="Hidden replicate", sd=None, contributors=())
    stat_style = PlotAppearance(statistics=StatisticsStyle(individuals=False),
                               curves={mean.key: CurveOptions(label="Material A mean · charge")})
    first = ComparisonData("capacity", "Cycle", "", "Capacity", "mAh/g", (mean, hidden),
                           appearance=stat_style)
    voltage = replace(hidden, dataset_id="profile-id", label="Measured cell", cycle=2, x=np.array([.1, .2]),
                      y=np.array([3.2, 3.4]), excluded=np.array([False, True]), plot="profiles")
    second = ComparisonData("profiles", "Capacity", "mAh", "Potential", "V", (voltage,))
    from electrochem.studio.publication import PageOptions
    studio.page_options = PageOptions(dpi=300, margin_mm=5.)
    studio.size_override = (100., 80.)
    studio.annotation = "Complete clipboard figure"
    studio.show_grid(Page((first, second), ("Statistics", "Profile"), GridOptions(rows=1, columns=2)))
    pump(app)
    assert studio.preview_page is not None
    # A recalculation can replace the source while the previous pixels remain on the screen.
    studio.grid_page = replace(studio.grid_page, panels=(replace(first, series=()), second))
    plot_menu = studio.editor.menu(0)
    entries = {action.text(): action for action in plot_menu.actions()}
    entries["Copy visible curves as XY columns"].trigger()
    copied = QApplication.clipboard().text()
    rows = list(csv.reader(StringIO(copied), delimiter="\t"))
    assert "Material A mean · charge" in rows[0][0] and "Sample SD (mAh/g)" in rows[0][2]
    assert rows[1:] == [["1", "5", "0.5", "2"], ["2", "7", "", "1"]]
    assert "Hidden replicate" not in copied and "Measured cell" not in copied
    entries["Copy all panels as XY columns"].trigger()
    rows = list(csv.reader(StringIO(QApplication.clipboard().text()), delimiter="\t"))
    assert "Measured cell" in rows[0][4] and "Potential (V)" in rows[0][5]
    assert rows[2][5] == ""
    from xml.etree import ElementTree

    clipboard = QApplication.clipboard()
    graph_menu = entries["Copy graph"].menu()
    svg_action, png_action = graph_menu.actions()
    assert [svg_action.text(), png_action.text()] == ["Copy SVG", "Copy PNG"]
    svg_action.trigger()
    pump(app)
    mime = clipboard.mimeData()
    assert mime.hasFormat("image/svg+xml") and not mime.hasImage()
    svg = ElementTree.fromstring(bytes(mime.data("image/svg+xml")))
    ns = {"s": "http://www.w3.org/2000/svg"}
    assert svg.findall(".//s:path", ns) and not svg.findall(".//s:image", ns)
    assert {"Statistics", "Profile", "Complete clipboard figure"} <= set(svg.itertext())
    assert abs(float(svg.attrib["width"].removesuffix("pt")) - 100 * 72 / 25.4) < .001
    png_action.trigger()
    pump(app)
    mime = clipboard.mimeData()
    assert mime.hasFormat("image/png") and mime.hasImage() and not mime.hasFormat("image/svg+xml")
    image = clipboard.image()
    assert abs(image.width() - 100 * 300 / 25.4) <= 1
    assert abs(image.height() - 80 * 300 / 25.4) <= 1
    assert abs(image.dotsPerMeterX() * .0254 - 300) < .1
    clipboard.clear()
    assert not messages


def test_selected_origin_exports_and_legend_layout(win, app, workspace, tmp_path, monkeypatch):
    import json
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from electrochem.studio.plot_edit import LegendLayout

    project, errors = workspace
    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 3)
    rec, = load_cells(win, app, tmp_path)
    win.show_view(win.stack.indexOf(win.comparison))
    view = win.comparison
    view.settings.members[rec.dataset_id].cycles = "1:3"
    view.redraw()
    legend = view.legend
    first, second, third = legend.entry_names
    layout = LegendLayout(left=8., top=10., width=57., height=28., columns=2,
                          order=[third, first, second], breaks=[third], hidden=[second], border=True)
    view._change_appearance(legend_layout=layout)
    app.processEvents()
    assert [item[1]._cyclara_key for item in legend.items] == [third, first]
    assert legend.layout.itemAt(0, 1)._cyclara_key == third
    assert legend.layout.itemAt(1, 1)._cyclara_key == first

    viewport = view.plot.viewport()
    start = view.plot.mapFromScene(legend.mapToScene(QPointF(2, 2)))
    QTest.mouseMove(viewport, start)
    QTest.mousePress(viewport, Qt.LeftButton, pos=start)
    QTest.qWait(35)
    QTest.mouseMove(viewport, start + QPoint(26, 20))
    QTest.qWait(35)
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=start + QPoint(26, 20))
    app.processEvents()
    moved = view.data().appearance.legend_layout
    assert moved.left > layout.left and moved.top > layout.top
    start = view.plot.mapFromScene(legend.mapToScene(QPointF(legend.width() - 4, legend.height() - 4)))
    QTest.mouseMove(viewport, start)
    QTest.mousePress(viewport, Qt.LeftButton, pos=start)
    QTest.qWait(35)
    QTest.mouseMove(viewport, start + QPoint(24, 14))
    QTest.qWait(35)
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=start + QPoint(24, 14))
    app.processEvents()
    changed = view.data().appearance.legend_layout
    assert changed.width > moved.width and changed.height > moved.height

    interior = view.plot.mapFromScene(legend.mapToScene(QPointF(legend.width() * .8, legend.height() * .5)))
    QTest.mouseMove(viewport, interior)
    QTest.mousePress(viewport, Qt.LeftButton, pos=interior)
    QTest.qWait(35)
    QTest.mouseMove(viewport, interior + QPoint(24, 14))
    QTest.qWait(35)
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=interior + QPoint(24, 14))
    assert view.data().appearance.legend_layout == changed

    label = legend.items[0][1]
    QTest.mouseMove(viewport, view.plot.mapFromScene(label.sceneBoundingRect().center()))
    QTest.mouseClick(viewport, Qt.LeftButton, pos=view.plot.mapFromScene(label.sceneBoundingRect().center()))
    QTest.qWait(QApplication.doubleClickInterval() + 30)
    assert any(not curve.visible for curve in view.data().appearance.curves.values())
    assert all(trace.key not in view.data().appearance.curves or view.data().appearance.curves[trace.key].visible
               for trace in view.data().series if trace.cycle == 2)

    win._comparison_figure()
    pump(app)
    editor = win.studio.editor
    box = next(values for _, _, _, texts, _ in editor.targets
               for kind, _, values, _ in texts if kind == "legend_box")
    sheet = win.studio.sheet
    position = QPoint(round(box[0] * (sheet.width() - 2) + 3),
                      round((1 - (box[1] + box[3]) / 2) * (sheet.height() - 2)))
    QTest.mouseMove(sheet, position)
    assert editor.legend_outline.isVisible()
    QTest.mousePress(sheet, Qt.LeftButton, pos=position)
    QTest.mouseMove(sheet, position + QPoint(15, 10))
    QTest.mouseRelease(sheet, Qt.LeftButton, pos=position + QPoint(15, 10))
    pump(app)
    publication = win.studio.editable_page().panels[0].appearance.legend_layout
    assert publication.left > changed.left and publication.top > changed.top
    # A hidden group stays clickable in the preview so it can be restored.
    def click_figure_entry(key):
        bounds = next(values for _, _, _, texts, _ in editor.targets
                      for kind, name, values, _ in texts if kind == "legend_entry" and name == key)
        pos = QPoint(round((bounds[0] + bounds[2]) * (sheet.width() - 2) / 2),
                     round((1 - (bounds[1] + bounds[3]) / 2) * (sheet.height() - 2)))
        QTest.mouseClick(sheet, Qt.LeftButton, pos=pos)
        pump(app)

    for visible in (True, False):
        click_figure_entry(third)
        panel, = win.studio.editable_page().panels
        group = [trace for trace in panel.series if trace.cycle == 3]
        assert len(group) == 2 and all(panel.appearance.curves[trace.key].visible == visible for trace in group)
    project.save_figure("Edited legend", "Synthetic comparison")

    project.save_comparison("Legend order")
    saved = tmp_path / "legend.cyclara"
    assert project.save(saved) and project.open(saved)
    assert project.comparisons["Legend order"].settings().appearance["profiles"].legend_layout == changed
    assert publication in [style.legend_layout for style in
                           project.figures["Edited legend"].appearance.publication_styles.values()]

    studio = win.studio
    win.show_view(win.stack.indexOf(studio))
    studio.show_record(win.rec)
    names = {"potential_capacity", "dqde", "capacity_efficiency"}
    for box in studio.fmt.values():
        box.setChecked(False)
    studio.fmt["png"].setChecked(True)
    studio.origin.setChecked(True)
    for row in range(studio.list.count()):
        item = studio.list.item(row)
        if item.flags() & Qt.ItemIsUserCheckable:
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in names else Qt.Unchecked)
    pump(app)
    studio._pick(next(row for row in range(studio.list.count())
                      if studio.list.item(row).data(Qt.UserRole) == "potential_capacity"))
    pump(app)
    assert studio.current == "potential_capacity"
    assert studio.options().plots == names
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)

    def export(button):
        before = set(tmp_path.glob("*/origin"))
        button.click()
        pump(app)
        folder, = set(tmp_path.glob("*/origin")) - before
        return json.loads((folder / "origin_spec.json").read_text()), (
            folder / "build_origin_project.ogs").read_text(encoding="utf-8-sig")

    spec, script = export(studio.export_current_btn)
    assert [page["name"] for page in spec["pages"]] == ["Potential capacity"]
    assert "Building figure 1 of 1" in script
    spec, script = export(studio.export_btn)
    assert [page["name"] for page in spec["pages"]] == ["Potential capacity", "Dqde", "Capacity efficiency"]
    assert "Building figure 3 of 3" in script
    assert not errors


def test_figures_crossed_eye_is_preview_only(win, app, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from electrochem.studio import figures

    monkeypatch.setattr(plateau_cell, "DT", 200.)
    monkeypatch.setattr(plateau_cell, "N_CYCLES", 2)
    load_cells(win, app, tmp_path)
    studio = win.studio
    win.show_view(win.stack.indexOf(studio))

    paints, faded = [], []
    icon = figures.invisibleEye.qicon

    def paint_eye(painter, rect):
        paints.append(rect)
        icon.paint(painter, rect)

    hide = figures._hidden_legend_entries

    def fade(fig, page, name):
        entries = hide(fig, page, name)
        faded.extend(caption.get_alpha() for _, caption in entries)
        return entries

    monkeypatch.setattr(figures, "invisibleEye", SimpleNamespace(qicon=SimpleNamespace(paint=paint_eye)))
    monkeypatch.setattr(figures, "_hidden_legend_entries", fade)
    charge = Series("cell", "Cell", "#005599", "", "", 1, "charge", np.array([1., 2.]), np.array([3., 4.]),
                    plot="profiles", point_numbers=np.array([1, 2]), excluded=np.zeros(2, dtype=bool))
    discharge = replace(charge, branch="discharge")
    panel = ComparisonData("profiles", "Capacity", "mAh", "Potential", "V", (charge, discharge))
    studio.show_grid(Page((panel,), grid=GridOptions(rows=1, columns=1)))
    pump(app)
    assert not paints and not faded

    def click_entry():
        (left, bottom, right, top), = [bounds for _, _, _, texts, _ in studio.editor.targets
                                     for kind, _, bounds, _ in texts if kind == "legend_entry"]
        sheet = studio.sheet
        pos = QPoint(round((left + right) * (sheet.width() - 2) / 2),
                      round((1 - (bottom + top) / 2) * (sheet.height() - 2)))
        QTest.mouseClick(sheet, Qt.LeftButton, pos=pos)
        pump(app)

    click_entry()
    curves = studio.editable_page().panels[0].appearance.curves
    assert all(not curves[trace.key].visible for trace in panel.series)
    assert len(paints) == 1 and faded == [.35]

    svg = figures._graph_bytes(*studio.displayed_figure, "svg")
    assert b"<svg" in svg and b"Cell \xc2\xb7 cycle 1" not in svg and b"<image" not in svg
    assert len(paints) == 1 and faded == [.35]

    click_entry()
    curves = studio.editable_page().panels[0].appearance.curves
    assert all(curves[trace.key].visible for trace in panel.series)
    assert len(paints) == 1 and faded == [.35]
