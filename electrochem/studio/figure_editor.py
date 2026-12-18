"""Appearance-only controls for the publication preview."""
import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QLabel, QLineEdit, QInputDialog,
                               QMenu, QMessageBox, QRubberBand, QVBoxLayout)

from .legend_item import drag_zone, legend_cursor
from .plot_controls import ANNOTATION_FIELDS, TEXT_FIELDS, edit_fields, field_panel
from .reference_lines import LINE_FIELDS, update_note
from .plot_clipboard import figure_columns
from .plot_edit import (Annotation, AxisOptions, CurveOptions, PlotAppearance, Typography, branch_legend,
                        curve_effective, legend_groups, legend_visibility, orient_differential)
from .publication import PageOptions, StylePreset


class FigureEditor(QObject):
    annotationMoved = Signal(int, int, dict)

    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self.targets = []
        self.drag = None
        self.presets = None
        self.legend_drag = None
        self.legend_press = None
        self.legend_outline = QRubberBand(QRubberBand.Rectangle, studio.sheet)
        self.legend_outline.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.annotation_outline = QRubberBand(QRubberBand.Rectangle, studio.sheet)
        self.annotation_outline.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.legend_handle = QLabel(studio.sheet)
        self.legend_handle.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.legend_handle.setStyleSheet("background: #6484ac; border: 1px solid white")
        self.legend_handle.resize(8, 8)
        self.legend_handle.hide()
        studio.sheet.setMouseTracking(True)
        studio.sheet.installEventFilter(self)

    def menu(self, panel=None, target=None, text_hit=None):
        menu = QMenu(self.studio)
        guide_hit = text_hit is not None and text_hit[0] == "differential_guide"
        if text_hit is not None and not guide_hit:
            menu.addAction("Edit annotation…" if text_hit[0] == "annotation" else "Edit this text…",
                           lambda: self.edit_text_hit(panel, *text_hit))
            if text_hit[0] == "annotation":
                menu.addAction("Hide annotation", lambda: self.annotation_change(panel, text_hit[1], visible=False))
                menu.addAction("Delete annotation", lambda: self.annotation_change(panel, text_hit[1], delete=True))
            if text_hit[0] == "legend_entry":
                menu.addAction("Hide from legend", lambda: self.hide_legend_entry(panel, text_hit[1]))
            menu.addSeparator()
        if target is not None and (chosen := self.panel(panel)) is not None:
            data = chosen[1]
            style = data.appearance.curves.get(target, CurveOptions())
            keys = [label for label, traces in legend_groups(data) if any(trace.key == target for trace in traces)]
            show = not style.legend_visible or any(key in data.appearance.legend_layout.hidden for key in keys)
            menu.addAction("Show in legend" if show else "Hide from legend",
                           lambda: self.curve_legend_visibility(panel, target, keys, show))
        menu.addAction("Data properties…", lambda: self.curves(panel, target))
        menu.addAction("Axis properties…", lambda: self.axis("x", panel))
        menu.addAction("Plot appearance…", lambda: self.general(panel))
        menu.addAction("Cycles and data…", lambda: self.cycles(panel))
        copy_data = menu.addAction("Copy visible curves as XY columns", lambda: self.copy_data(panel))
        copy_all = menu.addAction("Copy all panels as XY columns", lambda: self.copy_data())

        copy_graph = menu.addMenu("Copy graph")
        copy_graph.addAction("Copy SVG", lambda: self.studio.copy_graph("svg"))
        copy_graph.addAction("Copy PNG", lambda: self.studio.copy_graph("png"))

        def sync_copy():
            page = self.studio.preview_page
            available = bool(page and any(data.series for data in page.panels))
            copy_graph.setEnabled(self.studio.displayed_figure is not None)
            copy_data.setEnabled(available)
            copy_all.setVisible(bool(available and panel is not None and len(page.panels) > 1))

        sync_copy()
        menu.aboutToShow.connect(sync_copy)
        self.studio.add_export_actions(menu)
        menu.addSeparator()
        notes = menu.addMenu("Annotations")
        notes.addAction("Add annotation…", lambda: self.annotate(panel))
        notes.addAction("Add arrow…", lambda: self.annotate(panel, kind="arrow"))
        notes.addAction("Edit or delete annotation…", lambda: self.manage_annotations(panel))
        notes.addAction("Panel label…", lambda: self.edit_text_hit(panel, "panel_label", None, {}))
        notes.addAction("Clear annotations", lambda: self.change(panel, annotations=[]))
        page = self.studio.editable_page()
        if page and any(data.plot == "differential" for i, data in enumerate(page.panels) if panel is None or i == panel):
            menu.addAction("Charge/Discharge annotations…",
                           lambda: self.edit_differential_guides(panel, text_hit[1] if guide_hit else None))
            orient = menu.addMenu("Potential axis")
            for value, label in (("vertical", "Vertical"), ("horizontal", "Horizontal")):
                action = orient.addAction(label, lambda _=False, value=value: self.set_differential_orientation(panel, value))
                if panel is not None:
                    action.setCheckable(True)
                    action.setChecked(page.panels[panel].appearance.potential_axis == value)
        refs = menu.addMenu("Reference lines")
        refs.addAction("Add vertical line…", lambda: self.annotate(panel, kind="vertical"))
        refs.addAction("Add horizontal line…", lambda: self.annotate(panel, kind="horizontal"))
        refs.addAction("Edit or delete lines…", lambda: self.manage_annotations(panel))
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
        widths = menu.addMenu("Size and layout")
        widths.addAction("Size, resolution and margins…", self.dimensions)
        for width in (85, 180):
            widths.addAction(f"{width} mm", lambda _=False, width=width: self.width(width))
        menu.addAction("Reset to source appearance", lambda: self.reset(panel))
        return menu

    def copy_data(self, panel=None):
        page = self.studio.preview_page
        if page is None:
            return
        indices = range(len(page.panels)) if panel is None else (panel,)
        name = self.studio.preview_name
        # Overlaid axes belong to the same visible panel.
        twins = {"capacity_efficiency": ((0, 1),), "average_voltage": ((0, 1),),
                 "summary": ((1, 4), (3, 5))}.get(name, ())
        if page.dual_ce:
            twins = ((0, 1),)
        for pair in twins:
            if panel in pair and max(pair) < len(page.panels):
                indices = pair
                break
        if text := figure_columns(page, indices):
            QApplication.clipboard().setText(text)
            self.studio.status.emit("Copied plotted columns")
        else:
            self.studio.status.emit("There are no visible curves to copy.")

    def eventFilter(self, watched, event):
        if self.studio.current is None:
            return False
        kind = event.type()
        if kind == QEvent.Leave and self.legend_drag is None:
            self.outline()
            watched.unsetCursor()
        if kind in {QEvent.MouseMove, QEvent.ContextMenu, QEvent.MouseButtonPress,
                    QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick}:
            pos = event.pos() if kind == QEvent.ContextMenu else event.position().toPoint()
            box = self.legend_at(pos)
            zone = drag_zone(box[1], pos) if box else None
            if kind == QEvent.MouseMove:
                if self.drag is not None and self.drag[0][1] == "annotation":
                    self.preview_annotation_drag(pos)
                    return True
                preview = self.dragged_legend(pos) if self.legend_drag else box[1] if box else None
                self.outline(preview)
                if self.legend_drag:
                    zone = "resize" if self.legend_drag[-1] else "move"
                watched.setCursor(legend_cursor(zone))
                if self.legend_drag or self.legend_press:
                    return True
            if box and kind == QEvent.ContextMenu:
                self.legend_press = None
                self.general(box[0], tab="Legend")
                return True
            if box and kind == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                self.legend_press = self.legend_drag = None
                if zone:
                    self.general(box[0], tab="Legend")
                return True
            if box and kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self.drag = None
                panel, bounds, plot = box
                hit = self.text_at(pos)
                if hit and hit[1] == "legend_entry" and zone != "resize":
                    self.legend_press = hit[0], hit[2], pos
                elif zone:
                    self.legend_drag = panel, bounds, plot, pos, zone == "resize"
                return True
            if kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                if self.legend_press:
                    panel, label, start = self.legend_press
                    self.legend_press = None
                    hit = self.text_at(pos)
                    if hit and hit[:3] == (panel, "legend_entry", label) and (pos - start).manhattanLength() <= 4:
                        self.toggle_legend(panel, label)
                    return True
                if self.legend_drag:
                    panel, _, plot, start, resize = self.legend_drag
                    rect = self.dragged_legend(pos)
                    self.legend_drag = None
                    self.outline()
                    if (pos - start).manhattanLength() > 4:
                        self.move_legend(panel, plot, rect, resize)
                    return True
        if event.type() == QEvent.ContextMenu:
            hit = self.text_at(event.pos())
            panel, curve, side = self.at(event.pos())
            if hit and hit[1] != "legend_box":
                panel, *hit = hit
            if hit is None and side is not None and panel is not None:
                self.axis(side, panel)
                return True
            self.menu(panel, curve, hit).exec(event.globalPos())
            return True
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            hit = self.text_at(event.position())
            if hit and hit[1] in {"annotation", "differential_guide"}:
                self.drag = (hit, event.position())
        if event.type() == QEvent.MouseButtonRelease and self.drag is not None:
            hit, start = self.drag
            self.drag = None
            self.annotation_outline.hide()
            if (event.position() - start).manhattanLength() > 4:
                if hit[1] == "differential_guide":
                    self.move_differential_guide(hit[0], hit[2], start, event.position())
                else:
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

    def outline(self, rect=None):
        if rect is None:
            self.legend_outline.hide()
            self.legend_handle.hide()
            return
        self.legend_outline.setGeometry(rect)
        self.legend_handle.move(rect.bottomRight() - QPoint(7, 7))
        self.legend_outline.show()
        self.legend_handle.show()
        self.legend_handle.raise_()

    def legend_at(self, pos):
        (_, _), size = self.position(pos)
        def pixels(bounds):
            left, bottom, right, top = bounds
            return QRect(QPoint(round(left * size[0] + 1), round((1 - top) * size[1] + 1)),
                         QPoint(round(right * size[0] + 1), round((1 - bottom) * size[1] + 1)))
        for panel, plot, _, texts, _ in reversed(self.targets):
            for kind, _, bounds, _ in texts:
                if kind == "legend_box" and (rect := pixels(bounds)).contains(pos):
                    return panel, rect, pixels(plot)
        return None

    def dragged_legend(self, pos):
        _, original, plot, start, resize = self.legend_drag
        rect = QRect(original)
        delta = pos - start
        if resize:
            rect.setWidth(max(20, min(plot.width(), rect.width() + delta.x())))
            rect.setHeight(max(20, min(plot.height(), rect.height() + delta.y())))
        else:
            rect.moveLeft(max(plot.left(), min(plot.right(), rect.x() + delta.x())))
            rect.moveTop(max(plot.top(), min(plot.bottom(), rect.y() + delta.y())))
        return rect

    def move_legend(self, panel, plot, rect, resize):
        index, data = self.panel(panel) or (None, None)
        if data is None:
            return
        if resize:
            fields = {"width": round(100 * rect.width() / plot.width(), 2),
                      "height": round(100 * rect.height() / plot.height(), 2)}
        else:
            fields = {"left": round(100 * (rect.left() - plot.left()) / plot.width(), 2),
                      "top": round(100 * (rect.top() - plot.top()) / plot.height(), 2)}
        self.change(index, legend_layout=data.appearance.legend_layout.model_copy(update=fields))

    @staticmethod
    def legend_members(page, name, panel, label):
        if page is None or not 0 <= panel < len(page.panels):
            return []
        twins = {"capacity_efficiency": ((0, 1),), "average_voltage": ((0, 1),),
                 "summary": ((1, 4), (3, 5))}.get(name, ())
        indices = next((pair for pair in twins if panel in pair and max(pair) < len(page.panels)), (panel,))
        if page.dual_ce:
            indices = (0, 1)
        if page.grid and page.grid.shared_legend:
            indices = range(len(page.panels))
        members = []
        for index in indices:
            data = page.panels[index]
            keys = [trace.key for key, group in legend_groups(data) if key == label for trace in group]
            if not keys:
                # Native paper figures use short cycle labels and separate branch handles.
                keys = [trace.key for trace in data.series if
                        (trace.cycle is not None and label == f"Cycle {trace.cycle}")
                        or (label in {"Charge", "Discharge"} and trace.branch == label.lower())
                        or (label == "Coulombic efficiency" and data.plot == "efficiency")
                        or (label.startswith("Hysteresis,") and data.plot == "hysteresis")]
            if keys:
                members.append((index, data.appearance, keys))
        return members

    def toggle_legend(self, panel, label):
        page = self.studio.editable_page()
        name = self.studio.current
        changes = self.legend_members(page, name, panel, label)
        if not changes:
            return
        show = not any(appearance.curves.get(key, CurveOptions()).visible
                       for _, appearance, keys in changes for key in keys)
        for index, appearance, keys in changes:
            curves = dict(appearance.curves)
            for key in keys:
                curves[key] = curves.get(key, CurveOptions()).model_copy(update={"visible": show})
            self.studio.publication_styles[page.style_key(name, index)] = appearance.model_copy(update={"curves": curves})
        self.studio.publication_changed()

    def hide_legend_entry(self, panel, label):
        page = self.studio.editable_page()
        name = self.studio.current
        members = self.legend_members(page, name, panel, label)
        for index, appearance, _ in members or [(panel, page.panels[panel].appearance, ())]:
            layout = appearance.legend_layout
            self.studio.publication_styles[page.style_key(name, index)] = appearance.model_copy(
                update={"legend_layout": layout.model_copy(update={"hidden": sorted({*layout.hidden, label})})})
        self.studio.publication_changed()

    def curve_legend_visibility(self, index, key, labels, show):
        _, data = self.panel(index)
        style = data.appearance
        hidden = set(style.legend_layout.hidden)
        if show:
            hidden.difference_update(labels)
        self.change(index, curves=legend_visibility(style, [key], show),
                    legend_layout=style.legend_layout.model_copy(update={"hidden": sorted(hidden)}))

    def text_at(self, pos):
        (x, y), size = self.position(pos)
        for index, _, _, texts, _ in reversed(self.targets):
            for kind, key, (left, bottom, right, top), appearance in reversed(texts):
                if left <= x <= right and bottom <= y <= top:
                    if segment := appearance.get("segment"):
                        start, end = np.asarray(segment) * size
                        delta = end - start
                        cursor = np.array([x, y]) * size - start
                        fraction = np.clip(cursor @ delta / max(1., delta @ delta), 0., 1.)
                        if np.linalg.norm(cursor - fraction * delta) > 7:
                            continue
                    return index, kind, key, appearance
        return None

    def preview_annotation_drag(self, pos):
        (index, _, slot, _), start = self.drag
        page = self.studio.editable_page()
        if page is None or index >= len(page.panels) or slot >= len(page.panels[index].appearance.annotations):
            return
        kind = page.panels[index].appearance.annotations[slot].kind
        dx, dy = pos.x() - start.x(), pos.y() - start.y()
        (_, _), size = self.position(pos)
        boxes = [bounds for i, _, _, texts, _ in self.targets if i == index
                 for name, key, bounds, _ in texts if name == "annotation" and key == slot]
        if not boxes:
            return
        left, bottom, right, top = np.asarray(boxes).reshape(-1, 4).T
        lo = QPoint(round(min(left) * size[0] + 1), round((1 - max(top)) * size[1] + 1))
        hi = QPoint(round(max(right) * size[0] + 1), round((1 - min(bottom)) * size[1] + 1))
        delta = QPoint(0 if kind in {"horizontal", "y-range"} else dx,
                       0 if kind in {"vertical", "x-range"} else dy)
        self.annotation_outline.setGeometry(QRect(lo + delta, hi + delta))
        self.annotation_outline.show()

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
                side = "top" if y > top and self.axis_values(panel, "top") else "x"
                candidates.append((40, panel, None, side))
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
        from .plot_properties import edit_axes

        page = self.studio.editable_page()
        twin = page and len(page.panels) == 2 and (
            page.dual_ce or self.studio.current in {"capacity_efficiency", "average_voltage"})
        chosen = self.panel(0 if twin else index)
        if chosen is None:
            return
        panel, data = chosen
        axes = {"x": data.appearance.x, "y": data.appearance.y}
        if (data.profile_axes.mode != "capacity" and data.profile_axes.low is not None
                and axes["x"].low is None and axes["x"].range_mode != "auto"):
            axes["x"] = axes["x"].model_copy(update={"low": data.profile_axes.low, "high": data.profile_axes.high})
        effective = {name: self.axis_values(panel, name) for name in axes}
        if data.secondary is not None:
            axes["top"] = data.appearance.top
            effective["top"] = self.axis_values(panel, "top")
        if twin:
            axes["right"] = page.panels[1].appearance.y
            effective["right"] = self.axis_values(1, "y")
            if index == 1 and side == "y":
                side = "right"
        def apply(updates):
            left = {name: value for name, value in updates.items() if name != "right"}
            if left:
                self.change(panel, **left)
            if "right" in updates:
                self.change(1, y=updates["right"])

        edit_axes(self.studio, axes, effective, side, preview=apply, linked_top=data.secondary is not None,
                  representation=data.appearance.capacity_representation if data.plot == "profiles" and
                  data.profile_axes.mode == "capacity" else None)

    def general(self, index, tab=None):
        from .plot_properties import edit_plot_panels

        page = self.studio.editable_page()
        if page is None or not page.panels:
            self.panel(index)
            return
        panels, extras, entries = {}, {}, {}
        for i, data in enumerate(page.panels):
            actual = self.axis_values(i, "x").get("text_style", {})
            effective = {"font": data.appearance.font or actual.get("family", ""),
                         "font_size": data.appearance.font_size or actual.get("size"),
                         "background": data.appearance.background or "#ffffff"}
            for prefix, source in (("title_", "title"), ("legend_style_", "legend_title")):
                rendered = self.axis_values(i, "legend_style") if source == "legend_title" else actual
                style = next((item for k, _, _, texts, _ in self.targets if k == i
                              for kind, _, _, item in texts if kind == source), rendered or actual)
                effective.update({prefix + key: val for key, val in style.items() if key in Typography.model_fields})
                if style.get("text"):
                    effective[source] = style["text"]
            panels[i] = (f"{i + 1}. {data.y_quantity}", data.appearance, effective)
            entries[i] = {label: [trace.key for trace in traces] for label, traces in legend_groups(data)}
            if branch_legend(data):
                entries[i].update({branch.title(): [trace.key for trace in data.series if trace.branch == branch]
                                   for branch in ("charge", "discharge") if any(t.branch == branch for t in data.series)})
            for key in data.appearance.legend_layout.hidden:
                entries[i].setdefault(key, [])
            for panel, _, _, texts, _ in self.targets:
                if panel == i:
                    for kind, key, _, _ in texts:
                        if kind == "legend_entry" and key and key not in entries[i]:
                            entries[i][key] = next((keys for index, _, keys in
                                                   self.legend_members(page, self.studio.current, i, key)
                                                   if index == i), [])
            extras[i] = {
                "Annotations": [("Add annotation…", lambda _, panel=i: self.annotate(panel)),
                                ("Edit annotations…", lambda _, panel=i: self.manage_annotations(panel))],
                "Layout": [("Size and margins…", self.dimensions)],
            }

        def apply(panel, appearance):
            keys = ("font", "font_size", "background", "frame", "grid", "title", "title_style",
                    "legend", "legend_title", "legend_style", "legend_layout", "legend_labels", "publication_guides", "curves")
            self.change(panel, **{name: getattr(appearance, name) for name in keys})

        edit_plot_panels(self.studio, panels, index or 0, publication=True, preview=apply, extras=extras, entries=entries, tab=tab)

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
        if kind == "differential_guide":
            self.edit_differential_guides(index, key)
            return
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

    def annotate(self, index, slot=None, effective=None, kind="text"):
        if (chosen := self.panel(index)) is None:
            return
        index, data = chosen

        def target():
            return self.studio.current, id(self.studio.rec), id(self.studio.comparison), id(self.studio.grid_page)

        initial = target()
        if (existing := self.studio.findChild(QDialog, "figure-annotation")) and existing.isVisible():
            existing.close()
        axes = self.axis_values(index, "x"), self.axis_values(index, "y")

        def position(axis, fraction):
            low, high = axis.get("limits", (0., 1.))
            return low * (high / low) ** fraction if axis.get("scale") == "log" else low + (high - low) * fraction

        note = data.appearance.annotations[slot] if slot is not None else Annotation(
            kind=kind, x=position(axes[0], .5), y=position(axes[1], .5),
            end=position(axes[0], .65), end_y=position(axes[1], .65))
        dialog = QDialog(self.studio)
        dialog.setObjectName("figure-annotation")
        dialog.setWindowTitle("Figure annotation")
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog)
        kinds = ANNOTATION_FIELDS[0][2] | {"arrow": "Arrow"}
        geometry = (("kind", "Type", kinds), *ANNOTATION_FIELDS[1:3],
                    ("end", "End X / range end", float), ("end_y", "End Y", float), *ANNOTATION_FIELDS[4:])
        stroke = (*LINE_FIELDS, ("arrow_style", "Arrowhead", {"filled": "Filled", "open": "Open", "line": "None"}))
        text = tuple((f"text_{key}", label, field) for key, label, field in TEXT_FIELDS)
        fields = (*geometry, *stroke, *text)
        values = note.model_dump() | {f"text_{key}": val for key, val in note.style.model_dump().items()}
        text_style = (axes[0].get("text_style", {}) | (effective or {})
                      | {key: value for key, value in note.style.model_dump().items() if value not in ("", None)})
        panel, read = field_panel(dialog, fields, values,
                                  effective={"color": note.color or "#808080"} |
                                  {f"text_{key}": val for key, val in text_style.items() if key in Typography.model_fields},
                                  tabs={"Position and text": [key for key, *_ in geometry],
                                        "Line and arrow": [key for key, *_ in stroke],
                                        "Typography": [key for key, *_ in text]})
        layout.addWidget(panel)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.Apply)
        layout.addWidget(buttons)

        def submit(close):
            nonlocal slot
            page = self.studio.editable_page() if target() == initial else None
            if page is None or index >= len(page.panels):
                dialog.reject()
                return
            notes = page.panels[index].appearance.annotations
            if slot is not None and slot >= len(notes):
                dialog.reject()
                return
            current = note if slot is None else notes[slot]
            try:
                delta = read()
                style = {key.removeprefix("text_"): delta.pop(key) for key in list(delta) if key.startswith("text_")}
                updated = Annotation.model_validate(current.model_dump() | delta |
                                                     {"style": current.style.model_dump() | style})
            except ValueError as exc:
                QMessageBox.warning(dialog, "Check the annotation properties", str(exc))
                return
            if slot is None or updated != current:
                fresh = update_note(notes, slot, updated)
                if slot is None:
                    slot = len(notes)
                self.change(index, annotations=fresh)
            read(reset=True)
            if close:
                dialog.accept()

        def sync(panel_number, note_number, moved):
            if target() == initial and (panel_number, note_number) == (index, slot):
                for key, value in moved.items():
                    panel.findChild(QLineEdit, key).setText(str(value))

        self.annotationMoved.connect(sync)

        def check_target():
            if target() != initial:
                dialog.reject()

        self.studio.configurationChanged.connect(check_target)

        def disconnect():
            self.annotationMoved.disconnect(sync)
            self.studio.configurationChanged.disconnect(check_target)

        dialog.finished.connect(disconnect)
        buttons.accepted.connect(lambda: submit(True))
        buttons.rejected.connect(dialog.reject)
        buttons.button(QDialogButtonBox.Apply).clicked.connect(lambda: submit(False))
        dialog.resize(510, 375)
        dialog.show()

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
        target = next((target for target in self.targets if target[0] == index), None)
        if target is None:
            return
        _, (left, bottom, right, top), *_ = target
        (x0, y0), _ = self.position(start)
        (x1, y1), _ = self.position(end)
        updates = {}
        for side, fraction in (("x", (x1-x0)/(right-left)), ("y", (y1-y0)/(top-bottom))):
            if (note.kind, side) in {("horizontal", "x"), ("vertical", "y"), ("x-range", "y"), ("y-range", "x")}:
                continue
            limits = self.axis_values(index, side)
            a, b = limits["limits"]
            fields = [side]
            if note.kind == f"{side}-range" or note.kind == "arrow":
                fields.append("end_y" if note.kind == "arrow" and side == "y" else "end")
            for field in fields:
                value = getattr(note, field)
                updates[field] = float(value * (b / a) ** fraction if limits["scale"] == "log"
                                       else value + (b - a) * fraction)
        self.annotation_change(index, slot, **updates)
        self.annotationMoved.emit(index, slot, updates)

    def set_differential_orientation(self, index, value):
        if (chosen := self.panel(index)) is not None and chosen[1].plot == "differential":
            appearance = chosen[1].appearance
            if appearance.potential_axis != value:
                self.apply(chosen[0], orient_differential(appearance, value))

    def differential_guide(self, index, data, key):
        from .differential_guides import guide_coordinates

        appearance = data.appearance
        labels = self.axis_values(index, "differential_labels") or ("Discharge", "Charge")
        return guide_coordinates(labels, appearance.potential_axis, appearance.differential_guides)[key]

    def save_differential_guide(self, index, data, key, note):
        from .differential_guides import transpose

        if data.appearance.potential_axis == "horizontal":
            note = transpose(note)
        self.change(index, differential_guides=data.appearance.differential_guides | {key: note})

    def edit_differential_guides(self, index, selected=None):
        from .differential_guide_controls import GuideDialog

        if (chosen := self.panel(index)) is None or chosen[1].plot != "differential":
            return
        if dialog := self.studio.findChild(QDialog, "differential-guide-properties"):
            dialog.raise_()
            dialog.activateWindow()
            return
        index, _ = chosen
        labels = self.axis_values(index, "differential_labels") or ("Discharge", "Charge")

        def target():
            return self.studio.current, id(self.studio.rec), id(self.studio.comparison), id(self.studio.grid_page)

        initial = target()

        def state():
            if target() == initial and (page := self.studio.editable_page()) and index < len(page.panels):
                return page.panels[index].appearance, labels
            return None

        dialog = GuideDialog(self.studio, state, lambda guides: self.change(index, differential_guides=guides),
                             self.studio.configurationChanged, selected)
        dialog.setObjectName("differential-guide-properties")
        dialog.show()

    def move_differential_guide(self, index, key, start, end):
        from .differential_guides import translate

        if (chosen := self.panel(index)) is None:
            return
        _, data = chosen
        note = self.differential_guide(index, data, key)
        _, (left, bottom, right, top), *_ = next(t for t in self.targets if t[0] == index)
        (x0, y0), _ = self.position(start)
        (x1, y1), _ = self.position(end)
        dx, dy = float((x1 - x0) / (right - left)), float((y1 - y0) / (top - bottom))
        self.save_differential_guide(index, data, key, translate(note, dx, dy))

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
        from .plot_properties import DataObject, edit_data

        curves = dict(data.appearance.curves)
        objects = [DataObject(trace.key, trace.label, trace.cycle, trace.branch, trace.legend,
                              curves.get(trace.key, CurveOptions()),
                              curve_effective(data, trace) | self.curve_values(index, trace.key),
                              data.plot in {"capacity", "efficiency", "average_voltage", "hysteresis", "retention", "rate"})
                   for trace in data.series]
        def apply(updates, statistics, groups):
            fields = {"curves": curves | updates, "graphical_groups": groups}
            if statistics is not None:
                fields["statistics"] = statistics
            self.change(index, **fields)

        edit_data(self.studio, objects, (key,) if key else (), preview=apply, graphical_groups=data.appearance.graphical_groups, saved_curves=curves,
                  statistics=data.appearance.statistics if data.statistics_available else None)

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
            self.presets.publication_presets[name] = StylePreset.from_plot(
                chosen[1], rendered=self.axis_values(chosen[0], "curves"),
                journal=self.studio.journal.currentData(), size_mm=self.studio.saved_size())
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
            preset = presets[name]
            self.studio.set_preset_dimensions(preset)
            targets = (enumerate(self.studio.editable_page().panels) if all_panels else [(index, data)])
            for i, panel in targets:
                if panel.plot == data.plot:
                    self.apply(i, preset.for_plot(panel))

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
