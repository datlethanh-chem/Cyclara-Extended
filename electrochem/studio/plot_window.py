"""Independent desktop windows backed by the same comparison renderer and runs."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QGuiApplication, QShortcut, QUndoStack
from PySide6.QtWidgets import QFileDialog, QMainWindow, QToolBar

from . import theme
from .comparison import PLOTS, ComparisonSettings, Member
from .comparison_view import ComparisonView
from .project import Study
from .strip import compress
from ..cycling import capacity_basis


class PlotWindow(QMainWindow):
    def __init__(self, studio, source):
        super().__init__(studio, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.studio = studio
        self.source = source
        self.linked = True
        self._source_settings = None
        self.resize(900, 650)
        geometry = studio.settings.value(f"plot_windows/{source}/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        screens = QGuiApplication.screens()
        if screens and not any(screen.availableGeometry().intersects(self.frameGeometry()) for screen in screens):
            self.move(screens[0].availableGeometry().center() - self.rect().center())
        self.view = ComparisonView(studio.open_records, QUndoStack(self), lambda: studio.rec, detached=True)
        self.setCentralWidget(self.view)
        QShortcut("Escape", self, activated=self.view.interaction.clear)
        self.view.status.connect(lambda message: self.statusBar().showMessage(message, 7000))
        self.view.publicationRequested.connect(self._export)
        self.view.focusRequested.connect(self._toggle_focus)
        self.view.appearanceEdited.connect(self._appearance_edited)
        self.view.split.splitterMoved.connect(self._remember_table_size)
        table_height = studio.settings.value(f"plot_windows/{source}/table", 120, type=int)
        self.view.split.setSizes([table_height, 400])
        self.view._initial_table_size = bool(table_height)
        self._has_focus = False
        panel_key = f"plot_windows/{source}"
        self.view.set_panels(studio.settings.value(f"{panel_key}/cells", True, type=bool),
                             studio.settings.value(f"{panel_key}/tools", True, type=bool))
        self.view.cells_panel.toggled.connect(lambda on: studio.settings.setValue(f"{panel_key}/cells", on))
        self.view.analysis_panel.toggled.connect(lambda on: studio.settings.setValue(f"{panel_key}/tools", on))

        toolbar = QToolBar("Plot window", self)
        self.addToolBar(toolbar)
        link = QAction("Live linked", self, checkable=True)
        link.setChecked(True)
        link.toggled.connect(self.set_linked)
        toolbar.addAction(link)
        pin = QAction("Always on Top", self, checkable=True)
        pin.toggled.connect(self._pin)
        toolbar.addAction(pin)
        full = QAction("Full screen", self, checkable=True)
        full.setShortcut("F11")
        full.toggled.connect(lambda on: self.showFullScreen() if on else self.showNormal())
        toolbar.addAction(full)
        toolbar.addAction("Save as comparison…", self._save_study)
        toolbar.addAction("Export to Origin…", lambda: self.studio.export_plot_origin(self.view))
        toolbar.addAction(theme.icon("figure"), "Open in Figures", lambda: self.studio.open_detached_publication(self.view))
        self._pending = QTimer(self, singleShot=True, interval=20)
        self._pending.timeout.connect(self.refresh)
        self.refresh()

    def _remember_table_size(self, *_):
        height = self.view.split.sizes()[0]
        if self.view.cells_panel.open and height > 16:
            self.studio.settings.setValue(f"plot_windows/{self.source}/table", height)

    def _pin(self, enabled):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, enabled)
        self.show()

    def _toggle_focus(self):
        self._has_focus = not self._has_focus
        self.view.set_panels(self.view.cells_panel.open, self.view.analysis_panel.open, self._has_focus)

    def _main_settings(self):
        if self.source == "comparison":
            return self.studio.comparison.settings.to_dict()
        if self.source == "polarisation":
            from .views import VoltageView

            view = next(view for view in self.studio.views if isinstance(view, VoltageView))
            return (view.polarisation.settings() or ComparisonSettings(plot=self.source)).to_dict()
        if self.source in {"waterfall", "peak_tracking", "capacity_regions"}:
            from .views import EvolutionView
            view = next(view for view in self.studio.views if isinstance(view, EvolutionView))
            settings = {"waterfall": view.waterfall_settings, "peak_tracking": view.peak_settings,
                        "capacity_regions": view.region_settings}[self.source]()
            return (settings or ComparisonSettings(plot=self.source)).to_dict()
        rec = self.studio.rec
        run = rec.valid_run() if rec else None
        entries = {rec.dataset_id: Member(cycles=compress(rec.selected_cycles()) or "1")} if rec else {}
        settings = ComparisonSettings(entries, plot=self.source,
                                      normalization=capacity_basis(run.settings) if run else "absolute")
        if rec and self.source == "profiles":
            settings.profile_axes = rec.profile_axes
        if rec and (appearance := rec.plot_appearance.get(settings.appearance_key)) is not None:
            from .native_publication import comparison_appearance
            settings.appearance[settings.appearance_key] = comparison_appearance(appearance, self.source)
        return settings.to_dict()

    def _appearance_edited(self):
        if self.linked and self.source == "comparison":
            self.studio.comparison.settings.appearance = {
                key: value.model_copy(deep=True) for key, value in self.view.settings.appearance.items()}
            self._source_settings = self.studio.comparison.settings.to_dict()
            self.studio.comparison.refresh(True)
        elif self.linked and self.studio.rec is not None:
            key = self.view.settings.appearance_key
            appearance = self.view.settings.appearance.get(key)
            if appearance is not None:
                from .native_publication import comparison_appearance
                self.studio.rec.plot_appearance[key] = comparison_appearance(appearance, self.source)
            else:
                self.studio.rec.plot_appearance.pop(key, None)
            self._source_settings = self._main_settings()
            self.studio.update_plot_appearance()

    def set_linked(self, linked):
        self.linked = linked
        self._source_settings = None
        self.refresh()

    def schedule_refresh(self):
        self._pending.start()

    def refresh(self):
        if self.linked:
            current = self._main_settings()
            if current != self._source_settings:
                self._source_settings = current
                self.view.set_settings(ComparisonSettings.from_dict(current))
        self.view.table.setEnabled(not self.linked)
        for widget in (self.view.plot_picker, self.view.shared_cycles, self.view.apply_all_button,
                       self.view.analysis_button, self.view.replicate_button, self.view.rate_setup_button,
                       self.view.polarisation_mode, self.view.polarisation_setup):
            widget.setEnabled(not self.linked)
        if self.linked:
            self.view.basis.setEnabled(False)
            self.view.history.setEnabled(False)
        else:
            self.view._options_changed()
        title = PLOTS.get(self.view.settings.plot, "Plot")
        self.setWindowTitle(f"{title} · {'Live linked' if self.linked else 'Independent'} · Cyclara")
        self.view.refresh(True)

    def _save_study(self):
        project = self.studio.project
        name = project._name("Save detached comparison", project.comparisons)
        if name:
            project.comparisons[name] = Study.model_validate(self.view.settings.to_dict())
            project.enabled = True
            project.changed()

    def _export(self):
        data = self.view.data()
        if not data.series:
            return
        parent = QFileDialog.getExistingDirectory(self, "Choose where the plot export goes")
        if parent:
            from pathlib import Path
            out = self.studio._claim_folder(Path(parent), "Cyclara-plot")
            if out is not None:
                from . import worker
                settings = self.view.settings
                worker.start(worker.Job(out, self.studio._comparison_export_job, data, out, settings.journal, settings.formats),
                             done=lambda *_: self.studio._status(f"Saved plot to {out}"),
                             failed=lambda _, error, __: self.studio._status(f"Plot export failed: {error}"))

    def closeEvent(self, event):
        self.studio.settings.setValue(f"plot_windows/{self.source}/geometry", self.saveGeometry())
        if self in self.studio.plot_windows:
            self.studio.plot_windows.remove(self)
        self._pending.stop()
        self.view._timer.stop()
        self.view._legend_timer.stop()
        super().closeEvent(event)
