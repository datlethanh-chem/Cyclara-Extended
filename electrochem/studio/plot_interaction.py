"""Transient plot interaction tools, separate from authored appearance."""
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, Signal

from .plot_controls import plot_button, plot_mouse_mode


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
            for plot, _ in self._plots.values():
                self._hide(plot)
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

    def _hide(self, plot):
        pair = self._plots[plot.viewport()][1]
        if pair is not None:
            for guide in pair:
                guide.hide()

    def _move(self, plot, scene):
        view = plot.getViewBox()
        if not self.guides:
            return
        if not view.sceneBoundingRect().contains(scene):
            self._hide(plot)
            return
        viewport = plot.viewport()
        pair = self._plots[viewport][1]
        if pair is None:
            pair = tuple(pg.InfiniteLine(angle=angle, pen=pg.mkPen("#71849b", style=Qt.DotLine))
                         for angle in (90, 0))
            self._plots[viewport] = (plot, pair)
        point = view.mapSceneToView(scene)
        for guide, position in zip(pair, (point.x(), point.y())):
            if guide not in view.addedItems:
                view.addItem(guide, ignoreBounds=True)
            guide.setValue(position)
            guide.show()

    def eventFilter(self, viewport, event):
        if event.type() in (QEvent.Leave, QEvent.Hide) and viewport in self._plots:
            self._hide(self._plots[viewport][0])
        return False
