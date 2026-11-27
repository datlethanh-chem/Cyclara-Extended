"""Shared differential capacity processing dialog."""
from dataclasses import replace

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QSpinBox,
)


def edit_differential(parent, current):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Differential capacity processing")
    form = QFormLayout(dialog)
    method = QComboBox()
    method.addItem("Existing method · preserve cleaning gaps", "existing")
    method.addItem("Linear Q(V) in measurement order", "linear")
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
    note = QLabel("Gap width is measured between the retained points on either side. "
                  "Reconstructed derivative bins are estimates and can affect peak results.")
    note.setWordWrap(True)
    form.addRow(note)
    error = QLabel()
    error.setWordWrap(True)
    form.addRow(error)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    form.addRow(buttons)
    result = None

    def update(change=False):
        linear = method.currentData() == "linear"
        gap.setEnabled(linear)
        count.setEnabled(linear and gap.value() > 0)
        if linear and change and current.method == "existing" and interval.value() == current.bin_mV:
            interval.setValue(5.)

    def save():
        nonlocal result
        try:
            result = replace(current, method=method.currentData(), bin_mV=interval.value(),
                             max_gap_mV=gap.value(), max_excluded=count.value())
        except ValueError as exc:
            error.setText(str(exc))
            return
        dialog.accept()

    method.currentIndexChanged.connect(lambda _: update(True))
    gap.valueChanged.connect(lambda _: update())
    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    update()
    dialog.resize(470, dialog.sizeHint().height())
    return result if dialog.exec() else None
