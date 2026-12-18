"""Collapsible secondary panels that leave only a chevron when folded."""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QBoxLayout, QLabel, QSizePolicy, QSplitter, QToolButton, QVBoxLayout, QWidget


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


class SidebarSection(QWidget):
    """Keep the heading visible when the list is folded."""

    def __init__(self, title, content):
        super().__init__()
        self.content = content
        self.heading = QToolButton()
        self.heading.setAutoRaise(True)
        self.heading.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.heading.setText(title)
        self.heading.setCheckable(True)
        self.heading.setAccessibleName(title)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.heading, 0, Qt.AlignLeft)
        layout.addWidget(content, 1)

    def set_open(self, opened):
        self.heading.setChecked(opened)
        self.heading.setArrowType(Qt.DownArrow if opened else Qt.RightArrow)
        self.content.setVisible(opened)
        self.setMaximumHeight(16777215 if opened else self.heading.sizeHint().height())


class FilesSidebar(QSplitter):
    def __init__(self, settings, entries):
        super().__init__(Qt.Vertical)
        self.settings = settings
        self.setChildrenCollapsible(False)
        self.setHandleWidth(3)
        self.sections = {}
        self.heights = {}
        for key, title, widget, default_height in entries:
            section = self.sections[key] = SidebarSection(title, widget)
            self.heights[key] = settings.value(f"panels/sidebar/{key}_height", default_height, type=int)
            self.addWidget(section)
            section.set_open(settings.value(f"panels/sidebar/{key}_open", True, type=bool))
            section.heading.clicked.connect(lambda opened, key=key: self._toggle(key, opened))
        self.space = QWidget()
        self.addWidget(self.space)
        self._restore_sizes()
        self.splitterMoved.connect(self._save_sizes)

    def _toggle(self, key, opened):
        if not opened:
            size = self.sizes()[list(self.sections).index(key)]
            self._remember_height(key, self.sections[key], size)
        self.sections[key].set_open(opened)
        self.settings.setValue(f"panels/sidebar/{key}_open", opened)
        self._restore_sizes()

    def _save_sizes(self, *_):
        for (key, section), size in zip(self.sections.items(), self.sizes()):
            self._remember_height(key, section, size)

    def _remember_height(self, key, section, size):
        if not section.content.isHidden() and size > section.heading.height():
            self.heights[key] = size
            self.settings.setValue(f"panels/sidebar/{key}_height", size)

    def _restore_sizes(self):
        sizes = [section.heading.sizeHint().height() if section.content.isHidden() else self.heights[key]
                 for key, section in self.sections.items()]
        self.space.setVisible(all(section.content.isHidden() for section in self.sections.values()))
        self.setSizes([*sizes, self.height() if not self.space.isHidden() else 0])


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
