"""Project commands for the existing Studio window and settings controls."""
from __future__ import annotations

from dataclasses import asdict
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
from zipfile import BadZipFile

from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMenu, QMessageBox

from . import project
from .comparison import collect


class ProjectUI:
    def __init__(self, win):
        self.win = win
        self.path = None
        self.stamp = None
        self.staging = None
        self.enabled = False
        self.saved_key = None
        self.comparisons = {}
        self.figures = {}
        self.figure_inputs = {}
        self.publication_presets = {}
        self.notes = ""
        self.active_comparison = None
        self.active_figure = None
        self.base_appearance = None
        self.base_ticks = None
        self.opening_figure = False
        self._figure_key = None
        self.timer = QTimer(win, singleShot=True)
        self.timer.timeout.connect(self.update_modified)
        self.saved_lists = {"figure": win.saved_figures, "comparison": win.saved_comparisons}
        for kind, listing in self.saved_lists.items():
            listing.itemActivated.connect(lambda item, kind=kind: self.open_saved_item(kind, item.text()))
            listing.setContextMenuPolicy(Qt.CustomContextMenu)
            listing.customContextMenuRequested.connect(lambda pos, kind=kind: self.saved_item_menu(kind, pos))

    def add_menus(self, file_menu, project_menu, actions):
        file_menu.addActions([actions[key] for key in ("new_project", "open_project", "save_project",
                                                      "save_project_as", "close_project")])
        recent = file_menu.addMenu("Recent projects")
        recent.aboutToShow.connect(lambda: self.recent_menu(recent))
        file_menu.addSeparator()
        comparisons = project_menu.addMenu("Comparisons")
        comparisons.addAction("New comparison", self.new_comparison)
        comparisons.addAction("Save current comparison…", self.save_comparison_dialog)
        figures = project_menu.addMenu("Figures")
        figures.addAction("Save current figure…", self.save_figure_dialog)
        figures.addAction("Compose multi-panel figure…", self.compose_figure_dialog)
        project_menu.addAction("Batch export figures and comparisons…", self.batch_export_dialog)
        project_menu.addAction("Project notes…", self.edit_notes)

    def open_saved_item(self, kind, name):
        if kind == "figure":
            self.open_figure(name)
        else:
            self.open_comparison(name)

    def saved_item_menu(self, kind, position):
        listing = self.saved_lists[kind]
        item = listing.itemAt(position)
        if item is None:
            return
        name = item.text()
        menu = QMenu(listing)
        menu.addAction("Open", lambda: self.open_saved_item(kind, name))
        menu.addAction("Export…", lambda: self.batch_export_dialog(selected=(kind, name)))
        if kind == "figure" and self.figures[name].frozen_inputs:
            menu.addAction("Refresh from updated datasets", lambda: self.refresh_saved_figure(name))
        menu.addAction("Rename…", lambda: self.rename_dialog(kind, name))
        menu.addAction("Duplicate…", lambda: self.rename_dialog(kind, name, duplicate=True))
        menu.addAction("Delete…", lambda: self.delete_dialog(kind, name))
        menu.exec(listing.viewport().mapToGlobal(position))

    def _sync_saved_lists(self):
        names_changed = False
        for kind, items, active in (("figure", self.figures, self.active_figure),
                                    ("comparison", self.comparisons, self.active_comparison)):
            listing = self.saved_lists[kind]
            names = list(items)
            selected = listing.currentItem()
            name = active if active in items else selected.text() if selected is not None else None
            with QSignalBlocker(listing):
                if names != [listing.item(row).text() for row in range(listing.count())]:
                    listing.clear()
                    listing.addItems(names)
                    names_changed = True
                listing.setCurrentRow(names.index(name) if name in items else -1)
        if names_changed:
            QTimer.singleShot(0, self.win._panels)

    def recent_menu(self, menu):
        menu.clear()
        paths = self.win.settings.value("projects/recent", [], list)
        if not paths:
            menu.addAction("No recent projects").setEnabled(False)
        for path in paths:
            action = menu.addAction(Path(path).name.replace("&", "&&"), lambda _=False, p=path: self.open(Path(p)))
            action.setToolTip(path)

    def remember(self, path):
        value = str(path)
        old = self.win.settings.value("projects/recent", [], list)
        self.win.settings.setValue("projects/recent", [value, *(p for p in old if p != value)][:10])

    def title(self):
        return f"{self.path.name if self.path else 'Untitled project'}[*]"

    def changed(self):
        self._sync_saved_lists()
        if self.enabled:
            self.timer.start(120)

    def _workspace(self):
        return self.win.view_buttons.checkedButton().text()

    def _single_appearance(self):
        return self.base_appearance or self.win.studio.project_appearance()

    def _live_study(self):
        return project.Study.model_validate(self.win.comparison.settings.to_dict())

    def _key(self):
        # Dirty tracking compares authored settings, so a worker completing does not dirty a project.
        return (
            [(rec.dataset_id, rec.path, rec.source_fingerprint, rec.update_source, rec.captured_measurements,
              rec.display_label, rec.color, rec.default_color, rec.answers.to_dict(),
              rec.differential, rec.cycles_spec, rec._cycles_explicit, rec.focus_cycle, frozenset(rec.plot_masks),
              rec.voltage_exclusions, rec.draft_voltage_exclusions,
              rec.automatic_voltage_exclusions, rec.draft_automatic_voltage_exclusions,
              rec.cleaning_auto_exclude, rec.cleaning_auto_pending,
              rec.peak_tracking, rec.capacity_regions, rec.polarisation, rec.evolution_mode, rec.evolution_branch,
              rec.gitt_parameters, rec.gitt_display,
              rec.composition, rec.profile_axes, dict(rec.plot_appearance),
              rec.loaded.meta.get("cycle_removal") if rec.loaded else None) for rec in self.win.records],
            self._live_study(), self.comparisons.copy(), self.figures.copy(), self.publication_presets.copy(), self.notes,
            self._single_appearance(), self._saved_ticks(),
            self.win.rec.dataset_id if self.win.rec else None, self._workspace(),
            self.active_comparison, self.active_figure, self.win.studio.comparison is not None,
        )

    def _saved_ticks(self):
        source = self.win.studio.ticks if self.base_ticks is None else self.base_ticks
        return {key: dict(ticks) for key, ticks in source.items()}

    def figure_controls_changed(self):
        if self.active_figure is not None and not self.opening_figure:
            figure = self.figures[self.active_figure]
            appearance = self.win.studio.project_appearance(single=False)
            changes = {"appearance": appearance, "size_mm": self.win.studio.size_override}
            if figure.dataset_id is not None and appearance.picked != figure.appearance.picked:
                self.win.studio.size_override = None
                changes["size_mm"] = None
            if figure.dataset_id is not None and self.win.studio.cycle_override is not None:
                changes["cycles"] = list(self.win.studio.cycle_override)
            if figure.comparison is not None:
                study = project.Study.model_validate(self.win.studio.comparison_settings.to_dict())
                changes["comparison"] = study.model_copy(
                    update={"journal": appearance.journal, "formats": appearance.formats})
            self.figures[self.active_figure] = figure.model_copy(update=changes)
        self.changed()

    def is_dirty(self):
        return self.enabled and self._key() != self.saved_key

    def update_modified(self):
        self.win.setWindowModified(self.is_dirty())

    def confirm_discard(self, ordinary=False):
        if not self.is_dirty() and not (ordinary and not self.enabled and self.win.records):
            return True
        answer = QMessageBox.warning(self.win, "Unsaved workspace", "Save your workspace before leaving it?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        return answer == QMessageBox.Discard or (answer == QMessageBox.Save and self.save())

    def _fail(self, title, exc):
        QMessageBox.warning(self.win, title, str(exc))

    def _select_save(self):
        path, _ = QFileDialog.getSaveFileName(self.win, "Save Cyclara project", str(self.path or "Untitled.cyclara"),
                                             "Cyclara project (*.cyclara)")
        if not path:
            return None
        chosen = Path(path)
        return chosen if chosen.suffix.lower() == project.SUFFIX else chosen.with_name(chosen.name + project.SUFFIX)

    def _manifest(self, staging):
        datasets, files, figure_inputs = [], [], {}
        revisions = {revision for figure in self.figures.values() for revision in figure.frozen_inputs.values()}
        records = [(None, rec) for rec in self.win.records] + [(key, self.figure_inputs[key]) for key in sorted(revisions)]
        for revision, rec in records:
            if rec.source_fingerprint is None:
                raise ValueError(f"Finish opening or close {rec.source_name} before saving the project.")
            reduced = rec.loaded.compact_seg is not None
            captured = not reduced and (rec.captured_measurements or revision is not None)
            source, digest = rec.path, rec.source_fingerprint
            if reduced or captured:
                from .cycle_removal import write_measurements

                source = staging / str(revision or rec.dataset_id)
                write_measurements(source, rec.loaded)
                with source.open("rb") as handle:
                    digest = file_digest(handle, "sha256").hexdigest()
            asset = project.Asset(name=rec.source_name, sha256=digest)
            files.append((asset, source))
            sidecar = None
            if not (reduced or captured) and rec.loaded.header_source and rec.loaded.header_source != rec.source_name:
                sidecar = project.Asset(name=rec.loaded.header_source, sha256=rec.loaded.header_sha256)
                files.append((sidecar, rec.path.with_name(sidecar.name)))
            profile = rec.import_mapping
            # LANHE's native reader reports its provenance in the same metadata slot as user mappings.
            mapping = project.ImportProfile.model_validate(profile) if profile and "bindings" in profile else None
            run = rec.valid_run()
            review = ([project.IcaVoltageDecision(**asdict(point)) for point in run.ica_voltage_review()]
                      if run is not None else [])
            dataset = project.Dataset(
                dataset_id=UUID(rec.dataset_id), source=asset, sidecar=sidecar, mapping=mapping, reduced=reduced,
                captured_measurements=captured, update_source=str(rec.update_source) if rec.update_source and revision is None else None,
                display_label=rec.display_label, color=rec.color, default_color=rec.default_color,
                answers=project.ScientificAnswers.model_validate(rec.answers.to_dict()),
                differential=project.Processing.model_validate(asdict(rec.differential)), cycles=rec.cycles_spec,
                ica_voltage_review=review, peak_tracking=rec.peak_tracking, capacity_regions=rec.capacity_regions,
                polarisation=rec.polarisation,
                gitt_parameters=rec.gitt_parameters, gitt_display=rec.gitt_display,
                evolution_mode=rec.evolution_mode, evolution_branch=rec.evolution_branch,
                composition=rec.composition, profile_axes=rec.profile_axes, plot_appearance=rec.plot_appearance,
                explicit_cycles=rec._cycles_explicit, focus_cycle=rec.focus_cycle, plot_masks=sorted(rec.plot_masks),
                voltage_exclusions=sorted(rec.voltage_exclusions),
                draft_voltage_exclusions=(sorted(rec.draft_voltage_exclusions)
                                          if rec.draft_voltage_exclusions != rec.voltage_exclusions else None),
                automatic_voltage_exclusions=sorted(rec.automatic_voltage_exclusions),
                draft_automatic_voltage_exclusions=(sorted(rec.draft_automatic_voltage_exclusions)
                                                     if rec.draft_automatic_voltage_exclusions != rec.automatic_voltage_exclusions else None),
                cleaning_auto_exclude=rec.cleaning_auto_exclude, cleaning_auto_pending=rec.cleaning_auto_pending,
                potential_column=run.tab.labels.get("potential") if run is not None else None,
            )
            if revision is None:
                datasets.append(dataset)
            else:
                figure_inputs[revision] = dataset
        active = UUID(self.win.rec.dataset_id) if self.win.rec else None
        return project.Manifest(datasets=datasets, comparison=self._live_study(), comparisons=self.comparisons,
                                figures=self.figures, figure_inputs=figure_inputs, publication_presets=self.publication_presets,
                                appearance=self._single_appearance(), figure_ticks=self._saved_ticks(),
                                active_dataset=active, active_workspace=self._workspace(), notes=self.notes,
                                active_comparison=self.active_comparison, active_figure=self.active_figure,
                                comparison_publication=self.win.studio.comparison is not None and self.win.studio.follow_comparison), files

    def save(self, path=None, *, save_as=False):
        if path is None:
            path = self._select_save() if save_as or self.path is None else self.path
        if path is None:
            return False
        path = Path(path).resolve()
        try:
            if path.suffix.lower() != project.SUFFIX:
                raise ValueError("Use the .cyclara project file extension.")
            if any(rec.path.resolve() == path for rec in self.win.records):
                raise ValueError("Choose a project filename separate from the original measurement files.")
            stamp = self.stamp if path == self.path else project.file_stamp(path)
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                with TemporaryDirectory(prefix="cyclara-save-") as staging:
                    manifest, files = self._manifest(Path(staging))
                    if any(source.resolve() == path for _, source in files):
                        raise ValueError("Choose a project filename separate from the original measurement files.")
                    project.save_archive(path, manifest, files, stamp)
            finally:
                QApplication.restoreOverrideCursor()
        except (ValueError, OSError, RuntimeError, BadZipFile) as exc:
            self._fail("Could not save project", exc)
            return False
        self.path, self.stamp, self.enabled = path, project.file_stamp(path), True
        self.saved_key = self._key()
        self.remember(path)
        self.win._update_chrome()
        self.update_modified()
        self.win._status(f"Saved project {path.name}")
        return True

    def open(self, path=None):
        if path is None:
            chosen, _ = QFileDialog.getOpenFileName(self.win, "Open Cyclara project", str(self.path or ""),
                                                    "Cyclara project (*.cyclara)")
            if not chosen:
                return False
            path = chosen
        path = Path(path).resolve()
        if not self.confirm_discard(ordinary=True):
            return False
        try:
            stamp = project.file_stamp(path)
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                manifest, records, staging = project.load_archive(path)
                if project.file_stamp(path) != stamp:
                    staging.cleanup()
                    raise ValueError("The project changed while opening it. Open it again.")
            finally:
                QApplication.restoreOverrideCursor()
        except (ValueError, OSError, RuntimeError, BadZipFile, NotImplementedError) as exc:
            self._fail("Could not open project", exc)
            return False
        self._install(manifest, records, path, stamp, staging)
        self.remember(path)
        self.win._status(f"Opened project {path.name}")
        studies = [manifest.comparison, *manifest.comparisons.values()]
        for figure in manifest.figures.values():
            if figure.comparison is not None:
                studies.append(figure.comparison)
            if figure.layout is not None:
                studies.extend(panel.study for panel in figure.layout.panels)
        legacy = project.GittParameters(diffusion_version="legacy")
        if (any(rec.gitt_parameters.diffusion_version == "legacy" for rec in records)
                and (manifest.active_workspace == "GITT" or any(study.plot in {"gitt", "gitt_comparison"} for study in studies)
                     or any(rec.gitt_parameters.diffusion_version == "legacy" and rec.gitt_parameters != legacy for rec in records))):
            self.win.toast.show_message("Legacy GITT diffusivity retained. Open GITT and choose Recalculate diffusivity…")
        if manifest.application_version != project.workflow.VERSION:
            self._fail("Project reanalysed", f"This project was saved by Cyclara {manifest.application_version}. "
                       "Results have been regenerated with the current version. Review scientific settings before export.")
        return True

    def new(self):
        if self.confirm_discard(ordinary=True):
            self._install(project.Manifest(), [], None, None, None, enabled=True)

    def close(self):
        if self.confirm_discard(ordinary=True):
            self._install(project.Manifest(), [], None, None, None, enabled=False)

    def _install(self, manifest, records, path, stamp, staging, enabled=True):
        win = self.win
        previous = self.staging
        self.leave_figure()
        win.close_all_records(force=True)
        self.path, self.stamp, self.staging, self.enabled = path, stamp, staging, enabled
        self.comparisons, self.figures = manifest.comparisons, manifest.figures
        self.figure_inputs = manifest._figure_records
        self.publication_presets = manifest.publication_presets
        self.notes, self.active_comparison = manifest.notes, manifest.active_comparison
        win.records[:] = records
        win._next_color = len(records)
        win.rec = win.record_by_id(str(manifest.active_dataset)) if manifest.active_dataset else next(iter(records), None)
        win.comparison.set_settings(manifest.comparison.settings())
        win.studio.ticks = manifest.figure_ticks
        win._refresh_files()
        win._show_record()
        win.studio.set_project_appearance(manifest.appearance)
        if manifest.active_figure is not None:
            self.open_figure(manifest.active_figure)
        else:
            workspace = {"Timeline": "Data", "Evolution": "dQ/dV Evolution", "Voltage": "Polarisation"}
            for button in win.view_buttons.buttons():
                if button.text() == workspace.get(manifest.active_workspace, manifest.active_workspace):
                    win.show_view(win.view_buttons.id(button))
                    break
            if manifest.comparison_publication and win.rec is not None:
                win._comparison_figure()
                win.studio.set_project_appearance(manifest.appearance)
        self.saved_key = self._key()
        self.update_modified()
        if previous:
            previous.cleanup()

    def _name(self, label, existing, seed=""):
        value, ok = QInputDialog.getText(self.win, label, "Name", text=seed)
        name = value.strip()
        if not ok or not name:
            return None
        if name in existing:
            answer = QMessageBox.question(self.win, "Replace saved configuration?", f"Replace {name}?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return None
        return name

    def new_comparison(self):
        self.active_comparison = None
        self.win.comparison.set_settings(project.Study().settings())
        self.win.show_view(self.win.stack.indexOf(self.win.comparison))
        self.changed()

    def save_comparison_dialog(self, *, settings=None):
        default = (self.active_comparison or "") if settings is None else ""
        name = self._name("Save comparison", self.comparisons, default)
        if name:
            self.save_comparison(name, settings=settings)

    def save_comparison(self, name, *, settings=None):
        study = self._live_study() if settings is None else project.Study.model_validate(settings.to_dict())
        self.enabled = True
        self.comparisons[name] = study
        if settings is None:
            self.active_comparison = name
        self.win._update_chrome()
        self.changed()

    def open_comparison(self, name):
        self.active_comparison = name
        self.win.comparison.set_settings(self.comparisons[name].settings())
        self.win.show_view(self.win.stack.indexOf(self.win.comparison))
        self.changed()

    def save_figure_dialog(self):
        if self.win.stack.currentWidget() is not self.win.studio:
            self._fail("Open a figure first", "Use Figures or Comparison’s Publication figure button to choose a preview.")
            return
        name = self._name("Save current figure", self.figures, self.active_figure or "")
        if name:
            annotation, ok = QInputDialog.getMultiLineText(self.win, "Figure annotation", "Optional title or note",
                                                           self.win.studio.annotation)
            if ok:
                try:
                    self.save_figure(name, annotation)
                except ValueError as exc:
                    self._fail("Could not save figure", exc)

    def save_figure(self, name, annotation=""):
        win = self.win
        active = self.figures.get(self.active_figure)
        if win.studio.grid_page is not None and active is not None and active.layout is not None:
            figure = active.model_copy(update={"appearance": win.studio.project_appearance(single=False),
                                               "annotation": annotation, "size_mm": win.studio.saved_size(),
                                               "scientific_inputs": {}})
        elif win.studio.comparison is not None:
            study = project.Study.model_validate(win.studio.comparison_settings.to_dict())
            controls = win.studio.project_appearance(single=False)
            study = study.model_copy(update={"journal": controls.journal, "formats": controls.formats})
            figure = project.Figure(comparison=study, comparison_name=(active.comparison_name if active else
                                                                       self.active_comparison if win.studio.follow_comparison else None),
                                    appearance=controls, annotation=annotation, size_mm=win.studio.saved_size())
        elif win.rec is not None and win.rec.valid_run() is not None:
            figure = project.Figure(dataset_id=UUID(win.rec.dataset_id), cycles=win.studio.selected_cycles(win.rec),
                                    appearance=win.studio.project_appearance().model_copy(
                                        update={"picked": win.studio.current, "profile_axes": win.studio.options().profile_axes,
                                                "plot_appearance": dict(win.studio.options().studio_plot_record.plot_appearance)}),
                                    annotation=annotation,
                                    size_mm=win.studio.saved_size())
        else:
            raise ValueError("The preview needs a current analysis before it can be saved.")
        if active is not None and active.frozen_inputs:
            figure = figure.model_copy(update={"frozen_inputs": {key: revision for key, revision in active.frozen_inputs.items()
                                                                 if key in figure.dataset_ids()}})
        figure.scientific_inputs.update(self._signatures(figure))
        self.enabled = True
        self.figures[name] = figure
        self.open_figure(name)
        self.win._update_chrome()

    def edit_figure_cycles(self, index):
        from .comparison import TIME_PLOTS, ComparisonSettings
        from .strip import compress

        win, studio = self.win, self.win.studio
        figure = self.figures.get(self.active_figure)
        panel = figure.layout.panels[index] if figure is not None and figure.layout is not None else None
        settings = panel.study.settings() if panel else studio.comparison_settings
        if settings is None:
            rec = studio.rec
            if rec is None or studio.current not in {"summary", "potential_capacity", "dqde", "dqde_map", "dqde_surface"}:
                studio.status.emit("Choose a figure with cycle-resolved curves.")
                return
            initial = compress(studio.selected_cycles(rec))
        else:
            if settings.plot in TIME_PLOTS:
                studio.status.emit("Time plots use the complete recording.")
                return
            members = [rec for rec in win.records if rec.dataset_id in settings.members
                       and settings.members[rec.dataset_id].enabled]
            if not members:
                return
            if len(members) == 1:
                rec = members[0]
            else:
                labels = [f"{i}. {item.label}" for i, item in enumerate(members, 1)]
                label, ok = QInputDialog.getItem(win, "Figure dataset", "Dataset", labels, editable=False)
                if not ok:
                    return
                rec = members[labels.index(label)]
            initial = settings.members[rec.dataset_id].cycles
        text, ok = QInputDialog.getText(win, "Figure cycles", f"Cycles for {rec.label}", text=initial)
        if not ok:
            return
        missing = []
        cycles = project.workflow.parse_cycles(text, rec.available_cycles(), missing, report_ranges=True)
        if missing or not cycles:
            self._fail("Check the figure cycles", "Missing or invalid selections: " + ", ".join(missing or [text]))
            return
        if settings is None:
            studio.cycle_override = tuple(cycles)
        else:
            settings = ComparisonSettings.from_dict(settings.to_dict())
            settings.members[rec.dataset_id].cycles = text
            settings.complete_history = False
            if panel is not None:
                panels = list(figure.layout.panels)
                panels[index] = panel.model_copy(update={"study": project.Study.model_validate(settings.to_dict())})
                self.figures[self.active_figure] = figure.model_copy(
                    update={"layout": figure.layout.model_copy(update={"panels": panels})})
                self._figure_key = None
                self.refresh_figure()
            else:
                studio.show_comparison(collect(win.records, settings), settings, follow=False)
        studio.publication_changed()
        win._update_chrome()

    def batch_export_dialog(self, *, selected=None):
        from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QListWidget, QVBoxLayout)
        from .batch_export import export_batch, from_figure, from_study
        from .origin_options import choose_origin
        from . import worker

        sources = ([("Comparison", name, value) for name, value in self.comparisons.items()] +
                   [("Figure", name, value) for name, value in self.figures.items()])
        if selected is not None:
            sources = [entry for entry in sources if (entry[0].lower(), entry[1]) == selected]
        if not sources:
            self._fail("Nothing to export", "Save one or more figures or comparisons first.")
            return
        dialog = QDialog(self.win)
        dialog.setWindowTitle("Batch export publications")
        layout = QVBoxLayout(dialog)
        listing = QListWidget()
        listing.setSelectionMode(QListWidget.ExtendedSelection)
        listing.addItems([f"{kind} · {name}" for kind, name, _ in sources])
        listing.selectAll()
        layout.addWidget(listing)
        formats = {fmt: QCheckBox(fmt.upper()) for fmt in ("pdf", "svg", "png")}
        for option in formats.values():
            option.setChecked(True)
            layout.addWidget(option)
        origin_check = QCheckBox("Origin package")
        layout.addWidget(origin_check)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if not dialog.exec():
            return
        entries = []
        missing = []
        for item in listing.selectedItems():
            kind, name, value = sources[listing.row(item)]
            make = from_study if kind == "Comparison" else from_figure
            entry = make(name, value, self.win.records if kind == "Comparison" else self.figure_records(value))
            (missing if entry is None else entries).append(name if entry is None else entry)
        if not entries:
            self._fail("Nothing to export", "The selected publications have no current results.")
            return
        panels = tuple(panel for entry in entries if entry.page for panel in entry.page.panels)
        origin = None
        if origin_check.isChecked() and panels:
            origin = choose_origin(self.win, panels, individual=False)
            if origin is None:
                return
        parent = QFileDialog.getExistingDirectory(self.win, "Choose where the batch goes",
                                                  self.win.settings.value("export_dir", ""))
        if not parent:
            return
        target = self.win._claim_folder(Path(parent), "publication-batch")
        if target is None:
            return
        self.win._exports += 1
        self.win._busy(True, "Batch exporting publications…")
        def finished(path, results):
            self.win._comparison_exported(path, results)
            completed, failures = results
            self.win._status(f"Exported {len(completed)} publications. {len(missing) + len(failures)} unavailable or failed.")
        worker.start(worker.Job(target, export_batch, entries, target,
                                tuple(fmt for fmt, cb in formats.items() if cb.isChecked()), origin),
                     done=finished, failed=self.win._comparison_export_failed)

    def _figure_panels(self, fig):
        """Yield panel settings and original plot styles for saved figure operations."""
        from .native_publication import GROUPS, comparison_appearance, single_settings

        if fig.layout is not None:
            sources = [(f"layout:{panel.panel_id}", panel.study.settings(), panel.native_dq_units, panel.native_dq_orientation)
                       for panel in fig.layout.panels]
        elif fig.comparison is not None:
            sources = [("comparison:0", fig.comparison.settings(), None, None)]
        else:
            from dataclasses import replace

            rec = self.win.record_by_id(str(fig.dataset_id))
            if rec is None or rec.valid_run() is None:
                return
            if fig.appearance.plot_appearance is not None:
                rec = replace(rec, plot_appearance=fig.appearance.plot_appearance)
            chosen = fig.appearance.picked or "potential_capacity"
            axes = fig.appearance.profile_axes or rec.profile_axes
            differential = rec.plot_appearance.get("differential")
            sources = [(f"{chosen}:{index}", single_settings(rec, fig.cycles, kind, axes),
                        fig.appearance.dqde_units if kind == "differential" else None,
                        differential.potential_axis if kind == "differential" and differential else "vertical")
                       for index, kind in enumerate(GROUPS.get(chosen, ()))
                       if kind != "efficiency" or fig.appearance.show_ce]
        for key, settings, dq_units, orientation in sources:
            settings.profile_axes = fig.appearance.publication_axes.get(key, settings.profile_axes)
            override = fig.appearance.publication_styles.get(key)
            if override is not None:
                settings.appearance[settings.appearance_key] = (
                    comparison_appearance(override, "differential") if dq_units else override)
                if dq_units or settings.plot == "differential" and "potential_axis" in override.model_fields_set:
                    orientation = override.potential_axis
            yield key, settings, dq_units, orientation

    def figure_sources(self):
        from .comparison import PLOTS

        sources = {f"Comparison · {name}": project.FigurePanel(study=study)
                   for name, study in self.comparisons.items()}
        for name, fig in self.figures.items():
            if fig.layout is not None:
                continue
            for _, settings, dq_units, orientation in self._figure_panels(fig):
                label = f"Figure · {name}"
                if fig.dataset_id is not None:
                    label += f" · {PLOTS[settings.plot]}"
                sources[label] = project.FigurePanel(study=project.Study.model_validate(settings.to_dict()),
                                                     native_dq_units=dq_units, native_dq_orientation=orientation or "vertical")
        return sources

    def apply_publication_preset(self, preset):
        from .native_publication import native_differential, oriented_differential

        count = 0
        for name, fig in self.figures.items():
            updates = {}
            for key, settings, dq_units, orientation in self._figure_panels(fig):
                if settings.plot == preset.plot:
                    data = collect(self.win.records, settings)
                    if dq_units:
                        data = native_differential(data, dq_units, orientation)
                    elif orientation is not None and data.plot == "differential":
                        data = oriented_differential(data, orientation)
                    if data.series:
                        updates[key] = preset.for_plot(data)
            if not updates:
                continue
            styles = fig.appearance.publication_styles | updates
            appearance = fig.appearance.model_copy(update={"publication_styles": styles,
                                                           "journal": preset.journal or fig.appearance.journal})
            size = preset.size_mm if preset.size_mm or preset.journal else fig.size_mm
            self.figures[name] = fig.model_copy(update={"appearance": appearance, "size_mm": size})
            if name == self.active_figure:
                self.win.studio.publication_styles = styles.copy()
                self.win.studio.set_preset_dimensions(preset)
                self.win.studio.publication_changed()
            count += 1
        self.changed()
        return count

    def compose_figure_dialog(self):
        from .figure_grid_dialog import edit_grid

        existing = self.figures.get(self.active_figure)
        editing = existing is not None and existing.layout is not None
        sources = self.figure_sources()
        if not sources and not editing:
            self._fail("No saved analyses", "Save a comparison or a figure first, then choose its panels.")
            return
        layout = edit_grid(self.win, sources, existing.layout if editing else None)
        if layout is None:
            return
        name = self.active_figure if editing else self._name("Name the multi-panel figure", self.figures)
        if name:
            if editing:
                styles = existing.appearance.publication_styles
                keys = {f"layout:{panel.panel_id}" for panel in layout.panels}
                appearance = existing.appearance.model_copy(update={
                    "publication_styles": {k: v for k, v in styles.items() if k in keys},
                    "publication_axes": {k: v for k, v in existing.appearance.publication_axes.items() if k in keys},
                })
                figure = existing.model_copy(update={"layout": layout, "appearance": appearance, "scientific_inputs": {}})
            else:
                from ..plotting import single_panel_size_mm
                from .publication import journal_appearance

                styles = {}
                for panel in layout.panels:
                    data = collect(self.win.records, panel.study.settings())
                    styles[f"layout:{panel.panel_id}"] = journal_appearance(data, "nature", initial=True)
                appearance = self.win.studio.project_appearance(single=False).model_copy(
                    update={"picked": None, "journal": "nature", "publication_styles": styles,
                            "publication_axes": {}, "plot_appearance": None})
                figure = project.Figure(layout=layout, appearance=appearance,
                                        size_mm=single_panel_size_mm() if len(layout.panels) == 1 else None)
            figure.scientific_inputs.update(self._signatures(figure))
            self.figures[name] = figure
            self.enabled = True
            self.open_figure(name)

    def figure_records(self, figure):
        return [self.figure_inputs[figure.frozen_inputs[rec.dataset_id]] if rec.dataset_id in figure.frozen_inputs else rec
                for rec in self.win.records]

    def figure_record(self, rec):
        figure = self.figures.get(self.active_figure)
        if rec is not None and figure is not None and str(figure.dataset_id) == rec.dataset_id:
            revision = figure.frozen_inputs.get(rec.dataset_id)
            if revision is not None:
                return self.figure_inputs[revision]
        return rec

    def pin_figures(self, dataset_id):
        from uuid import uuid4
        from .dataset_update import snapshot

        revisions = {}
        changes = {}
        for name, figure in self.figures.items():
            if dataset_id not in figure.dataset_ids() or dataset_id in figure.frozen_inputs:
                continue
            frozen = dict(figure.frozen_inputs)
            for record in self.figure_records(figure):
                key = record.dataset_id
                if key in figure.dataset_ids() and key not in frozen and record.source_fingerprint is not None:
                    if key not in revisions:
                        revisions[key] = uuid4()
                        self.figure_inputs[revisions[key]] = snapshot(record)
                    frozen[key] = revisions[key]
            changes[name] = (figure, figure.model_copy(update={"frozen_inputs": frozen}))
        return changes

    def refresh_saved_figure(self, name):
        figure = self.figures[name].model_copy(update={"frozen_inputs": {}, "scientific_inputs": {}})
        figure.scientific_inputs.update(self._signatures(figure))
        self.figures[name] = figure
        self.open_figure(name)

    def _signatures(self, figure):
        return {rec.dataset_id: project.signature(rec) for rec in self.figure_records(figure)
                if rec.dataset_id in figure.dataset_ids()}

    def open_figure(self, name):
        win = self.win
        figure = self.figures[name]
        self.leave_figure()
        self.base_appearance = win.studio.project_appearance()
        self.base_ticks = self._saved_ticks()
        self.active_figure = name
        self.opening_figure = True
        try:
            win.studio.annotation = figure.annotation
            if figure.dataset_id:
                rec = win.record_by_id(str(figure.dataset_id))
                win._refresh_files(select=rec)
                win.studio.show_record(self.figure_record(rec))
                win.studio.size_override = figure.size_mm
                win.studio.cycle_override = tuple(figure.cycles)
                win.studio.ticks[rec.dataset_id] = {key: key in figure.appearance.plots for key in project.workflow.FIGURE_NAMES}
                win.studio.set_project_appearance(figure.appearance)
            else:
                self.refresh_figure()
                win.studio.size_override = figure.size_mm
            win.show_view(win.stack.indexOf(win.studio), comparison_figure=figure.comparison is not None or figure.layout is not None)
            win.studio.set_project_appearance(figure.appearance)
            self.refresh_figure()
        finally:
            self.opening_figure = False
        self.changed()

    def leave_figure(self):
        if self.active_figure is not None:
            studio = self.win.studio
            figure = self.figures[self.active_figure]
            self.active_figure = None
            self._figure_key = None
            studio.annotation = ""
            studio.cycle_override = None
            studio.size_override = None
            studio.figure_notice("")
            was_grid = studio.grid_page is not None
            studio.clear_grid()
            if studio.comparison is not None or was_grid or figure.frozen_inputs:
                studio.show_record(self.win.rec)
            if self.base_appearance is not None:
                studio.set_project_appearance(self.base_appearance)
            self.base_appearance = None
            if self.base_ticks is not None:
                studio.ticks = self.base_ticks
                self.base_ticks = None
                if self.win.rec is not None:
                    studio.show_record(self.win.rec)
            self.changed()

    def refresh_figure(self):
        if self.active_figure is None:
            return
        win = self.win
        figure = self.figures[self.active_figure]
        records = self.figure_records(figure)
        signatures = self._signatures(figure)
        old = self._figure_key
        key = (self.active_figure, tuple((rec.dataset_id, id(rec.valid_run()), signatures.get(rec.dataset_id),
                                         frozenset(rec.plot_masks))
                                        for rec in records if rec.dataset_id in figure.dataset_ids()))
        if figure.comparison is not None and key != old:
            self._figure_key = key
            settings = figure.comparison.settings()
            win.studio.show_comparison(collect(records, settings), settings, follow=False)
        elif figure.layout is not None and key != old:
            from .native_publication import native_differential
            from .publication import Page

            self._figure_key = key
            panels = []
            for panel in figure.layout.panels:
                data = collect(records, panel.study.settings())
                panels.append(native_differential(data, panel.native_dq_units, panel.native_dq_orientation)
                              if panel.native_dq_units else data)
            win.studio.show_grid(Page(tuple(panels), tuple(p.label for p in figure.layout.panels),
                                      figure.layout.options, panel_ids=tuple(p.panel_id for p in figure.layout.panels)))
        changed = signatures != figure.scientific_inputs
        if figure.frozen_inputs:
            win.studio.figure_notice("This figure uses its saved dataset revisions. To refresh it, right-click its name in Saved figures.")
        else:
            win.studio.figure_notice("Scientific inputs changed. Preview regenerates from current results. Save the figure again to acknowledge the change."
                                     if changed else "")
        if changed and figure.dataset_id and win.rec and not win.rec.current:
            win.studio.invalidate_scientific_preview()

    def rename_dialog(self, kind, old, duplicate=False):
        items = self.figures if kind == "figure" else self.comparisons
        name, ok = QInputDialog.getText(self.win, f"{'Duplicate' if duplicate else 'Rename'} {kind}", "Name",
                                        text=f"{old} copy" if duplicate else old)
        if ok and name.strip() and name.strip() != old:
            try:
                self.rename(kind, old, name.strip(), duplicate)
            except ValueError as exc:
                self._fail("Name already in use", exc)

    def rename(self, kind, old, new, duplicate=False):
        items = self.figures if kind == "figure" else self.comparisons
        if new in items or not new.strip():
            raise ValueError("Choose a unique name.")
        items[new] = items[old].model_copy(deep=True)
        if not duplicate:
            del items[old]
            if kind == "comparison":
                if self.active_comparison == old:
                    self.active_comparison = new
                self.figures = {name: f.model_copy(update={"comparison_name": new}) if f.comparison_name == old else f
                                for name, f in self.figures.items()}
            elif self.active_figure == old:
                self.active_figure = new
        self.changed()

    def delete_dialog(self, kind, name):
        if QMessageBox.question(self.win, f"Delete {kind}?", f"Delete {name}?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.delete(kind, name)

    def delete(self, kind, name):
        if kind == "comparison":
            del self.comparisons[name]
            if self.active_comparison == name:
                self.active_comparison = None
            self.figures = {k: f.model_copy(update={"comparison_name": None}) if f.comparison_name == name else f
                            for k, f in self.figures.items()}
        else:
            if self.active_figure == name:
                self.leave_figure()
            del self.figures[name]
        self.changed()

    def remove_references(self, ids):
        studies = [name for name, study in self.comparisons.items() if ids & study.members.keys()]
        figures = [name for name, fig in self.figures.items() if ids & fig.dataset_ids()]
        if studies or figures:
            text = "Closing these datasets removes their links from saved comparisons and deletes their saved figures."
            if studies:
                text += "\n\nComparisons: " + ", ".join(studies)
            if figures:
                text += "\nFigures: " + ", ".join(figures)
            if QMessageBox.warning(self.win, "Datasets used by saved work", text,
                                   QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
                return False
            for name in studies:
                study = self.comparisons[name]
                self.comparisons[name] = study.model_copy(update={"members": {k: v for k, v in study.members.items()
                                                                             if k not in ids}})
            for name in figures:
                self.delete("figure", name)
        if self.base_ticks is not None:
            for key in ids:
                self.base_ticks.pop(key, None)
        return True

    def edit_notes(self):
        value, ok = QInputDialog.getMultiLineText(self.win, "Project notes", "Notes", self.notes)
        if ok and value != self.notes:
            self.notes, self.enabled = value, True
            self.win._update_chrome()
            self.changed()
