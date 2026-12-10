"""Author and render project reference lines using the existing annotation model."""
from math import isfinite, log10

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog

from ..scientific_text import qt_text
from . import theme
from .plot_controls import edit_fields
from .line_styles import LINE_LABELS, qt_pen
from .plot_edit import Annotation

LINE_FIELDS = (
    ("line", "Line style", LINE_LABELS),
    ("color", "Line color", "color"), ("width", "Line width", float),
)


def update_note(notes, index, note):
    items = list(notes)
    if index is None:
        items.append(note)
    elif note is None:
        del items[index]
    else:
        items[index] = note
    return items


def reference_menu(menu, parent, plot, appearance, save):
    refs = menu.addMenu("Reference lines")

    def edit(kind, index=None):
        app = appearance()
        coordinate = "x" if kind == "vertical" else "y"
        if index is None:
            graph = plot() if callable(plot) else plot
            lo, hi = graph.viewRange()[coordinate == "y"]
            center = (lo + hi) / 2
            if getattr(app, coordinate).logarithmic:
                center = 10 ** center
            note = Annotation(kind=kind, **{coordinate: center})
        else:
            note = app.annotations[index]
        fields = ((coordinate, "Coordinate", float), ("text", "Label", "scientific"),
                  ("visible", "Show line", bool), *LINE_FIELDS)
        values = note.model_dump()
        result = edit_fields(parent, "Reference line", fields, values,
                             lambda delta: Annotation.model_validate(values | delta),
                             effective={"color": note.color or "#808080"}, changed_only=index is not None)
        if result is not None:
            save(update_note(app.annotations, index, result))

    def manage():
        notes = appearance().annotations
        options = {f"{index + 1}. {note.kind.capitalize()} · {note.text or (note.x if note.kind == 'vertical' else note.y)}": index
                   for index, note in enumerate(notes) if note.kind in {"vertical", "horizontal"}}
        if not options:
            return
        label, ok = QInputDialog.getItem(parent, "Reference lines", "Line", list(options), editable=False)
        if ok:
            index = options[label]
            action, accepted = QInputDialog.getItem(parent, "Reference line", "Action", ["Edit", "Delete"], editable=False)
            if accepted and action == "Delete":
                save(update_note(notes, index, None))
            elif accepted:
                edit(notes[index].kind, index)

    refs.addAction("Add vertical line…", lambda: edit("vertical"))
    refs.addAction("Add horizontal line…", lambda: edit("horizontal"))
    refs.addAction("Edit or delete lines…", manage)
    return refs


def draw_pg_annotations(plot, app, save):
    for artist in getattr(plot, "_cyclara_annotations", ()):
        plot.removeItem(artist)
    plot._cyclara_annotations = []
    def coord(value, axis):
        return log10(value) if axis.logarithmic and value > 0 else float("nan") if axis.logarithmic else value
    for index, note in enumerate(app.annotations):
        if not note.visible:
            continue
        x, y = coord(note.x, app.x), coord(note.y, app.y)
        if note.kind in {"vertical", "horizontal"}:
            side = "x" if note.kind == "vertical" else "y"
            value = x if side == "x" else y
            if not isfinite(value):
                continue
            item = pg.InfiniteLine(value, angle=90 if side == "x" else 0, movable=True,
                                   pen=qt_pen(note.color or "#808080", note.width, note.line),
                                   label=note.text or None)
            def moved(line, note=note, index=index, side=side):
                value = float(line.value())
                if getattr(app, side).logarithmic:
                    value = 10 ** value
                if isfinite(value):
                    save(update_note(app.annotations, index, note.model_copy(update={side: value})))
            item.sigPositionChangeFinished.connect(moved)
        elif note.kind in {"x-range", "y-range"}:
            vertical = note.kind == "x-range"
            start, end = (x, coord(note.end, app.x)) if vertical else (y, coord(note.end, app.y))
            if not (isfinite(start) and isfinite(end)):
                continue
            item = pg.LinearRegionItem((start, end), orientation="vertical" if vertical else "horizontal",
                                       movable=False, brush=(128, 128, 128, 45))
        elif note.kind == "text" and isfinite(x) and isfinite(y):
            item = pg.TextItem(html=qt_text(note.text), color=note.style.color or theme.tokens().ink)
            item.setPos(x, y)
        else:
            continue
        plot.addItem(item, ignoreBounds=True)
        plot._cyclara_annotations.append(item)
