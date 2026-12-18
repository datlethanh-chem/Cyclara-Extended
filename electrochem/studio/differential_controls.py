"""Shared differential capacity processing dialog."""
from dataclasses import replace

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QPushButton, QSpinBox, QVBoxLayout,
)


from .differential_preview import add_preview


def edit_differential(parent, current, record=None, open_smoothing=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Differential capacity processing")
    form = QFormLayout(dialog)
    method = QComboBox()
    method.addItem("Original Cyclara (Legacy)", "existing")
    method.addItem("Linear Q(V) interpolation", "qv")
    method.setCurrentIndex(method.findData("existing" if current.method == "existing" else "qv"))
    form.addRow("Calculation method", method)
    historical = current.method in {"linear", "origin"} or (current.method == "qv" and current.conservative)
    compatibility = QCheckBox("Keep this project’s previous interpolation")
    compatibility.setChecked(historical)
    form.addRow(compatibility)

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
    spacing.setCurrentIndex(spacing.findData("interval" if current.method == "linear" else current.spacing))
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
    auto_clean = QCheckBox("Review short voltage excursions automatically")
    auto_clean.setChecked(current.auto_clean)
    tolerance = QDoubleSpinBox()
    tolerance.setDecimals(3)
    tolerance.setRange(.01, 100.)
    tolerance.setValue(current.tolerance_mV)
    form.addRow(auto_clean)
    form.addRow("Voltage reversal tolerance (mV)", tolerance)
    if record is not None and open_smoothing is not None:
        noise = QPushButton("Noise detection and smoothing…")
        noise.setToolTip("Preview uses this dataset’s currently applied dQ/dV processing settings.")
        noise.clicked.connect(lambda: open_smoothing(record, dialog))
        form.addRow(noise)
    note = QLabel()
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
    kept_rows = set(current.keep_rows)

    def selected_method():
        if method.currentData() == "qv" and historical and compatibility.isChecked():
            return current.method
        return method.currentData()

    def update(*_):
        selected = selected_method()
        fixed_grid = selected in {"origin", "qv"}
        modern = selected == "qv"
        fixed_points = fixed_grid and spacing.currentData() == "points"
        form.setRowVisible(compatibility, historical and method.currentData() == "qv")
        for row in (spacing, lower, upper):
            form.setRowVisible(row, fixed_grid)
        form.setRowVisible(point_row, fixed_points)
        form.setRowVisible(grid, not fixed_points)
        conservative = modern and historical and compatibility.isChecked()
        use_gap_limits = selected == "linear" or conservative
        for row in (gap, count):
            form.setRowVisible(row, use_gap_limits)
            row.setEnabled(use_gap_limits)
        count.setEnabled(use_gap_limits and gap.value() > 0)
        form.setRowVisible(auto_clean, modern)
        form.setRowVisible(tolerance, modern)
        tolerance.setEnabled(modern and auto_clean.isChecked())
        if method.currentData() == "existing":
            note.setText("")
        elif historical and compatibility.isChecked():
            note.setText("Turn off project compatibility to use sorted XY interpolation.")
        elif record is not None and record.automatic_voltage_exclusions and auto_clean.isChecked():
            note.setText("Data Cleaning’s automatic exclusions are already applied. ICA skips a second noise review.")
        else:
            note.setText("Linear Q(V) sorts retained voltage–capacity pairs, then interpolates capacity before differentiation.")

    def proposed():
        try:
            return replace(current, method=selected_method(), bin_mV=interval.value(),
                           max_gap_mV=gap.value(), max_excluded=count.value(),
                           spacing=spacing.currentData() if selected_method() in {"qv", "origin"} else current.spacing,
                           points=points.value(), minimum_V=None if auto_lo.isChecked() else lo.value(),
                           maximum_V=None if auto_hi.isChecked() else hi.value(),
                           auto_clean=auto_clean.isChecked(), tolerance_mV=tolerance.value(),
                           conservative=(selected_method() == "qv" and historical and compatibility.isChecked()),
                           keep_rows=tuple(sorted(kept_rows)),
                           smoothing=record.differential.smoothing if record is not None else current.smoothing)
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

            def review(choices):
                for row, keep in choices.items():
                    if keep:
                        kept_rows.add(row)
                    else:
                        kept_rows.discard(row)
                window.accept()

            interpolation = record.analysis_interpolation(settings)
            add_preview(QVBoxLayout(window), run, pair, settings.bin_mV, interpolation, on_review=review)
            window.exec()

    for signal in (method.currentIndexChanged, spacing.currentIndexChanged, compatibility.toggled,
                   gap.valueChanged, auto_clean.toggled):
        signal.connect(update)
    preview.clicked.connect(show_preview)
    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    update()
    dialog.resize(470, dialog.sizeHint().height())
    return result if dialog.exec() else None
