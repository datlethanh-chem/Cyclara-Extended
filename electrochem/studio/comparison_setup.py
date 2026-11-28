"""Editors for the replicate assignments and rate protocols of a comparison."""
from bisect import bisect_left
import csv

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .plot_controls import ReadableCombo, style_icon
from .plot_edit import CurveOptions, SYMBOLS
from .quantitative import RateStage, validate_stages
from .strip import compress


def _item(text):
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    return item


class ReplicateDialog(QDialog):
    def __init__(self, parent, records, settings, appearance):
        super().__init__(parent)
        self.setWindowTitle("Replicate groups")
        self.settings = settings
        self.records = tuple(records)
        self.assignments = {rec.dataset_id: settings.members[rec.dataset_id].group.strip() for rec in records}
        names = (set(self.assignments.values()) | settings.group_styles.keys()) - {""}
        self.styles = {name: settings.group_styles.get(name, CurveOptions()) for name in sorted(names)}
        self.original = {name: name for name in self.styles}

        layout = QVBoxLayout(self)
        self.table = QTableWidget(len(records), 3)
        self.table.setHorizontalHeaderLabels(["Dataset", "Replicate group", "Enabled"])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        for row, rec in enumerate(records):
            member = settings.members[rec.dataset_id]
            self.table.setItem(row, 0, _item(member.label or rec.label))
            self.table.setItem(row, 2, _item("Yes" if member.enabled else "No"))
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.group = ReadableCombo()
        self.group.setAccessibleName("Replicate group")
        row.addWidget(self.group, 1)
        self.assign = QPushButton("Assign selected datasets")
        self.assign.clicked.connect(self._assign)
        row.addWidget(self.assign)
        for text, handler in (("New…", self._new), ("Rename…", self._rename), ("Delete", self._delete)):
            button = QPushButton(text)
            button.clicked.connect(handler)
            row.addWidget(button)
        layout.addLayout(row)

        form = QFormLayout()
        self.label = QLineEdit()
        self.label.setPlaceholderText("Group name + mean")
        self.label.setMaxLength(120)
        self.label.textEdited.connect(self._style)
        self.color = QPushButton("Choose color…")
        self.color.clicked.connect(self._choose_color)
        self.symbol = ReadableCombo()
        for kind in ("default", *SYMBOLS):
            self.symbol.addItem(style_icon("symbol", kind), kind.capitalize(), kind)
        self.symbol.currentIndexChanged.connect(self._style)
        form.addRow("Group legend name", self.label)
        form.addRow("Group color", self.color)
        form.addRow("Group symbol", self.symbol)

        stat = appearance.statistics
        self.enabled = QCheckBox("Calculate replicate statistics")
        self.enabled.setChecked(settings.replicate_statistics or not names)
        self.individuals = QCheckBox("Individual cells")
        self.individuals.setChecked(stat.individuals)
        self.mean = QCheckBox("Group means")
        self.mean.setChecked(stat.mean)
        display = QHBoxLayout()
        display.addWidget(self.individuals)
        display.addWidget(self.mean)
        form.addRow(self.enabled)
        form.addRow("Show", display)
        self.sd = ReadableCombo()
        for key, text in (("none", "None"), ("bars", "Error bars"), ("band", "Shaded area")):
            self.sd.addItem(text, key)
        self.sd.setCurrentIndex(self.sd.findData(stat.sd))
        self.opacity = QDoubleSpinBox()
        self.opacity.setDecimals(1)
        self.opacity.setRange(0, 100)
        self.opacity.setSuffix(" %")
        self.opacity.setValue(stat.opacity * 100)
        form.addRow("Sample standard deviation", self.sd)
        form.addRow("Shading opacity", self.opacity)
        layout.addLayout(form)
        self._initial_display = self._display()

        info = QLabel("Display changes apply to compatible plots in this comparison. Counts use distinct sources "
                      "from enabled cells with current results. Each branch and cycle or stage can have fewer contributors.")
        if settings.plot == "rate":
            info.setText(info.text() + " Rate capability groups use one capacity per cell and stage in Stage summary.")
        info.setWordWrap(True)
        layout.addWidget(info)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.group.currentIndexChanged.connect(self._load_style)
        self._refresh()
        self.resize(670, 450)

    def _refresh(self, selected=""):
        counts = {name: set() for name in self.styles}
        for row, rec in enumerate(self.records):
            name = self.assignments[rec.dataset_id]
            self.table.setItem(row, 1, _item(name or "Ungrouped"))
            if name and self.settings.members[rec.dataset_id].enabled and (run := rec.valid_run()) is not None:
                counts[name].add(run.tab.source_sha256)
        with QSignalBlocker(self.group):
            self.group.clear()
            self.group.addItem("Ungrouped", "")
            for name, sources in counts.items():
                self.group.addItem(f"{name} · {len(sources)} independent", name)
            self.group.setCurrentIndex(self.group.findData(selected))
        self._load_style()

    def _assign(self):
        name = self.group.currentData()
        for index in self.table.selectionModel().selectedRows():
            self.assignments[self.records[index.row()].dataset_id] = name
        self._refresh(name)

    def _name(self, current=""):
        name, ok = QInputDialog.getText(self, "Replicate group", "Group name", text=current)
        name = name.strip()
        if not ok or name == current:
            return None
        if not name or len(name) > 120 or any(k.casefold() == name.casefold() for k in self.styles if k != current):
            QMessageBox.warning(self, "Group name", "Enter a unique group name of 1–120 characters.")
            return None
        return name

    def _new(self):
        if name := self._name():
            self.styles[name] = CurveOptions()
            self.original[name] = None
            self._refresh(name)

    def _rename(self):
        current = self.group.currentData()
        if current and (name := self._name(current)):
            self.styles[name] = self.styles.pop(current)
            self.original[name] = self.original.pop(current)
            self.assignments = {key: name if value == current else value for key, value in self.assignments.items()}
            self._refresh(name)

    def _delete(self):
        name = self.group.currentData()
        if name and QMessageBox.question(self, "Delete replicate group?", f"Remove the group “{name}” and its assignments?",
                                         QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            del self.styles[name]
            del self.original[name]
            self.assignments = {key: "" if value == name else value for key, value in self.assignments.items()}
            self._refresh()

    def _load_style(self):
        name = self.group.currentData()
        style = self.styles.get(name, CurveOptions())
        for widget in (self.label, self.color, self.symbol):
            widget.setEnabled(bool(name))
        self.label.setText(style.label)
        self._set_color(style.color)
        with QSignalBlocker(self.symbol):
            self.symbol.setCurrentIndex(self.symbol.findData(style.symbol))

    def _set_color(self, name):
        self.color.setText(name or "Automatic")
        self.color.setToolTip("Choose a group color or reset it to the palette default.")
        self.color.setStyleSheet(f"border-left: 8px solid {name};" if name else "")

    def _choose_color(self):
        name = self.group.currentData()
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        choose = menu.addAction("Choose color…")
        automatic = menu.addAction("Automatic")
        action = menu.exec(self.color.mapToGlobal(self.color.rect().bottomLeft()))
        if action is choose:
            color = QColorDialog.getColor(QColor(self.styles[name].color), self, "Replicate group color")
            if not color.isValid():
                return
            value = color.name()
        elif action is automatic:
            value = ""
        else:
            return
        self.styles[name] = self.styles[name].model_copy(update={"color": value})
        self._set_color(value)

    def _style(self):
        name = self.group.currentData()
        if name:
            self.styles[name] = self.styles[name].model_copy(update={
                "label": self.label.text().strip(), "symbol": self.symbol.currentData()})

    def _display(self):
        return {"individuals": self.individuals.isChecked(), "mean": self.mean.isChecked(),
                "sd": self.sd.currentData(), "opacity": self.opacity.value() / 100}

    def display_changes(self):
        return {key: value for key, value in self._display().items() if value != self._initial_display[key]}


_STAGE_COLUMNS = ("Label", "First cycle", "Last cycle", "Match ID", "Shade", "Boundaries",
                  "Label position", "Color", "Label fraction")


class RateStageDialog(QDialog):
    def __init__(self, parent, records, members, apply):
        super().__init__(parent)
        self.setWindowTitle("Configure rate stages")
        self.apply_stages = apply
        self.records = {rec.dataset_id: rec for rec in records}
        self.original = {key: list(members[key].stages) for key in self.records}
        self.rows = {key: [self._values(stage) for stage in stages] for key, stages in self.original.items()}
        self.current = None
        self.cycles = {key: sorted(run.all_cycles) if (run := rec.valid_run()) is not None else []
                       for key, rec in self.records.items()}
        self.names = {key: members[key].label or rec.label for key, rec in self.records.items()}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.labels = QLineEdit()
        self.labels.setPlaceholderText("C/10, C/5, C/2, 1C, 2C, 5C, C/10 recovery")
        form.addRow("Ordered C-rate labels", self.labels)
        numeric = QHBoxLayout()
        self.start = QSpinBox()
        self.start.setAccessibleName("Starting cycle")
        self.start.setRange(1, 999_999_999)
        self.length = QSpinBox()
        self.length.setAccessibleName("Cycles per stage")
        self.length.setRange(1, 999_999_999)
        self.length.setValue(3)
        generate = QPushButton("Generate for checked datasets")
        generate.clicked.connect(self._generate)
        numeric.addWidget(QLabel("Starting cycle"))
        numeric.addWidget(self.start)
        numeric.addWidget(QLabel("Cycles per stage"))
        numeric.addWidget(self.length)
        numeric.addWidget(generate, 1)
        form.addRow(numeric)
        layout.addLayout(form)

        body = QHBoxLayout()
        cells = QVBoxLayout()
        self.datasets = QListWidget()
        self.datasets.setAccessibleName("Rate stage datasets")
        for key, cycles in self.cycles.items():
            item = QListWidgetItem(self.names[key], self.datasets)
            item.setData(Qt.UserRole, key)
            item.setToolTip(f"Available cycles: {compress(cycles)}" if cycles else "Current results unavailable")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if members[key].enabled and cycles else Qt.Unchecked)
        cells.addWidget(QLabel("Datasets"))
        cells.addWidget(self.datasets, 1)
        body.addLayout(cells, 1)
        stages = QVBoxLayout()
        self.context = QLabel()
        self.context.setTextFormat(Qt.PlainText)
        stages.addWidget(self.context)
        self.table = QTableWidget(0, len(_STAGE_COLUMNS))
        self.table.setAccessibleName("Protocol for selected dataset")
        self.table.setHorizontalHeaderLabels(_STAGE_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for column in range(len(_STAGE_COLUMNS)):
            self.table.setColumnWidth(column, 158 if column == 0 else 84)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        stages.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, handler in (("Add stage", self._add), ("Remove selected", self._remove)):
            button = QPushButton(text)
            button.clicked.connect(handler)
            row.addWidget(button)
        stages.addLayout(row)
        body.addLayout(stages, 3)
        layout.addLayout(body, 1)

        note = QLabel("Select a dataset to edit its ranges. Check the datasets to receive the generated protocol. "
                      "Matching IDs link stages across cells. Blank IDs match by protocol order and label.")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Apply).clicked.connect(lambda: self._submit(False))
        buttons.accepted.connect(lambda: self._submit(True))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.datasets.currentItemChanged.connect(self._select)
        self.datasets.setCurrentRow(0)
        self.resize(820, 425)

    @staticmethod
    def _values(stage):
        return (stage.label, str(stage.start), str(stage.end), stage.match_id,
                "1" if stage.shade else "0", "1" if stage.boundaries else "0",
                stage.position, stage.color, f"{stage.label_fraction:g}")

    def _read(self):
        if self.current is not None:
            self.rows[self.current] = [tuple(self.table.item(row, col).text().strip() for col in range(len(_STAGE_COLUMNS)))
                                       for row in range(self.table.rowCount())]

    def _load(self):
        self.table.setRowCount(0)
        for values in self.rows[self.current]:
            self._add(values)
        cycles = self.cycles[self.current]
        summary = compress(cycles)
        if len(summary) > 55:
            summary = summary[:52] + "…"
        self.context.setText(f"Available cycles: {summary} ({len(cycles)})" if cycles else "Current results unavailable.")

    def _select(self, item):
        self._read()
        if item is not None:
            self.current = item.data(Qt.UserRole)
            self._load()

    def _add(self, values=None):
        if self.current is not None:
            row = self.table.rowCount()
            self.table.insertRow(row)
            for col, value in enumerate(values or ("", "", "", "", "1", "1", "top", "", "0.5")):
                self.table.setItem(row, col, QTableWidgetItem(value))

    def _remove(self):
        for row in sorted((index.row() for index in self.table.selectionModel().selectedRows()), reverse=True):
            self.table.removeRow(row)

    def _validate(self, key, stages):
        available = self.cycles[key]
        for stage in validate_stages(stages):
            index = bisect_left(available, stage.start)
            if (not available or stage.start < available[0] or stage.end > available[-1]
                    or index == len(available) or available[index] > stage.end):
                raise ValueError(f"{self.names[key]}: {stage.label} ({stage.start}–{stage.end}) "
                                 "needs a range within the available cycles with at least one observed cycle.")

    def _generate(self):
        self._read()
        try:
            labels = [label.strip() for label in next(csv.reader([self.labels.text()], strict=True), [])]
            if not labels or not all(labels):
                raise ValueError("Enter the experimental C-rate labels in order.")
            targets = [self.datasets.item(i).data(Qt.UserRole) for i in range(self.datasets.count())
                       if self.datasets.item(i).checkState() == Qt.Checked]
            if not targets:
                raise ValueError("Check at least one dataset.")
            first, length = self.start.value(), self.length.value()
            # Uniform protocols match by ordered stage, keeping identical recovery labels distinct.
            generated = [RateStage(label=label, start=first + i * length, end=first + (i + 1) * length - 1)
                         for i, label in enumerate(labels)]
            for key in targets:
                self._validate(key, generated)
        except (ValueError, csv.Error) as exc:
            QMessageBox.warning(self, "Cannot generate rate stages", str(exc))
            return
        for key in targets:
            self.rows[key] = [self._values(stage) for stage in generated]
        self._load()

    def _submit(self, close):
        self._read()
        changes = {}
        for key, rows in self.rows.items():
            if rows == [self._values(stage) for stage in self.original[key]]:
                continue
            try:
                stages = []
                for label, first, last, match, shade, boundaries, position, color, fraction in rows:
                    if shade not in {"0", "1"} or boundaries not in {"0", "1"}:
                        raise ValueError("Shade and Boundaries must be 0 or 1.")
                    stages.append(RateStage(label=label, start=int(first), end=int(last), match_id=match,
                                            shade=shade == "1", boundaries=boundaries == "1",
                                            position=position, color=color, label_fraction=float(fraction)))
                self._validate(key, stages)
                changes[key] = stages
            except ValueError as exc:
                QMessageBox.warning(self, "Invalid rate stages", f"{self.names[key]}\n{exc}")
                return
        if changes:
            self.apply_stages(changes)
            self.original.update(changes)
        if close:
            self.accept()
