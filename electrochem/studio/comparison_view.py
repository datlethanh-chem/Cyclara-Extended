"""The interactive comparison tab."""

from dataclasses import asdict, replace
from pathlib import Path
from math import isfinite

import numpy as np

from PySide6.QtCore import QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QDialog, QDialogButtonBox, QInputDialog, QMenu, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget, QSplitter,
)
import pyqtgraph as pg

from .capacity_regions import REGION_METRICS, stacks
from .panels import Panel
from . import theme
from .composition_controls import CompositionTopAxis, configure_axes, edit_axes
from .differential_controls import edit_differential
from .comparison import (BASES, BRANCHES, CURVES, PLOTS, REPLICATE_PLOTS, TIME_PLOTS,
                         ComparisonSettings, Member, collect, write_csv)
from .comparison_setup import RateStageDialog, ReplicateDialog
from .gitt_comparison import AXIS_LABELS, GRID_AXES, METRIC_LABELS, PLOT as GITT_COMPARISON, STATISTICS_LABELS, GittComparison, pulses_for
from .gitt_data import DIFFUSION_METHODS, LEGACY_DIFFUSION_METHODS
from .quantitative import write_rows
from .polarisation import MODES
from .strip import compress
from .line_styles import qt_pen
from .plot_edit import (Annotation, CurveOptions, PlotAppearance,
                        branch_legend, curve_effective, curve_presentation, legend_groups, legend_series,
                        legend_visibility, safe_spacing, shown_legend_groups,
                        sd_bounds, visible_curve, visible_uncertainty)
from .plot_clipboard import comparison_columns
from .rate_plot import RateOptions, band_sections, connections
from .plot_controls import (ANNOTATION_FIELDS, MaskCommand, ReadableCombo, apply_pg_axis, clicked_axis,
                            edit_fields, plot_button)



class ComparisonView(QWidget):
    publicationRequested = Signal()
    saveRequested = Signal()
    detachRequested = Signal()
    appearanceEdited = Signal()
    focusRequested = Signal()
    dataChanged = Signal(object)
    status = Signal(str)
    differentialRequested = Signal(str, object)
    smoothingRequested = Signal(object, object)

    compositionRequested = Signal(object)

    def __init__(self, records, undo, active_record, *, detached=False, embedded=False):
        super().__init__()
        self.records = records
        self.active_record = active_record
        self.detached = detached
        self.embedded = embedded
        self.undo = undo
        self.selection = set()
        self.rectangle = None
        self._legend_timer = QTimer(self, singleShot=True)
        self._legend_timer.timeout.connect(self._legend_toggle)
        self._legend_pending = None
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
        self.csv = plot_button("export", "Export CSV…", lambda: self._export_csv())
        self.figure = plot_button("figure", "Create publication figure…", self.publicationRequested)
        controls.addWidget(self.csv)
        controls.addWidget(self.figure)
        self.controls_panel = QWidget()
        self.controls_panel.setLayout(controls)
        layout.addWidget(self.controls_panel)
        split = self.split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)

        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("Datasets in comparison")
        self.table.setHorizontalHeaderLabels(("Show", "Dataset label", "Color", "Available cycles", "Cycles", "Branch"))
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._item_changed)
        self.table.setMinimumHeight(55)
        self.cells_panel = Panel(self.table, "Comparison cell selection")
        self.cells_panel.toggled.connect(self._toggle_cells)
        split.addWidget(self.cells_panel)
        plot_panel = QWidget()
        layout = QVBoxLayout(plot_panel)
        layout.setContentsMargins(0, 0, 0, 0)
        split.addWidget(plot_panel)
        split.setStretchFactor(1, 1)

        shortcut = QHBoxLayout()
        self.shared_cycles = QLineEdit()
        self.shared_cycles.setPlaceholderText("1, 3, 5:10, -1")
        self.shared_cycles.setAccessibleName("Cycle expression for all datasets")
        self.shared_cycles.returnPressed.connect(self._apply_all)
        apply_all = self.apply_all_button = QPushButton("Apply cycles to all")
        apply_all.clicked.connect(self._apply_all)
        shortcut.addWidget(self.shared_cycles, 1)
        shortcut.addWidget(apply_all)
        tools = self.more_button = plot_button("more", "More plotting actions")
        tools.setPopupMode(QToolButton.InstantPopup)
        tools.setMenu(self._plot_actions_menu(tools))
        shortcut.addWidget(tools)
        analysis = self.analysis_button = plot_button("properties", "Analysis")
        analysis.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(analysis)
        self.group_means = menu.addAction("Show replicate mean and SD")
        self.group_means.setCheckable(True)
        self.group_means.toggled.connect(self._set_group_means)
        for title, action in (
            ("Replicate groups…", self._edit_group),
            ("Cell retention reference…", self._edit_reference),
            ("Common retention reference…", self._common_reference),
            ("Configure rate stages…", self._edit_stages),
            ("Rate-stage summary…", lambda: self._results("Rate-stage summary", self.data().stage_summary)),
            ("Measure voltage or capacity…", self._edit_measurement),
            ("Measurement results…", lambda: self._results("Measurement results", self.data().extraction)),
            ("Capacity region results…", lambda: self._results("Capacity regions",
                    [asdict(row) for row in self.data().region_results])),
            ("Polarisation results…", self._polarisation_results),
            ("Clear measurement", lambda: self._set_measurement(None)),
            ("Export individual and group values…", lambda: self._export_csv(original=True)),
        ):
            menu.addAction(title, action)
        analysis.setMenu(menu)
        shortcut.addWidget(analysis)
        self.tools_panel = QWidget()
        self.tools_panel.setLayout(shortcut)
        self.analysis_panel = Panel(self.tools_panel, "Analysis and plot properties")
        layout.addWidget(self.analysis_panel)
        from .plot_interaction import PlotInteraction
        self.interaction = PlotInteraction(self)
        self.plot_toolbar = QHBoxLayout()
        for key, label, handler in (
            ("fit", "Fit plot", self.fit), ("pan", "Pan", None), ("zoom", "Rectangle zoom", None),
            ("select", "Select points", None), ("cursor", "Inspect data", None), ("crosshair", "Crosshair guides", None),
            ("copy", "Copy visible curves as XY columns", self._copy_visible),
            ("detach", "Open in Separate Window", self.detachRequested),
            ("focus", "Focus Plot", self.focusRequested),
        ):
            if detached and key == "detach":
                continue
            if handler is None:
                mode = {"cursor": "inspect", "crosshair": "guides"}.get(key, key)
                self.plot_toolbar.addWidget(self.interaction.button(key, label, mode))
            else:
                self.plot_toolbar.addWidget(plot_button(key, label, handler))
        if not detached and not embedded:
            self.save_button = plot_button("save", "Save comparison…", self.saveRequested)
            self.plot_toolbar.addWidget(self.save_button)
        self.rate_picker = self._combo({"actual": "Actual cycles", "aligned": "Aligned stages", "summary": "Stage summary"})
        self.rate_picker.setAccessibleName("Rate capability coordinate")
        self.rate_metric = self._combo({"mean": "Mean capacity", "final": "Final-cycle capacity"})
        self.rate_metric.setAccessibleName("Rate stage summary statistic")
        self.plot_toolbar.addStretch()
        self.note = plot_button("info", "Processing details", self._show_processing)
        self.plot_toolbar.addWidget(self.note)
        layout.addLayout(self.plot_toolbar)

        setup = QHBoxLayout()
        self.replicate_button = QPushButton("Replicate groups…")
        self.replicate_button.clicked.connect(self._edit_group)
        self.region_metric = self._combo(REGION_METRICS)
        self.region_metric.setAccessibleName("Capacity region result")
        self.region_metric.currentIndexChanged.connect(self._options_changed)
        self.polarisation_mode = self._combo(MODES)
        self.polarisation_mode.setAccessibleName("Polarisation plot type")
        self.polarisation_setup = QPushButton("Plot settings…")
        self.polarisation_setup.clicked.connect(self._edit_polarisation)
        self.rate_setup_button = QPushButton("Configure rate stages…")
        self.rate_setup_button.clicked.connect(self._edit_stages)
        self.gitt_metric = self._combo(METRIC_LABELS)
        self.gitt_metric.setAccessibleName("GITT result")
        self.gitt_axis = self._combo(AXIS_LABELS)
        self.gitt_axis.setAccessibleName("GITT horizontal axis")
        self.gitt_setup = QPushButton("GITT options…")
        self.gitt_setup.clicked.connect(self._edit_gitt)
        for widget in (self.replicate_button, self.rate_setup_button, self.rate_picker, self.rate_metric, self.region_metric,
                       self.polarisation_mode, self.polarisation_setup, self.gitt_metric, self.gitt_axis, self.gitt_setup):
            setup.addWidget(widget)
        setup.addStretch()
        self.setup_panel = QWidget()
        self.setup_panel.setLayout(setup)
        setup.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.setup_panel)
        self.rate_hint = QLabel()
        self.rate_hint.setTextFormat(Qt.PlainText)
        self.rate_hint.setWordWrap(True)
        self.rate_hint.hide()
        layout.addWidget(self.rate_hint)

        self.plot = pg.PlotWidget(axisItems=theme.plain_axes() | {"top": CompositionTopAxis()})
        self.plot.setAccessibleName("Comparison overlay")
        self.interaction.register(self.plot)
        self.interaction.changed.connect(self._interaction_changed)
        from .legend_item import plot_legend
        self.legend = plot_legend(self.plot)
        self.legend.setToolTip("Click an entry to toggle a curve. Drag the box or its corner, and right-click the frame for legend properties.")
        layout.addWidget(self.plot, 1)
        self.cursor = QLabel("Move over the plot to inspect data.")
        self.cursor.setTextFormat(Qt.PlainText)
        self.cursor.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.cursor)
        self.count = QLabel()
        layout.addWidget(self.count)
        self._stage_labels = []
        self.plot.getViewBox().sigRangeChanged.connect(self._position_stage_labels)
        self.plot.scene().sigMouseClicked.connect(self._plot_click)
        self._hover_proxy = pg.SignalProxy(self.plot.scene().sigMouseMoved, rateLimit=30, slot=self._hover)
        self._selection_item = None
        self._items = {}
        self._stacks = {}
        self._options_changed()
        if embedded:
            for widget in (self.controls_panel, self.cells_panel, self.analysis_panel, self.count):
                widget.hide()

    def _plot_actions_menu(self, button):
        menu = QMenu(button)
        if not self.detached and not self.embedded:
            menu.addAction(theme.icon("save"), "Save comparison…", self.saveRequested.emit)
            publish = menu.addAction(theme.icon("figure"), "Create publication figure…", self.publicationRequested.emit)
            menu.addSeparator()
        else:
            publish = None

        appearance = menu.addMenu("Plot appearance")
        appearance.addAction("Plot appearance…", self._edit_general)
        appearance.addAction("Data properties…", self._choose_curve)
        appearance.addAction("X axis…", lambda: self._edit_axis("x"))
        appearance.addAction("Y axis…", lambda: self._edit_axis("y"))
        profile_axes = appearance.addAction("Profile horizontal axes…", self._edit_profile_axes)
        composition = appearance.addAction("Composition parameters…", self._edit_composition)
        processing = appearance.addAction("dQ/dV processing…", self._change_processing)
        appearance.addSeparator()
        appearance.addAction("Add annotation…", self._annotate)
        appearance.addAction("Clear annotations", lambda: self._change_appearance(annotations=[]))
        appearance.addAction("Reset appearance", self._reset_appearance)

        copy = menu.addMenu("Copy data")
        copy.addAction(theme.icon("copy"), "Copy visible curves as XY columns", self._copy_visible)
        copy.addAction("Copy selected values", self._copy_selection)
        copy.addAction("Copy plot image", self._copy_plot_image)

        selection = menu.addMenu("Selection and display exclusions")
        selection.addAction("Start / use selection rectangle", self._rectangle_selection)
        selection.addAction("Select X range…", self._select_range)
        selection.addAction("Clear selection", self._clear_selection)
        selection.addSeparator()
        mask_actions = (
            selection.addAction("Exclude selected points from plots", lambda: self.mask_selected(True)),
            selection.addAction("Restore selected points", lambda: self.mask_selected(False)),
            selection.addAction("Restore all points in enabled cells", self._restore_all),
        )
        self.show_excluded = selection.addAction("Show excluded points")
        self.show_excluded.setCheckable(True)
        self.show_excluded.toggled.connect(lambda value: self._change_appearance(show_excluded=value))

        self._reference_menu(menu)
        view = menu.addMenu("View and navigation")
        view.addAction(theme.icon("fit"), "Fit plot", self.fit)
        view.addAction(theme.icon("focus"), "Focus plot", self.focusRequested.emit)
        if not self.detached or self.embedded:
            view.addAction(theme.icon("detach"), "Open in Separate Window", self.detachRequested.emit)
        view.addAction("Reset axis limits to automatic", self._reset_limits)
        view.addAction("Show only the active cell", self._active_cell_only)
        view.addAction("Show all curves", lambda: self._legend_all(True))
        view.addAction("Hide all curves", lambda: self._legend_all(False))

        export = menu.addMenu("Export")
        export.addAction(theme.icon("export"), "Export CSV…", lambda: self._export_csv())
        export.addAction("Export original plotted values…", lambda: self._export_csv(original=True))

        def sync():
            plot = self.settings.plot
            profile_axes.setVisible(plot == "profiles")
            composition.setVisible(not self.detached and plot in {"profiles", "polarisation", "capacity_regions"})
            processing.setVisible(not self.detached and (
                plot in {"differential", "waterfall", "peak_tracking"} or
                (plot == "polarisation" and self.settings.polarisation.mode == "peaks")))
            data = self.data()
            can_mask = (plot not in {"polarisation", "capacity_regions", "peak_tracking"} and
                        any(trace.point_scope for trace in data.series))
            self.show_excluded.setVisible(can_mask)
            for action in mask_actions:
                action.setEnabled(can_mask and not self.detached)
            ready = bool(data.series)
            export.setEnabled(ready)
            if publish is not None:
                publish.setEnabled(ready)

        menu.aboutToShow.connect(sync)
        return menu

    def _toggle_cells(self, opened):
        if not opened and self.split.sizes()[0] > Panel.extent:
            self._cells_height = self.split.sizes()[0]
        self.cells_panel.set_open(opened)
        self.controls_panel.setVisible(opened)
        if opened:
            height = getattr(self, "_cells_height", 120)
            self.split.setSizes([height, max(80, self.split.height() - height)])

    def set_panels(self, cells, tools, focused=False):
        if cells != self.cells_panel.open:
            self._toggle_cells(cells)
        self.cells_panel.set_open(cells)
        self.cells_panel.setVisible(not focused)
        self.controls_panel.setVisible(cells and not focused)
        self.analysis_panel.set_open(tools)
        self.analysis_panel.setVisible(not focused)

    def _combo(self, values):
        box = ReadableCombo()
        for value, label in values.items():
            box.addItem(label, value)
        box.currentIndexChanged.connect(self._options_changed)
        return box

    def set_settings(self, settings):
        self.settings = settings
        self.selection.clear()
        with QSignalBlocker(self.plot_picker), QSignalBlocker(self.basis), QSignalBlocker(self.history):
            self.plot_picker.setCurrentIndex(self.plot_picker.findData(settings.plot))
            self.basis.setCurrentIndex(self.basis.findData(settings.normalization))
            self.history.setChecked(settings.complete_history)
        with QSignalBlocker(self.polarisation_mode):
            mode = settings.polarisation.mode
            self.polarisation_mode.setCurrentIndex(self.polarisation_mode.findData("curve" if mode == "overview" else mode))
        with QSignalBlocker(self.region_metric):
            self.region_metric.setCurrentIndex(self.region_metric.findData(settings.region_metric))
        with QSignalBlocker(self.rate_picker), QSignalBlocker(self.rate_metric):
            self.rate_picker.setCurrentIndex(self.rate_picker.findData(settings.rate.mode))
            self.rate_metric.setCurrentIndex(self.rate_metric.findData(settings.rate.metric))
        with QSignalBlocker(self.gitt_metric), QSignalBlocker(self.gitt_axis):
            self.gitt_metric.setCurrentIndex(self.gitt_metric.findData(settings.gitt_comparison.metric))
            self.gitt_axis.setCurrentIndex(self.gitt_axis.findData(settings.gitt_comparison.axis))
        self._show_rate_controls()
        self._rows = ()
        self._options_changed()
        self.refresh(True)

    def refresh(self, visible=False):
        records = self.records()
        live = {rec.dataset_id for rec in records}
        self.settings.members = {key: member for key, member in self.settings.members.items() if key in live}
        for rec in records:
            self.settings.members.setdefault(rec.dataset_id, Member(cycles=compress(rec.selected_cycles()) or "1",
                                                               enabled=not self.detached))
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
                               rec.label, rec.display_color, frozenset(rec.plot_masks), rec.composition, rec.peak_tracking, rec.capacity_regions,
                               rec.polarisation) for rec in records))
        if self.settings.plot == GITT_COMPARISON:
            key += (tuple((id(rec.loaded.tab) if rec.loaded else None, rec.gitt_parameters, rec.gitt_display,
                           rec.voltage_exclusions, rec.effective_settings()) for rec in records),)
        if key != self._data_key:
            self._data = collect(records, self.settings)
            self._data_key = key
        return self._data

    def _options_changed(self, *_):
        if self.settings.plot != self.plot_picker.currentData():
            self._legend_timer.stop()
            self._legend_pending = None
        self.settings.plot = self.plot_picker.currentData()
        self.settings.normalization = self.basis.currentData()
        self.settings.complete_history = self.history.isChecked()
        gitt = self.settings.plot == GITT_COMPARISON
        if gitt and hasattr(self, "gitt_setup"):
            metric, axis = self.gitt_metric.currentData(), self.gitt_axis.currentData()
            if metric == axis == "equilibrium":
                axis = "step"
                with QSignalBlocker(self.gitt_axis):
                    self.gitt_axis.setCurrentIndex(self.gitt_axis.findData(axis))
            self.settings.gitt_comparison = self.settings.gitt_comparison.model_copy(update={"metric": metric, "axis": axis})
        if hasattr(self, "rate_picker"):
            self.settings.region_metric = self.region_metric.currentData()
            if self.settings.plot == "polarisation" and hasattr(self, "polarisation_mode"):
                self.settings.polarisation = self.settings.polarisation.model_copy(
                    update={"mode": self.polarisation_mode.currentData()})
            self.settings.rate = RateOptions(mode=self.rate_picker.currentData(), metric=self.rate_metric.currentData())
            self._show_rate_controls()
        self.table.setColumnHidden(5, self.settings.plot == "polarisation")
        self.history.setVisible(not gitt)
        self.basis.setVisible(not gitt)
        self.history.setEnabled(self.settings.plot not in CURVES | TIME_PLOTS)
        self.basis.setEnabled(self.settings.plot not in {"efficiency", "retention", "average_voltage", "hysteresis", "polarisation"} | TIME_PLOTS and
                              not (self.settings.plot == "profiles" and self.settings.profile_axes.mode != "capacity"))
        self.table.setHorizontalHeaderLabels(("Show", "Dataset label", "Color", "Available pulses" if gitt else "Available cycles",
                                             "Pulses" if gitt else "Cycles", "Branch"))
        self.apply_all_button.setText("Apply pulses to all" if gitt else "Apply cycles to all")
        self.shared_cycles.setAccessibleName(f"{'Pulse' if gitt else 'Cycle'} expression for all datasets")
        self.shared_cycles.setPlaceholderText("all, or 1, 3, 5:10, -1" if gitt else "1, 3, 5:10, -1")
        self._timer.start(0)

    def _show_rate_controls(self):
        rate = self.settings.plot == "rate"
        supported = self.settings.plot in REPLICATE_PLOTS
        self.setup_panel.setVisible(supported and not self.embedded)
        self.region_metric.setVisible(self.settings.plot == "capacity_regions")
        self.polarisation_mode.setVisible(self.settings.plot == "polarisation")
        self.polarisation_setup.setVisible(self.settings.plot == "polarisation" and
                                          self.settings.polarisation.mode not in {"energy", "average_voltage"})
        self.replicate_button.setVisible(supported)
        self.rate_setup_button.setVisible(rate)
        self.rate_picker.setVisible(rate)
        self.rate_metric.setVisible(rate and self.settings.rate.mode == "summary")
        gitt = self.settings.plot == GITT_COMPARISON
        view = self.settings.gitt_comparison
        self.gitt_metric.setVisible(gitt)
        self.gitt_axis.setVisible(gitt and view.metric != "sqrt_time")
        self.gitt_axis.model().item(self.gitt_axis.findData("equilibrium")).setEnabled(view.metric != "equilibrium")
        self.gitt_setup.setVisible(gitt and (view.metric == "diffusion" or view.horizontal in GRID_AXES))
        if not rate:
            self.rate_hint.hide()

    def _show_processing(self):
        from PySide6.QtWidgets import QPlainTextEdit

        data = self.data()
        dialog = QDialog(self)
        dialog.setWindowTitle("Processing details and warnings")
        layout = QVBoxLayout(dialog)
        info = QPlainTextEdit("\n\n".join(data.warnings) or "No processing messages.")
        info.setReadOnly(True)
        layout.addWidget(info)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(620, 330)
        dialog.exec()

    def _update_table(self):
        gitt = self.settings.plot == GITT_COMPARISON
        records = self.records()
        rows = []
        for rec in records:
            # A queued redraw can see a new record just before refresh registers it.
            member = self.settings.members.get(rec.dataset_id)
            if member is None:
                continue
            cycles = pulses_for(rec) if gitt else rec.available_cycles() if rec.valid_run() is not None else []
            available = compress(cycles)
            if len(available) > 26:
                available = f"{available[:18]}… ({len(cycles)})"
            rows.append((rec.dataset_id, rec.label, rec.display_color, available, member.group, member.retention))
        rows = tuple(rows)
        if rows == self._rows and getattr(self, "_table_is_gitt", None) == gitt:
            return
        self._rows = rows
        self._table_is_gitt = gitt
        with QSignalBlocker(self.table):
            self.table.clearContents()
            self.table.setRowCount(len(rows))
            for row, (key, label, color, available, group, reference) in enumerate(rows):
                member = self.settings.members[key]
                checked = QTableWidgetItem()
                checked.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
                checked.setCheckState(Qt.Checked if member.enabled else Qt.Unchecked)
                self.table.setItem(row, 0, checked)
                name = QTableWidgetItem(member.label or label)
                name.setToolTip(f"Replicate group: {group or 'None'}\nDischarge retention reference: {reference}")
                self.table.setItem(row, 1, name)
                button = QPushButton()
                button.setAccessibleName(f"Comparison color for {label}")
                self._color(button, member.color or color)
                button.clicked.connect(lambda _=False, k=key, b=button: self._choose_color(k, b))
                self.table.setCellWidget(row, 2, button)
                cycles = QTableWidgetItem(available or "Unavailable")
                cycles.setFlags(cycles.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, 3, cycles)
                selection = QTableWidgetItem(member.gitt_pulses if gitt else member.cycles)
                if gitt:
                    selection.setToolTip("Use all, individual pulse numbers, or ranges such as 1, 3:10, -1.")
                self.table.setItem(row, 4, selection)
                branches = QComboBox()
                for side in BRANCHES:
                    branches.addItem(side.capitalize(), side)
                branches.setCurrentIndex(branches.findData(member.branch))
                branches.currentIndexChanged.connect(lambda _=0, k=key, b=branches: self._set_branch(k, b))
                branches.setAccessibleName(f"Branches for {label}")
                self.table.setCellWidget(row, 5, branches)
            header_height = self.table.horizontalHeader().height() + 4
            row_height = self.table.verticalHeader().defaultSectionSize()
            if not getattr(self, "_initial_table_size", False) and rows:
                self._initial_table_size = True
                self.split.setSizes([min(162, header_height + len(rows) * row_height), 380])

    def _item_changed(self, item):
        member = self.settings.members.get(self._rows[item.row()][0])
        if member is None:
            return
        if item.column() == 0:
            member.enabled = item.checkState() == Qt.Checked
        elif item.column() == 1:
            member.label = item.text().strip()
        elif item.column() == 4:
            if self._table_is_gitt:
                member.gitt_pulses = item.text()
            else:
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
            if self.settings.plot == GITT_COMPARISON:
                member.gitt_pulses = text
            else:
                member.cycles = text
        self._rows = ()
        self._timer.start(0)

    def redraw(self):
        self._update_table()
        previous = getattr(self, "_drawn", None)
        before_limits = self.plot.viewRange()
        auto_ranges = tuple(self.plot.getViewBox().autoRangeEnabled())
        data = self.data()
        if previous is data:
            return
        self._drawn = data
        self._stage_labels.clear()
        self.plot.clear()
        self.legend.clear()
        self._items.clear()
        self.rectangle = self._selection_item = None
        appearance = data.appearance
        self._show_rate_controls()
        with QSignalBlocker(self.show_excluded):
            self.show_excluded.setChecked(appearance.show_excluded)
        with QSignalBlocker(self.group_means):
            self.group_means.setChecked(self.settings.replicate_statistics)
        theme.style_plot(self.plot, xlabel=appearance.x.label or data.xlabel, ylabel=appearance.y.label or data.ylabel)
        self.plot.setLogMode(x=appearance.x.logarithmic, y=appearance.y.logarithmic)
        from .plot_properties import draw_legend_title, draw_plot_title
        draw_plot_title(self.plot, appearance)
        if appearance.background:
            self.plot.setBackground(appearance.background)
        if appearance.grid is not None:
            self.plot.showGrid(x=appearance.grid, y=appearance.grid, alpha=0.15)
        self.legend.setLabelTextColor(theme.tokens().ink)
        self.legend.setLabelTextSize(f"{appearance.legend_font_size or appearance.font_size or 9}pt")
        draw_legend_title(self.legend, appearance)
        self._stacks = stacked = stacks(data) if data.stack_regions else {}
        for trace in legend_series(data):
            options, color, line, (marker, _), filled, label = curve_presentation(data, trace)
            shade = QColor(color)
            shade.setAlphaF(options.opacity)
            pen = None if line == "none" else qt_pen(shade, options.width, line)
            symbols = marker
            if marker and options.every > 1:
                symbols = [marker if i % options.every == 0 else None for i in range(len(trace.x))]
            yy = trace.plotted_y
            if data.stack_regions:
                pen, symbols = None, None
            edge = QColor(options.edge_color or color)
            edge.setAlphaF(options.opacity)
            connect = connections(trace)
            if connect is not None:
                connect &= np.isfinite(trace.x) & np.isfinite(yy)
                connect[:-1] &= np.isfinite(trace.x[1:]) & np.isfinite(yy[1:])
            visible = visible_curve(data, trace)
            item = self.plot.plot(trace.x, yy, pen=pen, connect="finite" if connect is None else connect,
                                  symbol=symbols, symbolPen=pg.mkPen(edge, width=options.edge_width), symbolBrush=shade if filled else None,
                                  symbolSize=options.size)
            if data.stack_regions:
                if trace.key in stacked:
                    x, bottom, heights, width = stacked[trace.key]
                    self.plot.addItem(pg.BarGraphItem(x=x, y0=bottom, height=heights, width=width,
                                                      brush=shade, pen=pg.mkPen(edge, width=options.edge_width)))
            elif options.draw == "column" and visible:
                good = np.isfinite(trace.x) & np.isfinite(yy)
                offset = {"charge": -.19, "discharge": .19}.get(trace.branch, 0.)
                self.plot.addItem(pg.BarGraphItem(x=trace.x[good] + offset, height=yy[good], width=.36,
                                                  brush=shade, pen=pg.mkPen(edge, width=options.edge_width)))
            self._items[trace.key] = item
            item.setVisible(visible)
            if marker is None and trace.x.size > 5000 and np.isfinite(trace.x).all() and np.isfinite(yy).all():
                item.setDownsampling(auto=True, method="peak")
                item.setClipToView(True)
            if visible and trace.reconstructed is not None:
                mask = trace.reconstructed & np.isfinite(yy)
                if mask.any():
                    self.plot.plot(trace.x[mask], yy[mask], pen=None, symbol="o", symbolSize=6,
                                   symbolBrush=None, symbolPen=shade)
            if visible_uncertainty(data, trace):
                stats = appearance.statistics
                x = self._transform(trace.x, appearance.x)
                y = self._transform(yy, appearance.y)
                lo, hi = (self._transform(values, appearance.y) for values in sd_bounds(trace))
                good = np.isfinite(x) & np.isfinite(y) & np.isfinite(lo) & np.isfinite(hi)
                shade_color = QColor(stats.color or color)
                if stats.sd == "bars" and good.any():
                    self.plot.addItem(pg.ErrorBarItem(x=x[good], y=y[good], bottom=y[good] - lo[good],
                                                      top=hi[good] - y[good], pen=pg.mkPen(shade_color)))
                if stats.sd == "band":
                    edge_pen = pg.mkPen(shade_color, width=.8) if stats.boundaries else None
                    shade_color.setAlphaF(stats.opacity)
                    for section in band_sections(trace, x, lo, hi):
                        lower = pg.PlotCurveItem(x[section], lo[section], pen=edge_pen)
                        upper = pg.PlotCurveItem(x[section], hi[section], pen=edge_pen)
                        self.plot.addItem(lower)
                        self.plot.addItem(upper)
                        band = pg.FillBetweenItem(lower, upper, brush=pg.mkBrush(shade_color))
                        band.setZValue(-5)
                        self.plot.addItem(band)
            if visible and appearance.show_excluded and trace.excluded.any():
                excluded = self.plot.plot(trace.x[trace.excluded], trace.y[trace.excluded], pen=None, symbol="x",
                                          symbolPen="#888888", symbolSize=6)
                excluded._cyclara_snap = False
        groups = dict(legend_groups(data))
        for label, group in shown_legend_groups(data):
            representative = next((t for t in group if visible_curve(data, t)), group[0])
            item = self._items[representative.key]
            if data.stack_regions:
                opts, color, *_ = curve_presentation(data, representative)
                shade = QColor(color)
                shade.setAlphaF(opts.opacity)
                item = pg.PlotDataItem([], [], pen=None, symbol="s", symbolBrush=shade, symbolPen=pg.mkPen(shade))
            self._add_legend_entry(item, label, groups[label], appearance.font)
        if branch_legend(data):
            shade = QColor(theme.tokens().ink)
            for branch in ("charge", "discharge"):
                group = [trace for trace in data.series if trace.branch == branch]
                if group:
                    sample = pg.PlotDataItem([], [], pen=None, symbol="o", symbolPen=pg.mkPen(shade),
                                             symbolBrush=shade if branch == "discharge" else None)
                    self._add_legend_entry(sample, branch.capitalize(), group, appearance.font)
        self.legend.configure(appearance, lambda value: self._change_appearance(legend_layout=value),
                              lambda: self._edit_general("Legend"))
        self._draw_annotations(appearance)
        self._draw_analysis(data)
        if (previous is None or previous.plot != data.plot or previous.xlabel != data.xlabel
                or previous.ylabel != data.ylabel or any(
                    getattr(previous.appearance, side).low != getattr(appearance, side).low
                    or getattr(previous.appearance, side).high != getattr(appearance, side).high
                    or getattr(previous.appearance, side).range_mode != getattr(appearance, side).range_mode
                    or getattr(previous.appearance, side).logarithmic != getattr(appearance, side).logarithmic
                    for side in ("x", "y"))):
            self.fit()
        self._position_stage_labels()
        ranges = self.plot.getViewBox().viewRange()
        for index, (name, axis_settings) in enumerate((("bottom", appearance.x), ("left", appearance.y))):
            axis = self.plot.getAxis(name)
            axis.tick_precision = axis_settings.precision
            interval = safe_spacing(axis_settings, *sorted(ranges[index]))
            levels = [(interval, 0)] if interval is not None else None
            if levels and axis_settings.minor:
                minor = axis_settings.minor_interval or interval / 2
                if minor < interval and abs(ranges[index][1] - ranges[index][0]) <= 500 * minor:
                    levels.append((minor, 0))
            axis.setTickSpacing(levels=levels)
            axis.setStyle(maxTickLevel=2 if axis_settings.minor else 0,
                          tickLength=axis_settings.length * (-1 if axis_settings.direction == "in" else 1))
            axis.setPen(pg.mkPen(theme.tokens().muted, width=axis_settings.width))
            opposite = self.plot.getAxis(("top", "right")[index])
            opposite.setPen(pg.mkPen(theme.tokens().muted, width=axis_settings.width))
            opposite.setStyle(tickLength=axis_settings.length * (-1 if axis_settings.direction == "in" else 1))
            self.plot.getPlotItem().showAxis(("top", "right")[index], appearance.frame == "full")
            axis.picture = None
            apply_pg_axis(self.plot, "x" if index == 0 else "y", axis_settings, appearance)
        if data.secondary:
            apply_pg_axis(self.plot, "top", appearance.top, appearance, linked_range=True)
        if previous and previous.plot == data.plot:
            for i, name in enumerate(("x", "y")):
                old, new = getattr(previous.appearance, name), getattr(appearance, name)
                if not auto_ranges[i] and (old.low, old.high, old.logarithmic, old.range_mode) == (
                        new.low, new.high, new.logarithmic, new.range_mode):
                    (self.plot.setXRange if i == 0 else self.plot.setYRange)(*before_limits[i], padding=0)
        if data.rate and data.rate.mode != "actual" and data.stages:
            self.plot.getAxis("bottom").setTicks([[(i, str(i)) for i in range(1, len(data.stages) + 1)]])
            if appearance.x.low is None and (previous is None or previous.xlabel != data.xlabel
                                            or previous.stages != data.stages):
                self.plot.setXRange(.5, len(data.stages) + .5, padding=0)
        elif data.waterfall is not None:
            from .waterfall import tick_labels
            self.plot.getAxis("bottom" if data.waterfall.vertical else "left").setTicks(
                [tick_labels(data)] if data.waterfall.labels else None)
        self.selection.intersection_update({(trace.dataset_id, trace.point_id(i))
                                            for trace in data.series for i in self._selected_indices(trace)})
        self._draw_selection()
        warnings = "\n".join(data.warnings)
        routine_prefixes = ("Open circles mark", "Fixed-point grids", "Scientific voltage exclusions are applied",
                            "Retention uses", "Rate replicates are aggregated")
        serious = any((not line.startswith(routine_prefixes) and "discharge reference cycle" not in line)
                      or "invalid" in line.lower() for line in data.warnings)
        self.note.setIcon(theme.icon("warn" if serious else "info"))
        detail = warnings or ("No processing messages." if data.series else "Enable a dataset and select cycles with available results.")
        self.note.setToolTip(detail)
        self.note.setAccessibleDescription(detail)
        self.note.setVisible(bool(warnings) or not data.series)
        has_data = bool(data.series)
        if data.rate is not None:
            has_data = any(np.isfinite(trace.plotted_y).any() for trace in data.series)
            self._show_rate_hint(data, has_data)
        self.csv.setEnabled(has_data)
        self.figure.setEnabled(has_data)
        configure_axes(self.plot, data.profile_axes, data.secondary, title=appearance.x.label or data.xlabel,
                       frame=appearance.frame == "full", fit=appearance.x.low is None and appearance.x.range_mode != "auto" and (
                           previous is None or previous.profile_axes != data.profile_axes))
        if appearance.x.reversed:
            self.plot.getViewBox().invertX(True)
        self.dataChanged.emit(data)

    def _show_rate_hint(self, data, has_data):
        members = [member for member in self.settings.members.values() if member.enabled]
        if not members:
            hint = "Enable a dataset to plot rate capability."
        elif data.rate.mode != "actual" and not any(member.stages for member in members):
            hint = "Add the experimental protocol with Configure rate stages to use this view."
        elif not data.series and data.warnings:
            hint = f"No rate data to plot. {data.warnings[0]}"
        else:
            hint = ("No measured capacity for the selected branches and cycles. Check the rate ranges, "
                    "normalization, or Complete cycling history.")
        self.rate_hint.setText(hint)
        self.rate_hint.setVisible(not has_data)

    def _set_group_means(self, enabled):
        self.settings.replicate_statistics = enabled
        self.redraw()

    def _choose_members(self, *, shared=False):
        records = list(self.records())
        if not records:
            self.status.emit("Open a dataset first.")
            return []
        choices = [f"{index}. {rec.label}" for index, rec in enumerate(records, 1)]
        if shared:
            choices.insert(0, "All enabled datasets")
        choice, ok = QInputDialog.getItem(self, "Analysis settings", "Dataset", choices, editable=False)
        if not ok:
            return []
        if shared and choice == choices[0]:
            return [self.settings.members[rec.dataset_id] for rec in records
                    if self.settings.members[rec.dataset_id].enabled]
        return [self.settings.members[records[choices.index(choice) - int(shared)].dataset_id]]

    def _retention_choice(self, initial):
        text, ok = QInputDialog.getText(self, "Retention reference",
                                        "Discharge reference (default, first, or cycle number)", text=initial)
        if not ok:
            return None
        text = text.lower().strip()
        if text in {"default", "first"}:
            return text
        if text.isascii() and text.isdecimal() and len(text) <= 9 and int(text) > 0:
            return str(int(text))
        QMessageBox.warning(self, "Retention reference", "Enter default, first, or a positive cycle number.")
        return None

    def _edit_group(self):
        records = list(self.records())
        if not records:
            self.status.emit("Open a dataset first.")
            return
        current = self.data().appearance
        dialog = ReplicateDialog(self, records, self.settings, current)
        if not dialog.exec():
            return
        previous = {member.group.strip() for member in self.settings.members.values()} | self.settings.group_styles.keys()
        names = {original: name for name, original in dialog.original.items() if original is not None}
        for key, group in dialog.assignments.items():
            self.settings.members[key].group = group
        self.settings.group_styles = dialog.styles
        self.settings.replicate_statistics = dialog.enabled.isChecked()
        if edits := dialog.display_changes():
            keys = (REPLICATE_PLOTS - {GITT_COMPARISON}) | {self.settings.gitt_comparison.appearance_key}
            keys |= {key for key in self.settings.appearance if key.startswith(f"{GITT_COMPARISON}:")}
            for key in sorted(keys):
                default = self.settings.gitt_comparison.default_appearance() if key.startswith(f"{GITT_COMPARISON}:") else PlotAppearance()
                appearance = self.settings.appearance.get(key, default)
                statistics = appearance.statistics.model_copy(update=edits)
                if statistics != appearance.statistics:
                    self.settings.appearance[key] = appearance.model_copy(update={"statistics": statistics})
        for key, appearance in self.settings.appearance.items():
            curves = {}
            for trace, style in appearance.curves.items():
                dataset, *parts = trace.rsplit("/", 3)
                group = dataset.removeprefix("group:")
                if dataset.startswith("group:") and group in previous and group:
                    if group not in names:
                        continue
                    trace = "/".join((f"group:{names[group]}", *parts))
                curves[trace] = style
            if curves != appearance.curves:
                self.settings.appearance[key] = appearance.model_copy(update={"curves": curves})
        self.redraw()

    def _edit_reference(self):
        members = self._choose_members()
        if members and (reference := self._retention_choice(members[0].retention)) is not None:
            members[0].retention = reference
            self.redraw()

    def _common_reference(self):
        members = [member for member in self.settings.members.values() if member.enabled]
        if members and (reference := self._retention_choice(members[0].retention)) is not None:
            for member in members:
                member.retention = reference
            self.redraw()

    def _edit_stages(self):
        records = list(self.records())
        if not records:
            self.status.emit("Open a dataset first.")
            return

        def apply(changes):
            for key, stages in changes.items():
                self.settings.members[key].stages = stages
            self.redraw()

        RateStageDialog(self, records, self.settings.members, apply).exec()

    def _edit_measurement(self):
        self.plot_picker.setCurrentIndex(self.plot_picker.findData("profiles"))
        data = self.data()
        labels = {"voltage_at_capacity": f"{data.y_quantity} at capacity", "capacity_at_voltage": f"Capacity at {data.y_quantity.lower()}"}
        label, ok = QInputDialog.getItem(self, "Measurement", "Extract", list(labels.values()),
                                        list(labels).index(self.settings.extraction_mode), editable=False)
        if not ok:
            return
        mode = next(key for key, value in labels.items() if value == label)
        unit = data.x_unit if mode == "voltage_at_capacity" else data.y_unit
        initial = self.settings.extraction_value if mode == self.settings.extraction_mode else None
        value, ok = QInputDialog.getDouble(self, "Measurement", f"Coordinate ({unit})",
                                           initial or 0, -1e12, 1e12, 9)
        if ok:
            self.settings.extraction_mode = mode
            self._set_measurement(value)
            self._results("Measurement results", self.data().extraction)

    def _set_measurement(self, value):
        self.settings.extraction_value = value
        self.redraw()

    def _edit_polarisation(self):
        from .polarisation_controls import edit_settings

        if config := edit_settings(self, self.settings.polarisation):
            self.settings.polarisation = config
            self._timer.start(0)

    def _edit_gitt(self):
        current = self.settings.gitt_comparison
        fields = []
        if current.metric == "diffusion":
            versions = {rec.gitt_parameters.diffusion_version for rec in self.records()
                        if self.settings.members.get(rec.dataset_id) and self.settings.members[rec.dataset_id].enabled}
            methods = LEGACY_DIFFUSION_METHODS if versions == {"legacy"} else DIFFUSION_METHODS
            fields.extend((("diffusion_method", "Diffusivity method", methods),
                           ("diffusivity_statistics", "Replicate diffusivity statistics", STATISTICS_LABELS)))
        if current.horizontal in GRID_AXES:
            fields.extend((("grid_points", "Common grid points (blank for exact coordinates)", int),
                           ("grid_start", "Grid minimum (blank for automatic)", float),
                           ("grid_end", "Grid maximum (blank for automatic)", float)))
        values = current.model_dump()
        edited = edit_fields(self, "GITT comparison options", fields, values,
                             lambda changes: GittComparison.model_validate(values | changes), changed_only=True)
        if edited is not None:
            self.settings.gitt_comparison = edited
            self.redraw()

    def _polarisation_results(self):
        from .polarisation_controls import show_results

        show_results(self, self.data().polarisation_results, self.status.emit)

    def _results(self, title, rows):
        if not rows:
            self.status.emit(f"{title}: no eligible results for the current comparison.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        keys = [key for key in rows[0] if key not in {"dataset_id", "source_sha256"}]
        table = QTableWidget(len(rows), len(keys))
        table.setHorizontalHeaderLabels([key.replace("_", " ").capitalize() for key in keys])
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        for i, row in enumerate(rows):
            for j, key in enumerate(keys):
                value = row[key]
                table.setItem(i, j, QTableWidgetItem("" if value is None else
                                                      f"{value:.9g}" if isinstance(value, float) else str(value)))
        table.resizeColumnsToContents()
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        export = buttons.addButton("Export CSV…", QDialogButtonBox.ActionRole)

        def save():
            name = ("rate_stages.csv" if "stage" in rows[0] else "capacity_regions.csv"
                    if "region_id" in rows[0] else "measurements.csv")
            path, _ = QFileDialog.getSaveFileName(dialog, "Save results", name, "CSV (*.csv)")
            if path:
                try:
                    write_rows(Path(path), rows)
                except OSError as exc:
                    QMessageBox.warning(dialog, "CSV export failed", str(exc))

        export.clicked.connect(save)
        layout.addWidget(buttons)
        dialog.resize(860, 360)
        dialog.exec()

    def _draw_analysis(self, data):
        axes = data.appearance
        boundaries = set()
        for stage, label in data.stages:
            left, right = self._transform(np.array([stage.start - .5, stage.end + .5]), axes.x)
            if stage.shade:
                area = pg.LinearRegionItem((left, right), movable=False, brush=(128, 128, 128, 28), pen=None)
                area.setZValue(-10)
                self.plot.addItem(area, ignoreBounds=True)
            if stage.boundaries:
                boundaries.update((left, right))
            x = float(self._transform(stage.start - .5 + (stage.end - stage.start + 1) * stage.label_fraction, axes.x))
            item = pg.TextItem(label, color=stage.color or theme.tokens().ink, anchor=(.5, int(stage.position == "bottom")))
            item.setFont(QFont(axes.font or theme.FAMILY, axes.font_size or 9))
            self._stage_labels.append((item, x, stage.position))
            self.plot.addItem(item, ignoreBounds=True)
        for x in boundaries:
            self.plot.addItem(pg.InfiniteLine(x, pen=pg.mkPen("gray", style=Qt.DotLine)), ignoreBounds=True)
        if data.extraction_marker and data.series:
            mode, value = data.extraction_marker
            vertical = mode == "voltage_at_capacity"
            axis = axes.x if vertical else axes.y
            coordinate = self._transform(value, axis)
            if np.isfinite(coordinate):
                line = pg.InfiniteLine(coordinate, angle=90 if vertical else 0, movable=True,
                                       pen=pg.mkPen("#CC6677", width=2, style=Qt.DashLine))
                line.setToolTip("Drag to change the measurement coordinate")
                line.sigPositionChangeFinished.connect(
                    lambda item: self._set_measurement(10.0 ** item.value() if axis.logarithmic else item.value()))
                self.plot.addItem(line, ignoreBounds=True)

    def _position_stage_labels(self, *_):
        lo, hi = self.plot.getViewBox().viewRange()[1]
        for item, x, position in self._stage_labels:
            item.setPos(x, .96 * hi + .04 * lo if position == "top" else .96 * lo + .04 * hi)

    def _edit_composition(self):
        records = list(self.records())
        if not records:
            return
        choices = [f"{i + 1}. {rec.label}" for i, rec in enumerate(records)]
        answer, ok = QInputDialog.getItem(self, "Composition parameters", "Dataset", choices, editable=False)
        if ok:
            self.compositionRequested.emit(records[choices.index(answer)])

    def _edit_profile_axes(self):
        axes = edit_axes(self, self.settings.profile_axes)
        if axes is not None:
            self.settings.profile_axes = axes
            self._options_changed()

    def _interaction_changed(self):
        if self.rectangle is not None and self.interaction.mode != "select":
            self.plot.removeItem(self.rectangle)
            self.rectangle = None
        self.cursor.setVisible(self.interaction.mode in {"inspect", "select"})

    def fit(self):
        self.plot.enableAutoRange()
        data = self.data()
        if (data.profile_axes.mode != "capacity" and data.profile_axes.low is not None
                and data.appearance.x.range_mode != "auto"):
            self.plot.setXRange(data.profile_axes.low, data.profile_axes.high, padding=0)
        appearance = data.appearance
        for settings, apply in ((appearance.x, self.plot.setXRange), (appearance.y, self.plot.setYRange)):
            if settings.low is not None:
                lo, hi = (settings.low, settings.high)
                if settings.logarithmic:
                    lo, hi = np.log10([lo, hi])
                apply(lo, hi, padding=0)

    def restyle(self):
        self._drawn = None
        if self.isVisible():
            self._timer.start(0)

    def _export_csv(self, *, original=False):
        data = self.data()
        if not data.series:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save comparison CSV", "comparison.csv", "CSV (*.csv)")
        if path:
            try:
                write_csv(path, data, original=original)
            except OSError as exc:
                self.status.emit(f"Could not save comparison CSV: {exc}")
            else:
                self.status.emit(f"Saved comparison CSV to {path}")

    def _active_cell_only(self):
        active = self.active_record()
        if active is not None:
            for dataset_id, member in self.settings.members.items():
                member.enabled = dataset_id == active.dataset_id
            self._rows = ()
            self.refresh(True)

    def _change_appearance(self, **fields):
        key = self.settings.appearance_key
        self.settings.appearance[key] = self.data().appearance.model_copy(update=fields)
        self.appearanceEdited.emit()
        self.refresh(True)

    def _reset_appearance(self):
        self.settings.appearance.pop(self.settings.appearance_key, None)
        self.appearanceEdited.emit()
        self.refresh(True)

    def _edit_axis(self, axis):
        from .plot_controls import pg_axis_values
        from .plot_properties import edit_axes

        data = self.data()
        names = ["x", "y"] + (["top"] if data.secondary else [])
        axes = {name: getattr(data.appearance, name) for name in names}
        if (data.profile_axes.mode != "capacity" and data.profile_axes.low is not None
                and axes["x"].low is None and axes["x"].range_mode != "auto"):
            axes["x"] = axes["x"].model_copy(update={"low": data.profile_axes.low, "high": data.profile_axes.high})
        edit_axes(self, axes, {name: pg_axis_values(self.plot, name, value) for name, value in axes.items()},
                  axis, preview=lambda updates: self._change_appearance(**updates), linked_top=data.secondary is not None)

    def _reset_limits(self):
        app = self.data().appearance
        self._change_appearance(x=app.x.model_copy(update={"low": None, "high": None, "range_mode": "auto"}),
                                y=app.y.model_copy(update={"low": None, "high": None, "range_mode": "auto"}))

    def _edit_general(self, tab=None):
        from .plot_properties import edit_appearance, interactive_appearance
        current = self.data().appearance
        def apply(value):
            self.settings.appearance[self.settings.appearance_key] = value
            self.appearanceEdited.emit()
            self.refresh(True)

        data = self.data()
        entries = {label: [trace.key for trace in group] for label, group in legend_groups(data)}
        if branch_legend(data):
            entries.update({branch.title(): [trace.key for trace in data.series if trace.branch == branch]
                            for branch in ("charge", "discharge") if any(t.branch == branch for t in data.series)})
        edit_appearance(self, current, effective=interactive_appearance(self.plot, current), preview=apply,
                        entries=entries, tab=tab)

    def _add_legend_entry(self, item, label, traces, font=""):
        self.legend.add_entry(item, label)
        sample, caption = self.legend.items[-1]
        from .plot_properties import apply_legend_text
        apply_legend_text(self.legend, caption, label, self.data().appearance)
        data = self.data()
        visible = any(visible_curve(data, t) or visible_uncertainty(data, t) for t in traces)
        for entry in (sample, caption):
            entry.setOpacity(1.0 if visible else 0.35)
            entry.mouseClickEvent = lambda ev, group=tuple(traces): self._legend_click(ev, group, label)

    def _legend_click(self, event, traces, label=None):
        event._cyclara_legend = True
        event.accept()
        keys = tuple(t.key for t in traces)
        if event.button() == Qt.RightButton:
            self._curve_menu(traces, event.screenPos(), label)
        elif event.button() == Qt.LeftButton:
            if event.double():
                self._legend_timer.stop()
                self._legend_pending = None
                self._legend_isolate(keys)
            else:
                self._legend_pending = keys
                self._legend_timer.start(QApplication.doubleClickInterval())

    def _legend_toggle(self):
        keys, self._legend_pending = self._legend_pending, None
        if keys:
            show = not any(self._curve_options(key).visible for key in keys)
            self._set_visibility(dict.fromkeys(keys, show))

    def _curve_options(self, key):
        return self.data().appearance.curves.get(key) or CurveOptions()

    def _set_visibility(self, values):
        curves = dict(self.data().appearance.curves)
        for key, visible in values.items():
            curves[key] = self._curve_options(key).model_copy(update={"visible": visible})
        self._change_appearance(curves=curves)

    def _legend_all(self, visible):
        self._set_visibility({trace.key: visible for trace in self.data().series})

    def _legend_isolate(self, selected):
        selected = {selected} if isinstance(selected, str) else set(selected)
        keys = {trace.key for trace in self.data().series}
        restore = {k for k in keys if self._curve_options(k).visible} == selected
        self._set_visibility({k: restore or k in selected for k in keys})

    def _choose_curve(self):
        self._edit_curve()

    def _edit_curve(self, *traces):
        from .plot_properties import DataObject, edit_data

        data = self.data()
        objects = [DataObject(trace.key, trace.label, trace.cycle, trace.branch, trace.legend,
                              self._curve_options(trace.key), curve_effective(data, trace),
                              data.plot in {"capacity", "efficiency", "average_voltage", "hysteresis", "retention", "rate"})
                   for trace in data.series]
        def apply(updates, statistics, groups):
            fields = {"curves": data.appearance.curves | updates, "graphical_groups": groups}
            if statistics is not None:
                fields["statistics"] = statistics
            self._change_appearance(**fields)

        edit_data(self, objects, tuple(trace.key for trace in traces), preview=apply, graphical_groups=data.appearance.graphical_groups, saved_curves=data.appearance.curves,
                  statistics=data.appearance.statistics if data.plot in REPLICATE_PLOTS else None)

    def _copy_xy(self, traces):
        if text := comparison_columns(self.data(), traces):
            QApplication.clipboard().setText(text)
            self.status.emit("Copied plotted columns")

    def _copy_visible(self):
        data = self.data()
        self._copy_xy([trace for trace in data.series if visible_curve(data, trace) or visible_uncertainty(data, trace)])

    def _copy_plot_image(self):
        QApplication.clipboard().setPixmap(self.plot.grab())

    def _curve_menu(self, traces, screen, legend_label=None):
        traces = tuple(traces)
        first = traces[0]
        cycle = tuple(t for t in self.data().series if t.dataset_id == first.dataset_id
                      and t.cycle == first.cycle) if first.cycle is not None else ()
        menu = QMenu(self)
        menu.addAction("Data properties…", lambda: self._edit_curve(*traces))
        data = self.data()
        hidden = set(data.appearance.legend_layout.hidden)
        keys = {trace.key for trace in traces}
        labels = {label for label, group in legend_groups(data) if any(trace.key in keys for trace in group)}
        show = not any(self._curve_options(key).legend_visible for key in keys) or bool(labels & hidden)

        def change_legend():
            if legend_label is not None:
                hidden.add(legend_label)
                self._change_appearance(legend_layout=data.appearance.legend_layout.model_copy(update={"hidden": sorted(hidden)}))
            else:
                curves = legend_visibility(data.appearance, keys, show)
                if show:
                    hidden.difference_update(labels)
                self._change_appearance(curves=curves, legend_layout=data.appearance.legend_layout.model_copy(
                    update={"hidden": sorted(hidden)}))

        menu.addAction("Show in legend" if legend_label is None and show else "Hide from legend", change_legend)
        if len(cycle) > 1 and cycle != traces:
            menu.addAction("Style both branches…", lambda: self._edit_curve(*cycle))
        menu.addAction("Copy curve as XY columns", lambda: self._copy_xy(traces))
        if len(cycle) > 1:
            menu.addAction("Copy cycle as XY columns", lambda: self._copy_xy(cycle))
        menu.addAction("Copy all visible curves as XY columns", self._copy_visible)
        menu.addAction("Copy plot image", self._copy_plot_image)
        menu.addAction("Copy curve appearance", lambda: QApplication.clipboard().setText(
            self._curve_options(first.key).model_dump_json()))
        menu.addAction("Paste curve appearance", lambda: self._paste_curve_options(traces))
        menu.addAction("Reset curve appearance", lambda: self._store_curve_options(traces, None))
        menu.addAction("Isolate curves", lambda: self._legend_isolate([t.key for t in traces]))
        if not self.detached:
            menu.addAction("Open in Separate Window", self.detachRequested.emit)
        menu.exec(screen.toPoint() if hasattr(screen, "toPoint") else screen)

    def _store_curve_options(self, traces, style):
        options = dict(self.data().appearance.curves)
        for trace in traces:
            if style is None:
                options.pop(trace.key, None)
            else:
                options[trace.key] = style if len(traces) == 1 else style.model_copy(
                    update={"label": self._curve_options(trace.key).label})
        self._change_appearance(curves=options)

    def _paste_curve_options(self, traces):
        try:
            style = CurveOptions.model_validate_json(QApplication.clipboard().text())
        except ValueError:
            self.status.emit("The clipboard does not contain Cyclara curve appearance.")
            return
        self._store_curve_options(traces, style)

    def _annotate(self):
        value = edit_fields(self, "Add plot annotation", ANNOTATION_FIELDS, Annotation(kind="text").model_dump(),
                            Annotation.model_validate)
        if value is not None:
            self._change_appearance(annotations=[*self.data().appearance.annotations, value])

    @staticmethod
    def _transform(values, axis):
        if axis.logarithmic:
            values = np.asarray(values, dtype=float)
            with np.errstate(divide="ignore", invalid="ignore"):
                return np.where(values > 0, np.log10(values), np.nan)
        return values

    def _draw_annotations(self, app):
        from .reference_lines import draw_pg_annotations
        draw_pg_annotations(self.plot, app, lambda notes: self._change_appearance(annotations=notes))

    def _reference_menu(self, menu):
        from .reference_lines import reference_menu
        reference_menu(menu, self, lambda: self.plot, lambda: self.data().appearance,
                       lambda notes: self._change_appearance(annotations=notes))

    def _visible_xy(self, data, trace, *, include_means=False):
        eligible = np.isfinite(trace.x) & np.isfinite(trace.y)
        if not include_means or trace.sd is None:
            eligible &= trace.point_numbers >= 0
        item = self._items.get(trace.key)
        if not visible_curve(data, trace) or (item is not None and not item.isVisible()):
            eligible[:] = False
        if not data.appearance.show_excluded:
            eligible &= ~trace.excluded
        x = self._transform(trace.x, data.appearance.x)
        y = self._transform(trace.y, data.appearance.y)
        return x, y, eligible & np.isfinite(x) & np.isfinite(y)

    def _nearest(self, scene, *, include_means=False):
        data = self.data()
        view = self.plot.getViewBox()
        if not view.sceneBoundingRect().contains(scene):
            return None
        point = view.mapSceneToView(scene)
        if data.stack_regions:
            for trace in data.series:
                if trace.key in self._stacks:
                    x, bottom, height, width = self._stacks[trace.key]
                    hits = np.flatnonzero((abs(x - point.x()) <= width / 2) &
                                          (bottom <= point.y()) & (point.y() <= bottom + height))
                    if hits.size:
                        cycle = round(x[hits[0]])
                        index = int(np.searchsorted(trace.x, cycle))
                        if index < trace.x.size and trace.x[index] == cycle:
                            return trace, index
            return None
        dx, dy = map(abs, view.viewPixelSize())
        distance, result = 100.0, None
        if dx <= 0 or dy <= 0:
            return None
        for trace in data.series:
            xx, yy, eligible = self._visible_xy(data, trace, include_means=include_means)
            near = np.flatnonzero(eligible & (abs(xx - point.x()) <= 10 * dx) & (abs(yy - point.y()) <= 10 * dy))
            if near.size:
                metric = ((xx[near] - point.x()) / dx)**2 + ((yy[near] - point.y()) / dy)**2
                pick = int(np.argmin(metric))
                if metric[pick] <= distance:
                    distance, result = metric[pick], (trace, int(near[pick]))
        return result

    def _plot_click(self, event):
        if getattr(event, "_cyclara_legend", False):
            return
        if event.double() or event.button() == Qt.RightButton:
            axis = clicked_axis(self.plot, event.scenePos())
            if axis is not None:
                event.accept()
                self._edit_axis(axis)
                return
        if event.button() not in (Qt.LeftButton, Qt.RightButton) or self.rectangle is not None:
            return
        found = self._nearest(event.scenePos())
        if found:
            trace, index = found
            if event.button() == Qt.RightButton:
                event.accept()
                self._curve_menu((trace,), event.screenPos())
            elif self.interaction.mode == "select":
                key = (trace.dataset_id, trace.point_id(index))
                self.selection.symmetric_difference_update({key})
                self._draw_selection()
        elif event.button() == Qt.RightButton:
            menu = QMenu(self)
            menu.addAction("Data properties…", self._choose_curve)
            menu.addAction("Axis properties…", lambda: self._edit_axis("x"))
            menu.addAction("Plot appearance…", self._edit_general)
            menu.addAction("Clear selection", self._clear_selection)
            self._reference_menu(menu)
            if not self.detached or self.embedded:
                menu.addAction("Open in Separate Window", self.detachRequested.emit)
            menu.addAction("Copy visible curves as XY columns", self._copy_visible)
            menu.addAction("Focus Plot", self.focusRequested.emit)
            event.accept()
            menu.exec(event.screenPos().toPoint())

    def _point_text(self, trace, index):
        data = self.data()
        rate = trace.rate_points[index] if trace.rate_points else None
        if data.plot == GITT_COMPARISON:
            pulse = trace.point_numbers[index]
            context = f" · pulse {pulse}" if pulse > 0 and trace.gitt_pulse is None else ""
        else:
            cycle = (rate.cycle if rate else trace.cycle if trace.cycle is not None
                     else None if data.plot in TIME_PLOTS else int(trace.x[index]))
            context = f" · cycle {cycle}" if cycle is not None else ""
        text = (f"{trace.label}{context} {trace.branch} · "
                f"{trace.x[index]:.17g} {data.x_unit} · {trace.y[index]:.17g} {data.y_unit}")
        if rate and rate.label:
            text += f" · {rate.label} (stage {rate.stage or rate.stage_id})"
            if data.rate.mode == "summary":
                text += f" · {data.rate.metric} over cycles {rate.start}–{rate.end}" if rate.start is not None else " · replicate stage result"
            elif rate.aligned_x is not None:
                text += f" · aligned {rate.aligned_x:.5g}"
        if trace.sd is not None:
            sd = f"{trace.sd[index]:.6g} {trace.sd_unit(data.y_unit)}" if np.isfinite(trace.sd[index]) else "unavailable"
            text += f" · n = {trace.contributors[index]} · sample SD {sd}"
        return text

    def _hover(self, event):
        if self.interaction.mode != "inspect":
            return
        point = self._nearest(event[0], include_means=True)
        if point:
            self.cursor.setText(self._point_text(*point))

    def _select_where(self, predicate):
        data = self.data()
        for trace in data.series:
            x, y, good = self._visible_xy(data, trace)
            for index in np.flatnonzero(good & predicate(trace, x, y)):
                self.selection.add((trace.dataset_id, trace.point_id(index)))
        self._draw_selection()

    def _select_range(self):
        def validate(values):
            lo, hi = values["low"], values["high"]
            if lo is None or hi is None or not (isfinite(lo) and isfinite(hi) and lo <= hi):
                raise ValueError("Enter an increasing, finite X range.")
            return lo, hi

        result = edit_fields(self, "Select an X range", (("low", "From", float), ("high", "To", float)), {}, validate)
        if result is not None:
            lo, hi = result
            self._select_where(lambda trace, x, y: (trace.x >= lo) & (trace.x <= hi))

    def _rectangle_selection(self):
        self.interaction.set_mode("select")
        if self.rectangle is None:
            (x0, x1), (y0, y1) = self.plot.getViewBox().viewRange()
            width, height = (x1 - x0) / 2, (y1 - y0) / 2
            self.rectangle = pg.RectROI((x0 + width / 2, y0 + height / 2), (width, height), pen="#FF9800")
            self.plot.addItem(self.rectangle, ignoreBounds=True)
            self.status.emit("Drag or resize the rectangle, then choose Start / use selection rectangle again.")
        else:
            left, bottom = self.rectangle.pos()
            width, height = self.rectangle.size()
            self._select_where(lambda trace, x, y: (x >= left) & (x <= left + width) &
                               (y >= bottom) & (y <= bottom + height))
            self.plot.removeItem(self.rectangle)
            self.rectangle = None

    def _selected_indices(self, trace):
        prefix = trace.point_scope
        if not prefix:
            return ()
        numbers = [int(key[len(prefix):]) for dataset, key in self.selection
                   if dataset == trace.dataset_id and key.startswith(prefix)]
        return np.flatnonzero(np.isin(trace.point_numbers, numbers)) if numbers else ()

    def _draw_selection(self):
        if self._selection_item is not None:
            self.plot.removeItem(self._selection_item)
        data = self.data()
        xs, ys = [], []
        for trace in data.series:
            for i in self._selected_indices(trace):
                xs.append(trace.x[i])
                ys.append(trace.y[i])
        self._selection_item = pg.PlotDataItem(xs, ys, pen=None, symbol="o", symbolPen="#FF9800",
                                               symbolBrush=None, symbolSize=9)
        self.plot.addItem(self._selection_item, ignoreBounds=True)
        masked = {(trace.dataset_id, trace.point_id(i)) for trace in data.series for i in np.flatnonzero(trace.excluded)}
        self.count.setText(f"{len(self.selection)} selected · {len(masked)} excluded on this plot (display only)")

    def _clear_selection(self):
        self.selection.clear()
        self._draw_selection()

    def mask_selected(self, exclude):
        if self.settings.plot in {"capacity_regions", "polarisation"}:
            self.status.emit("Use the legend to hide curves. These results follow the applied scientific cleaning.")
            return
        updates = {}
        for rec in self.records():
            points = {key for dataset, key in self.selection if dataset == rec.dataset_id}
            old = rec.plot_masks
            new = old | points if exclude else old - points
            if old != new:
                updates[rec.dataset_id] = old, new
        if updates:
            self.selection.clear()
            self.undo.push(MaskCommand(self, updates, "Exclude plot points" if exclude else "Restore plot points"))

    def _restore_all(self):
        updates = {rec.dataset_id: (rec.plot_masks, set()) for rec in self.records() if rec.plot_masks
                   and self.settings.members.get(rec.dataset_id) and self.settings.members[rec.dataset_id].enabled}
        if updates and QMessageBox.question(self, "Restore plot points", "Restore all excluded points in enabled cells?",
                                            QMessageBox.Yes | QMessageBox.Cancel) == QMessageBox.Yes:
            self.selection.clear()
            self.undo.push(MaskCommand(self, updates, "Restore all plot points"))

    def _copy_selection(self):
        selected = [self._point_text(trace, i) for trace in self.data().series for i in self._selected_indices(trace)]
        if selected:
            QApplication.clipboard().setText("\n".join(selected))

    def _change_processing(self):
        records = [rec for rec in self.records() if rec.valid_run() is not None]
        if not records:
            return
        choices = [f"{i + 1}. {rec.label}" for i, rec in enumerate(records)]
        enabled = [rec for rec in records if self.settings.members[rec.dataset_id].enabled]
        shared = "All enabled datasets"
        if len(enabled) > 1:
            choices.append(shared)
        label, ok = QInputDialog.getItem(self, "Differential capacity", "Apply processing to", choices, editable=False)
        if ok:
            targets = enabled if label == shared else [records[choices.index(label)]]
            settings = edit_differential(self, targets[0].differential, targets[0], self.smoothingRequested.emit)
            if settings is not None:
                for rec in targets:
                    self.differentialRequested.emit(rec.dataset_id, replace(
                        settings, peak_pair_window_mV=rec.differential.peak_pair_window_mV,
                        smoothing=rec.differential.smoothing))
