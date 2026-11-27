"""Project commands for the existing Studio window and settings controls."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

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
        self.notes = ""
        self.active_comparison = None
        self.active_figure = None
        self.base_appearance = None
        self.base_ticks = None
        self.opening_figure = False
        self._figure_key = None
        self.timer = QTimer(win, singleShot=True)
        self.timer.timeout.connect(self.update_modified)

    def add_menus(self, file_menu, project_menu, actions):
        file_menu.addActions([actions[key] for key in ("new_project", "open_project", "save_project",
                                                      "save_project_as", "close_project")])
        recent = file_menu.addMenu("Recent projects")
        recent.aboutToShow.connect(lambda: self.recent_menu(recent))
        file_menu.addSeparator()
        comparisons = project_menu.addMenu("Comparisons")
        comparisons.addAction("New comparison", self.new_comparison)
        comparisons.addAction("Save current comparison…", self.save_comparison_dialog)
        self.named_menu(comparisons, self.comparisons_for_menu, self.open_comparison, "comparison")
        figures = project_menu.addMenu("Figures")
        figures.addAction("Save current figure…", self.save_figure_dialog)
        self.named_menu(figures, self.figures_for_menu, self.open_figure, "figure")
        project_menu.addAction("Project notes…", self.edit_notes)

    def comparisons_for_menu(self):
        return self.comparisons

    def figures_for_menu(self):
        return self.figures

    def named_menu(self, parent, items, open_item, kind):
        saved = parent.addMenu("Saved " + kind + "s")

        def populate():
            saved.clear()
            if not items():
                saved.addAction("None saved").setEnabled(False)
            for name in items():
                label = name
                if kind == "figure" and self._signatures(items()[name]) != items()[name].scientific_inputs:
                    label += " (inputs changed)"
                menu = saved.addMenu(label.replace("&", "&&"))
                menu.addAction("Open", lambda _=False, n=name: open_item(n))
                menu.addAction("Rename…", lambda _=False, n=name: self.rename_dialog(kind, n))
                menu.addAction("Duplicate…", lambda _=False, n=name: self.rename_dialog(kind, n, duplicate=True))
                menu.addAction("Delete…", lambda _=False, n=name: self.delete_dialog(kind, n))

        saved.aboutToShow.connect(populate)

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
            [(rec.dataset_id, rec.path, rec.display_label, rec.color, rec.default_color, rec.answers.to_dict(),
              rec.differential, rec.cycles_spec, rec._cycles_explicit, rec.focus_cycle, frozenset(rec.plot_masks),
              rec.voltage_exclusions, rec.draft_voltage_exclusions,
              rec.composition, rec.profile_axes, dict(rec.plot_appearance)) for rec in self.win.records],
            self._live_study(), self.comparisons.copy(), self.figures.copy(), self.notes,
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
            changes = {"appearance": appearance}
            if figure.dataset_id is not None and appearance.picked != figure.appearance.picked:
                self.win.studio.size_override = None
                changes["size_mm"] = None
            if figure.comparison is not None:
                changes["comparison"] = figure.comparison.model_copy(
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

    def _manifest(self):
        datasets, files = [], []
        for rec in self.win.records:
            if rec.source_fingerprint is None:
                raise ValueError(f"Finish opening or close {rec.source_name} before saving the project.")
            asset = project.Asset(name=rec.source_name, sha256=rec.source_fingerprint)
            files.append((asset, rec.path))
            sidecar = None
            if rec.loaded.header_source and rec.loaded.header_source != rec.source_name:
                sidecar = project.Asset(name=rec.loaded.header_source, sha256=rec.loaded.header_sha256)
                files.append((sidecar, rec.path.with_name(sidecar.name)))
            profile = rec.import_mapping
            # LANHE's native reader reports its provenance in the same metadata slot as user mappings.
            mapping = project.ImportProfile.model_validate(profile) if profile and "bindings" in profile else None
            datasets.append(project.Dataset(
                dataset_id=UUID(rec.dataset_id), source=asset, sidecar=sidecar, mapping=mapping,
                display_label=rec.display_label, color=rec.color, default_color=rec.default_color,
                answers=project.ScientificAnswers.model_validate(rec.answers.to_dict()),
                differential=project.Processing.model_validate(asdict(rec.differential)), cycles=rec.cycles_spec,
                composition=rec.composition, profile_axes=rec.profile_axes, plot_appearance=rec.plot_appearance,
                explicit_cycles=rec._cycles_explicit, focus_cycle=rec.focus_cycle, plot_masks=sorted(rec.plot_masks),
                voltage_exclusions=sorted(rec.voltage_exclusions),
                draft_voltage_exclusions=(sorted(rec.draft_voltage_exclusions)
                                          if rec.draft_voltage_exclusions != rec.voltage_exclusions else None),
                potential_column=rec.valid_run().tab.labels.get("potential") if rec.valid_run() else None,
            ))
        active = UUID(self.win.rec.dataset_id) if self.win.rec else None
        return project.Manifest(datasets=datasets, comparison=self._live_study(), comparisons=self.comparisons,
                                figures=self.figures, appearance=self._single_appearance(), figure_ticks=self._saved_ticks(),
                                active_dataset=active, active_workspace=self._workspace(), notes=self.notes,
                                active_comparison=self.active_comparison, active_figure=self.active_figure,
                                comparison_publication=self.win.studio.comparison is not None), files

    def save(self, path=None, *, save_as=False):
        if path is None:
            path = self._select_save() if save_as or self.path is None else self.path
        if path is None:
            return False
        path = Path(path).resolve()
        try:
            if path.suffix.lower() != project.SUFFIX:
                raise ValueError("Use the .cyclara project file extension.")
            manifest, files = self._manifest()
            if any(source.resolve() == path for _, source in files):
                raise ValueError("Choose a project filename separate from the original measurement files.")
            stamp = self.stamp if path == self.path else project.file_stamp(path)
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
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
        self.notes, self.active_comparison = manifest.notes, manifest.active_comparison
        win.records[:] = records
        win._next_color = len(records)
        win.rec = win.record_by_id(str(manifest.active_dataset)) if manifest.active_dataset else next(iter(records), None)
        win.comparison.set_settings(manifest.comparison.settings())
        win.studio.ticks = manifest.figure_ticks
        win.studio.set_project_appearance(manifest.appearance)
        win._refresh_files()
        win._show_record()
        if manifest.active_figure is not None:
            self.open_figure(manifest.active_figure)
        else:
            for button in win.view_buttons.buttons():
                if button.text() == manifest.active_workspace:
                    win.show_view(win.view_buttons.id(button))
                    break
            if manifest.comparison_publication and win.rec is not None:
                win._comparison_figure()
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

    def save_comparison_dialog(self):
        name = self._name("Save current comparison", self.comparisons, self.active_comparison or "")
        if name:
            self.save_comparison(name)

    def save_comparison(self, name):
        self.enabled = True
        self.comparisons[name] = self._live_study()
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
        if win.studio.comparison is not None:
            active = self.figures.get(self.active_figure)
            study = active.comparison if active else self._live_study()
            controls = win.studio.project_appearance(single=False)
            study = study.model_copy(update={"journal": controls.journal, "formats": controls.formats})
            figure = project.Figure(comparison=study, comparison_name=active.comparison_name if active else self.active_comparison,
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
        figure.scientific_inputs.update(self._signatures(figure))
        self.enabled = True
        self.figures[name] = figure
        self.open_figure(name)
        self.win._update_chrome()

    def _signatures(self, figure):
        return {key: project.signature(rec) for key in figure.dataset_ids()
                if (rec := self.win.record_by_id(key)) is not None}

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
            win.studio.size_override = figure.size_mm
            win.studio.cycle_override = tuple(figure.cycles) if figure.dataset_id else None
            if figure.dataset_id:
                rec = win.record_by_id(str(figure.dataset_id))
                win._refresh_files(select=rec)
                win.studio.ticks[rec.dataset_id] = {key: key in figure.appearance.plots for key in project.workflow.FIGURE_NAMES}
                win.studio.set_project_appearance(figure.appearance)
            else:
                self.refresh_figure()
            win.show_view(win.stack.indexOf(win.studio), comparison_figure=figure.comparison is not None)
            win.studio.set_project_appearance(figure.appearance)
            self.refresh_figure()
        finally:
            self.opening_figure = False
        self.changed()

    def leave_figure(self):
        if self.active_figure is not None:
            studio = self.win.studio
            self.active_figure = None
            self._figure_key = None
            studio.annotation = ""
            studio.cycle_override = None
            studio.size_override = None
            studio.figure_notice("")
            if studio.comparison is not None:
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
        signatures = self._signatures(figure)
        old = self._figure_key
        key = (self.active_figure, tuple((k, id(win.record_by_id(k).valid_run()), signatures.get(k),
                                          frozenset(win.record_by_id(k).plot_masks))
                                         for k in sorted(figure.dataset_ids()) if win.record_by_id(k) is not None))
        if figure.comparison is not None and key != old:
            self._figure_key = key
            settings = figure.comparison.settings()
            win.studio.show_comparison(collect(win.records, settings), settings)
        changed = signatures != figure.scientific_inputs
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
