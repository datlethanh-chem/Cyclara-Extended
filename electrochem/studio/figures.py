"""Figure studio: true-size preview, journal rules, automatic checks, export.

The preview is drawn by the same function table the export uses
(workflow.figure_builders) with the same options, so what is previewed is what
is written. Rendering is Matplotlib on the Agg canvas in a worker thread, one
figure at a time (pyplot keeps global state, so a lock serialises it).
"""
from __future__ import annotations

import io
from dataclasses import replace
import threading

from PySide6.QtCore import QMimeData, QRect, QSize, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QMenu, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
                               QWidget, QToolButton)

from pyqtgraph.icons import invisibleEye

from .. import plotting, workflow
from . import theme, worker
from .figure_editor import FigureEditor
from .panels import Panel
from ..palettes import CUSTOM, DIVERGING, SEQUENTIAL
from .palette_controls import PaletteCombo
from .plot_controls import ReadableCombo, plot_button
from .plot_edit import CurveOptions
from .publication import Page, PageOptions, build_page, click_targets

RENDER_LOCK = threading.Lock()


class CheckList(QScrollArea):
    """The figure checks, each with its whole detail wrapped to the panel's width, never cut off."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.inner = QWidget()
        self.lay = QVBoxLayout(self.inner)
        self.lay.setContentsMargins(0, 0, 6, 0)
        self.lay.setSpacing(9)
        self.lay.addStretch(1)
        self.setWidget(self.inner)
        self.setAccessibleName("Figure checks")

    def clear(self):
        while self.lay.count() > 1:
            w = self.lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()

    def add(self, icon, title, detail):
        import html
        row = QWidget()
        h = QHBoxLayout(row); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(8)
        ic = QLabel(); ic.setPixmap(icon.pixmap(16, 16)); ic.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        ic.setFixedWidth(18)
        tx = QLabel(f"<b>{html.escape(title)}</b><br>{html.escape(detail)}")
        tx.setTextFormat(Qt.RichText); tx.setWordWrap(True)
        tx.setTextInteractionFlags(Qt.TextSelectableByMouse)
        tx.setAccessibleName(f"{title}: {detail}")
        h.addWidget(ic); h.addWidget(tx, 1)
        self.lay.insertWidget(self.lay.count() - 1, row)

    def count(self):
        return self.lay.count() - 1

NAMES = {"summary": "Summary, four panels", "potential_capacity": "Potential vs. capacity",
         "capacity_efficiency": "Capacity and efficiency", "dqde": "Differential capacity",
         "average_voltage": "Average voltage and hysteresis", "overview_time": "Potential and current vs. time",
         "dqde_map": "dQ/dE map over cycles", "dqde_surface": "dQ/dE surfaces in 3D"}
ORDER = ["summary", "potential_capacity", "capacity_efficiency", "dqde", "average_voltage", "overview_time",
         "dqde_map", "dqde_surface"]
# preview size for "fit": (journal width role, height / width), as the figure functions draw them
SHAPES = {"summary": ("double", 0.80), "overview_time": ("double", 0.42), "dqde_map": ("one_half", 0.50),
          "dqde_surface": ("double", 0.28)}


def _publication_figure(run, opts, name, *, interactive=False):
    if opts.publication_source is not None:
        from .native_publication import apply_overrides
        fig = apply_overrides(workflow.figure_builders(run, opts)[name](), opts.publication_source,
                              opts.publication_page or opts.publication_source)
    elif opts.publication_page is not None:
        fig = build_page(opts.publication_page, opts.journal, interactive=interactive)
    elif name == "comparison":
        from .comparison import build_figure
        fig = build_figure(run, opts.journal, interactive=interactive)
    else:
        builders = workflow.figure_builders(run, opts)
        if name not in builders:
            raise ValueError(f"{NAMES.get(name, name)} is not available for this record")
        fig = builders[name]()
    return workflow.configure_figure(fig, opts.annotation, opts.figure_size_mm, page_options=opts.page_options)


def _graph_bytes(run, opts, name, format):
    from matplotlib import pyplot as plt

    with RENDER_LOCK:
        fig = _publication_figure(run, opts, name)
        try:
            if fig.get_layout_engine() is not None:
                plotting.finalize(fig)
            buffer = io.BytesIO()
            plotting.save_figure(fig, buffer, format, dpi=(opts.page_options or PageOptions()).dpi)
            return buffer.getvalue()
        finally:
            plt.close(fig)


def _hidden_legend_entries(fig, page, name):
    """Fade captions and reserve their sample slots for the Qt preview icon."""
    if page is None or all(style.visible for panel in page.panels for style in panel.appearance.curves.values()):
        return []
    hidden = []
    for position, axis in enumerate(fig.axes):
        panel = getattr(axis, "_cyclara_panel", position)
        legend = axis.get_legend()
        legends = ([legend] if legend is not None else []) + (fig.legends if position == 0 else [])
        for legend in legends:
            if not legend.get_visible():
                continue
            for sample, caption in zip(legend.legend_handles, legend.get_texts()):
                label = getattr(caption, "_cyclara_legend_key", caption.get_text())
                members = FigureEditor.legend_members(page, name, panel, label)
                if members and not any(appearance.curves.get(key, CurveOptions()).visible
                                       for _, appearance, keys in members for key in keys):
                    caption.set_alpha(.35)
                    if sample is not None:
                        sample.set_visible(False)
                    hidden.append((sample, caption))
    return hidden


def render(run, opts, name, dpi):
    """Draw the preview and record curve and axis hit locations in the worker."""
    with RENDER_LOCK:
        fig = _publication_figure(run, opts, name, interactive=True)
        fig.set_dpi(dpi)
        page = opts.publication_page or opts.publication_source
        hidden = _hidden_legend_entries(fig, page, name)
        checks = plotting.check_figure(fig, opts.journal)
        w, h = fig.get_size_inches() * 25.4
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, metadata={"Software": "electrochem-toolkit"})
        import matplotlib.pyplot as plt
        targets = click_targets(fig)
        renderer = fig.canvas.get_renderer()
        _, height = fig.canvas.get_width_height()
        eyes = []
        for sample, caption in hidden:
            text = caption.get_window_extent(renderer)
            marker = sample.get_window_extent(renderer) if sample is not None else None
            center = text.x0 - renderer.points_to_pixels(caption.get_fontsize())
            if marker is not None and 0 <= marker.x0 < marker.x1 <= text.x0:
                center = marker.x0 + marker.width / 2
            eyes.append((center, height - (text.y0 + text.height / 2), text.height))
        plt.close(fig)
        return buf.getvalue(), checks, (w, h), targets, page, eyes


class FigureStudio(QWidget):
    processingRequested = Signal()
    compositionRequested = Signal()
    exportRequested = Signal(object)          # ExportOptions
    status = Signal(str)
    appearanceChanged = Signal(str, object)
    configurationChanged = Signal()
    composeRequested = Signal()
    saveFigureRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rec = None
        self.profile_snapshot = None
        self.composition_snapshot = None
        self.plot_style_snapshot = None
        self.grid_page = None
        self.publication_styles = {}
        self.publication_axes = {}
        self.page_options = PageOptions()
        self._page_cache = None
        self.annotation = ""
        self.cycle_override = None
        self.size_override = None
        self.measured_size = None
        self.comparison = None
        self.comparison_settings = None
        self.follow_comparison = True
        self._single_appearance = None
        self._option_labels = {}
        self.preview_page = None
        self.preview_name = None
        self.displayed_figure = None
        self._clipboard_token = 0
        self.current = "summary"
        self.picked = None                        # the figure you chose; kept while it stays available
        self.ticks = {}                           # per record: figure -> exported or not, as you left it (r05)
        self.zoom = "fit"
        self._token = 0
        self._timer = QTimer(self, singleShot=True, interval=180)
        self._timer.timeout.connect(self._render)

        root = QHBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(3)

        # ---- controls
        side_panel = QFrame(); side_panel.setObjectName("Panel"); side_panel.setFixedWidth(280)
        self.side_panel = side_panel
        spl = QVBoxLayout(side_panel); spl.setContentsMargins(0, 0, 0, 0)
        side_scroll = QScrollArea(); side_scroll.setWidgetResizable(True)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side = QWidget(); side_scroll.setWidget(side)
        spl.addWidget(side_scroll)
        sl = QVBoxLayout(side); sl.setContentsMargins(7, 8, 7, 8); sl.setSpacing(5)
        self.list = QListWidget()
        self.list.setFixedHeight(len(ORDER) * 34 + 10)
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(lambda it: self._pick(self.list.row(it)))
        self.list.currentRowChanged.connect(lambda r: self._pick(r) if self.list.hasFocus() else None)
        self.list.itemChanged.connect(self._ticked)
        self.list.setAccessibleName("Figures")
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._figure_list_menu)
        sl.addWidget(self.list)

        def combo(label, items, attr):
            l = QLabel(label); l.setProperty("role", "section")
            c = ReadableCombo()
            for text, data in items:
                c.addItem(text, data)
            c.currentIndexChanged.connect(self._changed)
            c.setAccessibleName(label)
            l.setBuddy(c)
            sl.addWidget(l); sl.addWidget(c)
            setattr(self, attr, c)
            self._option_labels[attr] = l

        combo("Journal rules", [(f"{j.name} ({', '.join(f'{v:g}' for v in j.widths_mm.values())} mm)", k)
                                for k, j in plotting.JOURNALS.items()], "journal")
        self.journal.activated.connect(self._apply_journal_preset)
        palette_label = QLabel("Cycle colours")
        self._option_labels["palette"] = palette_label
        sl.addWidget(palette_label)
        self.palette = PaletteCombo(self, sample_count=lambda _: len(self.selected_cycles(self.rec)) if self.rec else 7)
        self.palette.currentIndexChanged.connect(self._changed)
        self.edit_palette = QPushButton("Edit color palette…")
        self.edit_palette.clicked.connect(self.palette.customize)
        sl.addWidget(self.palette)
        sl.addWidget(self.edit_palette)
        self._option_labels["map_palette"] = QLabel("Color map")
        self.map_palette = PaletteCombo(self, inherited=True, categories=(SEQUENTIAL, DIVERGING, CUSTOM),
                                        inherit_label="Default map colors")
        self.map_palette.currentIndexChanged.connect(self._map_palette_changed)
        self.edit_map_palette = QPushButton("Edit map palette…")
        self.edit_map_palette.clicked.connect(self.map_palette.customize)
        for widget in (self._option_labels["map_palette"], self.map_palette, self.edit_map_palette):
            sl.addWidget(widget)
            widget.hide()
        combo("Coulombic efficiency axis", [("Zoomed to the data", "auto"), ("0 to 100 %", "full")], "ce")
        combo("Differential capacity", [("Normalised (a.u.)", "au"), ("Real units", "real")], "dq")
        combo("dQ/dE map and surface", [("Every cycle", "all"), ("Selected cycles", "selected")], "evo")
        self.show_ce = QCheckBox("Show coulombic efficiency")
        self.show_ce.setChecked(True)
        self.show_ce.toggled.connect(self._changed)
        sl.addWidget(self.show_ce)
        self.profile_axes_button = QPushButton("Profile axes and composition…")
        self.profile_axes_button.clicked.connect(self._edit_profile_axes)
        sl.addWidget(self.profile_axes_button)
        self.processing_btn = QPushButton("dQ/dV processing…")
        self.processing_btn.clicked.connect(self.processingRequested)
        sl.addWidget(self.processing_btn)
        l = QLabel("Files"); l.setProperty("role", "section"); sl.addWidget(l)
        self.fmt = {}
        row = QHBoxLayout()
        for f, on in (("pdf", True), ("svg", True), ("png", True)):
            cb = QCheckBox(f.upper() if f != "png" else "PNG 600 dpi"); cb.setChecked(on)
            self.fmt[f] = cb; row.addWidget(cb)
            cb.toggled.connect(self._appearance_changed)
        sl.addLayout(row)
        self.origin = QCheckBox("Origin folder (tables and build script)"); self.origin.setChecked(True)
        self.origin.setToolTip("An Origin folder: the tables in Origin's import layout and a script that builds "
                               "the project")
        sl.addWidget(self.origin)
        self.origin.toggled.connect(self.configurationChanged.emit)
        sl.addStretch(1)
        self.export_current_btn = QPushButton("Export current…")
        self.export_current_btn.setAccessibleName("Export current figure")
        self.export_current_btn.setToolTip("Export the displayed figure with the current file settings")
        self.export_current_btn.clicked.connect(self.export_current)
        self.export_btn = QPushButton("Export selected…")
        self.export_btn.setAccessibleName("Export selected figures")
        self.export_btn.setToolTip("Export the checked figures and numerical tables")
        self.export_btn.setProperty("kind", "primary")
        self.restyle()
        self.export_btn.clicked.connect(lambda: self.exportRequested.emit(self.options()))
        brow = QVBoxLayout()
        brow.setContentsMargins(8, 4, 8, 8)
        brow.addWidget(self.export_current_btn)
        brow.addWidget(self.export_btn)
        spl.addLayout(brow)
        self.list_panel = Panel(side_panel, "Figure List", edge="left")
        root.addWidget(self.list_panel)

        # ---- preview
        mid = QVBoxLayout(); mid.setSpacing(6)
        bar = QHBoxLayout()
        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        self.notice.setProperty("role", "provisional")
        self.notice.hide()
        mid.addWidget(self.notice)
        self.size_label = QLabel(" "); self.size_label.setProperty("role", "secondary")
        self.size_label.setFont(theme.font(9, tabular=True))
        self.size_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)     # shrinks before the buttons
        bar.addWidget(self.size_label); bar.addStretch(1)
        seg = QWidget(); seg.setObjectName("Segmented")
        sg = QHBoxLayout(seg); sg.setContentsMargins(3, 3, 3, 3); sg.setSpacing(2)
        self.zoom_group = QButtonGroup(self)
        for key, text in (("true", "True size"), ("fit", "Fit"), ("x2", "200 %")):
            b = QToolButton(); b.setText(text); b.setCheckable(True); b.setChecked(key == "fit")
            b.setMinimumWidth(b.fontMetrics().horizontalAdvance(text) + 22)
            b.clicked.connect(lambda _=False, k=key: self._set_zoom(k))
            self.zoom_group.addButton(b); sg.addWidget(b)
        bar.addWidget(seg)
        mid.addLayout(bar)
        self.scroll = QScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.canvas = QWidget(); self.canvas.setObjectName("Frame")
        cl = QVBoxLayout(self.canvas); cl.setContentsMargins(8, 8, 8, 8); cl.setAlignment(Qt.AlignCenter)
        self.sheet = QLabel(); self.sheet.setAlignment(Qt.AlignCenter)
        self.sheet.setStyleSheet("background: white; border: 1px solid #D8DEE5;")
        shadow = QGraphicsDropShadowEffect(self.sheet); shadow.setBlurRadius(28); shadow.setOffset(0, 6)
        shadow.setColor(QColor(10, 20, 30, 50)); self.sheet.setGraphicsEffect(shadow)
        self.sheet.setAccessibleName("Figure preview")
        cl.addWidget(self.sheet)
        self.editor = FigureEditor(self)
        self.customize = plot_button("properties", "Customize figure")
        self.customize.setPopupMode(QToolButton.InstantPopup)
        self.customize.setMenu(self.editor.menu())
        bar.insertWidget(2, self.customize)
        self.compose_button = plot_button("figure", "Compose multi-panel figure…", self.composeRequested)
        bar.insertWidget(3, self.compose_button)
        self.save_figure_button = plot_button("save", "Save figure…", self.saveFigureRequested)
        bar.insertWidget(4, self.save_figure_button)
        self.scroll.setWidget(self.canvas)
        mid.addWidget(self.scroll, 1)
        self.scale_note = QLabel(" "); self.scale_note.setProperty("role", "muted"); self.scale_note.setWordWrap(True)
        mid.addWidget(self.scale_note)
        root.addLayout(mid, 1)

        # ---- checks
        chk = QFrame(); chk.setObjectName("Panel"); chk.setFixedWidth(240)
        self.check_panel = chk
        self._narrow = None
        cl2 = QVBoxLayout(chk); cl2.setContentsMargins(12, 12, 12, 12); cl2.setSpacing(6)
        h2 = QLabel("Figure checks"); h2.setProperty("role", "h2"); cl2.addWidget(h2)
        self.verdict = QLabel(" "); self.verdict.setWordWrap(True); cl2.addWidget(self.verdict)
        self.checks = CheckList()
        cl2.addWidget(self.checks, 1)
        self.rules = QLabel(""); self.rules.setProperty("role", "muted"); self.rules.setWordWrap(True)
        cl2.addWidget(self.rules)
        self.checks_panel = Panel(chk, "Figure Checks", edge="right")
        root.addWidget(self.checks_panel)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        narrow = self.width() < 820                     # beside the inspector on a narrow window
        if narrow != self._narrow:
            self._narrow = narrow
            self.side_panel.setFixedWidth(232 if narrow else 280)
            self.check_panel.setFixedWidth(200 if narrow else 240)
            self.origin.setText("Origin folder" if narrow else "Origin folder (tables and build script)")
            self.fmt["png"].setText("PNG" if narrow else "PNG 600 dpi")

    # ---------------------------------------------------------------- state
    def _edit_profile_axes(self):
        if self.rec is None:
            return
        from .composition_controls import edit_profile
        values = edit_profile(self, self.profile_snapshot or self.rec.profile_axes,
                              self.composition_snapshot or self.rec.composition, self.rec.answers.molar_mass_g_mol)
        if values is not None:
            self.profile_snapshot, self.composition_snapshot = values
            self.configurationChanged.emit()
            self._timer.start()

    def _map_palette_changed(self, *_):
        if self.rec is None or self.current not in {"dqde_map", "dqde_surface"}:
            return
        from .plot_edit import PlotAppearance

        styles = dict(self.rec.plot_appearance if self.plot_style_snapshot is None else self.plot_style_snapshot)
        base = styles.get("dqde_map", PlotAppearance())
        styles["dqde_map"] = base.model_copy(update={"map_palette": self.map_palette.currentData() or ""})
        self.plot_style_snapshot = styles
        self._changed()

    def options(self) -> workflow.ExportOptions:
        plots = {self.list.item(k).data(Qt.UserRole) for k in range(self.list.count())
                 if self.list.item(k).checkState() == Qt.Checked}
        return workflow.ExportOptions(plots=plots, formats=tuple(f for f, cb in self.fmt.items() if cb.isChecked()) or ("pdf",),
                                      palette=self.palette.currentData(), ce_range=self.ce.currentData(), show_ce=self.show_ce.isChecked(),
                                      dqde_units=self.dq.currentData(), origin=self.origin.isChecked(),
                                      journal=self.journal.currentData(), evolution_cycles=self.evo.currentData(),
                                      annotation=self.annotation, figure_size_mm=self.size_override,
                                      figure_size_plot=self.current if self.size_override is not None else None,
                                      profile_axes=self.profile_snapshot or (self.rec.profile_axes if self.rec else None),
                                      composition=self.composition_snapshot or (self.rec.composition if self.rec else None),
                                      page_options=self.page_options if self.page_options != PageOptions() else None,
                                      studio_plot_record=(replace(self.rec, plot_appearance=self.plot_style_snapshot)
                                                          if self.rec is not None and self.plot_style_snapshot is not None
                                                          else self.rec))

    def selected_cycles(self, rec):
        if self.cycle_override is None:
            return rec.selected_cycles()
        available = set(rec.available_cycles())
        return [cycle for cycle in self.cycle_override if cycle in available]

    def project_appearance(self, *, single=True):
        from .project import Appearance
        options = self.options()
        journal, formats = (self._single_appearance if single and self.comparison is not None
                            and self._single_appearance is not None else (options.journal, options.formats))
        plots = options.plots if self.comparison is None and self.grid_page is None else workflow.FIGURE_NAMES
        return Appearance(journal=journal, formats=list(formats), palette=options.palette,
                          ce_range=options.ce_range, show_ce=options.show_ce, dqde_units=options.dqde_units, origin=options.origin,
                          evolution_cycles=options.evolution_cycles, plots=sorted(plots), picked=self.picked, zoom=self.zoom,
                          profile_axes=self.profile_snapshot, composition=self.composition_snapshot, plot_appearance=self.plot_style_snapshot,
                          publication_styles=dict(self.publication_styles),
                          publication_axes=dict(self.publication_axes), page=self.page_options)

    def set_project_appearance(self, appearance):
        from PySide6.QtCore import QSignalBlocker
        self._apply_appearance(appearance.journal, appearance.formats)
        for widget, value in ((self.palette, appearance.palette), (self.ce, appearance.ce_range),
                              (self.dq, appearance.dqde_units), (self.evo, appearance.evolution_cycles)):
            with QSignalBlocker(widget):
                if widget is self.palette:
                    widget.select(value)
                else:
                    widget.setCurrentIndex(widget.findData(value))
        with QSignalBlocker(self.origin), QSignalBlocker(self.show_ce):
            self.origin.setChecked(appearance.origin)
            self.show_ce.setChecked(appearance.show_ce)
        self.profile_snapshot = appearance.profile_axes
        self.composition_snapshot = appearance.composition
        self.plot_style_snapshot = appearance.plot_appearance
        self.publication_styles = dict(appearance.publication_styles)
        self.publication_axes = dict(appearance.publication_axes)
        self.page_options = appearance.page
        self.editor.targets = []
        self.zoom = appearance.zoom
        self.picked = appearance.picked
        if self.comparison is None and self.grid_page is None:
            self.show_record(self.rec)
        else:
            self._timer.start()

    def saved_size(self):
        if self.size_override is not None:
            return self.size_override
        if self.measured_size is not None:
            name, journal, size = self.measured_size
            if (name, journal) == (self.current, self.journal.currentData()):
                return size
        return None

    def figure_notice(self, message):
        self.notice.setText(message)
        self.notice.setVisible(bool(message))

    def invalidate_scientific_preview(self):
        self._token += 1
        self._clear("Waiting for a current analysis.")
        self.export_btn.setEnabled(False)
        self.export_current_btn.setEnabled(False)

    def _ticked(self, it):
        if self.rec is not None:
            self.ticks.setdefault(self.rec.dataset_id, {})[it.data(Qt.UserRole)] = it.checkState() == Qt.Checked
        self._sync_export()
        self.configurationChanged.emit()

    def _comparison_mode(self, enabled):
        self.list.setFixedHeight(44 if enabled else len(ORDER) * 34 + 10)

    def _sidebar(self):
        plot = self.current
        choice = self.comparison.plot if self.comparison is not None else None
        flags = {"palette": plot in {"potential_capacity", "dqde", "summary"},
                 "map_palette": plot in {"dqde_map", "dqde_surface"},
                 "ce": plot == "capacity_efficiency", "dq": plot in {"dqde", "summary", "dqde_map", "dqde_surface"},
                 "evo": plot in {"dqde_map", "dqde_surface"}}
        for key, visible in flags.items():
            getattr(self, key).setVisible(visible)
            self._option_labels[key].setVisible(visible)
        self.show_ce.setVisible(flags["ce"])
        self.edit_palette.setVisible(flags["palette"])
        self.edit_map_palette.setVisible(flags["map_palette"])
        if flags["map_palette"] and self.rec:
            styles = self.rec.plot_appearance if self.plot_style_snapshot is None else self.plot_style_snapshot
            appearance = styles.get("dqde_map")
            with QSignalBlocker(self.map_palette):
                self.map_palette.select(appearance.map_palette if appearance else "")
        self.processing_btn.setVisible(flags["dq"] or choice in {"differential", "waterfall"})
        self.profile_axes_button.setVisible(plot == "potential_capacity")

    def _appearance(self):
        return self.journal.currentData(), tuple(f for f, box in self.fmt.items() if box.isChecked())

    def _apply_appearance(self, journal, formats):
        from PySide6.QtCore import QSignalBlocker
        with QSignalBlocker(self.journal):
            self.journal.setCurrentIndex(self.journal.findData(journal))
        for f, box in self.fmt.items():
            with QSignalBlocker(box):
                box.setChecked(f in formats)
        self._update_rules()

    def _appearance_changed(self, *_):
        self.configurationChanged.emit()
        if self.comparison is not None:
            self.appearanceChanged.emit(*self._appearance())

    def start_publication(self):
        self.size_override = None
        self.page_options = PageOptions()
        self._apply_appearance("nature", self._appearance()[1])
        from .publication import journal_appearance

        if page := self.source_page():
            native = self.comparison is None and self.grid_page is None
            for index, panel in enumerate(page.panels):
                self.publication_styles[page.style_key(self.current, index)] = journal_appearance(
                    panel, "nature", initial=True, native=native)
            if self.current not in SHAPES:
                self.size_override = plotting.single_panel_size_mm()
        self.publication_changed()

    def set_preset_dimensions(self, preset):
        if preset.journal in plotting.JOURNALS:
            self._apply_appearance(preset.journal, self._appearance()[1])
        if preset.size_mm is not None or preset.journal in plotting.JOURNALS:
            self.size_override = preset.size_mm

    def _apply_journal_preset(self, _index):
        from .publication import journal_appearance

        self.size_override = None
        if page := self.editable_page():
            for index, panel in enumerate(page.panels):
                self.publication_styles[page.style_key(self.current, index)] = journal_appearance(
                    panel, self.journal.currentData())
        self.publication_changed()

    def show_comparison(self, data, settings, *, follow=True):
        from .comparison import ComparisonSettings
        self.comparison_settings = ComparisonSettings.from_dict(settings.to_dict())
        self.follow_comparison = follow
        if self.comparison is data:
            return
        entering = self.comparison is None
        if entering:
            self._single_appearance = self._appearance()
        self.grid_page = None
        self.comparison = data
        self.rec = None
        self._token += 1
        self._comparison_mode(True)
        if entering:
            self._apply_appearance(settings.journal, settings.formats)
        self.list.blockSignals(True)
        self.list.clear()
        item = QListWidgetItem({"waterfall": "dQ/dV waterfall", "peak_tracking": "Peak tracking", "gitt": "GITT",
                                "gitt_comparison": "GITT comparison",
                                "capacity_regions": "Capacity contributions",
                                "polarisation": "Polarisation"}.get(data.plot, "Comparison overlay"))
        item.setData(Qt.UserRole, "comparison")
        self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        available = bool(data.series or data.auxiliary is not None)
        self.current = "comparison" if available else None
        self._clear(None if available else "No compatible comparison series are available.")
        self._sync_export()
        self._timer.start()

    def show_record(self, rec):
        if self.comparison is not None:
            self.comparison = None
            self.comparison_settings = None
            self._comparison_mode(False)
            self._apply_appearance(*self._single_appearance)
            self._single_appearance = None
        self._token += 1
        switched = self.rec is not rec
        if switched:
            self.publication_styles = {}
            self.publication_axes = {}
            self.profile_snapshot = None
            self.composition_snapshot = None
            self.plot_style_snapshot = None
            self.size_override = None
            self.cycle_override = None
            self.editor.targets = []
        self.rec = rec
        self.list.blockSignals(True)
        self.list.clear()
        mask_pending = bool(rec and rec.run and rec.run.tab.excluded_voltage_rows != rec.voltage_exclusions)
        run = replace(rec.run, selected=self.selected_cycles(rec)) if rec and rec.run and not mask_pending else None
        avail = workflow.figure_builders(run, self.options()) if run else {}
        kept = self.ticks.get(rec.dataset_id, {}) if rec else {}
        for name in ORDER:
            it = QListWidgetItem(NAMES[name])
            it.setData(Qt.UserRole, name)
            if name in avail:
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if kept.get(name, True) else Qt.Unchecked)
            else:
                it.setFlags(it.flags() & ~Qt.ItemIsEnabled)
                why = self._why_missing(name, rec)
                it.setToolTip(why)
                it.setText(NAMES[name] + f"  ({self._short_why(rec)})")
            self.list.addItem(it)
        self.list.blockSignals(False)
        if not avail or switched:
            self._clear(None if avail else self._why_missing(None, rec))
        names = [n for n in ORDER if n in avail]
        self.current = self.picked if self.picked in names else (names[0] if names else None)
        if self.current:
            self.list.blockSignals(True)                 # a programmatic selection is not your pick
            self.list.setCurrentRow(ORDER.index(self.current))
            self.list.blockSignals(False)
        self._sync_export()
        self._update_rules()
        self._timer.start()

    def _update_rules(self):
        j = plotting.JOURNALS[self.journal.currentData()]
        self.rules.setText(f"{j.name}: text {j.min_pt:g} to {j.max_pt:g} pt, panel labels {j.panel_pt:g} pt bold, "
                           f"maximum height {j.max_height_mm:g} mm. Source: {j.source}.")

    @staticmethod
    def _short_why(rec):
        if rec is None or rec.error:
            return "the file could not be read"
        if rec.loaded is None or rec.run is None or rec.run.tab.excluded_voltage_rows != rec.voltage_exclusions:
            return "not analysed yet"
        return "needs an answer"

    def _clear(self, why):
        """Nothing can be drawn for this record: no figure of another file stays on the sheet (r20)."""
        self.measured_size = None
        self.preview_page = None
        self.preview_name = None
        self.displayed_figure = None
        self.editor.targets = []
        self.editor.drag = None
        self.editor.annotation_outline.hide()
        if (dialog := self.findChild(QDialog, "figure-annotation")) and dialog.isVisible():
            dialog.reject()
        self.sheet.setPixmap(QPixmap())
        self.sheet.setText(why or "")
        self.sheet.setFixedSize(QSize(420, 120))
        self.size_label.setText(" ")
        self.scale_note.setText(" ")
        self.checks.clear()
        self.verdict.setText(" ")

    def restyle(self):
        self.export_current_btn.setIcon(theme.icon("export"))
        self.export_btn.setIcon(theme.icon("export", theme.tokens().primary_text))

    def _why_missing(self, name, rec):
        if rec is not None and rec.error:
            return f"This file could not be read: {rec.error}"
        if not rec or not rec.run:
            return "The file has not been analysed yet."
        if rec.run.tab.excluded_voltage_rows != rec.voltage_exclusions:
            return "Waiting for analysis with the applied voltage exclusions."
        s = rec.run.settings
        if name in ("average_voltage", "summary") and not s.energy_allowed:
            return "Needs what the potential column measures."
        if name in ("capacity_efficiency", "average_voltage", "summary"):
            return "Needs at least one complete cycle, which needs the charging direction."
        return "Not available for this file."

    def _sync_export(self):
        standalone = self.grid_page is None and self.comparison is None
        checked = standalone and any(self.list.item(row).checkState() == Qt.Checked for row in range(self.list.count()))
        ok = (any(data.series for data in self.grid_page.panels) if self.grid_page is not None else
              bool(self.comparison.series or self.comparison.auxiliary is not None) if self.comparison is not None else
              bool(self.current and self.rec and self.rec.current))
        self.export_current_btn.setEnabled(ok)
        self.export_btn.setEnabled(ok and checked)
        self._sidebar()
        self.processing_btn.setEnabled(ok)

    def export_current(self):
        if self.export_current_btn.isEnabled():
            self.exportRequested.emit(replace(self.options(), plots={self.current}))

    def add_export_actions(self, menu):
        current = menu.addAction("Export current…", self.export_current)
        selected = menu.addAction("Export selected…", self.export_btn.click)

        def sync():
            current.setEnabled(self.export_current_btn.isEnabled())
            selected.setEnabled(self.export_btn.isEnabled())

        sync()
        menu.aboutToShow.connect(sync)

    def _figure_list_menu(self, position):
        menu = QMenu(self)
        if self.rec is not None and self.current is not None:
            def new_figure():
                name = self.current
                if self.editor.presets is not None:
                    self.editor.presets.leave_figure()
                self.picked = name
                self.show_record(self.rec)
                self.start_publication()

            menu.addAction("New figure with Nature defaults", new_figure)
        self.add_export_actions(menu)
        menu.exec(self.list.viewport().mapToGlobal(position))

    def _pick(self, row):
        if row < 0 or self.comparison is not None or self.grid_page is not None:
            return
        it = self.list.item(row)
        if not (it.flags() & Qt.ItemIsEnabled):
            return
        name = it.data(Qt.UserRole)
        if name != self.current:
            self._token += 1
            self._clear("Drawing figure…")
        self.current = name
        self._sync_export()
        self.picked = self.current
        self.configurationChanged.emit()
        self._timer.start()

    def _changed(self, *_):
        if self.rec or self.comparison is not None:
            self._update_rules()
        self._appearance_changed()
        self._timer.start()

    def _set_zoom(self, key):
        self.zoom = key
        self.configurationChanged.emit()
        self._timer.start()

    # ---------------------------------------------------------------- rendering
    def show_grid(self, page):
        if self.comparison is not None:
            self.show_record(None)
        self.grid_page = page
        self.rec = None
        self.current = "layout"
        self._comparison_mode(True)
        self.list.blockSignals(True)
        self.list.clear()
        item = QListWidgetItem("Multi-panel figure")
        item.setData(Qt.UserRole, "layout")
        self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self._token += 1
        self._clear(None)
        self._sync_export()
        self._timer.start()

    def clear_grid(self):
        if self.grid_page is not None:
            self.grid_page = None
            self._comparison_mode(False)

    def source_page(self, name=None):
        name = name or self.current
        if self.grid_page is not None:
            page = self.grid_page
        elif self.comparison is not None:
            from .publication import comparison_page
            page = comparison_page(self.comparison)
        else:
            from .native_publication import GROUPS, single_panels
            if name not in GROUPS or self.rec is None or not self.rec.current:
                return None
            options = self.options()
            key = (id(self.rec.run), name, tuple(self.selected_cycles(self.rec)),
                   options.profile_axes, options.dqde_units, options.ce_range, options.show_ce, options.composition, options.palette,
                   dict(options.studio_plot_record.plot_appearance), frozenset(self.rec.plot_masks), self.rec.label,
                   self.rec.display_color)
            if self._page_cache is None or self._page_cache[0] != key:
                run = replace(self.rec.run, selected=list(key[2]))
                self._page_cache = key, single_panels(run, options, name)
            page = self._page_cache[1]
        return page

    def editable_page(self):
        page = self.source_page()
        return page.styled(self.publication_styles, self.publication_axes, self.current) if page else None

    def publication_page(self):
        overrides = self.publication_styles.keys() | self.publication_axes.keys()
        if self.grid_page is not None or self.comparison is not None or any(k.startswith(f"{self.current}:") for k in overrides):
            return self.editable_page()
        return None

    def export_pages(self, plots, *, origin=False):
        pages = {}
        overrides = self.publication_styles.keys() | self.publication_axes.keys()
        styles = self.options().studio_plot_record
        profile = styles.plot_appearance.get("profiles") if styles else None
        relative = profile is not None and profile.capacity_representation == "relative"
        for name in workflow.ORDER:
            relative_profile = relative and name in {"potential_capacity", "summary"}
            if name not in plots or not (origin or name == "dqde" or relative_profile or
                                         any(key.startswith(f"{name}:") for key in overrides)):
                continue
            if (source := self.source_page(name)) is not None:
                if name == "dqde" and not origin and not any(key.startswith("dqde:") for key in overrides):
                    if source.panels[0].appearance.potential_axis == "vertical":
                        continue
                pages[name] = (source, source.styled(self.publication_styles, self.publication_axes, name))
        return pages

    def publication_changed(self):
        self.editor.drag = None
        self._token += 1
        self.configurationChanged.emit()
        self._timer.start()

    def _px_per_mm(self):
        scr = self.screen() or QGuiApplication.primaryScreen()
        phys = scr.physicalSize()
        if phys.width() > 50:
            return scr.geometry().width() / phys.width(), True
        return scr.logicalDotsPerInch() / 25.4, False

    def _render(self):
        if not self.current or not self.isVisible():
            return
        opts = self.options()
        page = self.publication_page()
        if self.rec is not None:
            opts.publication_source = self.source_page()
        if page is not None:
            opts.publication_page = page
        run = self.comparison or self.grid_page
        if run is None:
            if not self.rec or not self.rec.run or (self.cycle_override is not None and not self.rec.current):
                return
            run = replace(self.rec.run, selected=self.selected_cycles(self.rec))
        self._token += 1
        token = self._token
        ppm, calibrated = self._px_per_mm()
        dpr = self.devicePixelRatioF()
        zoom = {"true": 1.0, "x2": 2.0}.get(self.zoom, None)
        if zoom is None:                                      # fit: scale so the width fills the view
            j = plotting.JOURNALS[self.journal.currentData()]
            if self.grid_page is not None:
                role, ratio = "double", min(1.6, .62 * self.grid_page.grid.rows)
            else:
                role, ratio = (("double", .63) if self.comparison is not None else
                               SHAPES.get(self.current, ("single", plotting.SINGLE_PANEL_ASPECT)))
            wmm = j.widths_mm.get(role, j.widths_mm["single"])
            hmm = wmm * ratio
            if self.size_override is not None:
                wmm, hmm = self.size_override
            vp = self.scroll.viewport()
            zoom = max(0.3, min((vp.width() - 70) / (wmm * ppm), (vp.height() - 70) / (hmm * ppm)))
        dpi = ppm * 25.4 * zoom * dpr
        self._scale = (ppm, calibrated, zoom)
        name = NAMES.get(self.current, "Multi-panel figure" if self.grid_page is not None else "Comparison overlay")
        self.status.emit(f"Drawing {name.lower()}…")
        self._render_request = run, opts, self.current
        worker.start(worker.Job(token, render, *self._render_request, dpi),
                     done=self._rendered, failed=self._failed)

    def copy_graph(self, format):
        if self.displayed_figure is None:
            return
        self._clipboard_token += 1
        self.status.emit(f"Preparing {format.upper()}…")
        worker.start(worker.Job((self._clipboard_token, format), _graph_bytes, *self.displayed_figure, format),
                     done=self._graph_copied, failed=self._graph_copy_failed)

    def _graph_copied(self, token, payload):
        number, format = token
        if number != self._clipboard_token:
            return
        mime = QMimeData()
        if format == "png":
            image = QImage.fromData(payload, "PNG")
            if image.isNull():
                self.status.emit("Could not copy the PNG image.")
                return
            mime.setImageData(image)
            mime.setData("image/png", payload)
        else:
            mime.setData("image/svg+xml", payload)
        QGuiApplication.clipboard().setMimeData(mime)
        self.status.emit(f"Copied graph as {format.upper()}")

    def _graph_copy_failed(self, token, message, _traceback):
        if token[0] == self._clipboard_token:
            self.status.emit(f"Could not copy graph: {message}")

    def _rendered(self, token, out):
        if token != self._token:
            return
        png, checks, (w, h), self.editor.targets, self.preview_page, eyes = out
        self.displayed_figure = self._render_request
        self.preview_name = self.current
        self.measured_size = (self.current, self.journal.currentData(), (float(w), float(h)))
        pm = QPixmap()
        pm.loadFromData(png, "PNG")
        dpr = self.devicePixelRatioF()
        pm.setDevicePixelRatio(dpr)
        if eyes:
            painter = QPainter(pm)
            painter.setOpacity(.6)
            icon = invisibleEye.qicon
            for x, y, height in eyes:
                size = max(8, min(16, round(height / dpr)))
                icon.paint(painter, QRect(round(x / dpr - size / 2), round(y / dpr - size / 2), size, size))
            painter.end()
        self.sheet.setPixmap(pm)
        self.sheet.setFixedSize(pm.size() / self.devicePixelRatioF() + QSize(2, 2))
        ppm, calibrated, zoom = self._scale
        self.size_label.setText(f"{w:.1f} × {h:.1f} mm, drawn at {zoom * 100:.0f} %")
        self.scale_note.setText(("True size is calibrated from the size your screen reports. "
                                 if calibrated else "Your screen does not report its size; true size assumes 96 dpi. ")
                                + "Hold a ruler to the sheet to check it once.")
        self._show_checks(checks)
        self.status.emit("Figure drawn")

    def _failed(self, token, msg, tb):
        if token != self._token:
            return
        self._clear(msg)
        self.status.emit(msg)

    def _show_checks(self, checks):
        t = theme.tokens()
        self.checks.clear()
        fails = [c for c in checks if c.status == "fail"]
        warns = [c for c in checks if c.status == "warn"]
        skips = [c for c in checks if c.status == "skip"]       # not evaluated, with the reason in the detail
        for c in checks:
            ic = {"pass": ("check", t.ok), "warn": ("warn", t.provisional), "fail": ("cross", t.error),
                  "skip": ("info", t.muted)}.get(c.status, ("info", t.muted))
            self.checks.add(theme.icon(*ic), c.name.capitalize(), c.detail)
        if fails:
            self.verdict.setText(f"{len(fails)} check{'s' if len(fails) > 1 else ''} failed. Fix before submitting.")
            self.verdict.setStyleSheet(f"color: {t.error}; font-weight: 600;")
        elif warns:
            self.verdict.setText(f"Passes the journal rules, with {len(warns)} note{'s' if len(warns) > 1 else ''}.")
            self.verdict.setStyleSheet(f"color: {t.provisional}; font-weight: 600;")
        elif skips:
            self.verdict.setText(f"{len(checks) - len(skips)} checks pass; {len(skips)} could not be evaluated.")
            self.verdict.setStyleSheet(f"color: {t.provisional}; font-weight: 600;")
        else:
            self.verdict.setText(f"All {len(checks)} checks pass.")
            self.verdict.setStyleSheet(f"color: {t.ok}; font-weight: 600;")

    def showEvent(self, e):
        super().showEvent(e)
        self._timer.start()
