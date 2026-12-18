"""Cyclara: the main window.

Layout (U01 section 4, adapted for cycling):

    top bar     open, undo/redo, search actions, readiness, theme, export
    left        files with their state in words
    centre      record title, view switcher, the view, the cycle strip, results
    right       inspector: questions, this record, the focused cycle, how the file was read

One selection (record, cycles, focused cycle) drives every view and table.
Every answer is one undo step and one Activity line, and re-analyses in the
background; a result is shown only for the answers it was computed from.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QEvent, QProcess, QProcessEnvironment, QRectF, QSettings, QSignalBlocker,
                            QSize, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPixmap,
                           QUndoCommand, QUndoStack)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QColorDialog, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMenuBar, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QToolButton, QVBoxLayout,
                               QWidget)

from .panels import CompactLabel, FilesSidebar, Panel
from .plot_controls import plot_button
from .. import __author__, __url__, __version__, methods_text, origin_export, workflow
from ..cycling import cycle_capacity
from ..metadata import _raw_header, exported_from
from ..readers import is_eclab, looks_tabular
from ..workflow import DEFAULT_CYCLES, EC_LAB_DEFAULT_MASS_MG, parse_cycles
from . import brand, platform_support, theme, worker
from .cleaning_view import CleaningView
from .gitt_view import GittView, GittWindow
from .comparison_view import ComparisonView
from .figures import FigureStudio
from .help_dialogs import CiteDialog, MethodsDialog
from .mapping import MappingPage
from .motion import (DropOverlay, FadeStack, Ignition, IngestScreen, Motion, Reactor, Ripple, Sweep, ThemeReveal,
                     animate)
from .inspector import Inspector, cell_defaults_dialog, metadata_checklist
from .composition_controls import edit_axes, edit_material
from .differential_controls import edit_differential
from .model import DATASET_COLORS, Answers, DifferentialSettings, Record, metadata_values, open_questions
from .palette import Palette
from .project_ui import ProjectUI
from .strip import CycleStrip, compress
from .tables import Results
from .views import (CapacityView, DataView, DifferentialView, EvolutionView, OverviewView, ProfilesView,
                    VoltageView, capacity_unit, ref_text)

APP_NAME = brand.APP_NAME
STORE = "electrochem-toolkit"


# ------------------------------------------------------------------ undo
class AnswerCommand(QUndoCommand):
    """One answer (or a set given together) for one file.

    Undo and redo act on the file the answer belongs to, which may not be the
    one on screen: that file is brought on screen first, so a change is never
    made out of sight (review finding r09). The first redo is the answer being
    given, so it never switches files.
    """

    def __init__(self, win, rec, new: dict, text: str | None = None, restore=False):
        if not restore and "mass_mg" in new and "mass_mps_source" not in new:
            new = new | {"mass_mps_source": ""}
        old = {k: getattr(rec.answers, k) for k in new}
        names = ", ".join(k.replace("_", " ") for k in new if k != "mass_mps_source")
        super().__init__(text or f"Set {names}")
        self.win, self.dataset_id, self.old, self.new = win, rec.dataset_id, old, dict(new)
        self.restore = restore                   # restoring a session's answers: the inspector says so
        self._given = False

    def redo(self):
        rec = self.win.record_by_id(self.dataset_id)
        if rec is None:
            self.win._status("That file was closed; the step was dropped")
            self.setObsolete(True)
            return
        if self._given:
            self.win._bring_forward(rec)
        self._given = True
        if self.restore:
            rec.restored = True
        self.win._apply_answers(rec, self.new)

    def undo(self):
        rec = self.win.record_by_id(self.dataset_id)
        if rec is None:
            self.win._status("That file was closed; the step was dropped")
            self.setObsolete(True)
            return
        self.win._bring_forward(rec)
        if self.restore:
            rec.restored = False
        self.win._apply_answers(rec, self.old, undo=True)


class GittParametersCommand(QUndoCommand):
    def __init__(self, win, rec, parameters, text):
        super().__init__(text)
        self.win, self.dataset_id = win, rec.dataset_id
        self.before, self.after = rec.gitt_parameters, parameters
        self.started = False

    def redo(self):
        self.apply(self.after, self.started)
        self.started = True

    def undo(self):
        self.apply(self.before, True)

    def apply(self, parameters, show_record):
        rec = self.win.record_by_id(self.dataset_id)
        if rec is None:
            self.win._status("That file was closed; the step was dropped")
            self.setObsolete(True)
            return
        if show_record:
            self.win._bring_forward(rec)
        rec.gitt_parameters = parameters
        self.win.gitt_configuration_changed()


class VoltageSmoothingCommand(QUndoCommand):
    def __init__(self, win, record, settings):
        super().__init__("Change dQ/dV voltage smoothing")
        self.win, self.dataset_id = win, record.dataset_id
        self.before, self.after = record.differential.smoothing, settings

    def _apply(self, settings):
        record = self.win.record_by_id(self.dataset_id)
        if record is None:
            self.setObsolete(True)
        else:
            self.win.set_differential_settings(self.dataset_id, replace(record.differential, smoothing=settings))
            self.win._cleaning_changed()

    def redo(self):
        self._apply(self.after)

    def undo(self):
        self._apply(self.before)


class DatasetUpdateCommand(QUndoCommand):
    def __init__(self, win, rec, replacement):
        super().__init__("Update dataset")
        from .dataset_update import snapshot

        self.win, self.dataset_id = win, rec.dataset_id
        self.before, self.after = snapshot(rec), replacement
        self.before.captured_measurements = True
        self.figures = win.project.pin_figures(rec.dataset_id)

    def redo(self):
        self.apply(self.after, 1)

    def undo(self):
        self.apply(self.before, 0)

    def apply(self, value, direction):
        from .dataset_update import UPDATE_FIELDS

        win = self.win
        rec = win.record_by_id(self.dataset_id)
        if rec is None:
            self.setObsolete(True)
            return
        for name in UPDATE_FIELDS:
            setattr(rec, name, getattr(value, name))
        rec._analysis_revision += 1
        rec._analysis_job = None
        rec.analysing = False
        rec.analysis_error = None
        rec.run.selected = rec.selected_cycles()
        for name, pair in self.figures.items():
            if win.project.figures.get(name) is pair[1 - direction]:
                win.project.figures[name] = pair[direction]
        win.project.enabled = True
        win._sync_busy()
        win._refresh_files()
        win._show_record()
        win._status(f"{'Updated' if direction else 'Restored previous data for'} {rec.label}")


# ------------------------------------------------------------------ small pieces
def app_icon() -> QIcon:
    """The app icon at every size the platforms ask for, from the bundled renders."""
    ic = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256, 512):
        f = brand.ASSETS / f"cyclara_{sz}.png"
        if f.exists():
            ic.addFile(str(f), QSize(sz, sz))
    if ic.isNull():
        ic = QIcon(QPixmap.fromImage(brand.icon_image(256)))
    return ic


def mark_pixmap(size: int) -> QPixmap:
    """The bare mark in the current theme's colours, for the top bar and the home screen."""
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(2)
    p = QPainter(pm)
    brand.draw_mark(p, QRectF(0, 0, size, size), dark=theme.tokens().name == "dark",
                    detail="small" if size <= 32 else "full")
    p.end()
    return pm


class FileList(QListWidget):
    filesDropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(False)             # drops are handled by the window, which shows the scanner
        self.setAccessibleName("Open files")
        self.setTextElideMode(Qt.ElideMiddle)


class EmptyPage(QWidget):
    """Home: the live mark, the name, the two ways in, the four steps and recent files."""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("Frame")
        self.win = win
        outer = QHBoxLayout(self); outer.setContentsMargins(40, 30, 40, 30); outer.setSpacing(48)
        outer.addStretch(1)
        left = QVBoxLayout(); left.setSpacing(10); left.setAlignment(Qt.AlignVCenter)
        self.reactor = Reactor(calm=True)
        self.reactor.setFixedSize(250, 250)
        left.addWidget(self.reactor, 0, Qt.AlignHCenter)
        name = QLabel(APP_NAME); name.setAlignment(Qt.AlignHCenter)
        name.setStyleSheet(theme.css(f"font-family: '{theme.DISPLAY}'; font-size: 26pt; font-weight: 600; "
                                     "letter-spacing: 6px;"))
        left.addWidget(name)
        tag = QLabel(brand.TAGLINE); tag.setProperty("role", "secondary"); tag.setAlignment(Qt.AlignHCenter)
        left.addWidget(tag)
        outer.addLayout(left)

        card = QFrame(); card.setObjectName("Panel"); card.setMinimumWidth(450); card.setMaximumWidth(560)
        lay = QVBoxLayout(card); lay.setContentsMargins(32, 28, 32, 26); lay.setSpacing(12)
        title = QLabel("Drop a cycling file anywhere"); title.setProperty("role", "title")
        title.setWordWrap(True)
        lay.addWidget(title)
        sub = QLabel("EC-Lab .mpr or .mpt, a LANHE .cex, the text or Excel export of another cycler (Arbin, Neware, "
                     "Maccor and the rest), or a whole experiment folder. Files are read, never changed.")
        sub.setProperty("role", "secondary"); sub.setWordWrap(True)
        lay.addWidget(sub)
        row = QHBoxLayout()
        self.b1 = b1 = QPushButton("Open a file"); b1.setProperty("kind", "primary")
        b1.clicked.connect(win.open_files)
        self.b2 = b2 = QPushButton("Open a folder"); b2.clicked.connect(win.open_folder)
        self.b3 = b3 = QPushButton("Try the demonstration"); b3.setProperty("kind", "ghost")
        b3.setToolTip("A synthetic 50-cycle cell that shows every step; nothing measured")
        b3.clicked.connect(win.open_demo)
        b3.setVisible(DEMO_FILE.exists())
        row.addWidget(b1); row.addWidget(b2); row.addWidget(b3); row.addStretch(1)
        lay.addLayout(row)
        lay.addSpacing(8)
        steps = QLabel("How a session runs")
        steps.setProperty("role", "section"); lay.addWidget(steps)
        for k, (head, text) in enumerate([
                ("Open", "The file is read and segmented into charge and discharge branches."),
                ("Answer", "Three questions only you can answer: current direction, what the potential means, the mass."),
                ("Review", "Every value with its state. Pick cycles on the strip; hover any curve for the measured point."),
                ("Export", "Journal-sized figures that pass their checks, every table, and an Origin folder.")], 1):
            r = QHBoxLayout(); r.setSpacing(12)
            n = QLabel(str(k)); n.setFixedWidth(22); n.setAlignment(Qt.AlignTop | Qt.AlignRight)
            n.setProperty("role", "secondary"); n.setStyleSheet("font-weight: 600;")
            l = QLabel(f"<b>{head}</b>&nbsp;&nbsp;{text}"); l.setWordWrap(True); l.setTextFormat(Qt.RichText)
            r.addWidget(n); r.addWidget(l, 1)
            lay.addLayout(r)
        self.recent = QVBoxLayout(); self.recent.setSpacing(2)
        lay.addSpacing(6)
        lay.addLayout(self.recent)
        right = QVBoxLayout(); right.setAlignment(Qt.AlignVCenter)
        right.addWidget(card)
        outer.addLayout(right)
        outer.addStretch(1)
        self.restyle()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        side = int(max(150, min(250, (self.width() - 600) * 0.45)))
        if self.reactor.width() != side:
            self.reactor.setFixedSize(side, side)

    def restyle(self):
        self.b1.setIcon(theme.icon("file", theme.tokens().primary_text))
        self.b2.setIcon(theme.icon("folder"))
        self.reactor.update()

    def set_recent(self, paths):
        while self.recent.count():
            w = self.recent.takeAt(0).widget()
            if w:
                w.deleteLater()
        paths = [p for p in paths if Path(p).exists()][:5]
        if not paths:
            return
        h = QLabel("Recent"); h.setProperty("role", "section"); self.recent.addWidget(h)
        for p in paths:
            b = QPushButton(Path(p).name); b.setProperty("kind", "ghost"); b.setToolTip(p)
            b.setStyleSheet("text-align: left;")
            b.clicked.connect(lambda _=False, p=p: self.win.open_paths([Path(p)]))
            self.recent.addWidget(b)


class Toast(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("Panel")
        lay = QHBoxLayout(self); lay.setContentsMargins(14, 10, 10, 10); lay.setSpacing(10)
        self.text = QLabel(""); self.text.setWordWrap(True); self.text.setMaximumWidth(460)
        lay.addWidget(self.text, 1)
        self.buttons = QHBoxLayout(); lay.addLayout(self.buttons)
        close = QToolButton(); close.setIcon(theme.icon("close")); close.setToolTip("Dismiss")
        close.clicked.connect(self.hide); lay.addWidget(close)
        self.hide()

    def show_message(self, text, actions=()):
        self.text.setText(text)
        while self.buttons.count():
            w = self.buttons.takeAt(0).widget()
            if w:
                w.deleteLater()
        for label, fn in actions:
            b = QPushButton(label); b.clicked.connect(fn); self.buttons.addWidget(b)
        self.adjustSize()
        p = self.parent()
        x, y = p.width() - self.width() - 24, p.height() - self.height() - 46
        self.show(); self.raise_()
        lift = 24 if Motion.moving() else 0

        def step(v):
            self.move(x, int(y + lift * (1 - v)))
        animate(self, Motion.ms(260), step, None, QEasingCurve.OutCubic)


# ------------------------------------------------------------------ window
VIEWS = [("Overview", OverviewView), ("Profiles", ProfilesView), ("Capacity", CapacityView),
         ("dQ/dE", DifferentialView), ("dQ/dV Evolution", EvolutionView), ("Polarisation", VoltageView),
         ("Data", DataView)]
VIEW_NAMES = [name for name, _ in VIEWS] + ["Figures", "Comparison", "Data Cleaning", "GITT"]
ISSUES = f"{__url__}/issues"
# what the window opens: EC-Lab files, and the text or workbook exports of any other cycler
DATA_SUFFIXES = (".mpr", ".mpt", ".cex", ".txt", ".csv", ".tsv", ".dat", ".xlsx", ".xlsm", ".xls", ".nda", ".ndax", ".res")
ERROR_LOG = Path.home() / ".electrochem-toolkit-errors.log"
ROOT = Path(__file__).resolve().parents[2]                     # the toolkit folder: data/demo lives beside electrochem/
DEMO_FILE = ROOT / "data" / "demo" / "cyclara_demo_synthetic.mpt"


def sc(seq) -> str:
    """A shortcut as this platform writes it: Ctrl+K on Windows and Linux, the command-key glyph on macOS."""
    return platform_support.shortcut_text(seq)


def styled_menu(m: QMenu) -> QMenu:
    """Qt-drawn menus get the rounded panel of the style sheet. On Windows and macOS the corners outside
    the rounding are made transparent; on Linux a compositor cannot be assumed, so they stay square."""
    if platform_support.IS_WINDOWS or platform_support.IS_MAC:
        m.setWindowFlags(m.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        m.setAttribute(Qt.WA_TranslucentBackground, True)
    return m


def _duration(hours: float) -> str:
    """70 h, 5.2 h, 25 min, 40 s: never "0 h" for a short run (review finding 27)."""
    if hours >= 10:
        return f"{hours:.0f} h"
    if hours >= 1:
        return f"{hours:.1f} h"
    if hours * 60 >= 1:
        return f"{hours * 60:.0f} min"
    return f"{hours * 3600:.0f} s"


def _size_text(n: int | None) -> str:
    if not n:
        return ""
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{max(n / 1e3, 0.1):.0f} kB"


class SelfCheck(QDialog):
    """Help > Check this installation: the toolkit's own test suite, run by the installed interpreter
    in a separate process, with the outcome shown in plain words. The same tests the author runs;
    passing them means the arithmetic, the readers and the window behave here as they did there."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Check this installation")
        self.setModal(False)
        self.resize(640, 420)
        self.proc = None
        self.total_done = 0
        lay = QVBoxLayout(self); lay.setContentsMargins(28, 22, 28, 20); lay.setSpacing(10)
        self.head = QLabel("Running the self-tests"); self.head.setProperty("role", "title")
        lay.addWidget(self.head)
        self.text = QLabel("Every calculation, reader and screen is tried once with the Python and the packages "
                           "installed here. It takes a few minutes; Cyclara stays usable meanwhile.")
        self.text.setProperty("role", "secondary"); self.text.setWordWrap(True)
        lay.addWidget(self.text)
        self.bar = QProgressBar(); self.bar.setRange(0, 100); self.bar.setValue(0); self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        self.out = QPlainTextEdit(); self.out.setReadOnly(True)
        self.out.setStyleSheet(theme.css("font-family: 'Consolas', 'Menlo', monospace; font-size: 8.5pt;"))
        lay.addWidget(self.out, 1)
        row = QHBoxLayout(); row.addStretch(1)
        self.copy = QPushButton("Copy the report"); self.copy.clicked.connect(self._copy); self.copy.setEnabled(False)
        self.close_btn = QPushButton("Stop"); self.close_btn.clicked.connect(self.close)
        row.addWidget(self.copy); row.addWidget(self.close_btn)
        lay.addLayout(row)
        self.tests = ROOT / "tests"
        self.command = [sys.executable, "-I", "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        "--rootdir", str(ROOT), str(self.tests)]

    def start(self):
        if not (self.tests / "test_cycling.py").exists():
            self._finish(None, "The self-tests are not part of this installation.")
            return
        self.proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("QT_QPA_PLATFORM", "offscreen")             # the window tests draw into memory, not on screen
        env.insert("PYTHONDONTWRITEBYTECODE", "1")
        self.proc.setProcessEnvironment(env)
        self.proc.setWorkingDirectory(str(ROOT))
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(lambda code, _status: self._finish(code))
        self.proc.errorOccurred.connect(lambda _e: self._finish(None, "The test runner could not be started."))
        self.proc.start(self.command[0], self.command[1:])
        self.out.appendPlainText(" ".join(Path(self.command[0]).name if k == 0 else c for k, c in enumerate(self.command)))

    def _read(self):
        chunk = bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.out.appendPlainText(chunk.rstrip("\n"))
        for m in re.finditer(r"\[\s*(\d+)%\]", chunk):
            self.bar.setValue(int(m.group(1)))
        self.out.verticalScrollBar().setValue(self.out.verticalScrollBar().maximum())

    def _finish(self, code, message=None):
        self.close_btn.setText("Close")
        self.copy.setEnabled(True)
        if message:
            self.head.setText("Could not check"); self.text.setText(message)
            return
        self.bar.setValue(100)
        last = [l for l in self.out.toPlainText().splitlines() if "passed" in l or "failed" in l or "error" in l]
        summary = last[-1].strip() if last else f"exit code {code}"
        if code == 0:
            self.head.setText("Everything passed")
            self.text.setText(f"{summary}. This installation behaves as the author's did; the figures and tables "
                              "it produces are the ones the tests check.")
        else:
            self.head.setText("Something did not pass")
            self.text.setText(f"{summary}. Copy the report and send it with Help > Report a problem; say which "
                              "computer and Windows or macOS version this is.")
            self.head.setProperty("role", "error")
        for w in (self.head, self.text):
            w.style().unpolish(w); w.style().polish(w)

    def _copy(self):
        QApplication.clipboard().setText(self.out.toPlainText())

    def closeEvent(self, e):
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
        super().closeEvent(e)


class OriginSetup(QDialog):
    """Help > Set up the Origin link: installs the originpro package into the Python that runs Cyclara,
    which is what 'Build Origin project' needs. Origin itself (2021 or later, Windows) must already be
    installed; originpro is the bridge OriginLab publishes on PyPI."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Set up the Origin link")
        self.setModal(False)
        self.resize(600, 380)
        self.proc = None
        lay = QVBoxLayout(self); lay.setContentsMargins(28, 22, 28, 20); lay.setSpacing(10)
        self.head = QLabel("Installing the Origin link"); self.head.setProperty("role", "title")
        lay.addWidget(self.head)
        self.text = QLabel("This adds OriginLab's originpro package to Cyclara's own Python (an internet connection is "
                           "needed once). With it, Export offers \"Build Origin project\", which opens Origin, imports "
                           "every table, draws the graphs and saves the .opju next to the figures. Origin 2021 or later "
                           "must be installed on this PC; Origin exists for Windows only.")
        self.text.setProperty("role", "secondary"); self.text.setWordWrap(True)
        lay.addWidget(self.text)
        self.out = QPlainTextEdit(); self.out.setReadOnly(True)
        self.out.setStyleSheet(theme.css("font-family: 'Consolas', 'Menlo', monospace; font-size: 8.5pt;"))
        lay.addWidget(self.out, 1)
        row = QHBoxLayout(); row.addStretch(1)
        self.close_btn = QPushButton("Cancel"); self.close_btn.clicked.connect(self.close)
        row.addWidget(self.close_btn)
        lay.addLayout(row)
        self.command = [sys.executable, "-I", "-X", "utf8", "-m", "pip", "install", "--disable-pip-version-check",
                        "originpro"]

    def start(self):
        if not platform_support.IS_WINDOWS and os.environ.get("CYCLARA_ORIGIN_ANYWHERE") is None:
            self._finish(None, "Origin runs on Windows only. On this computer the Origin folder still holds every "
                               "table in Origin's import layout and the build script, for a Windows PC with Origin.")
            return
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(lambda code, _status: self._finish(code))
        self.proc.errorOccurred.connect(lambda _e: self._finish(None, "pip could not be started."))
        self.proc.start(self.command[0], self.command[1:])
        self.out.appendPlainText(Path(self.command[0]).name + " " + " ".join(self.command[1:]))

    def _read(self):
        self.out.appendPlainText(bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace").rstrip("\n"))
        self.out.verticalScrollBar().setValue(self.out.verticalScrollBar().maximum())

    def _finish(self, code, message=None):
        self.close_btn.setText("Close")
        if message:
            self.head.setText("Not set up"); self.text.setText(message)
            return
        if code == 0:
            self.head.setText("The Origin link is ready")
            self.text.setText("Export a file, then click \"Build Origin project\" in the message that follows: Origin "
                              "opens, imports the tables, draws the graphs and saves the project next to the figures.")
        else:
            self.head.setText("Could not install the Origin link")
            self.text.setText(f"pip returned code {code}. The usual reasons: no internet connection, or a proxy. "
                              "The Origin folder of every export still holds the tables and the build script; "
                              "the README in it explains the manual route.")
            self.head.setProperty("role", "error")
            self.head.style().unpolish(self.head); self.head.style().polish(self.head)

    def closeEvent(self, e):
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
        super().closeEvent(e)


class AboutDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        self.setModal(True)
        self.setFixedWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 28, 40, 24)
        lay.setSpacing(4)
        self.reactor = Reactor(calm=True)
        self.reactor.setFixedSize(132, 132)
        lay.addWidget(self.reactor, 0, Qt.AlignHCenter)
        lay.addSpacing(6)
        name = QLabel(APP_NAME)
        name.setAlignment(Qt.AlignHCenter)
        name.setStyleSheet(theme.css(f"font-family: '{theme.DISPLAY}'; font-size: 20pt; font-weight: 600; "
                                     "letter-spacing: 3px;"))
        lay.addWidget(name)
        for text, role in ((brand.TAGLINE, "secondary"), (f"Version {__version__}", "muted")):
            lab = QLabel(text); lab.setProperty("role", role); lab.setAlignment(Qt.AlignHCenter)
            lay.addWidget(lab)
        lay.addSpacing(14)
        who = QLabel(f"Created by {__author__}")
        who.setAlignment(Qt.AlignHCenter)
        who.setStyleSheet(theme.css("font-size: 10.5pt; font-weight: 600;"))
        lay.addWidget(who)
        lay.addSpacing(6)
        about = QLabel("Free software under the GNU General Public License, version 3 or later. Reads BioLogic "
                       "EC-Lab .mpr and .mpt files and the text or spreadsheet exports of other cyclers; not "
                       "affiliated with any instrument maker.")
        about.setProperty("role", "secondary"); about.setWordWrap(True); about.setAlignment(Qt.AlignHCenter)
        lay.addWidget(about)                       # no alignment flag: a wrapping label then gets its full height
        fonts = QLabel("Type: Inter by Rasmus Andersson, under the SIL Open Font License.")
        fonts.setProperty("role", "muted"); fonts.setWordWrap(True); fonts.setAlignment(Qt.AlignHCenter)
        lay.addWidget(fonts)
        lay.addSpacing(16)
        row = QHBoxLayout()
        row.addStretch(1)
        src = QPushButton("Source code")
        src.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(__url__)))
        rep = QPushButton("Report a problem")
        rep.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ISSUES)))
        cite = QPushButton("How to cite")
        cite.clicked.connect(lambda: (self.accept(), parent.cite()) if hasattr(parent, "cite") else None)
        ok = QPushButton("Close"); ok.setProperty("kind", "primary"); ok.setDefault(True)
        ok.clicked.connect(self.accept)
        for b in (src, rep, cite, ok):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)


class MainWindow(QMainWindow):
    def __init__(self, store: str = STORE):
        super().__init__()
        self.settings = QSettings(store, "studio")
        self.records: list[Record] = []
        self.plot_windows = []
        self.plot_focus = False
        self.panel_preferences = {name: self.settings.value(f"panels/{name}", None)
                                  for name in self.PLOT_PANELS}
        self._next_color = 0
        self._analysis_sequence = 0
        self._exports = 0
        self.rec: Record | None = None
        self._ingesting: Record | None = None      # the file the reading screen is telling about
        self._intro: Ignition | None = None
        self._drop_window = None
        self._drop_ok = False
        self.undo = QUndoStack(self)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        # a 1920 x 1080 laptop screen at 150 % scaling is 1280 x 720, about 1280 x 640 inside the window frame
        self.setMinimumSize(1024, 600)
        self.setAcceptDrops(True)
        self._height_class = None                  # "tall", "short" or "low": what the layout last adapted to
        self._auto_folded = False                  # the tables were folded by a short window, not by the user
        self._auto_folding = False
        self._files_shown_for = 0                  # the file count the file list last appeared for
        worker.collect_on_gui_thread()
        self._build()
        self.project = ProjectUI(self)
        self.comparison.saveRequested.connect(self.project.save_comparison_dialog)
        self.studio.editor.presets = self.project
        self.studio.composeRequested.connect(self.project.compose_figure_dialog)
        self.studio.saveFigureRequested.connect(self.project.save_figure_dialog)
        self.studio.configurationChanged.connect(self.project.figure_controls_changed)
        self._actions()
        self._menus()
        self.drop = DropOverlay(self)
        self._update_chrome()
        self.empty.set_recent(self._recent())
        self._panels()
        self.resize(*self.comfortable_size())
        QTimer.singleShot(0, self._initial_focus)

    DEFAULT_SIZE = (1480, 920)

    def comfortable_size(self, screen=None) -> tuple[int, int]:
        """1480 x 920 where it fits with room around it, otherwise as much of the screen as is free,
        never less than the minimum size (a laptop at 125 or 150 % scaling has 1280 to 1536 points)."""
        scr = screen or self.screen() or QApplication.primaryScreen()
        w, h = self.DEFAULT_SIZE
        if scr is None:
            return w, h
        a = scr.availableGeometry()
        return (max(self.minimumWidth(), min(w, a.width() - 48)),
                max(self.minimumHeight(), min(h, a.height() - 72)))     # 72: the title bar and some air

    def screen_is_small(self, screen=None) -> bool:
        """True when the default size would not fit with room around it: start maximised there."""
        scr = screen or self.screen() or QApplication.primaryScreen()
        if scr is None:
            return False
        a = scr.availableGeometry()
        return a.width() < self.DEFAULT_SIZE[0] + 48 or a.height() < self.DEFAULT_SIZE[1] + 72

    def closeEvent(self, e):
        if not self.project.confirm_discard():
            e.ignore()
            return
        for window in tuple(self.plot_windows):
            window.close()
        self.settings.setValue("geometry", self.saveGeometry())   # size, place and maximised state, for next time
        super().closeEvent(e)

    def _initial_focus(self):
        (self._intro or self.files).setFocus(Qt.OtherFocusReason)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and hasattr(self, "act"):
            self.act["fullscreen"].setChecked(self.isFullScreen())    # also when the system leaves full screen

    # ---------------------------------------------------------------- layout
    def _build(self):
        root = QWidget(); root.setObjectName("Frame")
        self.setCentralWidget(root)
        v = QVBoxLayout(root); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(0)

        # top bar: the mark (About), the menus (in the bar on Windows and Linux, in the system bar on macOS),
        # opening, undo, search, the readiness pill, theme and export
        bar = QWidget(); bar.setObjectName("Bar"); bar.setFixedHeight(46)
        b = QHBoxLayout(bar); b.setContentsMargins(8, 4, 10, 4); b.setSpacing(6)
        self.mark = QToolButton()
        self.mark.setIconSize(QSize(26, 26))
        self.mark.setStyleSheet("padding: 3px;")
        self.mark.setToolTip(f"About {APP_NAME}")
        self.mark.setAccessibleName(f"About {APP_NAME}")
        self.mark.clicked.connect(self.about)
        b.addWidget(self.mark)
        self.name = QLabel(APP_NAME)
        self.name.setStyleSheet(theme.css(f"font-family: '{theme.DISPLAY}'; font-weight: 600; font-size: 12pt; "
                                          "letter-spacing: 1px;"))
        b.addWidget(self.name)
        b.addSpacing(8)
        self.menubar = QMenuBar()
        if platform_support.IS_MAC:
            self.setMenuBar(self.menubar)              # the system menu bar at the top of the screen
        else:
            self.menubar.setNativeMenuBar(False)
            self.menubar.setObjectName("Inline")       # in the top bar: no extra row above it
            b.addWidget(self.menubar, 0, Qt.AlignVCenter)
            b.addSpacing(6)
        self.menu_button = QToolButton()
        self.menu_button.setText("☰")
        self.menu_button.setToolTip("Application menu (Ctrl+Shift+M toggles the menu bar)")
        self.menu_button.setAccessibleName("Application menu")
        self.menu_button.setPopupMode(QToolButton.InstantPopup)
        b.addWidget(self.menu_button)
        self.btn_open = self._tool("Open", "file", self.open_files, f"Open files ({sc(QKeySequence.Open)})")
        self.btn_folder = self._tool("Folder", "folder", self.open_folder, f"Open a folder ({sc('Ctrl+Shift+O')})")
        b.addWidget(self.btn_open); b.addWidget(self.btn_folder)
        b.addSpacing(4)
        self.btn_undo = self._tool("", "undo", self.undo.undo, f"Undo ({sc(QKeySequence.Undo)})")
        self.btn_redo = self._tool("", "redo", self.undo.redo, f"Redo ({sc(QKeySequence.Redo)})")
        b.addWidget(self.btn_undo); b.addWidget(self.btn_redo)
        self.undo.canUndoChanged.connect(self.btn_undo.setEnabled)
        self.undo.canRedoChanged.connect(self.btn_redo.setEnabled)
        self.btn_undo.setEnabled(False); self.btn_redo.setEnabled(False)
        b.addSpacing(8)
        self.search = QPushButton("  Search actions")
        self.search.setMinimumWidth(220)
        self.search.setStyleSheet("text-align: left;")
        self.search.setToolTip(f"Every action by name ({sc('Ctrl+K')})")
        self.search.clicked.connect(self.show_palette)
        self.search_key = QLabel(sc("Ctrl+K")); self.search_key.setProperty("role", "muted")
        b.addWidget(self.search); b.addWidget(self.search_key)
        b.addStretch(1)
        self.pill = QPushButton("No file open"); self.pill.setProperty("kind", "pill"); self.pill.setProperty("state", "busy")
        self.pill.clicked.connect(self._pill_clicked)
        b.addWidget(self.pill)
        self.btn_theme = self._tool("", "moon", self.toggle_theme, f"Light or dark theme ({sc('Ctrl+Shift+L')})")
        b.addWidget(self.btn_theme)
        self.btn_export = QPushButton("Export"); self.btn_export.setProperty("kind", "primary")
        self.btn_export.setToolTip(f"Export figures and tables ({sc('Ctrl+E')})")
        self.btn_export.clicked.connect(lambda: self.export(None))
        b.addWidget(self.btn_export)
        v.addWidget(bar)

        # body
        split = QSplitter(Qt.Horizontal); split.setHandleWidth(3); split.setChildrenCollapsible(False)
        self.main_split = split
        body = QWidget(); body.setObjectName("Frame")
        bl = QHBoxLayout(body); bl.setContentsMargins(4, 4, 4, 3); bl.addWidget(split)
        v.addWidget(body, 1)

        left = QFrame(); left.setObjectName("Panel"); left.setMinimumWidth(210); left.setMaximumWidth(340)
        self.left_panel = left
        ll = QVBoxLayout(left); ll.setContentsMargins(8, 10, 8, 8); ll.setSpacing(6)
        self.files = FileList()
        self.files.currentRowChanged.connect(self._file_selected)
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self._file_menu)
        self.saved_figures, self.saved_comparisons = QListWidget(), QListWidget()
        for caption, listing in (("Saved figures", self.saved_figures), ("Saved comparisons", self.saved_comparisons)):
            listing.setAccessibleName(caption)
            listing.setMinimumHeight(36)
            listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sidebar = FilesSidebar(self.settings, (
            ("files", "Files", self.files, 320), ("figures", "Saved figures", self.saved_figures, 130),
            ("comparisons", "Saved comparisons", self.saved_comparisons, 130),
        ))
        ll.addWidget(self.sidebar, 1)
        self.files_panel = Panel(left, "Files sidebar", edge="left")
        self.files_panel.toggled.connect(lambda on: self._set_panel("files", on))
        split.addWidget(self.files_panel)

        # centre: home (0), the workspace (1), the reading screen (2)
        self.centre = FadeStack()
        self.empty = EmptyPage(self)
        self.centre.addWidget(self.empty)
        work = QWidget(); work.setObjectName("Frame")
        wl = QVBoxLayout(work); wl.setContentsMargins(6, 0, 6, 0); wl.setSpacing(8)
        head = QHBoxLayout(); head.setContentsMargins(0, 0, 0, 0); head.setSpacing(3)
        self.title = CompactLabel()
        self.title.setStyleSheet("font-weight: 600;")
        self.title.setMaximumWidth(180)
        self.title.setTextFormat(Qt.PlainText)
        self.meta = CompactLabel()
        self.meta.setTextFormat(Qt.PlainText)
        self.meta.setProperty("role", "muted")
        head.addWidget(self.title, 1)
        seg = QWidget(); seg.setObjectName("Segmented")
        sg = QGridLayout(seg); sg.setContentsMargins(3, 3, 3, 3); sg.setSpacing(2)
        self.view_buttons = QButtonGroup(self)
        for k, n in enumerate(VIEW_NAMES):
            tb = QToolButton(); tb.setText(n); tb.setCheckable(True); tb.setChecked(k == 0)
            shortcut = f"Ctrl+{k + 1}" if k < 9 else ("Ctrl+0" if k == 9 else "Ctrl+Alt+G" if n == "GITT" else "Ctrl+Alt+C")
            tb.setToolTip(f"{n} ({sc(shortcut)})")
            tb.setMinimumWidth(tb.fontMetrics().horizontalAdvance(n) + 16)
            if n == "Figures":
                tb.setIcon(theme.icon("figure")); tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
                tb.setMinimumWidth(tb.fontMetrics().horizontalAdvance(n) + 54)
                self.figures_button = tb
            tb.clicked.connect(lambda _=False, k=k: self.show_view(k))
            self.view_buttons.addButton(tb, k); sg.addWidget(tb, 0, k)
        head.addWidget(seg)
        self.panel_button = plot_button("more", "More plot controls and panel visibility")
        self.panel_button.setPopupMode(QToolButton.InstantPopup)
        head.addWidget(self.panel_button)
        self.detach_button = plot_button("detach", "Open in Separate Window", lambda: self.open_plot_window())
        head.addWidget(self.detach_button)
        head.addWidget(plot_button("focus", "Focus Plot", lambda: self.act["focus_plot"].trigger()))
        head.addWidget(plot_button("fit", "Fit plot", self.fit_view))
        self.interaction_buttons = {}
        for icon, label, mode in (("zoom", "Rectangle zoom", "zoom"), ("pan", "Pan plots", "pan"),
                                  ("cursor", "Inspect data", "inspect"), ("crosshair", "Crosshair guides", "guides")):
            button = plot_button(icon, label, lambda _=False, mode=mode: self._mouse_mode(mode))
            button.setCheckable(True)
            self.interaction_buttons[mode] = button
            head.addWidget(button)
        head.addWidget(plot_button("properties", "Plot properties", self._plot_properties))
        self.stale = QLabel("Updating for your last answer: until it is done, plots and tables show your previous answers")
        self.stale.setProperty("role", "provisional")
        self.stale.setWordWrap(True)
        self.stale.hide()
        head.addWidget(self.stale, 1)
        wl.addLayout(head)

        vsplit = QSplitter(Qt.Vertical); vsplit.setHandleWidth(3); vsplit.setChildrenCollapsible(False)
        self.vsplit = vsplit
        upper = QFrame(); upper.setObjectName("Panel")
        ul = QVBoxLayout(upper); ul.setContentsMargins(4, 4, 4, 2); ul.setSpacing(2)
        self.stack = FadeStack()
        self.views = []
        for n, cls in VIEWS:
            w = cls()
            w.focusRequested.connect(self.set_focus_cycle)
            w.detachRequested.connect(lambda kind: self.open_plot_window(kind or None))
            w.publicationRequested.connect(self.open_native_publication)
            w.plotAppearanceChanged.connect(self.update_plot_appearance)
            w.interaction.changed.connect(self._sync_modes)
            if isinstance(w, (EvolutionView, VoltageView)):
                w.configurationChanged.connect(self._refresh_plot_windows)
                w.configurationChanged.connect(lambda: self.project.changed())
            if hasattr(w, "compositionRequested"):
                w.compositionRequested.connect(lambda: self._edit_composition())
                w.profileAxesRequested.connect(self._edit_profile_axes)
            if hasattr(w, "processingRequested"):
                w.processingRequested.connect(self._edit_differential)
            self.views.append(w)
            self.stack.addWidget(w)
        self.studio = FigureStudio()
        self.studio.exportRequested.connect(self.export)
        self.studio.status.connect(self._status)
        self.studio.processingRequested.connect(self._edit_differential)
        self.studio.compositionRequested.connect(lambda: self._edit_composition())
        self.stack.addWidget(self.studio)
        self.comparison = ComparisonView(self.open_records, self.undo, lambda: self.rec)
        self.comparison.publicationRequested.connect(self._comparison_figure)
        self.comparison.detachRequested.connect(lambda: self.open_plot_window("comparison"))
        self.comparison.focusRequested.connect(lambda: self.act["focus_plot"].trigger())
        self.comparison.dataChanged.connect(self._comparison_updated)
        self.comparison.status.connect(self._status)
        self.comparison.compositionRequested.connect(self._edit_composition)
        self.comparison.differentialRequested.connect(self.set_differential_settings)
        self.comparison.smoothingRequested.connect(self._edit_voltage_smoothing)
        self.studio.appearanceChanged.connect(self._comparison_appearance)
        self.comparison.cells_panel.toggled.connect(lambda on: self._set_panel("comparison_cells", on))
        self.comparison.analysis_panel.toggled.connect(lambda on: self._set_panel("comparison_tools", on))
        self.studio.list_panel.toggled.connect(lambda on: self._set_panel("figure_list", on))
        self.studio.checks_panel.toggled.connect(lambda on: self._set_panel("figure_checks", on))
        self.stack.addWidget(self.comparison)
        saved_table = self.settings.value("panels/comparison_height", 0, type=int)
        if saved_table:
            self.comparison.split.setSizes([saved_table, 400])
            self.comparison._initial_table_size = True
        self.comparison.split.splitterMoved.connect(lambda *_: self._save_comparison_height())
        self.cleaning = CleaningView(self.undo, self.open_records)
        self.cleaning.applyRequested.connect(self._apply_cleaning)
        self.cleaning.smoothingRequested.connect(self._edit_voltage_smoothing)
        self.cleaning.toleranceChanged.connect(
            lambda rec, value: self.set_differential_settings(rec.dataset_id, replace(rec.differential, tolerance_mV=value)))
        self.cleaning.changed.connect(self._cleaning_changed)
        self.cleaning.status.connect(self._status)
        self.stack.addWidget(self.cleaning)
        self.gitt = GittView()
        self.gitt.publicationRequested.connect(lambda _: self.open_gitt_publication(self.gitt))
        self.gitt.detachRequested.connect(lambda _: self.open_plot_window("gitt"))
        self.gitt.plotAppearanceChanged.connect(self.update_plot_appearance)
        self.gitt.configurationChanged.connect(lambda: self.gitt_configuration_changed(self.gitt))
        self.gitt.parametersChanged.connect(self.change_gitt_parameters)
        self.gitt.interaction.changed.connect(self._sync_modes)
        self.views.append(self.gitt)
        self.stack.addWidget(self.gitt)
        ul.addWidget(self.stack, 1)
        # cycle strip row
        self.strip_row = QWidget()
        sr = QVBoxLayout(self.strip_row); sr.setContentsMargins(0, 4, 0, 0); sr.setSpacing(4)
        ctl = QHBoxLayout(); ctl.setSpacing(6)
        sl = QLabel("Cycles"); sl.setProperty("role", "h2"); ctl.addWidget(sl)
        self.strip_hint = QLabel("click to add or remove, drag for a range, double-click to focus")
        self.strip_hint.setProperty("role", "muted"); ctl.addWidget(self.strip_hint)
        ctl.addStretch(1)
        self.expr = QLineEdit(); self.expr.setMinimumWidth(240); self.expr.setMaximumWidth(380)
        self.expr.setPlaceholderText("1, 2, 5:10, -1   (-1 is the last cycle)")
        self.expr.setAccessibleName("Cycles to show, as a list")
        self.expr.setToolTip("Cycle numbers and ranges: 5:10 is 5 to 10, 0:100:10 every tenth, -1 the last cycle")
        self.expr.editingFinished.connect(self._expr_changed)
        ctl.addWidget(self.expr)
        preset = QToolButton(); preset.setText("Presets"); preset.setPopupMode(QToolButton.InstantPopup)
        self.preset_button = preset
        m = styled_menu(QMenu(preset))
        for text, spec in (("Default: 1, 2, 5, 10, 20, 50, 100", DEFAULT_CYCLES), ("First and last", "1,-1"),
                           ("First five", "1:5"), ("Every tenth", "1,10:100000:10,-1"), ("Last five", "-5:-1"),
                           ("Every cycle", "1:100000")):
            m.addAction(text, lambda spec=spec: self.set_cycles_spec(spec))
        preset.setMenu(m)
        ctl.addWidget(preset)
        sr.addLayout(ctl)
        self.strip = CycleStrip()
        self.strip.selectionChanged.connect(self._strip_selection)
        self.strip.focusChanged.connect(self.set_focus_cycle)
        self.strip.propertiesRequested.connect(self._cycle_plot_menu)
        sr.addWidget(self.strip)
        self.cycles_panel = Panel(self.strip_row, "Cycles bar", edge="bottom")
        self.cycles_panel.toggled.connect(lambda on: self._set_panel("cycles", on))
        ul.addWidget(self.cycles_panel)
        vsplit.addWidget(upper)
        lower = QFrame(); lower.setObjectName("Panel")
        self.lower = lower
        lo = QVBoxLayout(lower); lo.setContentsMargins(8, 4, 8, 8)
        self.results = Results()
        self.gitt.resultsChanged.connect(self.results.set_gitt_results)
        self.gitt.qualityResultsChanged.connect(self.results.set_gitt_quality_results)
        self.results.gittPulseRequested.connect(self.gitt.inspect)
        self.results.gittPointEdited.connect(self.gitt.set_point)
        self.results.gittExclusionToggled.connect(self.gitt.toggle_exclusion)
        self.gitt.sqrtResultsChanged.connect(self.results.set_gitt_sqrt_results)
        self.results.gittSqrtPulseRequested.connect(self.gitt.inspect_sqrt)
        self.gitt.originRequested.connect(lambda: self.export_plot_origin(self.gitt))
        self.gitt.compositionRequested.connect(self._edit_composition)
        evolution = next(view for view in self.views if isinstance(view, EvolutionView))
        evolution.peakResultsChanged.connect(self.results.set_peak_rows)
        evolution.peakSelected.connect(self.results.show_peak)
        evolution.regionResultsChanged.connect(self.results.regions.set_rows)
        polarisation = next(view for view in self.views if isinstance(view, VoltageView))
        polarisation.polarisationResultsChanged.connect(self.results.polarisation.set_rows)
        polarisation.originRequested.connect(lambda: self.export_plot_origin(polarisation.polarisation.view))
        self.results.bar.currentChanged.connect(
            lambda index: evolution.tracking.update_results() if index == self.results.peak_tab else
            evolution.regions.update_results() if index == self.results.region_tab else
            polarisation.polarisation.update_results() if index == self.results.polarisation_tab else None)
        self.results.peaks.rowActivated.connect(lambda row: self._show_tracked_peak(evolution, row))
        self.results.peakCorrection.connect(evolution.tracking.correct)
        self.results.cycleActivated.connect(self.set_focus_cycle)
        self.results.collapsedChanged.connect(self._tables_folded)
        lo.addWidget(self.results)
        self.numerical_panel = Panel(lower, "Numerical results")
        self.results.toggle.hide()
        self.results.header.insertWidget(1, self.meta, 1)
        self.numerical_panel.toggled.connect(self.toggle_tables)
        vsplit.addWidget(self.numerical_panel)
        vsplit.setSizes([640, 220])
        vsplit.setStretchFactor(0, 3)
        wl.addWidget(vsplit, 1)
        self.centre.addWidget(work)
        self.ingest = IngestScreen()
        self.centre.addWidget(self.ingest)
        self.mapping = MappingPage()                   # 3: an unrecognised instrument's columns, to map once
        self.mapping.confirmed.connect(self._mapping_confirmed)
        self.centre.addWidget(self.mapping)
        split.addWidget(self.centre)

        self.inspector = Inspector()
        self.inspector.answersChanged.connect(self._answer)
        self.inspector.metadataRequested.connect(self.answers_to_all)
        self.inspector.defaultInfoRequested.connect(self.edit_cell_defaults)
        self.inspector.clearRestored.connect(self._clear_restored)
        self.info_panel = Panel(self.inspector, "Cell Info", edge="right")
        self.info_panel.toggled.connect(lambda on: self._set_panel("cell_info", on))
        split.addWidget(self.info_panel)
        split.setSizes([self.settings.value("panels/files_width", 250, type=int), 900,
                        self.settings.value("panels/info_width", 340, type=int)])
        split.setStretchFactor(1, 1)
        split.splitterMoved.connect(self._save_panel_sizes)
        vsplit.splitterMoved.connect(self._save_panel_sizes)
        self._tables_height = self.settings.value("panels/results_height", 220, type=int)
        vsplit.setSizes([640, self._tables_height])

        # status bar
        sb = self.statusBar()
        self.status_text = QLabel("Ready"); sb.addWidget(self.status_text, 1)
        self.busy = QProgressBar(); self.busy.setRange(0, 0); self.busy.setMaximumWidth(120); self.busy.hide()
        sb.addPermanentWidget(self.busy)
        sb.addPermanentWidget(QLabel(f"{APP_NAME} {__version__} by {__author__}"))
        self.toast = Toast(self)

        # tab order: files -> questions -> views -> cycles -> results (P12 review finding 10, review r24).
        # The inspector chains its own controls between the file list and the first view button
        # every time it is rebuilt.
        buttons = [self.view_buttons.button(k) for k in range(len(VIEW_NAMES))]
        self.inspector.set_tab_neighbours(self.files, buttons[0])
        order = [self.files, *buttons, self.expr, self.preset_button, self.strip, self.results]
        for a, b in zip(order, order[1:]):
            QWidget.setTabOrder(a, b)
        self._restyle_chrome()

    def _tool(self, text, icon_name, fn, tip):
        b = QToolButton(); b.setText(text); b.setIconSize(QSize(18, 18))
        b.setProperty("icon_name", icon_name)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if text else Qt.ToolButtonIconOnly)
        b.setToolTip(tip); b.setAccessibleName(tip.split(" (")[0]); b.clicked.connect(fn)
        return b

    def _compact_switcher(self, compact: bool, wrap: bool):
        """Keep every workspace reachable on small windows."""
        mode = compact, wrap
        if getattr(self, "_compact", None) == mode:
            return
        self._compact = mode
        buttons = self.view_buttons.buttons()
        grid = buttons[0].parentWidget().layout()
        grid.setSpacing(1 if compact else 2)
        grid.setContentsMargins(*((2, 3, 2, 3) if compact else (3, 3, 3, 3)))
        for k, button in enumerate(buttons):
            grid.removeWidget(button)
            row, column = divmod(k, 6) if wrap else (0, k)
            grid.addWidget(button, row, column)
            button.setProperty("compact", compact)
            button.style().unpolish(button)
            button.style().polish(button)
            extra = (12 if compact else 30) + (24 if button is self.figures_button else 0)
            button.setMinimumWidth(max(button.fontMetrics().horizontalAdvance(button.text()) + extra,
                                       button.minimumSizeHint().width()))

    def _restyle_chrome(self):
        """Everything in the frame whose colour is drawn rather than styled: icons and the mark."""
        t = theme.tokens()
        self.mark.setIcon(QIcon(mark_pixmap(26)))
        for b in (self.btn_open, self.btn_folder, self.btn_undo, self.btn_redo):
            b.setIcon(theme.icon(b.property("icon_name")))
        self.search.setIcon(theme.icon("search"))
        self.btn_export.setIcon(theme.icon("export", t.primary_text))
        self.btn_theme.setIcon(theme.icon("sun" if t.name == "dark" else "moon"))
        self.figures_button.setIcon(theme.icon("figure"))
        self.empty.restyle()

    # ---------------------------------------------------------------- actions and menus
    def _actions(self):
        self.all_actions = []                  # what the command palette lists
        A = self.act = {}

        def act(key, text, shortcut, fn, role=QAction.NoRole, palette=True, checkable=False):
            a = QAction(text, self)
            if isinstance(shortcut, QKeySequence.StandardKey):
                a.setShortcuts(shortcut)
            elif isinstance(shortcut, (list, tuple)):
                a.setShortcuts([QKeySequence(x) for x in shortcut])
            elif shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.setMenuRole(role)                # nothing is moved to the macOS app menu by its wording alone
            a.setCheckable(checkable)
            a.setToolTip(text)
            a.triggered.connect(fn)
            self.addAction(a)
            A[key] = a
            if palette:
                self.all_actions.append(a)
            return a

        act("new_project", "New project", QKeySequence.New, self.project.new)
        act("open_project", "Open project…", "Ctrl+Shift+P", lambda: self.project.open())
        act("save_project", "Save project", QKeySequence.Save, lambda: self.project.save())
        act("save_project_as", "Save Project As…", QKeySequence.SaveAs, lambda: self.project.save(save_as=True))
        act("close_project", "Close project", "", self.project.close)
        act("open", "Open files…", QKeySequence.Open, lambda: self.open_files())
        act("folder", "Open a folder…", "Ctrl+Shift+O", lambda: self.open_folder())
        act("cell_defaults", "Default cell information…", "", self.edit_cell_defaults)
        act("export", "Export figures and tables…", "Ctrl+E", lambda: self.export(None))
        act("close", "Close the selected file", QKeySequence.Close, lambda: self.close_record())
        act("close_all", "Close all files", "", self.close_all_records)
        act("rename_dataset", "Rename the selected dataset…", "", lambda: self._rename_dataset(self.rec))
        act("dataset_color", "Choose a color for the selected dataset…", "", lambda: self._choose_dataset_color(self.rec))
        act("quit", "Exit" if platform_support.IS_WINDOWS else f"Quit {APP_NAME}", QKeySequence.Quit,
            lambda: self.close(), role=QAction.QuitRole, palette=False)
        undo = self.undo.createUndoAction(self, "Undo")
        undo.setShortcuts(QKeySequence.Undo); undo.setMenuRole(QAction.NoRole)
        redo = self.undo.createRedoAction(self, "Redo")
        redo.setShortcuts(QKeySequence.Redo); redo.setMenuRole(QAction.NoRole)
        for key, a in (("undo", undo), ("redo", redo)):
            self.addAction(a); A[key] = a; self.all_actions.append(a)
        act("copy", "Copy the selected table rows", "", lambda: self.results.currentWidget().copy()
            if hasattr(self.results.currentWidget(), "copy") else None)
        act("all", "Apply metadata to all datasets…", "", lambda: self.answers_to_all())
        act("next_q", "Answer the next question", "Ctrl+Return", lambda: self._pill_clicked())
        act("again", "Analyse again", ["F5", "Ctrl+R"], lambda: self.request_analysis(self.rec) if self.rec else None)
        act("search", "Search actions…", "Ctrl+K", lambda: self.show_palette())
        for k, n in enumerate(VIEW_NAMES):
            shortcut = f"Ctrl+{k + 1}" if k < 9 else ("Ctrl+0" if k == 9 else "Ctrl+Alt+G" if n == "GITT" else "Ctrl+Alt+C")
            act(f"view{k}", f"Show {n}", shortcut, lambda _=False, k=k: self.show_view(k))
        act("detach", "Open in Separate Window", "", lambda: self.open_plot_window())
        act("focus_plot", "Focus Plot", "Ctrl+Shift+J", self._focus_plot, checkable=True)
        act("menu_bar", "Show menu bar", "Ctrl+Shift+M", self._set_menu_bar, checkable=True)
        for panel, title in self.PLOT_PANELS.items():
            act(f"panel_{panel}", title, "", lambda on, p=panel: self._set_panel(p, on), checkable=True)
        act("fit", "Fit the data in view", "A", lambda: self.fit_view())
        act("end_interaction", "Exit plot interaction", "Esc", self._exit_plot_mode, palette=False)
        act("plot_origin", "Export plot to Origin…", "", lambda: self.export_plot_origin())
        act("tables", "Show the tables", "Ctrl+J", lambda on: self.toggle_tables(on), checkable=True)
        A["tables"].setChecked(True)
        act("prev", "Previous cycle", "[", lambda: self.step_focus(-1))
        act("next", "Next cycle", "]", lambda: self.step_focus(1))
        self._cycle_keys = []
        for k, (text, spec) in enumerate((("Cycles: default selection", DEFAULT_CYCLES), ("Cycles: first and last", "1,-1"),
                                          ("Cycles: every tenth", "1,10:100000:10,-1"), ("Cycles: every cycle", "1:100000"))):
            act(f"cycles{k}", text, "", lambda _=False, s=spec: self.set_cycles_spec(s))
            self._cycle_keys.append(f"cycles{k}")
        act("theme", "Switch light or dark theme", "Ctrl+Shift+L", lambda: self.toggle_theme())
        act("fullscreen", "Full screen", QKeySequence.FullScreen, lambda on: self.set_full_screen(on), checkable=True)
        self.motion_group = QActionGroup(self)
        for mode, text in (("full", "Full motion"), ("reduced", "Reduced motion: fades only"), ("off", "No motion")):
            a = act(f"motion_{mode}", text, "", lambda _=False, m=mode: self.set_motion(m), checkable=True)
            self.motion_group.addAction(a)
        A[f"motion_{Motion.mode}"].setChecked(True)
        act("intro", "Play the launch sequence", "", lambda on: self.settings.setValue("intro", "on" if on else "off"),
            checkable=True)
        A["intro"].setChecked(self.settings.value("intro", "on") != "off")
        guide_keys = [s.toString() for s in QKeySequence.keyBindings(QKeySequence.HelpContents)]
        act("guide", "Guide", list(dict.fromkeys(guide_keys + ["F1"])), lambda: self.guide())
        act("demo", "Open the demonstration file", "", lambda: self.open_demo())
        act("methods", "How the numbers are calculated…", "", lambda: self.methods_help())
        act("cite", "Cite Cyclara…", "", lambda: self.cite())
        act("check", "Check this installation…", "", lambda: self.self_check())
        act("origin_setup", "Set up the Origin link…", "", lambda: self.origin_setup())
        act("issues", "Report a problem…", "", lambda: QDesktopServices.openUrl(QUrl(ISSUES)))
        act("errors", "Show the error log", "", lambda: self.show_error_log())
        act("about", f"About {APP_NAME}", "", lambda: self.about(), role=QAction.AboutRole)

    def _menus(self):
        A, mb = self.act, self.menubar
        f = styled_menu(mb.addMenu("&File"))
        self.project.add_menus(f, styled_menu(mb.addMenu("&Project")), A)
        f.addActions([A["open"], A["folder"], A["cell_defaults"]])
        self.recent_menu = styled_menu(f.addMenu("Open recent"))
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        f.addSeparator(); f.addAction(A["export"])
        f.addSeparator(); f.addActions([A["rename_dataset"], A["dataset_color"], A["close"], A["close_all"]])
        f.addSeparator(); f.addAction(A["quit"])
        e = styled_menu(mb.addMenu("&Edit"))
        e.addActions([A["undo"], A["redo"]]); e.addSeparator()
        e.addActions([A["copy"], A["all"]]); e.addSeparator()
        e.addActions([A["next_q"], A["again"]]); e.addSeparator()
        e.addAction(A["search"])
        v = styled_menu(mb.addMenu("&View"))
        v.addActions([A[f"view{k}"] for k in range(len(VIEW_NAMES))]); v.addSeparator()
        v.addActions([A["fit"], A["prev"], A["next"], A["tables"], A["detach"], A["focus_plot"]])
        panels = styled_menu(v.addMenu("Plot panels"))
        panel_actions = [A[f"panel_{name}"] for name in self.PLOT_PANELS]
        panels.addActions(panel_actions)
        quick_panels = styled_menu(QMenu(self.panel_button))
        quick_panels.addActions([A["focus_plot"], A["detach"]])
        quick_panels.addAction(A["plot_origin"])
        quick_panels.addSeparator()
        quick_panels.addActions(panel_actions)
        self.panel_button.setMenu(quick_panels)
        v.addAction(A["menu_bar"])
        compact_menu = styled_menu(QMenu(self.menu_button))
        compact_menu.aboutToShow.connect(lambda: self._populate_compact_menu(compact_menu))
        self.menu_button.setMenu(compact_menu)
        self._set_menu_bar(self.settings.value("panels/menu_bar", True, type=bool))
        cm = styled_menu(v.addMenu("Cycles")); cm.addActions([A[k] for k in self._cycle_keys])
        v.addSeparator()
        v.addActions([A["theme"], A["fullscreen"]])
        mm = styled_menu(v.addMenu("Motion"))
        mm.addActions([A["motion_full"], A["motion_reduced"], A["motion_off"]]); mm.addSeparator()
        mm.addAction(A["intro"])
        h = styled_menu(mb.addMenu("&Help"))
        h.addActions([A["guide"], A["demo"], A["methods"], A["cite"]]); h.addSeparator()
        h.addActions([A["check"], A["origin_setup"], A["issues"], A["errors"]]); h.addSeparator()
        h.addAction(A["about"])

    def _fill_recent(self):
        m = self.recent_menu
        m.clear()
        paths = [p for p in self._recent() if Path(p).exists()]
        for p in paths[:10]:
            a = m.addAction(Path(p).name, lambda p=p: self.open_paths([Path(p)]))
            a.setToolTip(p)
        if not paths:
            m.addAction("No recent files").setEnabled(False)
        else:
            m.addSeparator()
            m.addAction("Clear the list", lambda: (self.settings.setValue("recent", "[]"), self.empty.set_recent([])))

    def set_motion(self, mode):
        Motion.mode = mode
        self.settings.setValue("motion", mode)
        self.act[f"motion_{mode}"].setChecked(True)
        self._status({"full": "Full motion", "reduced": "Reduced motion: fades only", "off": "No motion"}[mode])

    def set_full_screen(self, on):
        self.showFullScreen() if on else self.showNormal()

    def about(self):
        AboutDialog(self).exec()

    def show_error_log(self):
        """The window's own error log, or the launch log a windowed Cyclara keeps (Cyclara.exe, pythonw,
        an .app bundle): whichever exists, the launch log first because start-up trouble lands there."""
        for path in (platform_support.log_path(), ERROR_LOG):
            if path.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
                return
        self._status("No error has been logged")

    def origin_setup(self):
        if getattr(self, "_origin_setup", None) is None or not self._origin_setup.isVisible():
            self._origin_setup = OriginSetup(self)
            self._origin_setup.show()
            self._origin_setup.start()
        else:
            self._origin_setup.raise_()

    def self_check(self):
        if getattr(self, "_check", None) is None or not self._check.isVisible():
            self._check = SelfCheck(self)
            self._check.show()
            self._check.start()
        else:
            self._check.raise_()

    def methods_context(self) -> methods_text.Context:
        """The open file's settings and run, for the methods window and the methods paragraph."""
        rec = self.rec
        if rec is None or rec.loaded is None:
            return methods_text.Context()
        run = rec.run
        s = rec.run_settings if (run is not None and rec.run_settings is not None) else rec.effective_settings()
        # rec.profile holds the profile's name (meta["profile"]); reading .name from it gave None, so the methods
        # window never named the profile a file was read with
        prof = rec.profile if isinstance(rec.profile, str) else getattr(rec.profile, "name", None)
        return methods_text.Context(
            settings=s, run=run, dqde_mv=run.dqde_mv if run is not None else rec.differential.bin_mV,
            dqde_units=self.studio.dq.currentData() if hasattr(self.studio, "dq") else "au",
            file_name=rec.path.name, profile_name=prof,
            mass_warnings=tuple(run.warnings) if run is not None else ())

    def methods_help(self, topic: str | None = None):
        if getattr(self, "_methods", None) is None or not self._methods.isVisible():
            self._methods = MethodsDialog(self, self.methods_context())
            self._methods.show()
        else:
            self._methods.set_context(self.methods_context())
            self._methods.raise_()
        if topic:
            self._methods.select(topic)

    def _refresh_methods(self):
        d = getattr(self, "_methods", None)
        if d is not None and d.isVisible():
            d.set_context(self.methods_context())

    def cite(self):
        if getattr(self, "_cite", None) is None or not self._cite.isVisible():
            self._cite = CiteDialog(self)
            self._cite.show()
        else:
            self._cite.raise_()

    def open_demo(self):
        if DEMO_FILE.exists():
            self.open_paths([DEMO_FILE])
        else:
            self._status("The demonstration file is not part of this installation")

    # ---------------------------------------------------------------- the launch sequence
    def play_intro(self):
        """The launch sequence, drawn over the window. Any click or key cuts it short."""
        if Motion.mode == "off" or self._intro is not None:
            return
        self._intro = Ignition(self, __version__)
        self._intro.setGeometry(self.rect())
        self._intro.finished.connect(self._intro_done)
        self._intro.start()

    def _intro_done(self):
        self._intro = None
        self.files.setFocus(Qt.OtherFocusReason)

    # ---------------------------------------------------------------- dropping files
    # Drops are handled for the whole window at the window level, before any child sees them: a
    # plot under the cursor would otherwise take the drop and refuse it. The drop is always
    # accepted as a copy, never as a move, so the file manager can never delete the source.
    @staticmethod
    def _dropped_paths(mime):
        return [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()] if mime.hasUrls() else []

    def _drop_text(self, paths):
        files = self.expand(paths)
        if not files:
            return "Nothing here can be read: drop .mpr or .mpt files, or a folder that holds them"
        if len(paths) == 1 and paths[0].is_dir():
            return f"Release to open {len(files)} file{'s' if len(files) != 1 else ''} from {paths[0].name}"
        return f"Release to open {files[0].name}" if len(files) == 1 else f"Release to open {len(files)} files"

    @staticmethod
    def _as_copy(e):
        if e.possibleActions() & Qt.CopyAction:
            e.setDropAction(Qt.CopyAction)
            e.accept()
            return True
        e.ignore()
        return False

    def _drag_enter(self, e):
        paths = self._dropped_paths(e.mimeData())
        if not paths:
            return False
        self._drop_ok = self._as_copy(e)
        if self._drop_ok:
            self.drop.present(self._drop_text(paths))
        return True

    def _drag_move(self, e):
        if not self._dropped_paths(e.mimeData()):
            return False
        self._as_copy(e) if self._drop_ok else e.ignore()
        return True

    def _drag_leave(self):
        self.drop.dismiss()
        return True

    def _drop(self, e):
        paths = self._dropped_paths(e.mimeData())
        self.drop.dismiss()
        if not paths:
            return False
        if self._as_copy(e):
            QTimer.singleShot(0, lambda: self.open_paths(paths))     # let the file manager return first
        return True

    def eventFilter(self, obj, e):
        if obj is self._drop_window:
            t = e.type()
            if t == QEvent.DragEnter:
                return self._drag_enter(e)
            if t == QEvent.DragMove:
                return self._drag_move(e)
            if t == QEvent.DragLeave:
                return self._drag_leave()
            if t == QEvent.Drop:
                return self._drop(e)
        return super().eventFilter(obj, e)

    def showEvent(self, e):
        super().showEvent(e)
        h = self.windowHandle()
        if h is not None and h is not self._drop_window:
            h.installEventFilter(self)
            self._drop_window = h

    def dragEnterEvent(self, e):           # used only if the window-level filter is not installed
        if not self._drag_enter(e):
            e.ignore()

    def dragMoveEvent(self, e):
        if not self._drag_move(e):
            e.ignore()

    def dragLeaveEvent(self, e):
        self._drag_leave()

    def dropEvent(self, e):
        if not self._drop(e):
            e.ignore()

    # ---------------------------------------------------------------- opening
    def open_files(self):
        start = self.settings.value("last_dir", str(Path.home()))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open cycling files", start,
            "Cycling files (*.mpr *.mpt *.cex *.csv *.txt *.tsv *.dat *.xlsx *.xlsm);;EC-Lab files (*.mpr *.mpt);;"
            "LANHE files (*.cex);;Other cyclers' exports (*.csv *.txt *.tsv *.dat *.xlsx *.xlsm);;Cyclara project (*.cyclara);;All files (*)")
        if paths:
            self.open_paths([Path(p) for p in paths])

    def open_folder(self):
        start = self.settings.value("last_dir", str(Path.home()))
        d = QFileDialog.getExistingDirectory(self, "Open an experiment folder", start)
        if d:
            self.open_paths([Path(d)])

    @staticmethod
    def expand(paths: list[Path], skipped: list | None = None) -> list[Path]:
        """Folders open every measurement in them. A text export of a run whose .mpr is in the same
        folder is skipped in favour of the .mpr (U01 interaction rules), and `skipped` says which.

        An export is recognised by its name (the .mpr's name with .mpt) or, for any other name that
        starts the same way, by its header naming the .mpr it was saved from. A shared prefix alone
        is not enough: cell1.mpr does not hide cell10.mpt (review finding r19)."""
        out = []
        for p in paths:
            if p.is_dir():
                try:
                    entries = sorted(p.iterdir())
                except OSError:
                    continue
                mpr = [m for m in entries if m.suffix.lower() == ".mpr" and m.is_file()]
                names = {m.name.lower(): m for m in mpr}
                stems = {m.stem.lower(): m for m in mpr}
                out += mpr
                for t in (e for e in entries if e.suffix.lower() in DATA_SUFFIXES and e.suffix.lower() != ".mpr"
                          and e.is_file()):
                    src = stems.get(t.stem.lower()) if t.suffix.lower() == ".mpt" else None
                    if src is None and t.suffix.lower() == ".mpt" and any(t.stem.lower().startswith(st) for st in stems):
                        try:
                            named = exported_from(_raw_header(t))
                        except OSError:
                            named = None
                        src = names.get(named.lower()) if named else None
                    if src is not None:
                        if skipped is not None:
                            skipped.append(f"{t.name} is the text export of {src.name}, which is opened instead")
                        continue
                    if t.suffix.lower() in (".txt", ".csv", ".tsv", ".dat") and not (is_eclab(t) or looks_tabular(t)):
                        if skipped is not None:
                            skipped.append(f"{t.name} holds no table of measurements")
                        continue                            # a notes file or a log, not a measurement
                    out.append(t)
            elif p.suffix.lower() in DATA_SUFFIXES:
                out.append(p)
        return out

    def _nothing_to_open(self, raw: list[Path]):
        """Say why nothing was opened, instead of doing nothing (review finding r25)."""
        dirs = [p for p in raw if p.is_dir()]
        exts = sorted({p.suffix.lower() or "(no extension)" for p in raw if p.is_file()})
        has_mps = ".mps" in exts or any(any(d.glob("*.mps")) for d in dirs)
        if has_mps:
            msg = "An .mps file holds a protocol's settings, not measurements: open the run's .mpr or .mpt file."
        elif dirs and not exts:
            msg = f"There is no measurement file in {dirs[0].name} (.mpr, .mpt, .cex, .csv, .txt or .xlsx)."
        elif exts:
            msg = (f"{', '.join(exts)} files are not read: open an EC-Lab .mpr or .mpt, a LANHE .cex, another cycler's .csv, "
                   ".txt or .xlsx export, or a folder holding them.")
        else:
            msg = "Nothing to open."
        self.toast.show_message(msg)
        self._status(msg)

    def _cell_defaults(self):
        return {key: self.settings.value(f"cell_defaults/{key}", blank)
                for key, blank in (("charge", None), ("configuration", None), ("reference", ""))}

    def edit_cell_defaults(self):
        if (values := cell_defaults_dialog(self, self._cell_defaults())) is not None:
            for key, value in values.items():
                if value:
                    self.settings.setValue(f"cell_defaults/{key}", value)
                else:
                    self.settings.remove(f"cell_defaults/{key}")

    def open_paths(self, paths):
        paths = [Path(path) for path in paths]
        projects = [path for path in paths if path.suffix.lower() == ".cyclara"]
        if projects:
            if len(paths) == 1:
                self.project.open(projects[0])
            else:
                self._status("Open one project at a time. Add measurements after it opens.")
            return
        raw = [Path(p) for p in paths]
        skipped = []
        paths = self.expand(raw, skipped)
        for msg in skipped:
            self.results.activity.log(f"Skipped {msg}")
        opened = {r.path.resolve(): r for r in self.records}
        seen = set(opened)
        new = []
        for path in paths:
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                new.append(path)
        if not new:
            if paths:
                self._refresh_files(select=opened[paths[0].resolve()])
                self._status("Already open")
            else:
                self._nothing_to_open(raw)
            return
        if skipped:
            self._status(f"Skipped {len(skipped)} text export{'s' if len(skipped) != 1 else ''} of .mpr files "
                         "opened instead; the Activity tab lists them")
        self.settings.setValue("last_dir", str(new[0].parent))
        recs = []
        defaults = self._cell_defaults()
        for p in new:
            rec = Record(p, answers=Answers(**defaults), default_color=DATASET_COLORS[self._next_color % len(DATASET_COLORS)],
                         update_source=p.resolve(), differential=DifferentialSettings(method="qv", points=100, tolerance_mV=.1),
                         cleaning_auto_exclude=True, cleaning_auto_pending=True)
            self._next_color += 1
            self.records.append(rec)
            recs.append(rec)
            self.results.activity.log(f"Opening {p.name}")
            worker.start(worker.Job(rec, worker.in_process, workflow.open_file, p, progress=True),
                         done=self._opened, failed=self._open_failed, progress=self._reading_progress)
        self._remember_recent(new)
        first = recs[0]
        self._ingesting = first
        self.ingest.begin(first, f"Reading {first.path.name}", self._opening_line(first.path))
        self._refresh_files(select=first)
        self._busy(True, f"Reading {first.path.name}…")

    @staticmethod
    def _opening_line(path):
        try:
            size = _size_text(path.stat().st_size)
        except OSError:
            size = ""
        suffix = path.suffix.lower()
        kind = ("EC-Lab binary file" if suffix == ".mpr" else "workbook" if suffix in (".xlsx", ".xlsm", ".xls")
                else "text export")
        return f"Opening the {kind}, {size}" if size else f"Opening the {kind}"

    def _opened(self, rec, loaded):
        if rec not in self.records:
            return
        rec.loaded = loaded
        tab = loaded.tab
        if loaded.proposal is not None:                 # no profile recognises the file: map its columns first
            rec.proposal = loaded.proposal
            rec.profile = None
            self.results.activity.log(f"{rec.path.name}: no profile recognises its columns; mapping them is the next step")
            if self._ingesting is rec:
                prop = loaded.proposal
                rows = f"{prop.measured.get('rows', 0):,}".replace(",", "\u2009")
                self.ingest.step(f"A {prop.layout.kind} table with {len(prop.headers)} columns and {rows} rows")
                self.ingest.step("No profile recognises these columns: the next screen asks what the file cannot say",
                                 "note")
                self._ingest_finish(rec)
            self._refresh_files()
            if rec is self.rec:
                self._show_record()
            self._sync_busy()
            return
        rec.proposal = None
        if loaded.meta.get("profile"):
            # Profile imports have already put current on a charge-positive convention.
            rec.answers.charge = None
            rec.profile = loaded.meta.get("profile")
            if self._ingesting is rec:
                self.ingest.step(f"Read with the {loaded.meta['instrument']} profile "
                                 f"({loaded.meta['profile']})")
        if self._ingesting is rec:
            n = f"{tab.n:,}".replace(",", " ")
            self.ingest.step(f"{n} rows and {len(tab.columns)} columns read")
            pot, cur = tab.labels.get("potential"), tab.labels.get("current")
            if pot and cur:
                self.ingest.step(f"Potential from {pot}, current from {cur}")
            m = loaded.declared_mass_mg
            if m and m <= EC_LAB_DEFAULT_MASS_MG:          # the empty-field default is never offered (review r28)
                self.ingest.step(f"The header gives {m:g} mg, EC-Lab's default for an empty mass field: not offered",
                                 "note")
            elif m:
                self.ingest.step(f"The header states {m:g} mg of active material: offered, not applied", "note")
        self.results.activity.log(f"Read {rec.path.name}: {tab.n:,} rows, {tab.format}")
        if loaded.mps_mass is not None and rec.answers.mass_mg is None and not rec.answers.no_mass:
            mass, source = loaded.mps_mass
            if mass > EC_LAB_DEFAULT_MASS_MG:
                rec.answers.mass_mg, rec.answers.mass_mps_source = mass, source
        restored = self._restore_answers(rec)
        if rec.answers.mass_mps_source and rec.answers.mass_mg is not None and not rec.answers.no_mass:
            message = f"Detected {rec.answers.mass_mg:g} mg of active material from {rec.answers.mass_mps_source}"
            self.results.activity.log(f"{rec.path.name}: {message}")
            if self._ingesting is rec:
                self.ingest.step(message, "note")
        if not restored and loaded.meta.get("profile") and rec.answers.charge is None:
            # the profile settled the direction (the step types named it, or the sign convention was declared
            # with evidence) and the reader made the current charge-positive: that answer is given, not guessed,
            # and it stays one undoable step with its source shown in the inspector
            rep_ = loaded.meta.get("import_report", {})
            how = ("the file's step types name the direction" if rep_.get("current_sign_declared") in ("unsigned", "detect")
                   or rep_.get("direction_from_step_types")
                   else f"the {loaded.meta['profile']} profile declares positive current as charge")
            self.results.activity.log(f"{rec.path.name}: current direction answered from the import: {how}")
            if self._ingesting is rec:
                self.ingest.step(f"Charging direction known: {how}")
            self.undo.push(AnswerCommand(self, rec, {"charge": "ox"}, "Current direction from the import"))
            restored = True                       # the command's redo started the analysis
        if self._ingesting is rec:
            self.ingest.step("Segmenting charge and discharge branches")
        if not restored:
            self.request_analysis(rec)
        self._refresh_files()
        if rec is self.rec:
            self._show_record()

    @staticmethod
    def _source_answers_key(rec):
        path_digest = hashlib.sha256(os.fsencode(os.path.normcase(rec.path.resolve()))).hexdigest()
        return f"source-answers/{rec.source_fingerprint}/{path_digest}"

    def _restore_answers(self, rec) -> bool:
        """Answers given for these exact bytes in an earlier session come back as one undo step."""
        saved = self.settings.value(self._source_answers_key(rec))
        if not saved:
            self.settings.beginGroup(f"source-answers/{rec.source_fingerprint}")
            has_path_answers = bool(self.settings.childKeys())
            self.settings.endGroup()
            if not has_path_answers and not any(other is not rec and other.source_fingerprint == rec.source_fingerprint
                                               for other in self.records):
                saved = self.settings.value(f"answers/{rec.source_fingerprint}")
        if not saved:
            return False
        try:
            answers = Answers.from_dict(json.loads(saved))
        except Exception:
            return False
        # Explicit saved answers take precedence. Fill gaps from this import.
        current = rec.answers
        if answers.charge is None:
            answers.charge = "ox" if rec.profile else current.charge
        if answers.configuration is None:
            answers.configuration = current.configuration
        if answers.configuration == "half" and not answers.reference:
            answers.reference = current.reference
        if answers.mass_mg is None and not answers.no_mass:
            answers.mass_mg, answers.mass_mps_source = current.mass_mg, current.mass_mps_source
        diff = {k: v for k, v in answers.to_dict().items() if getattr(rec.answers, k) != v}
        if not diff:
            return False
        self.results.activity.log(f"{rec.path.name}: answers from your last session with these exact bytes restored")
        if self._ingesting is rec:
            self.ingest.step("Your answers from the last session with this exact file restored", "note")
        self.undo.push(AnswerCommand(self, rec, diff, "Restore the answers from your last session", restore=True))
        self._status(f"Answers from your last session with this file were restored; {sc(QKeySequence.Undo)} "
                     "clears them")
        return True

    def _mapping_confirmed(self, rec, loaded, profile, save_name, instrument):
        """The import review step passed its check: open the file with that mapping, and remember the
        instrument when asked, so the next file with these columns opens without questions."""
        if rec not in self.records or not rec.needs_mapping:
            return
        if save_name:
            from ..readers import Registry
            try:
                path = Registry(workflow.profiles_dir()).save(profile, list(rec.proposal.headers), rec.path.name)
                self.results.activity.log(f"Profile {profile.name} saved to {path}: files with these column names "
                                          "open without questions from now on")
                self._status(f"Remembered {instrument}: saved as {path.name}")
            except OSError as exc:
                self._status(f"The profile could not be saved: {exc}")
        rec.proposal = None
        self.results.activity.log(f"{rec.path.name}: mapped as {instrument} ({profile.name}); "
                                  f"evidence: {profile.conventions.evidence}")
        self._opened(rec, loaded)

    def _open_failed(self, rec, msg, tb):
        if rec not in self.records:
            return
        rec.error = msg
        self.results.activity.log(f"Could not read {rec.path.name}: {msg}")
        self._log_error(tb)
        if self._ingesting is rec:
            self.ingest.step(f"Could not read the file: {msg}", "error")
            self._ingest_finish(rec)
        self._refresh_files()
        if rec is self.rec:
            self._show_record()
        self._sync_busy()

    # ---------------------------------------------------------------- the reading screen
    def _ingest_finish(self, rec):
        self.ingest.finish()
        QTimer.singleShot(Motion.ms(650), lambda: self._ingest_done(rec))

    def _ingest_done(self, rec):
        if self._ingesting is not rec:
            return
        self._ingesting = None
        if self.stack.currentWidget() is self.comparison or self.studio.comparison is not None:
            return
        if self.rec is rec and rec.needs_mapping:
            self.centre.fade_to(3)                 # the import review step, for a file no profile recognises
            return
        if self.rec is rec:
            self.centre.fade_to(1)
            self._feed_strip(rec, grow=True)       # the bars rise once, now that they can be seen
            w = self.stack.currentWidget()
            if hasattr(w, "reveal"):
                w.reveal()                          # and the curves trace in, once

    # ---------------------------------------------------------------- analysis
    def request_analysis(self, rec):
        if rec not in self.records or rec.loaded is None or rec.loaded.tab is None:
            return
        self._analysis_sequence += 1
        rec._analysis_revision = self._analysis_sequence
        if not rec.analysing:
            self._start_analysis(rec)

    def set_differential_settings(self, dataset_id: str, settings: DifferentialSettings):
        """Set per-dataset differential inputs using the existing analysis workflow."""
        rec = self.record_by_id(dataset_id)
        if rec is not None and settings != rec.differential:
            if rec.automatic_cleaning_enabled and settings.tolerance_mV != rec.differential.tolerance_mV:
                self.cleaning.recheck_automatic(rec, settings)
            rec.differential = settings
            self.request_analysis(rec)
            if rec is self.rec:
                self._show_record()

    def _cleaning_changed(self):
        self.project.enabled = True
        self.project.changed()
        self._update_chrome()

    def _apply_cleaning(self, rec):
        if rec not in self.records:
            return
        old_mask, old_interpolation = rec.voltage_exclusions, rec.analysis_interpolation()
        rec.voltage_exclusions = rec.draft_voltage_exclusions
        rec.automatic_voltage_exclusions = rec.draft_automatic_voltage_exclusions
        if rec.voltage_exclusions != old_mask or rec.analysis_interpolation() != old_interpolation:
            self.request_analysis(rec)
        self._cleaning_changed()
        if rec is self.rec:
            self._show_record()

    def _start_analysis(self, rec):
        revision = rec._analysis_revision
        rec._analysis_job = revision
        rec.analysing = True
        rec.analysis_error = None
        if rec is self.rec:
            self._busy(True, f"Analysing {rec.path.name}…")
        else:
            self._sync_busy()
        worker.start(worker.Job((rec.dataset_id, revision), workflow.analyse_file, rec.loaded,
                                rec.effective_settings(), dqde_mv=rec.differential.bin_mV,
                                excluded_voltage_rows=rec.voltage_exclusions,
                                interpolation=rec.analysis_interpolation(), previous_run=rec.run),
                     done=self._analysed, failed=self._analysis_failed)
        self._refresh_files()

    def _finish_analysis_job(self, token):
        dataset_id, revision = token
        rec = self.record_by_id(dataset_id)
        if rec is None or revision != rec._analysis_job:
            return None
        rec._analysis_job = None
        rec.analysing = False
        if revision != rec._analysis_revision:
            self._start_analysis(rec)
            return None
        return rec

    def _analysed(self, token, run):
        rec = self._finish_analysis_job(token)
        if rec is None:
            return
        first = rec.run is None
        rec.run, rec.run_settings = run, replace(run.settings)
        self.cleaning.initialize_automatic(rec)
        selected = rec.selected_cycles()
        run.selected = selected
        if rec.focus_cycle not in rec.available_cycles():
            rec.focus_cycle = selected[0] if selected else None
        if first and self._ingesting is rec:
            self._tell_segmentation(rec)
        self._sync_busy()
        self._refresh_files()
        if rec is self.rec:
            self._show_record()

    def _reading_progress(self, rec, msg):
        """The reader's progress on a large file from another cycler: the reading screen's current line is
        rewritten, and the status bar says the same (both on the GUI thread; the signal crosses the thread)."""
        if rec in self.records and rec.loaded is None and not rec.error:
            if self._ingesting is rec:
                self.ingest.progress(msg)
            if self.rec is rec:
                self._status(f"{msg}: {rec.path.name}")

    def _tell_segmentation(self, rec):
        seg, sm = rec.run.seg, rec.run.an.summary
        nb = len(seg.branches)
        self.ingest.step(f"{nb} branch{'es' if nb != 1 else ''} segmented")
        if seg.pairs:
            inc = sum(1 for c in rec.run.an.cycles if not c.complete)
            tail = f", {inc} incomplete" if inc else ""
            self.ingest.step(f"{sm.complete_cycles} complete cycle{'s' if sm.complete_cycles != 1 else ''} paired{tail}")
        else:
            self.ingest.step("Cycles wait for the charging direction: the first question", "note")
        self._ingest_finish(rec)

    def _analysis_failed(self, token, msg, tb):
        rec = self._finish_analysis_job(token)
        if rec is None:
            return
        rec.analysis_error = msg
        self.results.activity.log(f"Analysis of {rec.path.name} failed: {msg}")
        self._log_error(tb)
        if self._ingesting is rec:
            self.ingest.step(f"Analysis failed: {msg}", "error")
            self._ingest_finish(rec)
        self._sync_busy()
        self._refresh_files()
        if rec is self.rec:
            self._show_record()

    # ---------------------------------------------------------------- answers
    def _answer(self, new: dict):
        if self.rec is None:
            return
        if new := self._allowed_answers(self.rec, new):
            self.undo.push(AnswerCommand(self, self.rec, new))

    def _allowed_answers(self, rec, values):
        fixed = {key for key in ("charge", "cycle_order") if key in values and values[key] != getattr(rec.answers, key)}
        if fixed and rec.loaded and rec.loaded.compact_seg is not None:
            self._status("Current direction and cycle order are fixed for a dataset with cycles removed.")
            if rec is self.rec:
                self.inspector.show_record(rec, rec.focus_cycle)
            return {key: value for key, value in values.items() if key not in fixed}
        return values

    def _clear_restored(self):
        rec = self.rec
        if rec is None:
            return
        rec.restored = False
        diff = {k: v for k, v in Answers().to_dict().items() if getattr(rec.answers, k) != v}
        if diff:
            self.undo.push(AnswerCommand(self, rec, diff, "Clear the restored answers"))
        else:
            self._show_record()

    def _bring_forward(self, rec):
        """Show the file an undo or redo acts on, so no change is made out of sight."""
        if rec in self.records and rec is not self.rec:
            self._refresh_files(select=rec)
            self.toast.show_message(f"Undo and redo act on the file each answer was given for: now showing "
                                    f"{rec.path.name}.")

    def _apply_answers(self, rec, values, undo=False):
        if rec not in self.records:
            self._status("That file was closed; the step was dropped")
            return
        if not (values := self._allowed_answers(rec, values)):
            return
        for k, v in values.items():
            setattr(rec.answers, k, v)
        txt = ", ".join(f"{k.replace('_', ' ')} = {v if v not in (None, '') else 'not given'}" for k, v in values.items())
        self.results.activity.log(f"{rec.path.name}: {'undo, ' if undo else ''}{txt}")
        if rec.source_fingerprint and not self.project.enabled:
            answers = json.dumps(rec.answers.to_dict())
            self.settings.setValue(self._source_answers_key(rec), answers)
            self.settings.setValue(f"answers/{rec.source_fingerprint}", answers)
        engine_keys = {"charge", "configuration", "reference", "mass_mg", "no_mass", "area_cm2", "molar_mass_g_mol",
                       "electrons", "reference_cycle", "cycle_order", "use_instrument_dq"}
        if engine_keys & set(values):
            self.request_analysis(rec)
        if rec is self.rec:
            self._show_record(keep_view=True)
        self._refresh_files()

    def answers_to_all(self, field=None):
        source = self.rec
        if source is None:
            return
        targets = [rec for rec in self.records if rec is not source and rec.loaded is not None]
        if not targets:
            self._status("Open another dataset to share metadata.")
            return
        selection = ([field], {rec.dataset_id for rec in targets}) if field else metadata_checklist(self, source, targets)
        if selection is None:
            return
        fields, selected = selection
        values = {key: val for item in fields for key, val in metadata_values(source.answers, item).items()}
        updates = []
        skipped = 0
        for rec in targets:
            if rec.dataset_id not in selected or rec not in self.records:
                continue
            include_reference = rec.answers.configuration == "half"
            skipped += int("reference" in values and not include_reference)
            diff = {key: val for key, val in values.items() if getattr(rec.answers, key) != val
                    and (key != "reference" or include_reference)}
            if diff:
                updates.append((rec, diff))
        if updates:
            self.undo.beginMacro("Apply selected metadata")
            for rec, diff in updates:
                self.undo.push(AnswerCommand(self, rec, diff))
            self.undo.endMacro()
        count = len(updates)
        message = f"Metadata updated for {count} dataset{'s' if count != 1 else ''}."
        if skipped:
            message += f" Reference applies to half-cells. Skipped for {skipped}."
        self._status(message)

    def open_records(self) -> tuple[Record, ...]:
        """Snapshot the open-record order. Borrow the records for read-only use."""
        return tuple(self.records)

    def record_by_id(self, dataset_id: str) -> Record | None:
        return next((rec for rec in self.records if rec.dataset_id == dataset_id), None)

    # ---------------------------------------------------------------- showing
    def _refresh_files(self, select=None):
        cur = select or self.rec
        self.files.blockSignals(True)
        self.files.clear()
        t = theme.tokens()
        for r in self.records:
            it = QListWidgetItem(f"{r.label}\n{r.state}")
            it.setToolTip(str(r.path))
            col = {"ready to export": t.ok, "could not be read": t.error, "analysis failed": t.error}.get(r.state)
            icon = "check" if r.state == "ready to export" else ("cross" if col == t.error else "file")
            it.setIcon(theme.icon(icon, col or t.muted))
            if r.color:
                swatch = QPixmap(9, 9)
                swatch.fill(QColor(r.color))
                it.setIcon(QIcon(swatch))
            it.setSizeHint(QSize(180, 46))
            self.files.addItem(it)
        if cur in self.records:
            self.files.setCurrentRow(self.records.index(cur))
        self.files.blockSignals(False)
        self.inspector.set_metadata_targets(any(rec is not cur and rec.loaded is not None for rec in self.records))
        if select is not None:
            self._file_selected(self.records.index(select))
        self._update_chrome()
        self.comparison.refresh(self.stack.currentWidget() is self.comparison or self.studio.comparison is not None)
        self._refresh_plot_windows()
        if (self.studio.comparison is not None and not self.studio.follow_comparison
                and self.project.active_figure is None):
            from .comparison import collect
            settings = self.studio.comparison_settings
            self.studio.show_comparison(collect(self.records, settings), settings, follow=False)
        self.project.refresh_figure()
        self.project.changed()

    def _file_selected(self, row):
        if row < 0 or row >= len(self.records):
            return
        if self.records[row] is not self.rec:
            if not self.project.opening_figure:
                self.project.leave_figure()
            self.rec = self.records[row]
            self._show_record()
            self.project.changed()

    def _populate_compact_menu(self, menu):
        menu.clear()
        menu.addAction(self.act["menu_bar"])
        menu.addSeparator()
        menu.addActions(self.menubar.actions())

    def _set_menu_bar(self, shown):
        self.menubar.setVisible(shown)
        self.menu_button.setVisible(not shown)
        self.settings.setValue("panels/menu_bar", shown)
        self.act["menu_bar"].setChecked(shown)

    PLOT_PANELS = {
        "files": "Files and project navigation",
        "cell_info": "Cell Info",
        "cycles": "Cycles bar",
        "results": "Numerical results",
        "comparison_cells": "Comparison cells",
        "comparison_tools": "Comparison tools",
        "figure_list": "Figure List",
        "figure_checks": "Figure Checks",
    }

    def _set_panel(self, name, visible):
        self._save_panel_sizes()
        self.panel_preferences[name] = "show" if visible else "hide"
        if name == "results":
            self.results.set_collapsed(not visible)
        self.settings.setValue(f"panels/{name}", self.panel_preferences[name])
        self._panels()

    def open_plot_window(self, source=None):
        from .plot_window import PlotWindow
        from .comparison import PLOTS
        if source is None:
            current = self.stack.currentWidget()
            source = ("comparison" if current is self.comparison or self.studio.comparison is not None else
                      "gitt" if isinstance(current, GittView) else "profiles" if isinstance(current, ProfilesView) else
                      "waterfall" if isinstance(current, EvolutionView) and current.mode.currentData() == "waterfall" else
                      "differential" if isinstance(current, (DifferentialView, EvolutionView)) else
                      "capacity" if isinstance(current, CapacityView) else
                      ("polarisation" if current.polarisation.settings() else "average_voltage")
                      if isinstance(current, VoltageView) else
                      None)
        if source not in PLOTS and source not in {"comparison", "gitt"}:
            choices = {**PLOTS, "comparison": "Current comparison", "gitt": "GITT"}
            text, ok = QInputDialog.getItem(self, "Open in Separate Window", "Plot", list(choices.values()), editable=False)
            if not ok:
                return None
            source = next(key for key, value in choices.items() if value == text)
        if source == "gitt" and self.rec is None:
            return None
        window = GittWindow(self, self.rec) if source == "gitt" else PlotWindow(self, source)
        self.plot_windows.append(window)
        window.show()
        return window

    def _refresh_plot_windows(self):
        for window in tuple(self.plot_windows):
            window.schedule_refresh()

    def update_plot_appearance(self):
        if self.rec is not None:
            for view in self.views:
                if view.rec is self.rec:
                    view.plot_tools.refresh()
            if self.studio.isVisible() and self.studio.comparison is None and self.studio.grid_page is None:
                self.studio.show_record(self.rec)
        self.project.changed()
        self._refresh_plot_windows()

    def _focus_plot(self, enabled):
        self._save_panel_sizes()
        self.plot_focus = enabled
        self._panels()

    def _save_panel_sizes(self, *_):
        if self.plot_focus:
            return
        sizes = self.main_split.sizes()
        if self.files_panel.open and sizes[0] > Panel.extent:
            self.settings.setValue("panels/files_width", sizes[0])
        if self.info_panel.open and sizes[2] > Panel.extent:
            self.settings.setValue("panels/info_width", sizes[2])
        height = self.vsplit.sizes()[1]
        if height > 70 and not self.results.collapsed:
            self._tables_height = height
            self.settings.setValue("panels/results_height", height)

    def _panel_shown(self, name, default):
        state = self.panel_preferences[name]
        return not self.plot_focus and (default if state is None else state == "show")

    FILES_WIDE = 1680        # from this width the file list stays in view even with one file open

    def _panels(self):
        """Home shows no side panels. The file list shows when two or more files are open, or with one
        file on a wide window (on a narrow one the title and the pill already say which file and how far
        it is, and the plots need the width). The Figures page hides the results and, once every
        question is answered, the inspector, so the preview has the room."""
        rec = self.rec
        on_figures = self.stack.currentWidget() is self.studio
        comparing = self.stack.currentWidget() is self.comparison or self.studio.comparison is not None
        n = len(self.records)
        show = n >= 2 or (n == 1 and (self.width() >= self.FILES_WIDE or bool(self.project.figures or self.project.comparisons)))
        first = show and not self.left_panel.isVisibleTo(self) and self._files_shown_for < n
        self.left_panel.setMinimumWidth(210 if self.width() >= 1280 else 170)
        before_left, before_right = self.left_panel.isHidden(), self.inspector.isHidden()
        before_results = self.lower.isHidden()
        self.files_panel.set_open(self._panel_shown("files", show))
        self.files_panel.setVisible(rec is not None and not self.plot_focus)
        if self.left_panel.isVisibleTo(self):
            self._files_shown_for = n
        if first and self.left_panel.isVisibleTo(self): # the file list appears with a file: the keyboard starts there
            self.files.setFocus(Qt.OtherFocusReason)
        cleaning = self.stack.currentWidget() is self.cleaning
        results_here = not on_figures and not comparing and not cleaning and not self.plot_focus
        self.numerical_panel.set_open(self._panel_shown("results", True) and not self.results.collapsed)
        self.numerical_panel.setVisible(results_here)
        self.cycles_panel.set_open(self._panel_shown("cycles", True))
        self.cycles_panel.setVisible(not comparing and not cleaning and self.stack.currentWidget() is not self.gitt
                                     and not self.plot_focus)
        # on the Figures page the questions stay beside the preview only where there is room for both;
        # on a narrow window the pill ("1 answer needed") brings them back
        default_info = self.width() >= 1100 and not comparing and not cleaning and (not on_figures or (
            self.width() >= 1200 and bool(rec and open_questions(rec.answers, rec.loaded, rec.run))))
        self.info_panel.set_open(self._panel_shown("cell_info", default_info))
        self.info_panel.setVisible(rec is not None and not rec.needs_mapping and not self.plot_focus)
        self.comparison.set_panels(self._panel_shown("comparison_cells", True),
                                   self._panel_shown("comparison_tools", True), self.plot_focus)
        self.studio.list_panel.set_open(self._panel_shown("figure_list", True))
        self.studio.checks_panel.set_open(self._panel_shown("figure_checks", True))
        self.studio.list_panel.setVisible(not self.plot_focus)
        self.studio.checks_panel.setVisible(not self.plot_focus)
        if (before_left and not self.left_panel.isHidden()) or (before_right and not self.inspector.isHidden()):
            left = self.settings.value("panels/files_width", 250, type=int) if not self.left_panel.isHidden() else Panel.extent
            right = self.settings.value("panels/info_width", 340, type=int) if not self.inspector.isHidden() else Panel.extent
            self.main_split.setSizes([left, max(300, self.main_split.width() - left - right), right])
        if before_results and not self.lower.isHidden() and not self.results.collapsed:
            self.vsplit.setSizes([max(150, self.vsplit.height() - self._tables_height), self._tables_height])
        if hasattr(self, "act"):
            self.act["tables"].setChecked(self.numerical_panel.open)
            visible = {"files": not self.left_panel.isHidden(), "cell_info": not self.inspector.isHidden(),
                       "results": not self.lower.isHidden(), "cycles": not self.strip_row.isHidden(),
                       "comparison_cells": self._panel_shown("comparison_cells", True),
                       "comparison_tools": self._panel_shown("comparison_tools", True),
                       "figure_list": self.studio.list_panel.open, "figure_checks": self.studio.checks_panel.open}
            for name, enabled in visible.items():
                self.act[f"panel_{name}"].setChecked(enabled)

    def _show_record(self, keep_view=True):
        self._refresh_plot_windows()
        rec = self.rec
        self._update_chrome()
        self._panels()
        self._refresh_methods()
        if self.stack.currentWidget() is self.cleaning:
            self.cleaning.show_record(rec)
        elif rec is None and self.cleaning.record is not None:
            self.cleaning.show_record(None)
        if self.mapping.rec is not None and (self.mapping.rec is not rec or not rec.needs_mapping):
            self.mapping.show_record(None)
        if rec is None:
            self.empty.set_recent(self._recent())
            self.centre.fade_to(0)
            self.inspector.show_record(None)
            self.studio.show_record(None)
            self.results.show_record(None)
            for view in self.views:
                view.show_record(None, [], None)
            return
        comparing = self.stack.currentWidget() is self.comparison or self.studio.comparison is not None
        if rec.needs_mapping and not comparing:
            self.title.setText(rec.label)
            self.title.setToolTip(str(rec.path))
            self.meta.setText(self._meta(rec))
            if self.mapping.rec is not rec:
                self.mapping.show_record(rec)
            self.centre.fade_to(2 if self._ingesting is rec else 3)
            for v in self.views:
                v.show_record(None, [], None)
            self.inspector.show_record(None)
            self.results.show_record(None)
            self.studio.show_record(None)
            self.strip.set_data([], [])
            return
        self.centre.fade_to(2 if self._ingesting is rec and not comparing else 1)
        self.title.setText("Comparison" if comparing else rec.label)
        metadata = "" if comparing else self._meta(rec)
        self.title.setToolTip("\n".join(detail for detail in (str(rec.path), metadata) if detail))
        self.meta.setText(metadata)
        self.meta.setToolTip(metadata)
        if rec.needs_mapping:
            return
        sel = rec.selected_cycles()
        if rec.focus_cycle not in rec.available_cycles():
            rec.focus_cycle = sel[0] if sel else None
        self._feed_strip(rec)
        for v in self.views:
            v.show_record(rec, sel, rec.focus_cycle)
        if self.studio.comparison is None and self.studio.grid_page is None:
            self.studio.show_record(self.project.figure_record(rec))
        self.results.show_record(rec)
        if self.results.currentIndex() == self.results.polarisation_tab:
            next(view.polarisation for view in self.views if isinstance(view, VoltageView)).update_results()
        self.inspector.show_record(rec, rec.focus_cycle)
        if rec.focus_cycle is not None:
            self.results.cycles.select_where("cycle", rec.focus_cycle)
        self.project.refresh_figure()

    def _meta(self, rec):
        if rec.error:
            return "could not be read"
        if rec.needs_mapping:
            p = rec.proposal
            rows = f"{p.measured.get('rows', 0):,}".replace(",", "\u2009")
            return f"{p.layout.kind} table, {len(p.headers)} columns, {rows} rows: no profile recognises it yet"
        if rec.loaded is None:
            return "reading…"
        tab = rec.loaded.tab
        parts = []
        if rec.loaded.meta.get("instrument"):
            parts.append(rec.loaded.meta["instrument"])
        if rec.run:
            sm = rec.run.an.summary
            if rec.run.seg.pairs:
                n = sm.complete_cycles
                parts.append(f"{n} complete cycle{'s' if n != 1 else ''}")
            else:
                n = len(rec.run.seg.branches)
                parts.append(f"{n} branch{'es' if n != 1 else ''}, not yet paired into cycles")
            parts.append(_duration(sm.total_test_time_h))
        parts.append(f"{tab.n:,} rows".replace(",", " "))
        a = rec.answers
        if a.configuration == "half" and a.reference.strip():
            parts.append(f"half-cell vs. {ref_text(a.reference)}")
        elif a.configuration == "full":
            parts.append("full cell")
        if a.mass_mg and not a.no_mass:
            parts.append(f"{a.mass_mg:g} mg active material")
        elif a.no_mass:
            parts.append("no mass: " + ("capacity per cm²" if a.area_cm2 else "capacity in mAh"))
        return ", ".join(parts)

    def _feed_strip(self, rec, grow=False):
        if rec.run is None:
            self.strip.empty_text = "Cycles appear here once the file is analysed"
        elif rec.answers.charge is None:
            self.strip.empty_text = "Cycles appear here once you say which current direction charges the cell"
        else:
            self.strip.empty_text = "No charge and discharge could be paired into a cycle"
        if not rec.run:
            self.strip.set_data([], [])
            self._show_cycle_expression(rec)
            return
        s = rec.run.settings
        cyc = rec.run.an.cycles
        vals = [cycle_capacity(c, "discharge", s) if c.complete else None for c in cyc]   # the basis the unit names
        key = rec.dataset_id if grow else None
        why = {c.cycle: ("no partner branch" if c.charge_branch is None or c.discharge_branch is None else
                         "a branch reaches the end of the file or has an unsupported interval")
               for c in cyc if not c.complete}
        self.strip.set_data([c.cycle for c in cyc], vals, {c.cycle: c.coulombic_efficiency_pct for c in cyc},
                            capacity_unit(s), incomplete=[c.cycle for c in cyc if not c.complete], key=key,
                            incomplete_why=why)
        self.strip.set_selection(rec.selected_cycles(), rec.focus_cycle)
        self._show_cycle_expression(rec)

    def _show_cycle_expression(self, rec):
        text = rec.cycles_spec if rec._cycles_explicit or rec.run is None else compress(rec.selected_cycles())
        with QSignalBlocker(self.expr):
            self.expr.setText(text)

    def _update_chrome(self):
        rec = self.rec
        if rec is None:
            self.pill.setText("No file open"); state = "busy"
        else:
            st = rec.state
            self.pill.setText(st[0].upper() + st[1:])
            state = ("ready" if st == "ready to export" else "failed" if st in ("could not be read", "analysis failed")
                     else "needs" if "needed" in st else "busy")
        self.pill.setProperty("state", state)
        self.pill.style().unpolish(self.pill); self.pill.style().polish(self.pill)
        f = theme.font(9.5, 600)
        from PySide6.QtGui import QFontMetrics
        self.pill.setMinimumWidth(QFontMetrics(f).horizontalAdvance(self.pill.text()) + 34)
        comparing = self.stack.currentWidget() is self.comparison or self.studio.comparison is not None
        if self.stack.currentWidget() is self.studio:
            self.btn_export.setEnabled(self.studio.export_btn.isEnabled())
        elif comparing:
            self.btn_export.setEnabled(self.comparison.has_series)
        else:
            self.btn_export.setEnabled(bool(rec and rec.run))
        self.stale.setVisible(bool(not comparing and rec and rec.run is not None and not rec.current))   # review finding r21
        title = f"{rec.label} – {APP_NAME}" if rec else APP_NAME
        if self.project.enabled:
            title = f"{self.project.title()} · {title}"
        self.setWindowTitle(title)
        # the lock-on: once, each time a file becomes ready to export
        if rec is not None:
            ready = state == "ready"
            if ready and not getattr(rec, "_ready_seen", False) and self.isVisible():
                QTimer.singleShot(80, self._lock_on)
            rec._ready_seen = ready

    def _lock_on(self):
        if not Motion.moving() or not self.pill.isVisible():
            return
        t = theme.tokens()
        Sweep(self.pill, t.ok)
        Ripple(self, self.pill, t.ok)

    # ---------------------------------------------------------------- selection
    def _cycle_plot_menu(self, cycle, screen):
        rec = self.rec
        if rec is None:
            return
        view = self.stack.currentWidget()
        from .plot_edit import CurveOptions
        if not isinstance(view, (ProfilesView, DifferentialView)):
            view = next(w for w in self.views if isinstance(w, ProfilesView))
        kind = "differential" if isinstance(view, DifferentialView) else "profiles"
        tools = view.plot_tools

        def keys(cycles):
            return [tools.key(rec, kind, c, side) for c in cycles for side in ("charge", "discharge")]

        pair = keys([cycle])
        menu = styled_menu(QMenu(self))
        menu.addAction(f"Cycle {cycle} properties…", lambda: tools.edit(kind, pair))
        menu.addAction("Charge curve properties…", lambda: tools.edit(kind, pair[:1]))
        menu.addAction("Discharge curve properties…", lambda: tools.edit(kind, pair[1:]))
        menu.addAction("Style all selected cycles…", lambda: tools.edit(kind, keys(rec.selected_cycles() or [cycle])))
        menu.addAction("Copy charge appearance", lambda: QApplication.clipboard().setText(
            tools.appearance(kind).curves.get(pair[0], CurveOptions()).model_dump_json()))
        menu.addAction("Paste appearance to both branches", lambda: tools.paste(kind, pair))
        menu.addAction("Reset cycle styles", lambda: tools.store(kind, pair, None))

        def visibility(visible, isolate=False):
            options = dict(tools.appearance(kind).curves)
            chosen = keys(view.drawn()) if isolate else pair
            for key in chosen:
                options[key] = options.get(key, CurveOptions()).model_copy(update={
                    "visible": key in pair if isolate else visible})
            tools.save(kind, curves=options)

        menu.addSeparator()
        menu.addAction("Show cycle curves", lambda: visibility(True))
        menu.addAction("Hide cycle curves", lambda: visibility(False))
        menu.addAction("Isolate cycle curves", lambda: visibility(True, True))
        menu.addSeparator()
        menu.addAction("Delete selected cycles…", lambda: self.delete_cycles_dialog(rec, fallback=cycle))
        menu.exec(screen)

    def delete_cycles_dialog(self, rec, fallback=None):
        run = rec.valid_run()
        if run is None or not run.all_cycles:
            self._status("Wait for a current analysis before deleting cycles.")
            return
        available = run.all_cycles
        default = rec.selected_cycles() or ([fallback] if fallback in available else [])
        spec, ok = QInputDialog.getText(self, "Delete selected cycles", f"Cycles in {rec.label} (e.g. 2,5:10)",
                                       text=compress(default))
        if not ok:
            return
        missing = []
        cycles = parse_cycles(spec, available, missing)
        if not cycles or missing:
            self._status("Enter valid cycle numbers or ranges for the selected dataset.")
            return
        all_cycles = set(cycles) == set(available)
        action = ("Remove this dataset and all its measurements from the project?" if all_cycles else
                  f"Permanently remove measurements for cycles {compress(sorted(cycles))} from this dataset?")
        details = ("The original experiment files stay on disk. Save the project to update the archive."
                   if all_cycles else "The retained cycles keep their numbers, current direction and pairing. "
                   "The original experiment files stay on disk. This clears the undo history.")
        if run.settings.reference_cycle in cycles and not all_cycles:
            details += f" Retention reference cycle {run.settings.reference_cycle} will be unavailable."
        answer = QMessageBox.warning(self, "Permanently delete cycle data?", f"{action}\n\n{details}",
                                     QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes or rec not in self.records or rec.valid_run() is not run:
            return
        if all_cycles:
            self.project.enabled = True
            self.close_record(rec)
        else:
            try:
                self._delete_cycles(rec, run, set(cycles))
            except (ValueError, MemoryError) as exc:
                QMessageBox.warning(self, "Could not delete cycles", str(exc) or "Insufficient memory to compact the measurements.")

    def _delete_cycles(self, rec, run, cycles):
        from .cycle_removal import remove_cycles
        from .quantitative import retention_reference

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            loaded, keep, position = remove_cycles(run, cycles, retention_reference(run, "first")[0])
        finally:
            QApplication.restoreOverrideCursor()

        def reindex(rows):
            return frozenset(int(position[row]) for row in rows if 0 <= row < len(keep) and keep[row])

        selected = [cycle for cycle in rec.selected_cycles() if cycle not in cycles]
        self.undo.clear()
        for name in ("voltage_exclusions", "draft_voltage_exclusions",
                     "automatic_voltage_exclusions", "draft_automatic_voltage_exclusions"):
            setattr(rec, name, reindex(getattr(rec, name)))
        rec.differential = replace(rec.differential, keep_rows=tuple(sorted(reindex(rec.differential.keep_rows))))
        if smoothing := rec.differential.smoothing:
            rec.differential = replace(rec.differential, smoothing=replace(
                smoothing, rows=tuple(sorted(reindex(smoothing.rows))),
                cycles=tuple(cycle for cycle in smoothing.cycles if cycle not in cycles)))
        row_masks = reindex(int(key.split(":")[1]) for key in rec.plot_masks if key.startswith("row:"))
        rec.plot_masks = {f"row:{row}" for row in row_masks}
        rec.loaded, rec.run, rec.run_settings = loaded, None, None
        rec._gitt_cache = None
        rec.cycles_spec = compress(selected)
        rec._cycles_explicit = bool(selected)
        if rec.focus_cycle in cycles:
            rec.focus_cycle = None
        self.project.enabled = True
        self.studio._page_cache = None
        self.studio.invalidate_scientific_preview()
        self.request_analysis(rec)
        if rec is self.rec:
            self._show_record()
        self._status(f"Removed {len(cycles)} cycles from {rec.label}. Save the project to update the archive.")

    def _strip_selection(self, sel):
        if not self.rec:
            return
        self.rec.cycles_spec = ":" if sel and set(sel) == set(self.rec.available_cycles()) else compress(sel)
        self.rec._cycles_explicit = True
        self._show_cycle_expression(self.rec)
        self._selection_changed()

    def _expr_changed(self):
        if self.rec and self.expr.isModified():
            self.set_cycles_spec(self.expr.text())

    def set_cycles_spec(self, spec):
        rec = self.rec
        if not rec or not rec.run:
            return
        if spec.strip().casefold() == "all":
            spec = ":"
        missing = []
        sel = parse_cycles(spec, rec.available_cycles(), missing)
        if not sel:
            self._status("No cycle in that list exists in this file; the selection was kept")
            self._show_cycle_expression(rec)
            return
        if missing:
            av = rec.available_cycles()
            self._status(f"Not in this file, left out: {', '.join(missing[:6])}{'…' if len(missing) > 6 else ''} "
                         f"(cycles {av[0]} to {av[-1]})")
        rec.cycles_spec = ":" if spec.strip() == ":" else compress(sel)
        rec._cycles_explicit = True
        self.strip.set_selection(sel, rec.focus_cycle if rec.focus_cycle in sel else sel[0])
        rec.focus_cycle = self.strip.focus
        self._show_cycle_expression(rec)
        self._selection_changed()

    def set_focus_cycle(self, c):
        """Focus a cycle. The selection, which is what is exported, is never changed by moving the focus
        (review finding r03/r27): a focused cycle outside it is previewed, dashed, in the plots."""
        rec = self.rec
        if not rec or c is None or c not in rec.available_cycles():
            return
        rec.focus_cycle = c
        self.strip.set_selection(rec.selected_cycles(), c)
        self._selection_changed()
        self.results.cycles.select_where("cycle", c)

    def step_focus(self, d):
        """[ and ]: the previous or next selected cycle from the focused one."""
        rec = self.rec
        if not rec or not rec.run:
            return
        sel = sorted(rec.selected_cycles())
        f = rec.focus_cycle
        nxt = [c for c in sel if (c > f if d > 0 else c < f)] if f is not None else sel
        if nxt:
            self.set_focus_cycle(nxt[0] if d > 0 else nxt[-1])

    def _selection_changed(self):
        self._refresh_plot_windows()
        self.project.changed()
        rec = self.rec
        sel = rec.selected_cycles()
        for v in self.views:
            v.set_selection(sel, rec.focus_cycle)
        if rec.run:
            rec.run.selected = sel
        self.inspector.show_record(rec, rec.focus_cycle)
        if self.stack.currentWidget() is self.studio and self.studio.comparison is None and self.studio.grid_page is None:
            self.studio.show_record(self.project.figure_record(rec))

    # ---------------------------------------------------------------- views
    def show_view(self, k, *, comparison_figure=False):
        if not 0 <= k < self.stack.count():
            return
        if not self.project.opening_figure:
            self.project.leave_figure()
        previous = self.stack.currentWidget()
        leaving_comparison = previous is self.comparison or self.studio.comparison is not None
        if self.studio.comparison is not None and not comparison_figure:
            self.studio.show_record(self.rec)
        self.stack.fade_to(k)
        on_gitt = self.stack.currentWidget() is self.gitt
        self.results.show_gitt_tabs(on_gitt)
        if on_gitt and previous is not self.gitt:
            self.results.setCurrentIndex(self.results.gitt_tabs[0])
        button = self.view_buttons.button(k)
        button.setChecked(True)
        if QApplication.focusWidget() in self.view_buttons.buttons():
            button.setFocus(Qt.OtherFocusReason)
        if self.stack.currentWidget() is self.comparison:
            self.comparison.refresh(True)
        if self.stack.currentWidget() is self.cleaning:
            self.cleaning.show_record(self.rec)
        if leaving_comparison or self.stack.currentWidget() is self.comparison or comparison_figure:
            self._show_record()
        else:
            self._panels()
            if self.stack.currentWidget() is self.studio and self.rec:
                self.studio.show_record(self.project.figure_record(self.rec))
        self._update_chrome()
        self._sync_modes()
        self.project.changed()

    def change_gitt_parameters(self, rec, parameters, description):
        if rec in self.records and rec.gitt_parameters != parameters:
            self.undo.push(GittParametersCommand(self, rec, parameters, description))

    def gitt_configuration_changed(self, source=None):
        if source is not self.gitt and self.gitt.isVisible():
            self.gitt.redraw()
        self._refresh_plot_windows()
        if self.studio.comparison is not None and self.studio.comparison.plot in {"gitt", "gitt_comparison"}:
            self._refresh_files()
        elif self.comparison.settings.plot == "gitt_comparison" and self.stack.currentWidget() is self.comparison:
            self.comparison.refresh(True)
        elif self.project.active_figure is not None:
            self.project.refresh_figure()
        self.project.changed()

    def open_gitt_publication(self, view):
        from .comparison import collect

        if view.rec is not None:
            settings = view.settings()
            self._open_publication_snapshot(collect([view.rec], settings), settings)

    def _edit_composition(self, record=None):
        rec = self.rec if record is None else record
        if rec is not None:
            material = edit_material(self, rec.composition, rec.answers.molar_mass_g_mol)
            if material is not None and rec in self.records:
                rec.composition = material
                self._show_record()
                self.comparison.refresh(True)
                self.project.changed()

    def _edit_profile_axes(self):
        if self.rec is not None:
            axes = edit_axes(self, self.rec.profile_axes)
            if axes is not None:
                self.rec.profile_axes = axes
                self._show_record()
                self.project.changed()

    def _edit_differential(self):
        if (record := self.rec) is not None:
            settings = edit_differential(self, record.differential, record, self._edit_voltage_smoothing)
            if settings is not None:
                self.set_differential_settings(record.dataset_id, settings)

    def _edit_voltage_smoothing(self, record, parent=None):
        from .smoothing_controls import SmoothingDialog

        if record is None or record not in self.records or record.valid_run() is None or record.run.tab.e is None:
            self._status("A current analysis with measured voltage is required.")
            return
        parent = parent or self
        for existing in parent.findChildren(SmoothingDialog):
            if existing.isVisible():
                existing.close()

        def save(settings):
            if record in self.records and settings != record.differential.smoothing:
                self.undo.push(VoltageSmoothingCommand(self, record, settings))

        def select(flags):
            if self.cleaning.record is record:
                self.cleaning.select_rows(set(flags).intersection(self.cleaning.plot_rows))
            else:
                self._status("Select this dataset in Data Cleaning to review its detected measurements.")

        window = SmoothingDialog(parent, record, save, lambda flags: self.cleaning.show_voltage_noise(record, flags),
                                 select, lambda: self.cleaning.selected if self.cleaning.record is record else set())
        window.show()

    def _save_comparison_height(self):
        if self.comparison.cells_panel.open:
            self.settings.setValue("panels/comparison_height", self.comparison.split.sizes()[0])

    def _show_tracked_peak(self, evolution, row):
        if self.rec is None or row["dataset_id"] != self.rec.dataset_id:
            return
        if self.stack.currentWidget() is not evolution:
            self.show_view(self.stack.indexOf(evolution))
        evolution.tracking.select(row)

    def open_native_publication(self, kind):
        from .native_publication import GROUPS
        if kind in {"waterfall", "peak_tracking", "capacity_regions", "polarisation"}:
            if kind == "polarisation":
                view = next(view for view in self.views if isinstance(view, VoltageView))
                settings = view.polarisation.settings()
            else:
                view = next(view for view in self.views if isinstance(view, EvolutionView))
                settings = {"waterfall": view.waterfall_settings, "peak_tracking": view.peak_settings,
                            "capacity_regions": view.region_settings}[kind]()
            if settings is not None:
                from .comparison import collect
                self._open_publication_snapshot(collect(self.records, settings), settings)
            return
        figure = "dqde_surface" if kind == "dqde_surface" else next((name for name, kinds in GROUPS.items() if kind in kinds), None)
        if figure is not None and self.rec is not None:
            self.project.leave_figure()
            self.studio.show_record(self.rec)
            prefix = f"{figure}:"
            self.studio.publication_styles = {k: v for k, v in self.studio.publication_styles.items() if not k.startswith(prefix)}
            self.studio.publication_axes = {k: v for k, v in self.studio.publication_axes.items() if not k.startswith(prefix)}
            self.studio.cycle_override = None
            self.studio.profile_snapshot = None
            self.studio.composition_snapshot = None
            self.studio.plot_style_snapshot = None
            self.studio.picked = figure
            self.show_view(self.stack.indexOf(self.studio))
            self.studio.start_publication()

    def _comparison_figure(self):
        data = self.comparison.data()
        if data.plot in {"capacity_regions", "polarisation"}:
            self._open_publication_snapshot(data, self.comparison.settings)
            return
        if data.series:
            self.project.leave_figure()
            for panel in (0, 1):
                self.studio.publication_styles.pop(f"comparison:{panel}", None)
                self.studio.publication_axes.pop(f"comparison:{panel}", None)
            self.studio.show_comparison(data, self.comparison.settings)
            self.show_view(len(VIEWS), comparison_figure=True)
            self.studio.start_publication()

    def open_detached_publication(self, view):
        from .comparison import ComparisonSettings
        settings = ComparisonSettings.from_dict(view.settings.to_dict())
        self._open_publication_snapshot(view.data(), settings)

    def _open_publication_snapshot(self, data, settings):
        if data.plot in {"capacity_regions", "polarisation"}:
            region_definitions = {rec.dataset_id: settings.region_definitions.get(rec.dataset_id, rec.capacity_regions)
                                  for rec in self.records if rec.dataset_id in settings.members}
            settings = replace(settings, region_definitions=region_definitions)
        if data.plot == "polarisation":
            definitions = {rec.dataset_id: settings.polarisation_definitions.get(rec.dataset_id, rec.polarisation)
                           for rec in self.records if rec.dataset_id in settings.members}
            settings = replace(settings, polarisation_definitions=definitions)
        if data.series or data.auxiliary is not None:
            self.project.leave_figure()
            for panel in (0, 1):
                self.studio.publication_styles.pop(f"comparison:{panel}", None)
                self.studio.publication_axes.pop(f"comparison:{panel}", None)
            self.studio.show_comparison(data, settings, follow=False)
            self.show_view(self.stack.indexOf(self.studio), comparison_figure=True)
            self.studio.start_publication()

    def _comparison_updated(self, data):
        self._refresh_plot_windows()
        if self.project.active_figure is not None:
            self.project.refresh_figure()
        elif self.studio.comparison is not None and self.studio.follow_comparison:
            self.studio.show_comparison(data, self.comparison.settings)
        self._update_chrome()
        self.project.changed()

    def _comparison_appearance(self, journal, formats):
        if self.project.active_figure is None and self.studio.follow_comparison:
            self.comparison.settings.journal = journal
            self.comparison.settings.formats = formats or ("pdf",)
        self.project.changed()

    def _sync_modes(self):
        view = self.stack.currentWidget()
        show = view in self.views
        tools = getattr(view, "interaction", None)
        for mode, button in self.interaction_buttons.items():
            button.setVisible(show)
            button.setChecked(bool(tools and (tools.guides if mode == "guides" else tools.mode == mode)))

    def _mouse_mode(self, mode):
        view = self.stack.currentWidget()
        if tools := getattr(view, "interaction", None):
            if mode == "guides":
                tools.set_guides(not tools.guides)
            else:
                tools.toggle(mode)
            for child in (*getattr(view, "children_views", ()),
                          *([view.raw] if hasattr(view, "raw") else [])):
                child.interaction.set_mode(tools.mode)
                child.interaction.set_guides(tools.guides)
            self._sync_modes()

    def _exit_plot_mode(self):
        view = self.stack.currentWidget()
        if view is self.cleaning:
            view.clear_selection()
        for item in (view, *getattr(view, "children_views", ()), *([view.raw] if hasattr(view, "raw") else [])):
            if tools := getattr(item, "interaction", None):
                tools.clear()

    def _plot_properties(self):
        view = self.stack.currentWidget()
        if view is self.comparison:
            return view._edit_general()
        if view is self.studio:
            return self.studio.editor.general(None)
        if isinstance(view, VoltageView) and view.polarisation.settings():
            return view.polarisation.view._edit_general()
        if hasattr(view, "plot_tools"):
            traces = [trace for entries in view.plot_tools.traces.values() for trace in entries.values()]
            if traces:
                view.plot_tools.edit_general(traces[0].kind)

    def export_plot_origin(self, origin_view=None):
        from .comparison import collect
        from .native_publication import single_panels
        from .origin_options import choose_origin
        from .publication import Page, PageOptions, comparison_page, export_page

        view = origin_view if origin_view is not None else self.stack.currentWidget()
        native = None
        if isinstance(view, VoltageView) and view.polarisation.settings():
            view.polarisation.update_results()
            view = view.polarisation.view
        if isinstance(view, GittView):
            page = comparison_page(view.data) if view.data is not None else None
            journal = "nature"
        elif isinstance(view, ComparisonView):
            page = comparison_page(view.data())
            journal = view.settings.journal
        elif view is self.studio:
            page = view.editable_page()
            opts = view.options()
            journal = opts.journal
            if view.rec is not None and view.rec.valid_run() is not None and page is not None:
                run = replace(view.rec.run, selected=view.selected_cycles(view.rec))
                native = run, opts, view.current, view.source_page()
        elif isinstance(view, EvolutionView) and view.mode.currentData() == "waterfall":
            settings = view.waterfall_settings()
            if settings is None:
                return
            page = Page((collect(self.records, settings),))
            journal = settings.journal
        else:
            rec = self.rec
            if rec is None or rec.valid_run() is None:
                return
            name = ("potential_capacity" if isinstance(view, (ProfilesView, OverviewView)) else
                    "capacity_efficiency" if isinstance(view, CapacityView) else
                    "dqde" if isinstance(view, (DifferentialView, EvolutionView)) else
                    "average_voltage" if isinstance(view, VoltageView) else "overview_time")
            opts = self.studio.options()
            opts = replace(opts, studio_plot_record=rec, profile_axes=rec.profile_axes, composition=rec.composition)
            run = replace(rec.run, selected=rec.selected_cycles())
            if name not in workflow.figure_builders(run, opts):
                self._status("The current dataset has no results for this plot.")
                return
            page = single_panels(run, opts, name)
            native = run, opts, name, page
            journal = opts.journal
        if page is None or not any(panel.series for panel in page.panels):
            self._status("There are no current scientific curves to export.")
            return
        options = choose_origin(self, page.panels)
        if options is None:
            return
        if options.scope == "individual" and not options.curve_ids:
            self._status("Select at least one curve.")
            return
        parent = QFileDialog.getExistingDirectory(self, "Choose where the Origin package goes",
                                                  self.settings.value("export_dir", ""))
        if not parent:
            return
        self.settings.setValue("export_dir", parent)
        out = self._claim_folder(Path(parent), f"Origin-{page.panels[0].plot}")
        if out is not None:
            self._exports += 1
            self._busy(True, "Exporting editable Origin package…")
            worker.start(worker.Job(out, export_page, page, out, journal, (), "", None, PageOptions(), options,
                                    native=native, title=page.panels[0].plot),
                         done=self._comparison_exported, failed=self._comparison_export_failed)

    def fit_view(self):
        w = self.stack.currentWidget()
        if hasattr(w, "fit"):
            w.fit()

    def _pill_clicked(self):
        if self.rec and open_questions(self.rec.answers, self.rec.loaded, self.rec.run):
            self.inspector.setVisible(True)
            self.inspector.focus_first_question()
        elif self.rec and self.rec.current:
            self.show_view(len(VIEWS))

    # ---------------------------------------------------------------- export
    def export(self, opts=None):
        page = self.studio.publication_page() if self.stack.currentWidget() is self.studio else None
        if page is not None and (self.studio.grid_page is not None or self.studio.comparison is not None):
            return self._export_publication_page(page, opts or self.studio.options())
        if self.stack.currentWidget() is self.comparison or self.studio.comparison is not None:
            return self._export_comparison(opts)
        rec = self.rec
        if not rec or not rec.run:
            return
        if not rec.current:
            self._status("The analysis is catching up with your last answer; export again in a moment")
            return
        opts = opts or self.studio.options()
        from .origin_options import OriginOptions
        in_figures = self.stack.currentWidget() is self.studio
        pages = self.studio.export_pages(opts.plots, origin=opts.origin) if in_figures else {}
        opts = replace(opts, plots=set(opts.plots), publication_figures=pages,
                       origin_options=OriginOptions() if in_figures and opts.origin else None)
        open_q = open_questions(rec.answers, rec.loaded, rec.run)
        if open_q:
            names = "; ".join(q.title for q in open_q)
            r = QMessageBox.question(self, "Export with open questions?",
                                     f"These questions are unanswered: {names}\n\nThe values that depend on them are "
                                     "withheld and the figures that need them are left out. Export anyway?")
            if r != QMessageBox.Yes:
                return
        start = self.settings.value("export_dir", str(rec.path.parent))
        parent = QFileDialog.getExistingDirectory(self, "Choose where the results folder goes", start)
        if not parent:
            return
        self.settings.setValue("export_dir", parent)
        out = self._claim_folder(Path(parent), rec.path.stem)
        if out is None:
            return
        run = replace(rec.run, selected=self.studio.selected_cycles(rec))
        self._exports += 1
        self._busy(True, f"Exporting to {out.name}…")
        self.results.activity.log(f"Export of {rec.path.name} to {out} started (cycles {compress(run.selected)})")
        token = (rec.dataset_id, out, opts, tuple(self.results.activity.lines()))
        worker.start(worker.Job(token, self._export_job, run, out, opts, progress=True),
                     done=self._exported, failed=self._export_failed, progress=self._export_progress)

    def _export_publication_page(self, page, opts):
        from .publication import PageOptions, export_page
        from .origin_options import OriginOptions

        parent = QFileDialog.getExistingDirectory(self, "Choose where the figure export goes",
                                                  self.settings.value("export_dir", ""))
        if not parent:
            return
        self.settings.setValue("export_dir", parent)
        out = self._claim_folder(Path(parent), "publication")
        if out is None:
            return
        self._exports += 1
        self._busy(True, "Exporting publication figure…")
        worker.start(worker.Job(out, export_page, page, out, opts.journal, opts.formats, opts.annotation,
                                opts.figure_size_mm, opts.page_options or PageOptions(), OriginOptions() if opts.origin else None),
                     done=self._comparison_exported, failed=self._comparison_export_failed)

    def _export_progress(self, token, message):
        if self.rec is not None and self.rec.dataset_id == token[0]:
            self._status(message)

    def _export_comparison(self, opts):
        in_figures = self.stack.currentWidget() is self.studio
        data = self.studio.comparison if in_figures and self.studio.comparison is not None else self.comparison.data()
        if data is None:
            return
        if not data.series:
            return
        settings = self.comparison.settings
        if in_figures or self.project.active_figure is not None:
            opts = opts or self.studio.options()
        journal, formats = (opts.journal, opts.formats) if opts else (settings.journal, settings.formats)
        parent = QFileDialog.getExistingDirectory(self, "Choose where the comparison folder goes",
                                                  self.settings.value("export_dir", ""))
        if not parent:
            return
        self.settings.setValue("export_dir", parent)
        out = self._claim_folder(Path(parent), "comparison")
        if out is None:
            return
        self._exports += 1
        self._busy(True, "Exporting comparison…")
        worker.start(worker.Job(out, self._comparison_export_job, data, out, journal, formats, self.studio.annotation,
                                self.studio.size_override, opts.page_options if opts else None),
                     done=self._comparison_exported, failed=self._comparison_export_failed)

    @staticmethod
    def _comparison_export_job(data, out, journal, formats, annotation="", size_mm=None, page_options=None):
        from .comparison import build_figure, write_tables
        from .figures import RENDER_LOCK
        from .origin_options import OriginOptions
        from .. import plotting

        write_tables(out, data, "comparison")
        with RENDER_LOCK:
            fig = workflow.configure_figure(build_figure(data, journal), annotation, size_mm, page_options=page_options)
            checks = plotting.check_figure(fig, journal)
            origin_export.write_plot_package(out, (data,), OriginOptions(),
                                             figure=fig, title="Comparison")
            plotting.save(fig, out / "comparison", formats, dpi=page_options.dpi if page_options else None)
        notes = [*data.warnings, "", *(f"{check.status}: {check.name}. {check.detail}" for check in checks)]
        (out / "comparison_notes.txt").write_text("\n".join(notes) + "\n", encoding="utf-8")

    def _comparison_exported(self, out, _result):
        self._exports -= 1
        self._sync_busy()
        self.toast.show_message(f"Exported to {out}.",
                                [("Open folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(out))))])

    def _comparison_export_failed(self, out, message, traceback):
        self._exports -= 1
        self._sync_busy()
        self._log_error(traceback)
        self.toast.show_message(f"Export failed: {message}")

    def _claim_folder(self, parent: Path, stem: str):
        """Create the results folder now, on this thread, under a name nothing else has: a folder or a
        file of that name means the next number. Choosing the name here and creating it later let two
        quick exports share one folder (review finding r04); a file of that name stopped the export
        without a word (r18)."""
        for k in range(1, 1000):
            out = parent / (f"{stem}_analysis" if k == 1 else f"{stem}_analysis_{k}")
            try:
                out.mkdir()
                return out
            except FileExistsError:
                continue
            except OSError as exc:
                msg = f"Could not create a results folder in {parent}: {exc.strerror or exc}"
                self.toast.show_message(msg)
                self._status(msg)
                return None
        self.toast.show_message(f"{parent} already holds 999 results folders for {stem}; choose another folder")
        return None

    @staticmethod
    def _export_job(run, out, opts, progress=None):
        from .figures import RENDER_LOCK
        with RENDER_LOCK:
            record = workflow.export(run, out, opts, progress)
        return record

    def _exported(self, token, record):
        dataset_id, out, opts, activity = token
        self._exports -= 1
        self._sync_busy()
        (out / "activity.txt").write_text("\n".join(activity) + "\n", encoding="utf-8")
        if self.record_by_id(dataset_id) is None:
            return
        fails = sum(1 for cs in record.get("figure_checks", {}).values() for c in cs if c["status"] == "fail")
        nfig = len(record.get("figures", {}))
        msg = f"Exported {nfig} figure{'s' if nfig != 1 else ''} and every table to {out}."
        if fails:
            msg += f" {fails} figure check{'s' if fails > 1 else ''} failed: see settings.json."
        self.results.activity.log(msg)
        actions = [("Open folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(out))))]
        if opts.origin:
            if origin_export._python_with_originpro():
                actions.append(("Build Origin project", lambda: self._build_origin(out / "origin")))
            elif platform_support.IS_WINDOWS:
                actions.append(("Set up Origin link", self.origin_setup))      # once; then Build appears here
        self.toast.show_message(msg, actions)
        if Motion.moving() and self.btn_export.isVisible():
            Ripple(self, self.btn_export, theme.tokens().primary)
        self._status("Export finished")

    def _export_failed(self, token, msg, tb):
        self._exports -= 1
        self._sync_busy()
        self._log_error(tb)
        rec = self.record_by_id(token[0])
        if rec is not None:
            self.results.activity.log(f"Export of {rec.path.name} failed: {msg}")
            if rec is self.rec:
                self.toast.show_message(f"Export failed: {msg}")

    def _build_origin(self, odir):
        self._busy(True, "Building the Origin project; Origin opens and closes by itself…")
        worker.start(worker.Job(odir, origin_export.build, odir),
                     done=lambda _, txt: (self._busy(False), self.toast.show_message(txt.splitlines()[-1] if txt else "Done")),
                     failed=lambda _, m, tb: (self._busy(False), self.toast.show_message(m)))

    # ---------------------------------------------------------------- misc
    def close_record(self, rec=None):
        closing = self.rec if rec is None else rec
        if closing not in self.records:
            return
        if not self.project.remove_references({closing.dataset_id}):
            return
        index = self.records.index(closing)
        self.records.remove(closing)
        self._forget_record(closing)
        self._refresh_plot_windows()
        if closing is self.rec:
            self.rec = self.records[min(index, len(self.records) - 1)] if self.records else None
            self._show_record()
        self._refresh_files()
        self._sync_busy()

    def close_all_records(self, *, force=False):
        if not force and not self.project.remove_references({rec.dataset_id for rec in self.records}):
            return
        for rec in self.records:
            self._forget_record(rec)
        self.records.clear()
        self.rec = None
        self.undo.clear()
        self._show_record()
        self._refresh_files()
        self._sync_busy()

    def _forget_record(self, rec):
        if self._ingesting is rec:
            self._ingesting = None
        rec._analysis_job = None
        rec.analysing = False
        self.studio.ticks.pop(rec.dataset_id, None)
        self.results.activity.log(f"Closed {rec.path.name}")

    def set_dataset_presentation(self, dataset_id: str, *, label=None, color=None):
        rec = self.record_by_id(dataset_id)
        if rec is None:
            return
        if color is not None:
            shade = QColor(color)
            if color and not shade.isValid():
                raise ValueError("Invalid dataset color")
            rec.color = shade.name() if color else None
        if label is not None:
            rec.display_label = label.strip()
        self._refresh_files()
        if rec is self.rec and self.stack.currentWidget() is not self.comparison and self.studio.comparison is None and self.studio.grid_page is None:
            self.title.setText(rec.label)

    def _rename_dataset(self, rec):
        if rec is not None:
            label, ok = QInputDialog.getText(self, "Rename dataset", "Display label", text=rec.label)
            if ok:
                self.set_dataset_presentation(rec.dataset_id, label=label)

    def _choose_dataset_color(self, rec):
        if rec is not None:
            color = QColorDialog.getColor(QColor(rec.display_color), self, "Dataset color")
            if color.isValid():
                self.set_dataset_presentation(rec.dataset_id, color=color.name())

    def update_dataset(self, rec, *, choose_file=False):
        from .dataset_update import prepare_update, revision, snapshot

        if rec.valid_run() is None or rec.analysing:
            return
        source = rec.update_source
        if choose_file:
            filename, _ = QFileDialog.getOpenFileName(self, "Choose an updated measurement file",
                                                      str(source or rec.path))
            if not filename:
                return
            source = Path(filename)
        if source is None or not source.is_file():
            QMessageBox.warning(self, "Measurement source unavailable",
                                "Use Update from another file… to choose the experimental source.")
            return
        source = source.resolve()
        if any(other is not rec and source in (other.update_source, other.path.resolve()) for other in self.records):
            QMessageBox.warning(self, "Measurement source already open", "This source belongs to another open dataset.")
            return
        token = revision(rec)
        self._status(f"Checking updated measurements for {rec.label}…")
        worker.start(worker.Job((rec, token), prepare_update, snapshot(rec), source),
                     done=self._dataset_update_ready, failed=self._dataset_update_failed)

    def _dataset_update_current(self, token):
        from .dataset_update import revision

        rec, before = token
        return rec in self.records and not rec.analysing and revision(rec) == before

    def _dataset_update_ready(self, token, update):
        if not self._dataset_update_current(token):
            self._status("The dataset changed while checking the replacement. Start the update again.")
            return
        dialog = QMessageBox(QMessageBox.Question if update.prefix else QMessageBox.Warning, "Update dataset",
                             update.preview(), QMessageBox.Cancel, self)
        dialog.setTextFormat(Qt.PlainText)
        if update.losses:
            dialog.setDetailedText(update.loss_details())
        apply = dialog.addButton("Update dataset" if update.prefix else "Replace dataset", QMessageBox.AcceptRole)
        dialog.setDefaultButton(QMessageBox.Cancel)
        dialog.exec()
        if dialog.clickedButton() is apply and self._dataset_update_current(token):
            self.undo.push(DatasetUpdateCommand(self, token[0], update.candidate))
        else:
            self._status("Dataset update cancelled.")

    def _dataset_update_failed(self, token, message, traceback):
        self._log_error(traceback)
        if self._dataset_update_current(token):
            self._status("Dataset update failed.")
            QMessageBox.warning(self, "Dataset update failed", message)

    def _file_menu(self, pos):
        item = self.files.itemAt(pos)
        if not item:
            return
        rec = self.records[self.files.row(item)]
        menu = styled_menu(QMenu(self))
        menu.addAction("Show in folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(rec.path.parent))))
        can_update = rec.valid_run() is not None and not rec.analysing and rec.loaded.compact_seg is None
        menu.addAction("Update dataset…", lambda: self.update_dataset(rec)).setEnabled(can_update)
        menu.addAction("Update from another file…", lambda: self.update_dataset(rec, choose_file=True)).setEnabled(can_update)
        menu.addAction("Rename dataset…", lambda: self._rename_dataset(rec))
        menu.addAction("Choose dataset color…", lambda: self._choose_dataset_color(rec))
        if rec.color:
            menu.addAction("Reset dataset color", lambda: self.set_dataset_presentation(rec.dataset_id, color=""))
        if rec is self.rec:
            menu.addAction("Apply metadata to all datasets…", self.answers_to_all)
        menu.addAction("Delete selected cycles…", lambda: self.delete_cycles_dialog(rec)).setEnabled(bool(rec.available_cycles()))
        menu.addSeparator()
        menu.addAction("Close", lambda: self.close_record(rec))
        menu.exec(self.files.mapToGlobal(pos))

    def show_palette(self):
        Palette(self, self.all_actions).exec()

    def toggle_theme(self):
        t = theme.DARK if theme.tokens().name == "light" else theme.LIGHT
        reveal = None
        if Motion.mode != "off" and self.isVisible():
            old = getattr(self, "_reveal", None)
            if old is not None:
                try:
                    old.hide(); old.deleteLater()
                except RuntimeError:
                    pass
            centre = self.btn_theme.mapTo(self, self.btn_theme.rect().center())
            reveal = self._reveal = ThemeReveal(self, self.grab(), centre)   # holds the old look while restyling
        theme.apply(QApplication.instance(), t)
        self.settings.setValue("theme", t.name)
        for v in self.views:
            v.restyle()
        self.strip.update()
        self.studio.restyle()
        self.comparison.restyle()
        for window in self.plot_windows:
            window.view.restyle()
        if self.stack.currentWidget() is self.cleaning:
            self.cleaning._plot()
        self.results.restyle()
        self.mapping.restyle()
        self._restyle_chrome()
        self._refresh_files()
        if self.rec:
            self._show_record()
        if reveal is not None:
            reveal.raise_()
            reveal.start(brand.RAMP_DARK[3] if t.name == "dark" else brand.RAMP_LIGHT[3])

    def guide(self):
        o, k, z = sc(QKeySequence.Open), sc("Ctrl+K"), sc(QKeySequence.Undo)
        QMessageBox.information(self, "Guide", (
            f"1  Open a file or folder ({o}, {sc('Ctrl+Shift+O')}), or drop it anywhere on the window.\n"
            "2  Answer the questions in the inspector. Each says what it unlocks; nothing is guessed.\n"
            "3  Pick cycles on the strip under the plots: click adds or removes, drag selects a range, "
            "double-click focuses. Or type 1, 2, 5:10, -1.\n"
            "4  Hover any curve: the measured point is read out under the plot.\n"
            f"5  Figures ({sc('Ctrl+9')}) shows each figure at true size with its journal checks. Export writes "
            "figures, every table, settings.json and an Origin folder to a new folder; nothing is overwritten.\n\n"
            f"{k} searches every action. [ and ] step through the selected cycles. A fits the data. "
            f"{z} undoes any answer, in the file it was given for.\n\n"
            "A cycle here is one charge paired with one discharge, numbered from 1. EC-Lab's own cycle "
            "counter can differ by one; the Branches table lists both."))

    def _sync_busy(self):
        pending = self._exports or any(
            rec.analysing or (rec.loaded is None and not rec.error) for rec in self.records)
        self._busy(pending)

    def _busy(self, on, text=None):
        self.busy.setVisible(bool(on))
        if text:
            self._status(text)
        elif not on:
            self._status("Ready")

    def _status(self, text):
        self.status_text.setText(text)

    def _recent(self):
        try:
            return json.loads(self.settings.value("recent", "[]"))
        except Exception:
            return []

    def _remember_recent(self, paths):
        rec = [str(p) for p in paths] + [p for p in self._recent() if p not in {str(x) for x in paths}]
        self.settings.setValue("recent", json.dumps(rec[:10]))
        self.empty.set_recent(rec[:10])

    def _log_error(self, tb):
        try:
            with open(ERROR_LOG, "a", encoding="utf-8") as fh:
                fh.write(tb + "\n")
        except Exception:
            pass

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._adapt()
        if self.toast.isVisible():
            self.toast.move(self.width() - self.toast.width() - 24, self.height() - self.toast.height() - 46)
        if self._intro is not None:
            self._intro.setGeometry(self.rect())
        if self.drop.isVisible():
            self.drop.setGeometry(self.rect())

    def _adapt(self):
        """Fit the frame to the window, so nothing is cut off from 1024 x 600 upwards.

        Width: the brand word, the shortcut hint and the folder button's word go first, then the view
        buttons lose padding and the file list leaves (see _panels). Height: below 820 points the cycle
        strip slims and the tables shrink; below 760 the tables fold to their tab row (a click opens
        them), so the plots keep a readable height."""
        w, h = self.width(), self.height()
        self.name.setVisible(w >= 1280)               # the mark stays; the word goes first on a narrow window
        self.search_key.setVisible(w >= 1220)
        self.search.setText("  Search actions" if w >= 1100 else "  Search")
        self.search.setMinimumWidth(220 if w >= 1180 else 160 if w >= 1100 else 116)
        self.btn_folder.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if w >= 1180 else Qt.ToolButtonIconOnly)
        self._compact_switcher(w < 1600, w < 1500)
        cls = "tall" if h >= 820 else "short" if h >= 760 else "low"
        self.strip.setFixedHeight(74 if cls == "tall" else 48)
        self.strip_hint.setVisible(cls == "tall" and w >= 1300)
        if cls != self._height_class:
            before, self._height_class = self._height_class, cls
            self._auto_folding = True
            try:
                if cls == "low" and not self.results.collapsed and self.panel_preferences["results"] is None:
                    self._auto_folded = True
                    self.results.set_collapsed(True)
                elif cls != "low" and before == "low" and self._auto_folded and self.results.collapsed:
                    self._auto_folded = False
                    self.results.set_collapsed(False)
            finally:
                self._auto_folding = False
        self._panels()
        if cls == "short" and not self.results.collapsed:
            total = sum(self.vsplit.sizes())
            if total > 0 and self.vsplit.sizes()[1] > 140:
                self.vsplit.setSizes([total - 130, 130])

    def _tables_folded(self, folded: bool):
        """The drawer folded or opened: the splitter gives the plots the room, or the tables theirs back."""
        self.act["tables"].setChecked(not folded)
        sizes = self.vsplit.sizes()
        total = sum(sizes)
        if folded:
            if sizes[1] > 60:
                self._tables_height = sizes[1]
            self.numerical_panel.set_open(False)
            self.vsplit.setSizes([max(total - Panel.extent, 0), Panel.extent])
        else:
            if not self._auto_folding:
                self._auto_folded = False
            self.numerical_panel.set_open(self._panel_shown("results", True))
            want = getattr(self, "_tables_height", 220 if self.height() >= 820 else 130)
            want = min(want, max(130, total // 2))
            self.vsplit.setSizes([max(total - want, 0), want])

    def toggle_tables(self, show: bool | None = None):
        show = not self.numerical_panel.open if show is None else show
        self._set_panel("results", show)


def main(argv=None):
    os.environ.setdefault("QT_API", "pyside6")
    os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")
    argv = list(sys.argv if argv is None else argv)
    platform_support.keep_a_log(argv)                  # no console (pythonw, Cyclara.exe, an .app): log to a file
    platform_support.set_app_id(brand.APP_ID)          # Windows: the taskbar shows Cyclara, not Python
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(STORE)
    app.setWindowIcon(app_icon())                      # macOS: the Dock icon while the app runs
    theme.load_fonts()
    app.setFont(theme.font(9.5))
    s = QSettings(STORE, "studio")
    Motion.load(STORE)
    if "--no-motion" in argv:
        Motion.mode = "off"
    worker.USE_PROCESSES = "--threads" not in argv     # files are read in a separate process
    app.aboutToQuit.connect(worker.shutdown)
    name = s.value("theme", "")
    if not name:
        name = "dark" if platform_support.system_prefers_dark() else "light"
    theme.apply(app, theme.DARK if name == "dark" else theme.LIGHT)
    win = MainWindow()
    if "--no-intro" not in argv and s.value("intro", "on") != "off":
        win.play_intro()                               # before show(), so the first frame is the intro
    geometry = s.value("geometry")
    if geometry is not None and win.restoreGeometry(geometry):
        win.show()                                     # where and how large it was last time, maximised included
    elif win.screen_is_small():
        win.showMaximized()                            # a laptop screen: all of it
    else:
        win.show()
    files = [Path(a) for a in argv[1:] if not a.startswith("-")]
    if files:
        win.open_paths(files)
    return app.exec()
