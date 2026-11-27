"""The interactive comparison tab."""

from html import escape

import numpy as np

from PySide6.QtCore import QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from . import theme
from .comparison import BASES, BRANCHES, CURVES, PLOTS, ComparisonSettings, Member, collect, write_csv
from .strip import compress

PENS = dict(zip(("-", "--", "-.", ":"), (Qt.SolidLine, Qt.DashLine, Qt.DashDotLine, Qt.DotLine)))


class ComparisonView(QWidget):
    publicationRequested = Signal()
    dataChanged = Signal(object)
    status = Signal(str)

    def __init__(self, records):
        super().__init__()
        self.records = records
        self.settings = ComparisonSettings()
        self._rows = ()
        self._data = None
        self._data_key = None
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.redraw)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        self.plot_picker = self._combo(PLOTS)
        self.plot_picker.setAccessibleName("Comparison plot")
        self.basis = self._combo(BASES)
        self.basis.setAccessibleName("Capacity normalization")
        self.history = QCheckBox("Complete cycling history")
        self.history.setChecked(True)
        self.history.toggled.connect(self._options_changed)
        for widget in (self.plot_picker, self.basis, self.history):
            controls.addWidget(widget)
        controls.addStretch()
        self.csv = QPushButton("Export CSV…")
        self.csv.clicked.connect(self._export_csv)
        self.figure = QPushButton("Publication figure…")
        self.figure.clicked.connect(self.publicationRequested)
        controls.addWidget(self.csv)
        controls.addWidget(self.figure)
        layout.addLayout(controls)

        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("Datasets in comparison")
        self.table.setHorizontalHeaderLabels(("Show", "Dataset label", "Color", "Available cycles", "Cycles", "Branch"))
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._item_changed)
        self.table.setMaximumHeight(162)
        layout.addWidget(self.table)

        shortcut = QHBoxLayout()
        self.shared_cycles = QLineEdit()
        self.shared_cycles.setPlaceholderText("1, 3, 5:10, -1")
        self.shared_cycles.setAccessibleName("Cycle expression for all datasets")
        self.shared_cycles.returnPressed.connect(self._apply_all)
        apply_all = QPushButton("Apply cycles to all")
        apply_all.clicked.connect(self._apply_all)
        shortcut.addWidget(self.shared_cycles, 1)
        shortcut.addWidget(apply_all)
        layout.addLayout(shortcut)

        self.note = QLabel()
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        self.note.setProperty("role", "provisional")
        self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.note)
        self.plot = pg.PlotWidget(axisItems=theme.plain_axes())
        self.plot.setAccessibleName("Comparison overlay")
        self.legend = self.plot.addLegend(colCount=2)
        layout.addWidget(self.plot, 1)
        self._options_changed()

    def _combo(self, values):
        box = QComboBox()
        for value, label in values.items():
            box.addItem(label, value)
        box.currentIndexChanged.connect(self._options_changed)
        return box

    def set_settings(self, settings):
        self.settings = settings
        with QSignalBlocker(self.plot_picker), QSignalBlocker(self.basis), QSignalBlocker(self.history):
            self.plot_picker.setCurrentIndex(self.plot_picker.findData(settings.plot))
            self.basis.setCurrentIndex(self.basis.findData(settings.normalization))
            self.history.setChecked(settings.complete_history)
        self._rows = ()
        self._options_changed()
        self.refresh(True)

    def refresh(self, visible=False):
        records = self.records()
        live = {rec.dataset_id for rec in records}
        self.settings.members = {key: member for key, member in self.settings.members.items() if key in live}
        for rec in records:
            self.settings.members.setdefault(rec.dataset_id, Member(cycles=compress(rec.selected_cycles()) or "1"))
        if visible:
            self._timer.start(0)

    @property
    def has_series(self):
        return self._data is not None and bool(self._data.series)

    def data(self):
        records = self.records()
        options = self.settings.to_dict()
        options.pop("journal")
        options.pop("formats")
        key = (options, tuple((rec.dataset_id, id(rec.valid_run()), rec.analysis_status,
                               rec.label, rec.display_color) for rec in records))
        if key != self._data_key:
            self._data = collect(records, self.settings)
            self._data_key = key
        return self._data

    def _options_changed(self, *_):
        self.settings.plot = self.plot_picker.currentData()
        self.settings.normalization = self.basis.currentData()
        self.settings.complete_history = self.history.isChecked()
        self.history.setEnabled(self.settings.plot not in CURVES)
        self.basis.setEnabled(self.settings.plot not in {"efficiency", "retention"})
        self._timer.start(0)

    def _update_table(self):
        records = self.records()
        rows = []
        for rec in records:
            cycles = rec.available_cycles() if rec.valid_run() is not None else []
            available = compress(cycles)
            if len(available) > 26:
                available = f"{available[:18]}… ({len(cycles)})"
            rows.append((rec.dataset_id, rec.label, rec.display_color, available))
        rows = tuple(rows)
        if rows == self._rows:
            return
        self._rows = rows
        with QSignalBlocker(self.table):
            self.table.clearContents()
            self.table.setRowCount(len(rows))
            for row, (key, label, color, available) in enumerate(rows):
                member = self.settings.members[key]
                checked = QTableWidgetItem()
                checked.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
                checked.setCheckState(Qt.Checked if member.enabled else Qt.Unchecked)
                self.table.setItem(row, 0, checked)
                self.table.setItem(row, 1, QTableWidgetItem(member.label or label))
                button = QPushButton()
                button.setAccessibleName(f"Comparison color for {label}")
                self._color(button, member.color or color)
                button.clicked.connect(lambda _=False, k=key, b=button: self._choose_color(k, b))
                self.table.setCellWidget(row, 2, button)
                cycles = QTableWidgetItem(available or "Unavailable")
                cycles.setFlags(cycles.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, 3, cycles)
                self.table.setItem(row, 4, QTableWidgetItem(member.cycles))
                branches = QComboBox()
                for side in BRANCHES:
                    branches.addItem(side.capitalize(), side)
                branches.setCurrentIndex(branches.findData(member.branch))
                branches.currentIndexChanged.connect(lambda _=0, k=key, b=branches: self._set_branch(k, b))
                branches.setAccessibleName(f"Branches for {label}")
                self.table.setCellWidget(row, 5, branches)
            header_height = self.table.horizontalHeader().height() + 4
            row_height = self.table.verticalHeader().defaultSectionSize()
            self.table.setFixedHeight(min(162, header_height + max(1, len(rows)) * row_height))

    def _item_changed(self, item):
        member = self.settings.members.get(self._rows[item.row()][0])
        if member is None:
            return
        if item.column() == 0:
            member.enabled = item.checkState() == Qt.Checked
        elif item.column() == 1:
            member.label = item.text().strip()
        elif item.column() == 4:
            member.cycles = item.text()
        self._timer.start(0)

    def _set_branch(self, dataset_id, box):
        member = self.settings.members.get(dataset_id)
        if member is not None:
            member.branch = box.currentData()
            self._timer.start(0)

    @staticmethod
    def _color(button, color):
        button.setStyleSheet(f"background-color: {color};")
        button.setToolTip(color)

    def _choose_color(self, dataset_id, button):
        color = QColorDialog.getColor(QColor(button.toolTip()), self, "Comparison color")
        member = self.settings.members.get(dataset_id)
        if color.isValid() and member is not None:
            member.color = color.name()
            self._color(button, member.color)
            self._timer.start(0)

    def _apply_all(self):
        text = self.shared_cycles.text().strip()
        if not text:
            return
        for member in self.settings.members.values():
            member.cycles = text
        self._rows = ()
        self._timer.start(0)

    def redraw(self):
        self._update_table()
        previous = getattr(self, "_drawn", None)
        data = self.data()
        if previous is data:
            return
        self._drawn = data
        self.plot.clear()
        self.legend.clear()
        theme.style_plot(self.plot, xlabel=data.xlabel, ylabel=data.ylabel)
        for trace in data.series:
            color = QColor(trace.color)
            if data.plot in CURVES:
                item = self.plot.plot(trace.x, trace.y, pen=pg.mkPen(color, width=1.4, style=PENS[trace.style]),
                                      connect="finite", name=escape(trace.legend))
                if trace.x.size > 5000 and np.isfinite(trace.x).all() and np.isfinite(trace.y).all():
                    # Set clipping after attachment to its ViewBox. Keep interrupted curves undownsampled.
                    item.setDownsampling(auto=True, method="peak")
                    item.setClipToView(True)
            else:
                charge = trace.branch == "charge"
                self.plot.plot(trace.x, trace.y, pen=None, symbol="o" if charge else "s",
                               symbolPen=color, symbolBrush=None if charge else color, symbolSize=6,
                               name=escape(trace.legend))
        if previous is None or previous.plot != data.plot or previous.xlabel != data.xlabel or previous.ylabel != data.ylabel:
            self.fit()
        warnings = "\n".join(data.warnings)
        if warnings:
            self.note.setText("\n".join(data.warnings[:2]) + ("\nMore details in the tooltip." if len(data.warnings) > 2 else ""))
        else:
            self.note.setText("" if data.series else "Enable a dataset and select cycles with available results.")
        self.note.setToolTip(warnings)
        self.note.setVisible(bool(self.note.text()))
        self.csv.setEnabled(bool(data.series))
        self.figure.setEnabled(bool(data.series))
        self.dataChanged.emit(data)

    def fit(self):
        self.plot.enableAutoRange()

    def restyle(self):
        self._drawn = None
        if self.isVisible():
            self._timer.start(0)

    def _export_csv(self):
        data = self.data()
        if not data.series:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save comparison CSV", "comparison.csv", "CSV (*.csv)")
        if path:
            try:
                write_csv(path, data)
            except OSError as exc:
                self.status.emit(f"Could not save comparison CSV: {exc}")
            else:
                self.status.emit(f"Saved comparison CSV to {path}")
