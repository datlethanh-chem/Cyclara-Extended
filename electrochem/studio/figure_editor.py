"""Appearance-only controls for the publication preview."""
import numpy as np
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from .plot_controls import (ANNOTATION_FIELDS, AXIS_VISIBILITY, GENERAL_FIELDS, TEXT_FIELDS, edit_axis_options, edit_curves,
                            edit_fields)
from .plot_edit import Annotation, AxisOptions, CurveOptions, PlotAppearance, Typography, curve_effective, legend_groups
from .publication import PageOptions, StylePreset


class FigureEditor(QObject):
    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self.targets = []
        self.drag = None
        self.presets = None
        studio.sheet.installEventFilter(self)

    def menu(self, panel=None, target=None, text_hit=None):
        menu = QMenu(self.studio)
        if text_hit is not None:
            menu.addAction("Edit this text…", lambda: self.edit_text_hit(panel, *text_hit))
            if text_hit[0] == "annotation":
                menu.addAction("Hide annotation", lambda: self.annotation_change(panel, text_hit[1], visible=False))
                menu.addAction("Delete annotation", lambda: self.annotation_change(panel, text_hit[1], delete=True))
            menu.addSeparator()
        for text, action in (
            ("Curve properties…", lambda: self.curves(panel, target)),
            ("Horizontal axis…", lambda: self.axis("x", panel)),
            ("Vertical axis…", lambda: self.axis("y", panel)),
            ("Horizontal axis visibility…", lambda: self.visibility("x", panel)),
            ("Vertical axis visibility…", lambda: self.visibility("y", panel)),
            ("Secondary horizontal axis visibility…", lambda: self.visibility("top", panel)),
            ("Plot and legend…", lambda: self.general(panel)),
            ("Title text and style…", lambda: self.edit_text_hit(panel, "title", None, {})),
            ("Legend text and style…", lambda: self.edit_text_hit(panel, "legend_title", None, {})),
            ("Panel label…", lambda: self.edit_text_hit(panel, "panel_label", None, {})),
            ("Horizontal tick labels…", lambda: self.edit_tick_labels(panel, "x")),
            ("Vertical tick labels…", lambda: self.edit_tick_labels(panel, "y")),
            ("Figure cycles…", lambda: self.cycles(panel)),
            ("Add annotation or reference line…", lambda: self.annotate(panel)),
            ("Edit, show or delete annotation…", lambda: self.manage_annotations(panel)),
            ("Clear panel annotations", lambda: self.change(panel, annotations=[])),
            ("Reset panel to source appearance", lambda: self.reset(panel)),
        ):
            menu.addAction(text, action)
        copy = menu.addMenu("Copy or paste styles")
        for what, label in (("curve", "curve"), ("x", "horizontal axis"), ("y", "vertical axis")):
            copy.addAction(f"Copy {label} style", lambda _=False, part=what: self.clipboard(part, False, panel, target))
            copy.addAction(f"Paste {label} style", lambda _=False, part=what: self.clipboard(part, True, panel, target))
        presets = menu.addMenu("Style presets")
        presets.setEnabled(self.presets is not None)
        for text, action in (("Save panel style…", lambda: self.save_preset(panel)),
                             ("Apply to this panel…", lambda: self.load_preset(panel)),
                             ("Apply to compatible panels…", lambda: self.load_preset(panel, all_panels=True)),
                             ("Apply to compatible saved figures…", self.apply_saved_preset),
                             ("Duplicate…", self.duplicate_preset), ("Delete…", self.delete_preset)):
            presets.addAction(text, action)
        menu.addSeparator()
        menu.addAction("Size, resolution and margins…", self.dimensions)
        widths = menu.addMenu("Width presets")
        for width in (85, 180):
            widths.addAction(f"{width} mm", lambda _=False, width=width: self.width(width))
        return menu

    def eventFilter(self, watched, event):
        if self.studio.current is None:
            return False
        if event.type() == QEvent.ContextMenu:
            hit = self.text_at(event.pos())
            panel, curve, side = self.at(event.pos())
            if hit:
                panel, *hit = hit
            if hit is None and side is not None and panel is not None:
                self.axis(side, panel)
                return True
            self.menu(panel, curve, hit).exec(event.globalPos())
            return True
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            hit = self.text_at(event.position())
            if hit and hit[1] == "annotation":
                self.drag = (hit, event.position())
        if event.type() == QEvent.MouseButtonRelease and self.drag is not None:
            hit, start = self.drag
            self.drag = None
            if (event.position() - start).manhattanLength() > 4:
                self.move_annotation(hit[0], hit[2], start, event.position())
                return True
        if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
            self.drag = None
            if hit := self.text_at(event.position()):
                self.edit_text_hit(*hit)
                return True
            panel, _, side = self.at(event.position())
            if panel is not None and side:
                self.axis(side, panel)
                return True
        return False

    def position(self, pos):
        size = np.array([max(1, self.studio.sheet.width() - 2), max(1, self.studio.sheet.height() - 2)])
        return ((pos.x() - 1) / size[0], 1 - (pos.y() - 1) / size[1]), size

    def text_at(self, pos):
        (x, y), _ = self.position(pos)
        for index, _, _, texts, _ in reversed(self.targets):
            for kind, key, (left, bottom, right, top), appearance in reversed(texts):
                if left <= x <= right and bottom <= y <= top:
                    return index, kind, key, appearance
        return None

    def at(self, pos):
        (x, y), size = self.position(pos)
        candidates = []
        for panel, (left, bottom, right, top), lines, _, _ in self.targets:
            inside_x, inside_y = left <= x <= right, bottom <= y <= top
            if inside_x and inside_y:
                for key, points in lines:
                    distance = np.linalg.norm((points - [x, y]) * size, axis=1).min()
                    if distance <= 15:
                        candidates.append((distance, panel, key, None))
                candidates.append((100, panel, None, None))
            elif inside_x and min(abs(y-bottom), abs(y-top)) * size[1] <= 34:
                candidates.append((40, panel, None, "x"))
            elif inside_y and min(abs(x-left), abs(x-right)) * size[0] <= 38:
                # The right edge of overlapping capacity/CE axes belongs to CE.
                candidates.insert(0 if x > right else len(candidates), (40, panel, None, "y"))
        return min(candidates, key=lambda entry: entry[0])[1:] if candidates else (None, None, None)

    def panel(self, index=None):
        page = self.studio.editable_page()
        if page is None or not page.panels:
            self.studio.status.emit("Choose a voltage profile, cycle plot, differential-capacity plot or comparison.")
            return None
        if index is None:
            index = 0
            if len(page.panels) > 1:
                entries = [f"{k+1}. {data.y_quantity}" for k, data in enumerate(page.panels)]
                label, accepted = QInputDialog.getItem(self.studio, "Figure panel", "Panel", entries, editable=False)
                if not accepted:
                    return None
                index = entries.index(label)
        if 0 <= index < len(page.panels):
            return index, page.panels[index]

    def apply(self, index, appearance):
        self.studio.publication_styles[self.studio.editable_page().style_key(self.studio.current, index)] = appearance
        self.studio.publication_changed()

    def change(self, index, **fields):
        if (chosen := self.panel(index)) is not None:
            index, data = chosen
            self.apply(index, data.appearance.model_copy(update=fields))

    def reset(self, index):
        if (chosen := self.panel(index)) is not None:
            key = self.studio.editable_page().style_key(self.studio.current, chosen[0])
            self.studio.publication_styles.pop(key, None)
            self.studio.publication_axes.pop(key, None)
            self.studio.publication_changed()

    def axis(self, side, index):
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        if side == "x" and data.profile_axes.mode != "capacity":
            from ..composition import ProfileAxes
            from .composition_controls import AXES_FIELDS

            mode = data.profile_axes.mode
            fields = [field for field in AXES_FIELDS if field[0] != "mode"]
            values = data.profile_axes.model_dump()
            changed = edit_fields(self.studio, "Figure composition axes", fields, values,
                                  lambda delta: ProfileAxes.model_validate(values | delta | {"mode": mode}),
                                  changed_only=True)
            if changed is not None:
                key = self.studio.editable_page().style_key(self.studio.current, index)
                self.studio.publication_axes[key] = changed
                self.studio.publication_changed()
            return
        current = getattr(data.appearance, side)
        effective = self.axis_values(index, side)
        changed = edit_axis_options(self.studio, f"Figure {side.upper()} axis", current, effective,
                                    (("scientific", "Scientific notation", bool),))

        if changed is not None:
            self.apply(index, data.appearance.model_copy(update={side: changed}))

    def visibility(self, side, index):
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        if side == "top" and data.secondary is None:
            self.studio.status.emit("This panel has no secondary horizontal scale.")
            return
        current = getattr(data.appearance, side)
        changed = edit_fields(self.studio, "Axis visibility", AXIS_VISIBILITY, current.model_dump(),
                              lambda delta: current.model_copy(update=delta),
                              effective=self.axis_values(index, side), changed_only=True)
        if changed is not None:
            self.apply(index, data.appearance.model_copy(update={side: changed}))

    def general(self, index):
        if (chosen := self.panel(index)) is not None:
            index, data = chosen
            app = data.appearance
            x_axis = self.axis_values(index, "x").get("text_style", {})
            effective = {"font": app.font or x_axis.get("family", ""),
                         "font_size": app.font_size or x_axis.get("size"),
                         "legend_font_size": app.legend_font_size or app.legend_style.size or x_axis.get("size"),
                         "background": app.background or "#ffffff"}
            fields = (*GENERAL_FIELDS, ("publication_guides", "Show exclusion and reconstruction markers", bool))
            changed = edit_fields(self.studio, "Plot and legend", fields, app.model_dump(),
                                  lambda changes: PlotAppearance.model_validate(app.model_dump() | changes),
                                  effective=effective, changed_only=True)
            if changed is not None:
                self.apply(index, changed)

    def cycles(self, index):
        if self.presets is not None:
            if self.studio.grid_page is not None:
                chosen = self.panel(index)
                if chosen is None:
                    return
                index = chosen[0]
            self.presets.edit_figure_cycles(index or 0)

    def axis_values(self, index, side):
        return next((axes.get(side, {}) for k, _, _, _, axes in self.targets if k == index), {})

    def edit_text_hit(self, index, kind, key, effective):
        if kind == "annotation":
            self.annotate(index, key, effective)
            return
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        if not effective:
            effective = next((values for k, _, _, texts, _ in self.targets if k == index
                              for name, item, _, values in texts if name == kind and item == key),
                             {name: value for name, value in self.axis_values(index, "x").get("text_style", {}).items() if name in Typography.model_fields})
        app = data.appearance
        style_name = {"title": "title_style", "panel_label": "panel_style",
                      "legend_title": "legend_style", "legend_entry": "legend_style"}[kind]
        style = getattr(app, style_name)
        page = self.studio.editable_page()
        default_label = page.labels[index] if index < len(page.labels) and page.labels[index] else f"({chr(97 + index)})"
        value = (app.legend_labels.get(key, key) if kind == "legend_entry" else
                 default_label if kind == "panel_label" and app.panel_label is None else getattr(app, kind))
        updated = edit_fields(self.studio, kind.replace("_", " ").capitalize(),
                              (("text", "Text", "scientific"), *TEXT_FIELDS), {"text": value} | style.model_dump(),
                              dict, effective=effective, changed_only=True)
        if updated:
            text = updated.pop("text", None)
            change = {style_name: Typography.model_validate(style.model_dump() | updated)}
            if text is not None:
                if kind == "legend_entry":
                    change["legend_labels"] = app.legend_labels | {key: text}
                else:
                    change[kind] = text
            self.apply(index, app.model_copy(update=change))

    def edit_tick_labels(self, index, side):
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        current = getattr(data.appearance, side)
        field = current.tick_style
        examples = "; ".join(f"{k}={val}" for k, val in current.tick_labels.items())
        axis_style = current.text_style.model_dump()
        def validate(changes):
            labels = current.tick_labels
            if "labels" in changes:
                labels = {}
                for entry in changes.pop("labels").split(";"):
                    if entry.strip():
                        value, label = entry.split("=", 1)
                        number = float(value)
                        if not np.isfinite(number):
                            raise ValueError("Enter a finite tick value.")
                        labels[str(number)] = label.strip()
            axis_updates = {key.removeprefix("axis_"): changes.pop(key)
                            for key in list(changes) if key.startswith("axis_")}
            return current.model_copy(update={
                "tick_style": Typography.model_validate(field.model_dump() | changes),
                "text_style": Typography.model_validate(axis_style | axis_updates), "tick_labels": labels,
            })
        settings = self.axis_values(index, side)
        defaults = settings.get("tick_style", {})
        result = edit_fields(self.studio, f"{side.upper()} axis typography",
                             (("labels", "Tick text (value=label, separated by ;)", "scientific"), *TEXT_FIELDS,
                              *((f"axis_{key}", "Axis label " + label.lower(), dtype) for key, label, dtype in TEXT_FIELDS)),
                             {"labels": examples} | field.model_dump() | {f"axis_{k}": v for k, v in axis_style.items()},
                             validate, effective=defaults | {f"axis_{k}": v for k, v in settings.get("text_style", {}).items()}, changed_only=True)
        if result is not None:
            self.apply(index, data.appearance.model_copy(update={side: result}))

    def annotate(self, index, slot=None, effective=None):
        if (chosen := self.panel(index)) is not None:
            index, data = chosen
            notes = list(data.appearance.annotations)
            axes = self.axis_values(index, "x"), self.axis_values(index, "y")
            x, y = (sum(item.get("limits", (0., 0.))) / 2 for item in axes)
            note = notes[slot] if slot is not None else Annotation(kind="text", x=x, y=y)
            native = note.model_dump()
            native.pop("style")
            values = native | note.style.model_dump()
            def validate(changes):
                return Annotation.model_validate(native | {k: v for k, v in changes.items() if k in native}
                                                | {"style": note.style.model_dump() |
                                                   {k: v for k, v in changes.items() if k not in native}})
            result = edit_fields(self.studio, "Figure annotation", (*ANNOTATION_FIELDS, *TEXT_FIELDS), values,
                                 validate, effective=effective or {}, changed_only=True)
            if result is not None:
                if slot is None:
                    notes.append(result)
                else:
                    notes[slot] = result
                self.apply(index, data.appearance.model_copy(update={"annotations": notes}))

    def manage_annotations(self, index):
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        names = [f"{i}. {note.text or note.kind}{'' if note.visible else ' (hidden)'}"
                 for i, note in enumerate(data.appearance.annotations, 1)]
        if not names:
            self.studio.status.emit("There are no annotations on this panel.")
            return
        name, ok = QInputDialog.getItem(self.studio, "Figure annotations", "Annotation", names, editable=False)
        if ok:
            slot = names.index(name)
            action, accepted = QInputDialog.getItem(self.studio, "Manage annotation", "Action",
                                                   ["Edit", "Delete"], editable=False)
            if accepted:
                if action == "Delete":
                    self.annotation_change(index, slot, delete=True)
                else:
                    self.annotate(index, slot)

    def annotation_change(self, index, slot, *, delete=False, **changes):
        if (chosen := self.panel(index)) is not None:
            _, data = chosen
            notes = list(data.appearance.annotations)
            if delete:
                del notes[slot]
            else:
                notes[slot] = notes[slot].model_copy(update=changes)
            self.apply(index, data.appearance.model_copy(update={"annotations": notes}))

    def move_annotation(self, index, slot, start, end):
        if (chosen := self.panel(index)) is None:
            return
        note = chosen[1].appearance.annotations[slot]
        _, (left, bottom, right, top), *_ = next(target for target in self.targets if target[0] == index)
        (x0, y0), _ = self.position(start)
        (x1, y1), _ = self.position(end)
        updates = {}
        for side, fraction in (("x", (x1-x0)/(right-left)), ("y", (y1-y0)/(top-bottom))):
            limits = self.axis_values(index, side)
            a, b = limits["limits"]
            value = getattr(note, side)
            if limits["scale"] == "log":
                value *= (b / a) ** fraction
            else:
                value += (b - a) * fraction
            updates[side] = float(value)
        self.annotation_change(index, slot, **updates)

    def select_curve(self, data, key):
        if not data.series:
            return []
        options = {f"{i+1}. {trace.legend}": [trace] for i, trace in enumerate(data.series)}
        for label, traces in legend_groups(data):
            if len(traces) > 1:
                options[f"Linked · {label}"] = traces
        labels = list(options)
        initial = next((i for i, group in enumerate(options.values()) if len(group) == 1 and group[0].key == key), 0)
        label, ok = QInputDialog.getItem(self.studio, "Figure curve", "Curve or linked branches", labels, initial, editable=False)
        return options[label] if ok else []

    def curves(self, index, key):
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        traces = self.select_curve(data, key)
        if not traces:
            return
        curves = dict(data.appearance.curves)
        updated = edit_curves(self.studio, "Figure curve properties",
                              [curves.get(trace.key, CurveOptions()) for trace in traces],
                              [curve_effective(data, trace) | self.curve_values(index, trace.key) for trace in traces])
        if updated is not None:
            curves.update({trace.key: style for trace, style in zip(traces, updated)})
            self.apply(index, data.appearance.model_copy(update={"curves": curves}))

    def curve_values(self, index, key):
        curves = self.axis_values(index, "curves")
        return curves.get(key, curves.get(key.split("/", 1)[-1], {}))

    def apply_curves(self, index, data, traces, updated):
        curves = dict(data.appearance.curves)
        for trace in traces:
            label = curves.get(trace.key, CurveOptions()).label
            curves[trace.key] = updated if len(traces) == 1 else updated.model_copy(update={"label": label})
        self.apply(index, data.appearance.model_copy(update={"curves": curves}))

    def clipboard(self, part, paste, index, key):
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        clipboard = QApplication.clipboard()
        model = CurveOptions if part == "curve" else AxisOptions
        if not paste:
            if part == "curve":
                traces = self.select_curve(data, key)
                if not traces:
                    return
                style = data.appearance.curves.get(traces[0].key, CurveOptions())
            else:
                style = getattr(data.appearance, part)
            clipboard.setText(style.model_dump_json())
            return
        try:
            style = model.model_validate_json(clipboard.text())
        except ValueError:
            self.studio.status.emit("The clipboard does not contain a compatible Cyclara style.")
            return
        if part == "curve":
            if traces := self.select_curve(data, key):
                self.apply_curves(index, data, traces, style)
        else:
            self.apply(index, data.appearance.model_copy(update={part: style}))

    def save_preset(self, index):
        if self.presets is None or (chosen := self.panel(index)) is None:
            return
        name = self.presets._name("Save publication style", self.presets.publication_presets)
        if name:
            self.presets.publication_presets[name] = StylePreset.from_plot(chosen[1])
            self.presets.enabled = True
            self.presets.changed()

    def choose_preset(self, names):
        if names:
            name, accepted = QInputDialog.getItem(self.studio, "Publication style", "Preset", list(names), editable=False)
            if accepted:
                return name
        else:
            self.studio.status.emit("No compatible publication style presets.")
        return None

    def load_preset(self, index, *, all_panels=False):
        if self.presets is None or (chosen := self.panel(index)) is None:
            return
        index, data = chosen
        presets = self.presets.publication_presets
        name = self.choose_preset([key for key, preset in presets.items() if preset.plot == data.plot])
        if name is not None:
            targets = (enumerate(self.studio.editable_page().panels) if all_panels else [(index, data)])
            for i, panel in targets:
                if panel.plot == data.plot:
                    self.apply(i, presets[name].for_plot(panel))

    def apply_saved_preset(self):
        presets = self.presets.publication_presets
        if (name := self.choose_preset(presets)) is not None and QMessageBox.question(
                self.studio, "Update compatible saved figures?",
                f"Apply {name} to all compatible saved figures?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            count = self.presets.apply_publication_preset(presets[name])
            self.studio.status.emit(f"Updated {count} saved figures.")

    def duplicate_preset(self):
        presets = self.presets.publication_presets
        if (source := self.choose_preset(presets)) is not None:
            target = self.presets._name("Duplicate publication style", presets, f"{source} copy")
            if target:
                presets[target] = presets[source].model_copy(deep=True)
                self.presets.changed()

    def delete_preset(self):
        presets = self.presets.publication_presets
        if (name := self.choose_preset(presets)) is not None and QMessageBox.question(
                self.studio, "Delete publication style?", name, QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
            del presets[name]
            self.presets.changed()

    def width(self, width):
        w, h = self.studio.saved_size() or (85, 60)
        self.studio.size_override = width, max(20, min(1000, width * h / w))
        self.studio.publication_changed()

    def dimensions(self):
        options = self.studio.page_options
        w, h = self.studio.saved_size() or (85, 60)
        fields = (("width", "Width (mm)", float), ("height", "Height (mm)", float),
                  ("dpi", "PNG resolution (dpi)", int), ("margin_mm", "Outer margin (mm, blank for auto)", float),
                  ("spacing", "Panel spacing (0 to 1)", float))

        def validate(values):
            width, height = values.pop("width"), values.pop("height")
            if width is None or height is None or not (20 <= width <= 1000 and 20 <= height <= 1000):
                raise ValueError("Choose width and height from 20 to 1000 mm.")
            if values["margin_mm"] is not None and 2 * values["margin_mm"] >= min(width, height):
                raise ValueError("The margin must fit inside the figure.")
            return (width, height), PageOptions.model_validate(values)

        change = edit_fields(self.studio, "Figure size and export", fields,
                             options.model_dump() | {"width": w, "height": h}, validate)
        if change is not None:
            self.studio.size_override, self.studio.page_options = change
            self.studio.publication_changed()
