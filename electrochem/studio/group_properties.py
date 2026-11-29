"""Appearance groups in the existing Data Properties tree and batch editor."""
from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QInputDialog, QListWidget, QListWidgetItem, QMenu, QPushButton, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from ..palettes import PRESETS
from ..plotting import cycle_colors
from .line_styles import LINE_LABELS, style_name
from .palette_controls import PaletteCombo, swatches
from .plot_controls import edit_fields, style_icon
from .plot_edit import CurveOptions, GraphicalGroup, SYMBOLS

GROUP_ROLE = Qt.UserRole + 1
FIELDS = {
    "color": ("Color", "color", ("#0072B2", "#D55E00")),
    "line": ("Line style", LINE_LABELS, ("-", "--")),
    "symbol": ("Symbol", {key: key.capitalize() for key in SYMBOLS}, ("circle", "square")),
    "filled": ("Symbol fill", {False: "Open", True: "Filled"}, (False, True)),
    "width": ("Line width", float, (1.4, 2.4)),
    "size": ("Symbol size", float, (6., 9.)),
    "opacity": ("Opacity", float, (1., .6)),
}


def _element_icon(field, value):
    return swatches([value], 62) if field == "color" else style_icon(field, value)


def _element_text(field, value):
    choices = FIELDS[field][1]
    return style_name(value) if field == "line" else choices[value] if isinstance(choices, dict) else str(value)


def edit_sequence(parent, field, values, *, uniform=False):
    """Edit one rule with the same color, line or symbol pickers as an individual curve."""
    label, choices, _ = FIELDS[field]
    dialog = QDialog(parent)
    dialog.setWindowTitle(label if uniform else f"{label} sequence")
    layout = QVBoxLayout(dialog)
    items = QListWidget()
    items.setIconSize(QSize(90, 18))
    if not uniform:
        items.setDragDropMode(QListWidget.InternalMove)
    layout.addWidget(items)

    def item(value):
        row = QListWidgetItem(_element_icon(field, value), _element_text(field, value))
        row.setData(Qt.UserRole, value)
        return row

    for value in values:
        items.addItem(item(value))
    items.setCurrentRow(0)

    def validate(changes):
        value = getattr(CurveOptions.model_validate(changes), field)
        if field == "color" and not value:
            raise ValueError("Choose a color or use Keep existing.")
        return value

    def edit(add=False):
        row = items.currentRow()
        if row < 0 or (add and items.count() >= 64):
            return
        current = items.item(row).data(Qt.UserRole)
        value = edit_fields(dialog, label, [(field, label, choices)], {field: current},
                            validate)
        if value is not None:
            if not add:
                items.takeItem(row)
            items.insertItem(row + int(add), item(value))
            items.setCurrentRow(row + int(add))

    def remove():
        if items.count() > 1 and items.currentRow() >= 0:
            items.takeItem(items.currentRow())

    def reverse():
        rows = [items.takeItem(0) for _ in range(items.count())]
        for row in reversed(rows):
            items.addItem(row)
        items.setCurrentRow(0)

    controls = QHBoxLayout()
    actions = [("Edit…", edit)] if uniform else [("Edit…", edit), ("Add…", lambda: edit(True)),
                                                   ("Remove", remove), ("Reverse", reverse)]
    for label, callback in actions:
        button = QPushButton(label)
        button.clicked.connect(lambda _=False, fn=callback: fn())
        controls.addWidget(button)
    items.itemDoubleClicked.connect(lambda _: edit())
    layout.addLayout(controls)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    layout.addWidget(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    return [items.item(i).data(Qt.UserRole) for i in range(items.count())] if dialog.exec() else None


class GroupProperties(QWidget):
    def __init__(self, parent, tree, objects, groups, assign):
        super().__init__(parent)
        self.tree, self.objects, self.assign = tree, objects, assign
        self.groups = {group.id: group.model_copy(deep=True) for group in groups}
        self.nodes = []
        self.pending = set()
        form = QFormLayout(self)
        self.pick = QComboBox()
        self.pick.setAccessibleName("Graphical group")
        form.addRow("Graphical group", self.pick)
        self.by = QComboBox()
        for key in ("dataset", "cycle", "curve"):
            self.by.addItem("Curve / branch" if key == "curve" else key.capitalize(), key)
        form.addRow("Increment by", self.by)
        self.link = QCheckBox("Link charge and discharge")
        form.addRow(self.link)
        self.controls = {}
        for key, (label, _, _) in FIELDS.items():
            row = QWidget()
            box = QHBoxLayout(row)
            box.setContentsMargins(0, 0, 0, 0)
            mode = QComboBox()
            mode.setAccessibleName(f"{label} mode")
            mode.addItems(("Keep existing", "Uniform", "Incremental"))
            if key == "color":
                mode.addItem("Palette")
            if key == "filled":
                mode.addItem("By branch")
            mode.currentTextChanged.connect(lambda value, field=key: self.mode_changed(field, value))
            button = QPushButton("Edit…")
            button.setAccessibleName(f"Edit group {label.lower()}")
            button.setIconSize(QSize(90, 18))
            button.clicked.connect(lambda _=False, field=key: self.edit(field))
            box.addWidget(mode)
            box.addWidget(button, 1)
            self.controls[key] = mode, button
            form.addRow(label, row)
        self.apply = QPushButton("Assign styles to group")
        self.apply.setToolTip("Stage this group’s styles. Apply or OK updates the plot and keeps individual overrides.")
        self.apply.clicked.connect(lambda: self.assign(self.current()) if self.current() else None)
        form.addRow(self.apply)
        self.pick.currentIndexChanged.connect(self.load)
        self.by.currentIndexChanged.connect(lambda: self.update_group(increment_by=self.by.currentData()))
        self.link.toggled.connect(lambda value: self.update_group(link_branches=value))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.menu)
        self.rebuild()

    def current(self):
        return self.groups.get(self.pick.currentData())

    def update_group(self, **values):
        if group := self.current():
            updated = group.model_copy(update=values)
            if updated != group:
                self.groups[group.id] = updated
                self.pending.add(group.id)

    def load(self):
        group = self.current()
        with QSignalBlocker(self.by), QSignalBlocker(self.link):
            self.by.setEnabled(group is not None)
            self.link.setEnabled(group is not None)
            self.by.setCurrentIndex(self.by.findData(group.increment_by) if group else 1)
            self.link.setChecked(group.link_branches if group else True)
        self.apply.setEnabled(group is not None)
        for field, (mode, button) in self.controls.items():
            values = group.rules.get(field, []) if group else []
            label = ("Palette" if group and field == "color" and group.palette else
                     "By branch" if group and field == "filled" and group.branch_fill else
                     "Incremental" if len(values) > 1 else "Uniform" if values else "Keep existing")
            with QSignalBlocker(mode):
                mode.setCurrentText(label)
                mode.setEnabled(group is not None)
            button.setEnabled(label not in {"Keep existing", "By branch"})
            button.setIcon(swatches(cycle_colors(6, group.palette), 76) if label == "Palette" else
                           _element_icon(field, values[0]) if values else _element_icon("line", "none"))
            button.setText(f"Edit… ({len(values)})" if len(values) > 1 else "Edit…")

    def mode_changed(self, field, mode):
        if not (group := self.current()):
            return
        rules = dict(group.rules)
        values = rules.pop(field, []) or list(FIELDS[field][2])
        if mode == "Uniform":
            rules[field] = values[:1]
        elif mode == "Incremental":
            rules[field] = values if len(values) > 1 else values * 2
        changes = {"rules": rules}
        if field == "color":
            changes["palette"] = (group.palette or "okabe-ito") if mode == "Palette" else ""
        if field == "filled":
            changes["branch_fill"] = mode == "By branch"
        self.update_group(**changes)
        self.load()

    def edit(self, field):
        group = self.current()
        mode = self.controls[field][0].currentText()
        if group is None:
            return
        if mode == "Palette":
            dialog = QDialog(self)
            dialog.setWindowTitle("Group palette")
            form = QVBoxLayout(dialog)
            picker = PaletteCombo(dialog, sample_count=lambda _: len(set(group.members)))
            picker.select(group.palette)
            form.addWidget(picker)
            custom = QPushButton("Edit palette…")
            custom.clicked.connect(picker.customize)
            form.addWidget(custom)
            buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            form.addWidget(buttons)
            if dialog.exec():
                self.update_group(palette=picker.currentData())
        elif values := group.rules.get(field):
            result = edit_sequence(self, field, values, uniform=mode == "Uniform")
            if result is not None:
                self.update_group(rules=group.rules | {field: result})
        self.load()

    def rebuild(self, selected=None):
        tree = self.tree
        with QSignalBlocker(tree), QSignalBlocker(self.pick):
            for node in self.nodes:
                tree.takeTopLevelItem(tree.indexOfTopLevelItem(node))
            self.nodes.clear()
            self.pick.clear()
            for key, group in self.groups.items():
                self.pick.addItem(group.name, key)
                node = QTreeWidgetItem(tree, [f"Group · {group.name}"])
                node.setData(0, GROUP_ROLE, key)
                self.nodes.append(node)
                for member in group.members:
                    obj = self.objects.get(member)
                    if obj:
                        cycle = f"Cycle {obj.cycle}" if obj.cycle is not None else ""
                        label = " · ".join(part for part in (obj.dataset, cycle, obj.branch if cycle else obj.label) if part)
                    else:
                        label = f"Unavailable · {member.rsplit('/', 2)[-2]} · {member.rsplit('/', 1)[-1]}"
                    leaf = QTreeWidgetItem(node, [label])
                    leaf.setData(0, Qt.UserRole, member)
                    leaf.setData(0, GROUP_ROLE, key)
                node.setExpanded(key == selected)
                if key == selected:
                    tree.clearSelection()
                    tree.setCurrentItem(node)
                    self.pick.setCurrentIndex(self.pick.findData(key))
        self.load()

    @staticmethod
    def keys(item):
        key = item.data(0, Qt.UserRole)
        if key:
            return [key]
        return [key for row in range(item.childCount()) for key in GroupProperties.keys(item.child(row))]

    def selected_group(self):
        keys = {item.data(0, GROUP_ROLE) for item in self.tree.selectedItems()}
        key = next(iter(keys)) if len(keys) == 1 else None
        if key is not None:
            self.pick.setCurrentIndex(self.pick.findData(key))
        return key

    def name(self, title, old=""):
        name, accepted = QInputDialog.getText(self, title, "Group name", text=old)
        return name.strip()[:120] if accepted else ""

    def _set_members(self, key, members):
        if key not in self.groups:
            return
        group = self.groups[key]
        order = list(dict.fromkeys(group.members + members))
        self.set_order(group, order)
        moved = set(members)
        for item, other in list(self.groups.items()):
            if item != key:
                order = [member for member in other.members if member not in moved]
                self.set_order(other, order)
        self.finish(key)

    def create(self, members):
        if members and (name := self.name("New graphical group")):
            group = GraphicalGroup(name=name)
            self.groups[group.id] = group
            self._set_members(group.id, members)

    def remove(self, members):
        dropped = set(members)
        current = self.current()
        for group in self.groups.values():
            self.set_order(group, [member for member in group.members if member not in dropped])
        self.finish(current.id if current else None)

    def ungroup(self, key):
        self.groups.pop(key, None)
        self.pending.discard(key)
        self.finish()

    def rename(self, key):
        group = self.groups[key]
        if name := self.name("Rename graphical group", group.name):
            self.groups[key] = group.model_copy(update={"name": name})
            self.finish(key)

    def move(self, key, member, offset):
        group = self.groups[key]
        order = list(group.members)
        index = order.index(member)
        other = index + offset
        if 0 <= other < len(order):
            order[index], order[other] = order[other], order[index]
            self.set_order(group, order)
            self.finish(key)

    def set_order(self, group, order):
        if order != group.members:
            self.groups[group.id] = group.with_members(order)
            self.pending.add(group.id)

    def finish(self, key=None):
        self.rebuild(key)
        self.tree.itemSelectionChanged.emit()

    def menu(self, pos):
        node = self.tree.itemAt(pos)
        if node is None:
            return
        if not node.isSelected():
            self.tree.clearSelection()
            self.tree.setCurrentItem(node)
        selected = sorted(self.tree.selectedItems(), key=lambda item: self.tree.indexFromItem(item).row())
        raw = {key for item in selected for key in self.keys(item)}
        members = [key for key in self.objects if key in raw]
        members += sorted(raw - set(members))
        group = self.selected_group()
        menu = QMenu(self.tree)
        menu.addAction("Create new group…", lambda: self.create(members)).setEnabled(bool(members))
        targets = menu.addMenu("Add to existing group")
        targets.setEnabled(bool(self.groups and members))
        for key, definition in self.groups.items():
            targets.addAction(definition.name, lambda _=False, target=key: self._set_members(target, members))
        menu.addAction("Remove from group", lambda: self.remove(members)).setEnabled(
            any(raw.intersection(g.members) for g in self.groups.values()))
        if group:
            menu.addSeparator()
            menu.addAction("Rename group…", lambda: self.rename(group))
            menu.addAction("Ungroup", lambda: self.ungroup(group))
            member = node.data(0, Qt.UserRole)
            if len(selected) == 1 and member and member in self.groups[group].members:
                index = self.groups[group].members.index(member)
                menu.addAction("Move member up", lambda: self.move(group, member, -1)).setEnabled(index > 0)
                menu.addAction("Move member down", lambda: self.move(group, member, 1)).setEnabled(
                    index + 1 < len(self.groups[group].members))
        menu.exec(self.tree.viewport().mapToGlobal(pos))
