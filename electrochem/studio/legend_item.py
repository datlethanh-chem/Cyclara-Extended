"""Position and arrange the existing PyQtGraph legend on the plot's ViewBox."""
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor

from . import theme


class PlotLegend(pg.LegendItem):
    def __init__(self, plot):
        super().__init__()
        item = plot.getPlotItem()
        item.legend = self
        self.setParentItem(item.vb)
        self.setZValue(20)
        self.active = False
        self.drag_origin = None
        self.layout_options = None
        self.entry_names = []
        item.vb.geometryChanged.connect(self._fit_size)

    def add_entry(self, item, label, *, title=False):
        self.addItem(item, label)
        self.items[-1][1]._cyclara_key = None if title else label

    def _addItemToLayout(self, sample, caption):
        # Entries get their final row and column in configure(), after grouping.
        row = len(self.items) - 1
        while row < self.layout.rowCount() and (self.layout.itemAt(row, 0) or self.layout.itemAt(row, 1)):
            row += 1
        self.layout.addItem(sample, row, 0)
        self.layout.addItem(caption, row, 1)

    def configure(self, appearance, moved, edit):
        options = self.layout_options = appearance.legend_layout
        self.moved, self.edit = moved, edit
        self.setBrush(pg.mkBrush(None))
        if options.background:
            color = QColor(options.background)
            color.setAlphaF(options.opacity)
            self.setBrush(color)
        self.setPen(theme.tokens().line if options.border else None)

        items = self.items[:]
        entries = [pair for pair in items if getattr(pair[1], "_cyclara_key", pair[1].text) is not None]
        self.entry_names = [getattr(caption, "_cyclara_key", caption.text) for _, caption in entries]
        cols = options.columns or 2
        rect = self.parentItem().boundingRect()
        if not options.columns and options.width:
            cell = max((sample.width() + text.width() + options.horizontal + options.symbol_gap
                        for sample, text in entries), default=1)
            cols = max(1, min(20, int(rect.width() * options.width / (100 * cell))))
        rows = options.rows(self.entry_names, cols)

        for i in range(self.layout.count() - 1, -1, -1):
            self.layout.removeAt(i)
        self.layout.setContentsMargins(*([options.padding] * 4))
        self.layout.setHorizontalSpacing(0)
        self.layout.setVerticalSpacing(options.vertical)
        self.items = []
        title = [pair for pair in items if getattr(pair[1], "_cyclara_key", pair[1].text) is None]
        if title:
            sample, caption = title[0]
            sample.hide()
            self.layout.addItem(caption, 0, 0, 1, cols * 3)
            self.items.append((sample, caption))
        for row, indices in enumerate(rows, bool(title)):
            for col, index in enumerate(indices):
                sample, caption = entries[index]
                self.layout.addItem(sample, row, 3 * col, Qt.AlignVCenter)
                self.layout.addItem(caption, row, 3 * col + 1, Qt.AlignVCenter)
                self.items.append((sample, caption))
        for col in range(self.layout.columnCount()):
            # Put the inter-entry gap in a separate empty grid column.
            self.layout.setColumnMinimumWidth(col, options.horizontal if col % 3 == 2 and col < cols * 3 - 1 else 0)
            if col % 3 == 0:
                self.layout.setColumnSpacing(col, options.symbol_gap)
        for pair in items:
            if pair not in self.items:
                for widget in pair:
                    widget.close()
                    if widget.scene():
                        widget.scene().removeItem(widget)
        self.layout.invalidate()
        self._fit_size()
        right, lower = appearance.legend.endswith("right"), appearance.legend.startswith("lower")
        corner = (int(right), int(lower))
        if options.left is not None or options.top is not None:
            left = options.left if options.left is not None else (95 if right else 3)
            top = options.top if options.top is not None else (95 if lower else 3)
            self.anchor((0, 0), (left / 100, top / 100))
        else:
            self.anchor(corner, corner, (-8 if right else 8, -8 if lower else 8))
        self.setVisible(appearance.legend != "hidden" and bool(self.items))

    def _fit_size(self):
        options = self.layout_options
        if options is not None and self.items:
            rect = self.parentItem().boundingRect()
            wanted = self.layout.effectiveSizeHint(Qt.PreferredSize)
            self.resize(max(wanted.width(), rect.width() * (options.width or 0) / 100),
                        max(wanted.height(), rect.height() * (options.height or 0) / 100))

    def clear(self):
        super().clear()
        self.entry_names = []

    def paint(self, painter, *args):
        super().paint(painter, *args)
        if not self.active:
            return
        painter.setPen(pg.mkPen("#6484ac", style=Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        box = self.boundingRect()
        painter.drawRect(box.adjusted(1, 1, -1, -1))
        painter.setBrush(QColor("#6484ac"))
        painter.drawRect(QRectF(box.right() - 8, box.bottom() - 8, 6, 6))

    def hoverEvent(self, event):
        super().hoverEvent(event)
        self.active = not event.isExit()
        if self.active and not any(widget.isVisible() and widget.sceneBoundingRect().contains(event.scenePos())
                                   for pair in self.items for widget in pair):
            event.acceptClicks(Qt.RightButton)
            event.acceptClicks(Qt.LeftButton)
        self.update()

    def mouseClickEvent(self, event):
        if event.button() == Qt.RightButton or event.double():
            event.accept()
            self.edit()

    def mouseDragEvent(self, event):
        if event.button() != Qt.LeftButton or self.layout_options is None:
            return
        event.accept()
        parent = self.parentItem()
        rect = parent.boundingRect()
        if event.isStart():
            local = self.mapFromScene(event.buttonDownScenePos())
            resize = self.width() - local.x() <= 10 and self.height() - local.y() <= 10
            self.drag_origin = self.pos(), self.layout.effectiveSizeHint(Qt.PreferredSize), (self.width(), self.height()), resize
        if self.drag_origin is None or min(rect.width(), rect.height()) <= 0:
            return
        start, minimum, size, resize = self.drag_origin
        delta = parent.mapFromScene(event.scenePos()) - parent.mapFromScene(event.buttonDownScenePos())
        if resize:
            width = min(rect.width(), max(minimum.width(), size[0] + delta.x()))
            height = min(rect.height(), max(minimum.height(), size[1] + delta.y()))
            self.resize(width, height)
            change = {"width": 100 * width / rect.width(), "height": 100 * height / rect.height()}
        else:
            left = max(0., min(rect.width() - self.width(), start.x() - rect.left() + delta.x()))
            top = max(0., min(rect.height() - self.height(), start.y() - rect.top() + delta.y()))
            self.anchor((0, 0), (left / rect.width(), top / rect.height()))
            change = {"left": 100 * left / rect.width(), "top": 100 * top / rect.height()}
        if event.isFinish():
            self.drag_origin = None
            self.moved(self.layout_options.model_copy(update={key: round(value, 2) for key, value in change.items()}))


def plot_legend(plot):
    """Upgrade the plot's existing legend once, retaining its standard entry controls."""
    item = plot.getPlotItem()
    if isinstance(item.legend, PlotLegend):
        return item.legend
    if item.legend is not None:
        item.legend.clear()
        if item.legend.scene():
            item.legend.scene().removeItem(item.legend)
    return PlotLegend(plot)
