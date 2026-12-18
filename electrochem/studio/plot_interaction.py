"""Transient plot interaction tools, separate from authored appearance."""
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QObject, QPointF, QSignalBlocker, Qt, Signal

from .plot_controls import plot_button, plot_mouse_mode


def nearest_plot_point(plot, scene, items=None, *, max_pixels=np.inf):
    """Find the nearest visible rendered observation in pixel distance."""
    main = plot.getViewBox()
    if not main.sceneBoundingRect().contains(scene):
        return None
    if items is None:
        items = list(main.addedItems)
        if right := getattr(plot, "_trend_right_view", None):
            if right.isVisible():
                items.extend(right.addedItems)
    result, best = None, max_pixels ** 2
    for item in items:
        if not item.isVisible() or not getattr(item, "_cyclara_snap", True):
            continue
        if isinstance(item, pg.PlotDataItem):
            if item.opts["pen"] is None and item.opts["symbol"] is None:
                continue
            x, y = item.getData()
        elif isinstance(item, pg.BarGraphItem):
            x, y = item.opts.get("x"), item.opts.get("height")
        else:
            continue
        if x is None or y is None:
            continue
        x, y = np.broadcast_arrays(x, y)
        box = item.getViewBox() or main
        area = box.viewRect().normalized()
        cursor = box.mapSceneToView(scene)
        dx, dy = map(abs, box.viewPixelSize())
        if not dx or not dy:
            continue
        visible = (x >= area.left()) & (x <= area.right()) & (y >= area.top()) & (y <= area.bottom())
        if isinstance(item, pg.PlotDataItem) and item.opts["pen"] is None:
            symbols = item.scatter.data["symbol"]
            if symbols.shape == x.shape and np.ndim(item.opts["symbol"]):
                visible &= symbols != None  # noqa: E711 - elementwise check for intentionally omitted markers
        indices = np.flatnonzero(visible)
        if indices.size:
            distances = ((x[indices] - cursor.x()) / dx) ** 2 + ((y[indices] - cursor.y()) / dy) ** 2
            index = int(np.argmin(distances))
            if distances[index] < best:
                chosen = indices[index]
                best = distances[index]
                result = item, box.mapViewToScene(QPointF(x[chosen], y[chosen]))
    return result


class PlotInteraction(QObject):
    changed = Signal()

    def __init__(self, parent, default="inspect"):
        super().__init__(parent)
        self.mode = default
        self.guides = False
        self._plots = {}

    def register(self, plot):
        self._plots[plot.viewport()] = (plot, None)
        plot.viewport().installEventFilter(self)
        plot.scene().sigMouseMoved.connect(lambda point: self._move(plot, point))
        plot_mouse_mode(plot, self.mode)

    def set_mode(self, mode):
        if mode == self.mode:
            return
        self.mode = mode
        for plot, _ in self._plots.values():
            plot_mouse_mode(plot, mode)
        self.changed.emit()

    def toggle(self, mode):
        self.set_mode(None if self.mode == mode else mode)

    def set_guides(self, enabled):
        self.guides = bool(enabled)
        if not self.guides:
            for viewport in self._plots:
                self._hide(viewport)
        self.changed.emit()

    def clear(self):
        self.set_mode(None)
        self.set_guides(False)

    def bind(self, button, mode):
        button.setCheckable(True)
        button.clicked.connect(lambda: self.set_guides(not self.guides) if mode == "guides" else self.toggle(mode))
        def refresh():
            with QSignalBlocker(button):
                button.setChecked(self.guides if mode == "guides" else self.mode == mode)
        refresh()
        self.changed.connect(refresh)
        return button

    def button(self, icon, text, mode):
        return self.bind(plot_button(icon, text), mode)

    def _hide(self, viewport):
        _, pair = self._plots.get(viewport, (None, None))
        if pair is not None:
            for guide in pair:
                guide.hide()

    def _move(self, plot, scene):
        view = plot.getViewBox()
        if not self.guides:
            return
        viewport = plot.viewport()
        if viewport not in self._plots:
            return
        found = nearest_plot_point(plot, scene)
        if found is None:
            self._hide(viewport)
            return
        pair = self._plots[viewport][1]
        if pair is None:
            pair = tuple(pg.InfiniteLine(angle=angle, pen=pg.mkPen("#71849b", style=Qt.DotLine))
                         for angle in (90, 0))
            self._plots[viewport] = (plot, pair)
        point = view.mapSceneToView(found[1])
        for guide, position in zip(pair, (point.x(), point.y())):
            if guide not in view.addedItems:
                view.addItem(guide, ignoreBounds=True)
            guide.setValue(position)
            guide.show()

    def eventFilter(self, viewport, event):
        if event.type() in (QEvent.Leave, QEvent.Hide):
            self._hide(viewport)
        elif event.type() == QEvent.Destroy:
            self._plots.pop(viewport, None)
        return False
