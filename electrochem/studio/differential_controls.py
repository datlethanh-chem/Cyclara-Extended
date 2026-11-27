"""Shared differential capacity processing dialog."""
from dataclasses import replace

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QPushButton, QSpinBox, QVBoxLayout,
)


from .differential_preview import add_preview


def edit_differential(parent, current, record=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Differential capacity processing")
    form = QFormLayout(dialog)
    method = QComboBox()
    method.addItem("Existing method · preserve cleaning gaps", "existing")
    method.addItem("Linear Q(V) in measurement order", "linear")
    method.addItem("Linear interpolation (Origin-style)", "origin")
    method.setCurrentIndex(method.findData(current.method))
    form.addRow("Calculation method", method)

    interval = QDoubleSpinBox()
    interval.setDecimals(3)
    interval.setRange(min(.1, current.bin_mV), max(1000., current.bin_mV))
    interval.setValue(current.bin_mV)
    presets = QComboBox()
    presets.addItem("Presets")
    for value in (1, 2, 5, 10, 20):
        presets.addItem(f"{value} mV", value)
    presets.activated.connect(lambda index: interval.setValue(presets.itemData(index)) if index else None)
    grid = QHBoxLayout()
    grid.addWidget(interval)
    grid.addWidget(presets)
    form.addRow("Voltage grid / bin (mV)", grid)

    gap = QDoubleSpinBox()
    gap.setDecimals(3)
    gap.setRange(0., 1000.)
    gap.setSpecialValueText("Off")
    gap.setValue(current.max_gap_mV)
    count = QSpinBox()
    count.setRange(1, 1000)
    count.setValue(current.max_excluded)
    form.addRow("Maximum cleaning gap (mV)", gap)
    form.addRow("Maximum consecutive excluded rows", count)
    spacing = QComboBox()
    spacing.addItem("Number of points", "points")
    spacing.addItem("Voltage interval", "interval")
    spacing.setCurrentIndex(spacing.findData(current.spacing))
    form.addRow("Generate voltage grid by", spacing)
    points = QSpinBox()
    points.setRange(3, 100_001)
    points.setValue(current.points)
    presets_n = QComboBox()
    presets_n.addItem("Presets")
    for n in (100, 150, 200, 300, 500, 1000):
        presets_n.addItem(str(n), n)
    presets_n.activated.connect(lambda i: points.setValue(presets_n.itemData(i)) if i else None)
    point_row = QHBoxLayout()
    point_row.addWidget(points)
    point_row.addWidget(presets_n)
    form.addRow("Number of points", point_row)

    def voltage_limit(title, value):
        row = QHBoxLayout()
        auto = QCheckBox("Auto")
        auto.setChecked(value is None)
        spin = QDoubleSpinBox()
        spin.setDecimals(6)
        spin.setRange(-1000, 1000)
        spin.setValue(value or 0)
        spin.setEnabled(value is not None)
        auto.toggled.connect(lambda checked: spin.setEnabled(not checked))
        row.addWidget(auto)
        row.addWidget(spin)
        form.addRow(title, row)
        return row, auto, spin

    lower, auto_lo, lo = voltage_limit("X minimum (V)", current.minimum_V)
    upper, auto_hi, hi = voltage_limit("X maximum (V)", current.maximum_V)
    note = QLabel("Gap width is measured between the retained points on either side. "
                  "Reconstructed derivative bins are estimates and can affect peak results.")
    note.setWordWrap(True)
    form.addRow(note)
    error = QLabel()
    error.setWordWrap(True)
    form.addRow(error)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Ok).setText("Apply and recalculate")
    preview = QPushButton("Preview")
    buttons.addButton(preview, QDialogButtonBox.ActionRole)
    run = record.valid_run() if record is not None else None
    focused = record.focus_cycle if record is not None else None
    pair = next((p for p in run.seg.pairs if p.index == focused), None) if run else None
    if run and pair is None and run.seg.pairs:
        pair = run.seg.pairs[0]
    preview.setEnabled(pair is not None)
    form.addRow(buttons)
    result = None

    def update(change=False):
        linear = method.currentData() == "linear"
        origin = method.currentData() == "origin"
        fixed_points = origin and spacing.currentData() == "points"
        for row in (spacing, lower, upper):
            form.setRowVisible(row, origin)
        form.setRowVisible(point_row, fixed_points)
        form.setRowVisible(grid, not fixed_points)
        form.setRowVisible(gap, not origin)
        form.setRowVisible(count, not origin)
        gap.setEnabled(linear)
        count.setEnabled(linear and gap.value() > 0)
        if linear and change and current.method == "existing" and interval.value() == current.bin_mV:
            interval.setValue(5.)

    def proposed():
        try:
            return replace(current, method=method.currentData(), bin_mV=interval.value(),
                           max_gap_mV=gap.value(), max_excluded=count.value(),
                           spacing=spacing.currentData(), points=points.value(),
                           minimum_V=None if auto_lo.isChecked() else lo.value(),
                           maximum_V=None if auto_hi.isChecked() else hi.value())
        except ValueError as exc:
            error.setText(str(exc))
            return None

    def save():
        nonlocal result
        result = proposed()
        if result is not None:
            dialog.accept()

    def show_preview():
        settings = proposed()
        if settings is not None and pair is not None:
            window = QDialog(dialog)
            window.setWindowTitle(f"Processing preview · cycle {pair.index}")
            window.resize(760, 570)
            add_preview(QVBoxLayout(window), run, pair, settings.bin_mV, settings.interpolation)
            window.exec()

    method.currentIndexChanged.connect(lambda _: update(True))
    spacing.currentIndexChanged.connect(lambda _: update())
    preview.clicked.connect(show_preview)
    gap.valueChanged.connect(lambda _: update())
    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    update()
    dialog.resize(470, dialog.sizeHint().height())
    return result if dialog.exec() else None
