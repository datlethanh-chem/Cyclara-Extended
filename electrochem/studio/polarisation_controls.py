"""Controls for the existing Polarisation workspace and comparison renderer."""
from dataclasses import asdict
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QListWidget,
                               QMessageBox, QPushButton, QVBoxLayout, QWidget)

from ..composition import chronology
from . import theme
from .comparison import ComparisonSettings, Member
from .comparison_view import ComparisonView
from .plot_controls import ReadableCombo, edit_fields, plot_button
from .plot_edit import PlotAppearance
from .polarisation import AXES, MODES, QUANTITIES, UNITS, PeakPair, Position, aligned_profiles, cycle_rows
from .quantitative import write_rows
from .strip import compress
from .tables import Table

REFERENCE_NOTE = ("Voltage hysteresis measures a charge–discharge difference. It can include thermodynamic "
                  "and kinetic contributions. Common-coordinate plots require a shared coulometric anchor, "
                  "confirmed active mass and composition settings in Profiles.")


def edit_settings(parent, config, *, history=False):
    choices = []
    if config.mode in {"curve", "positions"}:
        choices.append(("quantity", "Plot quantity", QUANTITIES))
    if config.mode == "curve":
        choices.extend((("axis", "Horizontal coordinate", AXES), ("grid_points", "Grid points", int)))
    if config.mode not in {"overview", "average_voltage", "energy"}:
        choices.append(("unit", "Difference unit", {"V": "V", "mV": "mV"}))
    if history and config.mode != "overview":
        choices.append(("complete_history", "Use complete cycling history", bool))
    if not choices:
        return None
    return edit_fields(parent, "Polarisation plot settings", choices, config.model_dump(),
                       lambda fields: type(config).model_validate(config.model_dump() | fields))


def show_results(parent, rows, status):
    if not rows:
        status("No polarisation results for the current selection.")
        return
    dialog = QDialog(parent)
    dialog.setWindowTitle("Polarisation results")
    layout = QVBoxLayout(dialog)
    table = Table()
    table.set_rows(rows)
    layout.addWidget(table)
    buttons = QDialogButtonBox(QDialogButtonBox.Close)
    buttons.rejected.connect(dialog.reject)
    export = buttons.addButton("Export CSV…", QDialogButtonBox.ActionRole)

    def save():
        path, _ = QFileDialog.getSaveFileName(dialog, "Export polarisation results", "polarisation.csv", "CSV (*.csv)")
        if path:
            try:
                write_rows(Path(path), [asdict(row) for row in rows])
            except OSError as exc:
                QMessageBox.warning(dialog, "CSV export failed", str(exc))

    export.clicked.connect(save)
    layout.addWidget(buttons)
    dialog.resize(900, 360)
    dialog.exec()


class PolarisationControls:
    def __init__(self, owner, layout):
        self.owner = owner
        self._key = None
        self._legacy_key = None
        bar = QHBoxLayout()
        self.mode = ReadableCombo()
        self.mode.setAccessibleName("Polarisation plot type")
        self.mode.setToolTip(REFERENCE_NOTE)
        for value, label in {"overview": "Average potentials and hysteresis", **MODES}.items():
            self.mode.addItem(label, value)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        bar.addWidget(self.mode, 1)
        self.options = plot_button("properties", "Polarisation plot settings…", self.configure)
        self.positions = QPushButton("Positions…", clicked=lambda: self.edit_definitions("positions"))
        self.pairs = QPushButton("Pair peaks…", clicked=lambda: self.edit_definitions("peak_pairs"))
        self.figure = plot_button("figure", "Open polarisation in Figures",
                                  lambda: owner.publicationRequested.emit("polarisation"))
        self.detach = plot_button("detach", "Open polarisation in Separate Window",
                                  lambda: owner.detachRequested.emit("polarisation"))
        self.origin = plot_button("export", "Export polarisation to Origin…", owner.originRequested.emit)
        for widget in (self.options, self.positions, self.pairs, self.figure, self.detach, self.origin):
            bar.addWidget(widget)
        layout.addLayout(bar)
        self.legacy = QWidget()
        layout.addWidget(self.legacy, 1)
        self.view = ComparisonView(lambda: [owner.rec] if owner.rec else [], None, lambda: owner.rec,
                                   detached=True, embedded=True)
        layout.addWidget(self.view, 1)
        self.view.hide()
        self.view.appearanceEdited.connect(self._save_appearance)

    def settings(self):
        rec = self.owner.rec
        if rec is None or rec.polarisation.mode == "overview":
            return None
        config = rec.polarisation
        settings = ComparisonSettings(
            {rec.dataset_id: Member(cycles=compress(self.owner.selected))},
            plot="polarisation", complete_history=config.complete_history, polarisation=config)
        if appearance := rec.plot_appearance.get(settings.appearance_key):
            settings.appearance[settings.appearance_key] = appearance
        return settings

    def _save(self, config):
        if rec := self.owner.rec:
            rec.polarisation = config
            self.owner.redraw()
            self.owner.configurationChanged.emit()

    def _mode_changed(self):
        if rec := self.owner.rec:
            self._save(rec.polarisation.model_copy(update={"mode": self.mode.currentData()}))

    def configure(self):
        if (rec := self.owner.rec) and (config := edit_settings(self.owner, rec.polarisation, history=True)):
            self._save(config)

    def _save_appearance(self):
        if rec := self.owner.rec:
            key = self.view.settings.appearance_key
            rec.plot_appearance[key] = self.view.settings.appearance.get(key, PlotAppearance())
            self.owner.plotAppearanceChanged.emit()

    def refresh(self):
        rec = self.owner.rec
        mode = rec.polarisation.mode if rec else "overview"
        advanced = mode != "overview"
        with QSignalBlocker(self.mode):
            self.mode.setCurrentIndex(self.mode.findData(mode))
        self.mode.setEnabled(rec is not None)
        for widget in (self.options, self.figure, self.detach, self.origin):
            widget.setVisible(advanced)
        self.positions.setVisible(mode in {"curve", "positions"})
        self.pairs.setVisible(mode == "peaks")
        self.legacy.setVisible(not advanced)
        self.view.setVisible(advanced)
        if advanced:
            self.owner.set_empty(None)
            self.owner.set_note([])
        if rec is None or self.owner.isVisible():
            self.update_results()
        return advanced

    def update_results(self):
        rec = self.owner.rec
        run = rec.valid_run() if rec else None
        settings = self.settings()
        if settings is None:
            key = (rec.dataset_id, rec.label, id(run)) if rec else ()
            if self._key is not None or self._legacy_key != key:
                self._key, self._legacy_key = None, key
                rows = list(cycle_rows(rec, run, sorted(run.all_cycles), "overview")) if run else []
                self.owner.polarisationResultsChanged.emit(rows)
            return
        key = (rec.dataset_id, id(run), rec.label, rec.display_color, rec.composition, rec.peak_tracking,
               rec.capacity_regions, settings.to_dict())
        if key != self._key:
            self._key = key
            self.view.set_settings(settings)
            self.owner.polarisationResultsChanged.emit(list(self.view.data().polarisation_results))

    def edit_definitions(self, field):
        rec = self.owner.rec
        if not rec:
            return
        config = rec.polarisation
        items = list(getattr(config, field))
        positions = field == "positions"
        editor = self._edit_position if positions else self._edit_peak_pair
        title = "Tracking positions" if positions else "Manual charge–discharge peak pairs"
        dialog = QDialog(self.owner)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        entries = QListWidget()
        layout.addWidget(entries)
        commands = QHBoxLayout()
        layout.addLayout(commands)

        def display(index):
            entries.clear()
            for item in items:
                text = f"{item.name} · {item.value:g} {UNITS[item.axis]}" if positions else item.name
                entries.addItem(text)
            entries.setCurrentRow(min(index, len(items) - 1))

        def change(add=False):
            index = len(items) if add else entries.currentRow()
            if index < 0 or (add and len(items) >= 40):
                return
            item = editor(dialog, items[index] if index < len(items) else None)
            if item is not None:
                items[index:index + 1] = [item]
                display(index)

        def remove():
            if (index := entries.currentRow()) >= 0:
                items.pop(index)
                display(index)

        def pick():
            index = entries.currentRow()
            if index >= 0 and (value := self._pick_position(dialog, items[index])) is not None:
                items[index] = items[index].model_copy(update={"value": value})
                display(index)

        for label, action in (("Add…", lambda: change(True)), ("Edit…", change), ("Remove", remove)):
            commands.addWidget(QPushButton(label, clicked=action))
        if positions:
            commands.addWidget(QPushButton("Pick on profile…", clicked=pick))
        entries.itemDoubleClicked.connect(lambda _: change())
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        layout.addWidget(buttons)

        def save():
            try:
                updated = type(config).model_validate(config.model_dump() | {field: [item.model_dump() for item in items]})
            except ValueError as exc:
                QMessageBox.warning(dialog, title, str(exc))
                return
            self._save(updated)
            dialog.accept()

        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        display(0)
        dialog.exec()

    def _edit_position(self, parent, item):
        fields = (("name", "Name", str), ("axis", "Coordinate type", AXES),
                  ("value", "Position (x or mAh/g)", float), ("color", "Color", "color"))
        values = (item or Position(name="Position", value=0., axis=self.owner.rec.polarisation.axis)).model_dump()
        return edit_fields(parent, "Tracking position", fields, values,
                           lambda changes: Position.model_validate(values | changes))

    def _edit_peak_pair(self, parent, item):
        peaks = self.owner.rec.peak_tracking.peaks
        choices = [{peak.id: peak.label for peak in peaks if peak.branch == branch}
                   for branch in ("charge", "discharge")]
        if not all(choices):
            QMessageBox.information(parent, "Pair peaks", "Create a charge and a discharge peak track in dQ/dV Evolution first.")
            return None
        values = (item or PeakPair(name="Peak pair", charge_id=next(iter(choices[0])),
                                  discharge_id=next(iter(choices[1])))).model_dump()
        if item is not None:
            for choice, field in zip(choices, ("charge_id", "discharge_id")):
                if values[field] not in choice:
                    choice[values[field]] = "Unavailable peak track"
        fields = (("name", "Name", str), ("charge_id", "Charge peak", choices[0]),
                  ("discharge_id", "Discharge peak", choices[1]), ("color", "Color", "color"))
        return edit_fields(parent, "Pair peak tracks", fields, values,
                           lambda changes: PeakPair.model_validate(values | changes))

    def _pick_position(self, parent, position):
        rec = self.owner.rec
        run = rec.valid_run()
        cycle = self.owner.focus
        pair = next((p for p in run.seg.pairs if p.index == cycle), None) if run else None
        if pair is None or rec.composition is None:
            QMessageBox.information(parent, "Pick a position", "Select a focused cycle and configure the composition in Profiles.")
            return None
        entries = chronology(run.tab, run.seg, run.settings, rec.composition, [cycle])
        charge, discharge, status = aligned_profiles(run, pair, entries, position.axis)
        if not (charge and discharge):
            QMessageBox.information(parent, "Pick a position", status)
            return None
        dialog = QDialog(parent)
        dialog.setWindowTitle(f"Pick position on cycle {cycle}")
        layout = QVBoxLayout(dialog)
        plot = pg.PlotWidget()
        theme.style_plot(plot, xlabel=f"{AXES[position.axis]} ({UNITS[position.axis]})", ylabel="Potential (V)")
        plot.addLegend()
        ranges = []
        for spans, color, label in ((charge, "#A8507F", "Charge"), (discharge, "#0072B2", "Discharge")):
            for index, (x, y) in enumerate(spans):
                plot.plot(x, y, pen=pg.mkPen(color, width=2), name=label if not index else None)
                ranges.extend((x[0], x[-1]))
        lo, hi = min(ranges), max(ranges)
        value = position.value if lo <= position.value <= hi else (lo + hi) / 2
        line = pg.InfiniteLine(value, angle=90, movable=True, bounds=(lo, hi), pen=pg.mkPen(theme.tokens().selection))
        plot.addItem(line, ignoreBounds=True)
        layout.addWidget(plot)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        dialog.resize(660, 440)
        return float(line.value()) if dialog.exec() else None
