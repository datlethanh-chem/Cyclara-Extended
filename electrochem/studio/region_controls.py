"""The compact region editor and Evolution's optional comparison panel."""
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QLabel, QListWidget, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from ..composition import chronology
from ..cycling import capacity_basis
from . import theme
from .capacity_regions import REGION_METRICS, CapacityRegion, RegionSettings, directions, measured_profile, sections
from .comparison import BASES, ComparisonSettings, Member
from .comparison_view import ComparisonView
from .model import DATASET_COLORS
from .plot_controls import edit_fields, plot_button
from .plot_edit import PlotAppearance


class RegionDialog(QDialog):
    def __init__(self, parent, rec, focus):
        super().__init__(parent)
        self.setWindowTitle("Configure capacity regions")
        self.rec, self.focus = rec, focus
        self.regions = list(rec.capacity_regions.regions)
        self.result_settings = None
        layout = QVBoxLayout(self)
        self.list = QListWidget()
        layout.addWidget(self.list)
        toolbar = QHBoxLayout()
        for title, handler in (("Add…", self.add), ("Edit…", self.edit), ("Graphical limits…", self.graphical),
                               ("Duplicate", self.duplicate), ("Delete", self.delete)):
            button = QPushButton(title)
            button.clicked.connect(handler)
            toolbar.addWidget(button)
        layout.addLayout(toolbar)
        self.list.itemDoubleClicked.connect(lambda _: self.edit())
        form = QFormLayout()
        self.basis = QComboBox()
        for key, label in {"native": "Dataset basis", **BASES}.items():
            self.basis.addItem(label, key)
        self.basis.setCurrentIndex(self.basis.findData(rec.capacity_regions.normalization))
        self.reference = QSpinBox()
        self.reference.setRange(0, 999_999_999)
        self.reference.setSpecialValueText("Dataset reference cycle")
        self.reference.setValue(rec.capacity_regions.reference_cycle or 0)
        self.history = QCheckBox("Use complete cycling history")
        self.history.setChecked(rec.capacity_regions.complete_history)
        form.addRow("Capacity basis", self.basis)
        form.addRow("Region retention reference", self.reference)
        form.addRow(self.history)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh(0)
        self.resize(530, 350)

    def refresh(self, index):
        self.list.clear()
        for region in self.regions:
            unit = "V" if region.axis == "voltage" else "x"
            self.list.addItem(f"{region.name} · {region.lower:g}–{region.upper:g} {unit} · {region.branch}")
            self.list.item(self.list.count() - 1).setForeground(QColor(region.color))
        self.list.setCurrentRow(min(index, len(self.regions) - 1))

    def name(self, label):
        used = {r.name.strip().casefold() for r in self.regions}
        return next(f"{label} {i}" for i in range(1, len(self.regions) + 2) if f"{label} {i}".casefold() not in used)

    def profile(self, axis, side):
        run = self.rec.valid_run()
        if run is None or not run.all_cycles:
            return None
        selected_cycle = self.focus if self.focus in run.all_cycles else run.all_cycles[0]
        pair = next((pair for pair in run.seg.pairs if pair.index == selected_cycle), None)
        branch = getattr(pair, side) if pair else None
        if branch is None:
            return None
        entry = None
        if axis == "composition" and self.rec.composition:
            entry = chronology(run.tab, run.seg, run.settings, self.rec.composition, [selected_cycle]).get(branch.index)
        return measured_profile(run, branch, axis, entry)

    def edit_fields(self, region):
        fields = (("name", "Region name", str), ("axis", "Coordinate", {"voltage": "Voltage / potential (V)",
                  "composition": "Apparent composition x"} if self.rec.composition or region.axis == "composition"
                  else {"voltage": "Voltage / potential (V)"}),
                  ("lower", "Lower limit", float), ("upper", "Upper limit", float),
                  ("branch", "Branch", {"both": "Both", "charge": "Charge", "discharge": "Discharge"}),
                  ("color", "Region color", "color"))
        return edit_fields(self, "Capacity region", fields, region.model_dump(),
                           lambda values: CapacityRegion.model_validate(region.model_dump() | values))

    def add(self):
        if len(self.regions) >= 40:
            QMessageBox.information(self, "Capacity regions", "This dataset already has 40 regions.")
            return
        profile = self.profile("voltage", "charge") or self.profile("voltage", "discharge")
        x = profile[0][np.isfinite(profile[0])] if profile is not None else np.empty(0)
        lo, hi = (float(x.min()), float(x.max())) if len(x) else (0., 1.)
        if hi <= lo:
            hi = lo + .1
        initial = CapacityRegion(name=self.name("Region"), lower=lo + (hi - lo) / 4, upper=hi - (hi - lo) / 4,
                                 color=DATASET_COLORS[len(self.regions) % len(DATASET_COLORS)])
        if result := self.edit_fields(initial):
            self.regions.append(result)
            self.refresh(len(self.regions) - 1)

    def edit(self):
        i = self.list.currentRow()
        if i >= 0 and (result := self.edit_fields(self.regions[i])):
            self.regions[i] = result
            self.refresh(i)

    def duplicate(self):
        i = self.list.currentRow()
        if i >= 0 and len(self.regions) < 40:
            source = self.regions[i]
            values = source.model_dump(exclude={"id"}) | {"name": self.name(source.name[:65] + " copy")}
            self.regions.insert(i + 1, CapacityRegion.model_validate(values))
            self.refresh(i + 1)

    def delete(self):
        i = self.list.currentRow()
        if i >= 0:
            self.regions.pop(i)
            self.refresh(i)

    def graphical(self):
        i = self.list.currentRow()
        if i < 0:
            return
        region = self.regions[i]
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Graphical limits · {region.name}")
        layout = QVBoxLayout(dialog)
        choose = QComboBox()
        for side in directions(region.branch):
            choose.addItem(side.capitalize(), side)
        layout.addWidget(choose)
        plot = pg.PlotWidget(axisItems=theme.plain_axes())
        bounds = pg.LinearRegionItem((region.lower, region.upper))
        bounds.setZValue(5)
        label = QLabel()
        layout.addWidget(plot)
        layout.addWidget(label)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def redraw():
            plot.clear()
            profile = self.profile(region.axis, choose.currentData())
            theme.style_plot(plot, xlabel="Apparent composition x" if region.axis == "composition" else "Voltage / potential (V)",
                             ylabel="Cumulative capacity (mAh)")
            buttons.button(QDialogButtonBox.Ok).setEnabled(profile is not None)
            if profile is not None:
                for span in sections(*profile):
                    plot.plot(profile[0][span], profile[1][span], pen=pg.mkPen(region.color, width=1.6))
                plot.addItem(bounds, ignoreBounds=True)
                plot.enableAutoRange()
                describe()
            else:
                label.setText("This cycle and branch has no measured profile on the chosen coordinate.")

        def describe():
            lo, hi = bounds.getRegion()
            label.setText(f"Drag the boundaries · {lo:.6g} to {hi:.6g}")
            buttons.button(QDialogButtonBox.Ok).setEnabled(hi > lo)

        # Keep measured curves readable through the region.
        tint = QColor(region.color)
        tint.setAlpha(45)
        bounds.setBrush(pg.mkBrush(tint))
        choose.currentIndexChanged.connect(redraw)
        bounds.sigRegionChanged.connect(describe)
        redraw()
        dialog.resize(570, 340)
        if dialog.exec():
            lo, hi = bounds.getRegion()
            self.regions[i] = region.model_copy(update={"lower": lo, "upper": hi})
            self.refresh(i)

    def save(self):
        try:
            current = self.rec.capacity_regions
            self.result_settings = RegionSettings.model_validate(current.model_dump() | {
                "regions": self.regions, "normalization": self.basis.currentData(),
                "reference_cycle": self.reference.value() or None, "complete_history": self.history.isChecked()})
        except ValueError as exc:
            QMessageBox.warning(self, "Check capacity regions", str(exc))
            return
        self.accept()


class RegionControls:
    def __init__(self, owner):
        self.owner = owner
        self.controls = QWidget()
        layout = QHBoxLayout(self.controls)
        layout.setContentsMargins(0, 0, 0, 0)
        configure = QPushButton("Configure capacity regions…")
        configure.clicked.connect(self.configure)
        layout.addWidget(configure)
        self.secondary = QComboBox()
        self.secondary.setAccessibleName("Evolution secondary plot")
        self.secondary.addItem("No secondary plot", "none")
        self.secondary.addItem("Peak tracking", "peaks")
        self.secondary.addItem("Capacity contributions", "regions")
        self.secondary.currentIndexChanged.connect(self._secondary_changed)
        layout.addWidget(self.secondary)
        self.metric = QComboBox()
        self.metric.setAccessibleName("Capacity contributions metric")
        for key, name in REGION_METRICS.items():
            self.metric.addItem(name, key)
        self.metric.currentIndexChanged.connect(self._metric_changed)
        self.metric.hide()
        layout.addWidget(self.metric)
        self.origin = plot_button("export", "Export capacity region Origin package…", self.export_origin)
        self.origin.hide()
        layout.addWidget(self.origin)
        layout.addStretch()

        self.view = ComparisonView(lambda: [owner.rec] if owner.rec else [], None, lambda: owner.rec,
                                   detached=True, embedded=True)
        self.view.hide()
        self.view.appearanceEdited.connect(self.appearance_changed)
        self.view.publicationRequested.connect(lambda: owner.publicationRequested.emit("capacity_regions"))
        self.view.detachRequested.connect(lambda: owner.detachRequested.emit("capacity_regions"))
        self.view.status.connect(lambda message: owner.set_note([message]))
        self.publication = plot_button("figure", "Open capacity contributions in Figures",
                                       lambda: owner.publicationRequested.emit("capacity_regions"))
        self.publication.hide()
        layout.insertWidget(layout.count() - 1, self.publication)
        self._key = None

    def settings(self):
        from .strip import compress

        rec = self.owner.rec
        run = rec.valid_run() if rec else None
        if run is None or not rec.capacity_regions.regions:
            return None
        config = rec.capacity_regions
        normalization = capacity_basis(run.settings) if config.normalization == "native" else config.normalization
        return ComparisonSettings(
            {rec.dataset_id: Member(cycles=compress(self.owner.selected) or "1")},
            plot="capacity_regions", normalization=normalization, complete_history=config.complete_history,
            region_metric=config.metric, region_definitions={rec.dataset_id: config},
            appearance={"capacity_regions": rec.plot_appearance.get("capacity_regions", PlotAppearance())})

    def update_results(self):
        settings = self.settings()
        if settings is None:
            if self._key is not None:
                self._key = None
                self.owner.regionResultsChanged.emit([])
            return None
        key = id(self.owner.rec.valid_run()), self.owner.rec.label, settings.to_dict()
        if key != self._key:
            self._key = key
            self.view.set_settings(settings)
            data = self.view.data()
            self.owner.regionResultsChanged.emit(list(data.region_results))
        return self.view.data()

    def configure(self):
        if (rec := self.owner.rec) is not None:
            dialog = RegionDialog(self.owner, rec, self.owner.focus)
            if dialog.exec():
                rec.capacity_regions = dialog.result_settings
                self.update_results()
                self.refresh()
                self.owner.configurationChanged.emit()

    def refresh(self):
        rec = self.owner.rec
        shown = bool(rec and rec.capacity_regions.shown)
        peaks = bool(rec and rec.peak_tracking.shown and not shown)
        self.controls.setEnabled(rec is not None)
        with QSignalBlocker(self.secondary), QSignalBlocker(self.metric):
            self.secondary.setCurrentIndex(self.secondary.findData("regions" if shown else "peaks" if peaks else "none"))
            self.metric.setCurrentIndex(self.metric.findData(rec.capacity_regions.metric if rec else "capacity"))
        available = bool(rec and rec.capacity_regions.regions and rec.valid_run() is not None)
        for widget in (self.view, self.metric, self.origin, self.publication):
            widget.setVisible(shown and available)
        self.owner.tracking.plot.setVisible(peaks)
        self.owner.tracking.shown.hide()
        self.owner.tracking.metric.setVisible(peaks)
        if shown or self._key is not None:
            self.update_results()

    def _secondary_changed(self):
        if (rec := self.owner.rec) is None:
            return
        selected = self.secondary.currentData()
        rec.capacity_regions = rec.capacity_regions.model_copy(update={"shown": selected == "regions"})
        rec.peak_tracking = rec.peak_tracking.model_copy(update={"shown": selected == "peaks"})
        self.owner.redraw()
        if selected == "regions" and not rec.capacity_regions.regions:
            self.owner.set_note(["Configure at least one capacity region to show its contributions."])
        self.owner.configurationChanged.emit()

    def _metric_changed(self):
        if (rec := self.owner.rec) is not None:
            rec.capacity_regions = rec.capacity_regions.model_copy(update={"metric": self.metric.currentData()})
            self.update_results()
            self.owner.configurationChanged.emit()

    def appearance_changed(self):
        if (rec := self.owner.rec) is not None:
            key = "capacity_regions"
            rec.plot_appearance[key] = self.view.settings.appearance.get(key, PlotAppearance())
            self.owner.configurationChanged.emit()

    def export_origin(self):
        data = self.update_results()
        if not data or not data.region_results:
            self.owner.set_note(["Configure a capacity region before exporting."])
            return
        folder = QFileDialog.getExistingDirectory(self.owner, "Choose a folder for the capacity region Origin package")
        if folder:
            from ..origin_export import write_plot_package
            from .origin_options import OriginOptions

            output = Path(folder)
            index = 1
            target = output / "capacity_regions"
            while target.exists():
                index += 1
                target = output / f"capacity_regions_{index}"
            try:
                destination = write_plot_package(target, (data,), OriginOptions())
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self.owner, "Capacity region export failed", str(exc))
            else:
                self.owner.set_note([f"Origin package saved to {destination}"])
