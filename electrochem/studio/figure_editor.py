"""Appearance-only controls for the publication preview."""
import numpy as np
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from .plot_controls import ANNOTATION_FIELDS, AXIS_FIELDS, CURVE_FIELDS, GENERAL_FIELDS, edit_fields
from .plot_edit import Annotation, AxisOptions, CurveOptions, PlotAppearance, legend_groups
from .publication import PageOptions, StylePreset


class FigureEditor(QObject):
    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self.targets = []
        self.presets = None
        studio.sheet.installEventFilter(self)

    def menu(self, panel=None, target=None):
        menu = QMenu(self.studio)
        for text, action in (
            ("Curve properties…", lambda: self.curves(panel, target)),
            ("Horizontal axis…", lambda: self.axis("x", panel)),
            ("Vertical axis…", lambda: self.axis("y", panel)),
            ("Plot and legend…", lambda: self.general(panel)),
            ("Figure cycles…", lambda: self.cycles(panel)),
            ("Add annotation or reference line…", lambda: self.annotate(panel)),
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
            panel, curve, _ = self.at(event.pos())
            self.menu(panel, curve).exec(event.globalPos())
            return True
        if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
            panel, _, side = self.at(event.position())
            if panel is not None and side:
                self.axis(side, panel)
                return True
        return False

    def at(self, pos):
        size = np.array([max(1, self.studio.sheet.width() - 2), max(1, self.studio.sheet.height() - 2)])
        x, y = (pos.x() - 1) / size[0], 1 - (pos.y() - 1) / size[1]
        candidates = []
        for panel, (left, bottom, right, top), lines in self.targets:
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
            changed = edit_fields(self.studio, "Figure composition axes", fields, data.profile_axes.model_dump(),
                                  lambda values: ProfileAxes.model_validate(values | {"mode": mode}))
            if changed is not None:
                key = self.studio.editable_page().style_key(self.studio.current, index)
                self.studio.publication_axes[key] = changed
                self.studio.publication_changed()
            return
        current = getattr(data.appearance, side)
        fields = (*AXIS_FIELDS, ("scientific", "Scientific notation", bool),
                  ("font", "Axis font family", str), ("font_size", "Axis font size (pt)", int))
        changed = edit_fields(self.studio, f"Figure {side.upper()} axis", fields, current.model_dump(), AxisOptions.model_validate)
        if changed is not None:
            self.apply(index, data.appearance.model_copy(update={side: changed}))

    def general(self, index):
        if (chosen := self.panel(index)) is not None:
            index, data = chosen
            app = data.appearance
            changed = edit_fields(self.studio, "Plot and legend", GENERAL_FIELDS, app.model_dump(),
                                  lambda fields: PlotAppearance.model_validate(app.model_dump() | fields))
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

    def annotate(self, index):
        if (chosen := self.panel(index)) is not None:
            index, data = chosen
            note = edit_fields(self.studio, "Figure annotation", ANNOTATION_FIELDS, Annotation(kind="text").model_dump(),
                               Annotation.model_validate)
            if note is not None:
                self.apply(index, data.appearance.model_copy(update={"annotations": [*data.appearance.annotations, note]}))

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
        current = data.appearance.curves.get(traces[0].key, CurveOptions())
        fields = CURVE_FIELDS if len(traces) == 1 else tuple(field for field in CURVE_FIELDS if field[0] != "label")
        updated = edit_fields(self.studio, "Figure curve properties", fields, current.model_dump(), CurveOptions.model_validate)
        if updated is not None:
            self.apply_curves(index, data, traces, updated)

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
