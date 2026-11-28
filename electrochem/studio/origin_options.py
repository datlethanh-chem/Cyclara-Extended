"""Options shared by plot and batch Origin exports."""
from dataclasses import dataclass

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QListWidget, QListWidgetItem, QPushButton)

from .plot_edit import CurveOptions


@dataclass(frozen=True)
class OriginOptions:
    graphs: bool = True
    scope: str = "selected"
    curve_ids: frozenset[str] = frozenset()
    template: str = ""

    def includes(self, trace, appearance):
        if self.scope == "individual":
            return trace.key in self.curve_ids
        return self.scope != "visible" or appearance.curves.get(trace.key, CurveOptions()).visible


def choose_origin(parent, panels, *, individual=True):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Origin package")
    form = QFormLayout(dialog)
    mode = QComboBox()
    mode.addItem("Data and editable graphs", True)
    mode.addItem("Data only", False)
    scope = QComboBox()
    scope.addItem("All selected curves", "selected")
    scope.addItem("Visible curves only", "visible")
    if individual:
        scope.addItem("Choose curves", "individual")
    curves = QListWidget()
    curves.setSelectionMode(QListWidget.ExtendedSelection)
    keys = {}
    for panel in panels:
        for trace in panel.series:
            if trace.key not in keys:
                item = QListWidgetItem(f"{panel.plot} · {trace.legend}")
                curves.addItem(item)
                keys[curves.count() - 1] = trace.key
    curves.hide()
    scope.currentIndexChanged.connect(lambda: curves.setVisible(scope.currentData() == "individual"))
    template = QPushButton("Choose graph template…")
    path = ""
    def choose():
        nonlocal path
        chosen, _ = QFileDialog.getOpenFileName(dialog, "Origin graph template", path, "Origin templates (*.otpu *.otp)")
        if chosen:
            from pathlib import Path
            path = chosen
            template.setText(Path(path).name)
    template.clicked.connect(choose)
    mode.currentIndexChanged.connect(lambda: template.setEnabled(mode.currentData()))
    form.addRow("Contents", mode)
    form.addRow("Curves", scope)
    form.addRow(curves)
    form.addRow(template)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    form.addRow(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    if not dialog.exec():
        return None
    return OriginOptions(mode.currentData(), scope.currentData(),
                         frozenset(keys[curves.row(item)] for item in curves.selectedItems()), path)
