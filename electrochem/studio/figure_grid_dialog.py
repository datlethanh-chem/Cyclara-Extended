"""Simple ordered panel selection from a project's existing analyses."""
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QInputDialog, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout)

from .project import FigureGrid
from .publication import GridOptions


def edit_grid(parent, sources, initial=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Compose publication figure")
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    shape = QComboBox()
    for rows, cols in ((1, 1), (1, 2), (2, 1), (2, 2), (1, 3), (3, 1), (2, 3), (3, 2), (3, 3)):
        shape.addItem(f"{rows} × {cols}", (rows, cols))
    options = initial.options if initial is not None else GridOptions()
    shape.setCurrentIndex(shape.findData((options.rows, options.columns)))
    form.addRow("Rows × columns", shape)
    share = {}
    for key, label in (("share_x", "Link compatible X axes"), ("share_y", "Link compatible Y axes"),
                       ("shared_legend", "Use one legend")):
        box = share[key] = QCheckBox(label)
        box.setChecked(getattr(options, key))
        form.addRow(box)
    layout.addLayout(form)
    rows = QListWidget()
    rows.setDragDropMode(QListWidget.InternalMove)
    layout.addWidget(rows)

    def row(name, panel):
        item = QListWidgetItem(f"{panel.label + ' ' if panel.label else ''}{name}")
        item.setData(Qt.UserRole, (name, panel))
        return item

    for i, panel in enumerate(initial.panels if initial else (), 1):
        rows.addItem(row(f"Panel {i} · {panel.study.plot}", panel))

    def choose(replace=False):
        current = rows.currentRow()
        if replace and current < 0 or not sources:
            return
        name, ok = QInputDialog.getItem(dialog, "Panel source", "Saved analysis", list(sources), editable=False)
        if ok:
            selected = sources[name].model_copy(update={"panel_id": uuid4().hex}, deep=True)
            if replace:
                rows.takeItem(current)
                rows.insertItem(current, row(name, selected))
                rows.setCurrentRow(current)
            else:
                rows.addItem(row(name, selected))
                rows.setCurrentRow(rows.count() - 1)

    def label():
        item = rows.currentItem()
        if item is None:
            return
        name, panel = item.data(Qt.UserRole)
        value, ok = QInputDialog.getText(dialog, "Panel label", "Blank for automatic lettering", text=panel.label)
        if ok:
            index = rows.currentRow()
            rows.takeItem(index)
            rows.insertItem(index, row(name, panel.model_copy(update={"label": value[:80]})))
            rows.setCurrentRow(index)

    controls = QHBoxLayout()
    for text, action in (("Add…", choose), ("Replace…", lambda: choose(True)),
                         ("Remove", lambda: rows.takeItem(rows.currentRow()) if rows.currentRow() >= 0 else None),
                         ("Label…", label)):
        button = QPushButton(text)
        button.clicked.connect(lambda _=False, action=action: action())
        controls.addWidget(button)
    layout.addLayout(controls)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    layout.addWidget(buttons)
    result = None

    def save():
        nonlocal result
        r, c = shape.currentData()
        panels = [rows.item(i).data(Qt.UserRole)[1] for i in range(rows.count())]
        try:
            result = FigureGrid(options=GridOptions(rows=r, columns=c,
                                **{key: control.isChecked() for key, control in share.items()}), panels=panels)
        except ValueError as error:
            QMessageBox.warning(dialog, "Check the layout", str(error))
            return
        dialog.accept()

    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    dialog.resize(490, 430)
    return result if dialog.exec() else None
