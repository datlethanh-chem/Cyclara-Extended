"""Focused tests for effective-value editors and cosmetic publication changes."""
from dataclasses import replace

import numpy as np
from matplotlib import pyplot as plt
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QLineEdit

from electrochem import plotting
from electrochem.scientific_text import mpl_text, qt_text
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect
from electrochem.studio.plot_controls import edit_curves, format_selection
from electrochem.studio.plot_edit import Annotation, CurveOptions, Typography
from test_comparison import records
from test_studio import app


def test_effective_curve_editor_preserves_mixed_properties_and_previews_symbols(app):
    styles = [CurveOptions(), CurveOptions(line=":", color="#ba3072")]
    effective = [styles[0].model_dump() | {"line": "-", "color": "#3d6aaa", "symbol": "circle", "filled": False},
                 styles[1].model_dump() | {"symbol": "circle", "filled": True}]
    observed = {}

    def interact():
        dialog = QApplication.activeModalWidget()
        combos = dialog.findChildren(QComboBox)
        observed["mixed"] = combos[0].currentIndex()
        symbols = combos[1]
        observed["star"] = not symbols.itemIcon(symbols.findData("star")).isNull()
        observed["selected"] = symbols.currentData()
        symbols.setCurrentIndex(symbols.findData("inverted triangle"))
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()

    QTimer.singleShot(0, interact)
    result = edit_curves(None, "Selected curves", styles, effective)
    assert observed == {"mixed": -1, "star": True, "selected": "circle"}
    assert result == [style.model_copy(update={"symbol": "inverted triangle"}) for style in styles]
    def cancel():
        dialog = QApplication.activeModalWidget()
        dialog.findChild(QLineEdit).setText("Discarded")
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Cancel).click()
    QTimer.singleShot(0, cancel)
    assert edit_curves(None, "Selected curves", styles, effective) is None
    editor = QLineEdit("LiFePO4")
    editor.setSelection(6, 1)
    format_selection(editor, "sub")
    assert editor.text() == "LiFePO<sub>4</sub>"
    assert qt_text(editor.text()) == editor.text()
    assert "mathdefault" in mpl_text("mAh g⁻¹")


def test_publication_hides_diagnostics_and_annotations_leave_limits_unchanged(records, tmp_path):
    a, *_ = records
    data = collect(records, ComparisonSettings({a.dataset_id: Member(cycles="1", branch="charge")}, plot="differential"))
    curve = data.series[0]
    mask = np.arange(len(curve.x)) == 1
    curve = replace(curve, reconstructed=mask, excluded=mask, interpolation={"spacing": "points"})
    data = replace(data, series=(curve,))
    style = data.appearance.model_copy(update={
        "show_excluded": True,
        "title": "LiFePO<sub>4</sub>",
        "title_style": Typography(color="#213c67", bold=True, italic=True),
        "annotations": [Annotation(kind="vertical", x=500.),
                        Annotation(kind="text", x=3., y=0., text="V<sup>2</sup>", style=Typography(italic=True)),
                        Annotation(kind="text", x=3., y=0., text="Hidden", visible=False)],
    })
    baseline = build_figure(data, "nature")
    figure = build_figure(replace(data, appearance=style), "nature")
    try:
        axis = figure.axes[0]
        figure.canvas.draw()
        assert axis.get_xlim() == baseline.axes[0].get_xlim()
        assert axis.get_ylim() == baseline.axes[0].get_ylim()
        assert not axis.collections
        assert [label.get_text() for label in axis.get_legend().get_texts()] == [baseline.axes[0].get_legend().get_texts()[0].get_text()]
        assert "Uniform Q(V) resampling" in [check.detail for check in plotting.check_figure(figure)]
        assert axis.title.get_fontweight() == "bold" and axis.title.get_color() == "#213c67"
        assert len(axis.texts) == 1 and axis.texts[0].get_fontstyle() == "italic"
        np.testing.assert_array_equal(axis.lines[0].get_ydata(), curve.plotted_y)
        exported = plotting.save(figure, tmp_path / "formatted", ("pdf", "svg", "png"), dpi=100)
        assert len(exported) == 3 and all(path.stat().st_size > 0 for path in exported)
    finally:
        plt.close(figure)
        plt.close(baseline)
