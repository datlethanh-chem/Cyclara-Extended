"""Collapsible secondary panels that leave only a chevron when folded."""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QBoxLayout, QLabel, QSizePolicy, QToolButton, QWidget


class PanelArrow(QToolButton):
    def sizeHint(self):
        return QSize(16, 16)

    minimumSizeHint = sizeHint


class Panel(QWidget):
    toggled = Signal(bool)
    extent = 16

    def __init__(self, content, name, *, edge="top"):
        super().__init__()
        self.content = content
        self.name = name
        self.edge = edge
        self.open = True
        self.button = PanelArrow(self)
        self.button.setAutoRaise(True)
        self.button.setFixedSize(self.extent, self.extent)
        self.button.setStyleSheet("QToolButton { padding: 0; margin: 0; }")
        self.button.clicked.connect(self._click)
        self.side = edge in ("left", "right")
        layout = QBoxLayout(QBoxLayout.LeftToRight if self.side else QBoxLayout.TopToBottom, self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        if edge in ("right", "top"):
            layout.addWidget(self.button, 0, Qt.AlignTop if self.side else Qt.AlignLeft)
        layout.addWidget(content, 1)
        if edge in ("left", "bottom"):
            layout.addWidget(self.button, 0, Qt.AlignTop if self.side else Qt.AlignLeft)
        self.set_open(True)

    def _click(self):
        opened = not self.open
        self.toggled.emit(opened)
        self.set_open(opened)

    def set_open(self, opened):
        self.open = opened
        self.content.setVisible(opened)
        collapse = {"top": Qt.UpArrow, "bottom": Qt.DownArrow, "left": Qt.LeftArrow, "right": Qt.RightArrow}
        expand = {"top": Qt.DownArrow, "bottom": Qt.UpArrow, "left": Qt.RightArrow, "right": Qt.LeftArrow}
        self.button.setArrowType((collapse if opened else expand)[self.edge])
        label = f"{'Collapse' if opened else 'Expand'} {self.name}"
        self.button.setToolTip(label)
        self.button.setAccessibleName(label)
        self.setSizePolicy(QSizePolicy.Preferred if opened or not self.side else QSizePolicy.Fixed,
                           QSizePolicy.Preferred if opened or self.side else QSizePolicy.Fixed)
        if self.side:
            self.setMaximumWidth(16777215 if opened else self.extent)
        else:
            self.setMaximumHeight(16777215 if opened else self.extent)
        self.updateGeometry()


class CompactLabel(QLabel):
    def __init__(self, *args):
        super().__init__(*args)
        self.caption = self.text()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text):
        self.caption = text
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def _elide(self):
        super().setText(self.fontMetrics().elidedText(self.caption, Qt.ElideRight, self.contentsRect().width()))
