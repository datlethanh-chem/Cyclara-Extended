"""Composition dialogs and synchronised linear axes for Studio plots."""
from html import escape

import numpy as np
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QComboBox, QLabel, QLineEdit
from pyqtgraph import AxisItem

from ..composition import Composition, MODES, ProfileAxes, secondary_mapping
from ..formula import molar_mass
from .plot_controls import edit_fields

MATERIAL_FIELDS = (
    ("ion", "Alkali ion (Li, Na, K or custom)", str), ("formula", "Chemical formula (optional)", str),
    ("molar_mass_mode", "Molar mass mode", {"automatic": "Automatic from formula", "manual": "Manual override"}),
    ("molar_mass", "Reference molar mass (g/mol)", float), ("x0", "Initial apparent content x₀", float),
    ("electrons", "Electrons per ion", float),
    ("charge_reaction", "Electrode reaction during labelled charge",
     {"": "Choose a reaction", "insertion": "Alkali insertion", "extraction": "Alkali extraction"}),
    ("reference", "Reference mode", {"per_cycle": "Reset each cycle", "continuous": "Continuous"}),
    ("reference_cycle", "Anchor cycle (continuous mode)", int),
    ("start_branch", "Anchor at start of", {"first": "First recorded branch", "charge": "Charge", "discharge": "Discharge"}),
    ("overrides", "Cycle overrides (e.g. 3:0.8, 12:1.1)", str),
)
AXES_FIELDS = (
    ("mode", "Horizontal axes", MODES), ("reverse", "Reverse bottom axis", bool),
    ("label", "Bottom label", str), ("top_label", "Top label", str),
    ("low", "Bottom minimum (blank for auto)", float), ("high", "Bottom maximum (blank for auto)", float),
    ("major", "Bottom major tick interval", float), ("minor", "Bottom minor tick interval", float),
    ("top_major", "Top major tick interval", float), ("top_minor", "Top minor tick interval", float),
    ("precision", "Decimal places", int), ("font_size", "Font size (pt)", int), ("font_family", "Font family", str),
)


def _material_values(material, mass):
    values = (material.model_dump() if material is not None else dict(
        ion="Na", formula="", molar_mass=mass, x0=1., electrons=1., charge_reaction="",
        molar_mass_mode="manual" if mass is not None else "automatic", reference="per_cycle", reference_cycle=1, start_branch="first", overrides=[]))
    values["overrides"] = ", ".join(f"{cycle}:{value:g}" for cycle, value in values["overrides"])

    return values


def _material(fields):
    overrides = []
    for item in fields["overrides"].split(","):
        if item.strip():
            cycle, value = item.split(":")
            overrides.append((int(cycle), float(value)))
    mass = molar_mass(fields["formula"]) if fields["molar_mass_mode"] == "automatic" else fields["molar_mass"]
    return Composition.model_validate(fields | {"overrides": overrides, "molar_mass": mass})


def _mass_preview(panel):
    formula = panel.findChild(QLineEdit, "formula")
    mass = panel.findChild(QLineEdit, "molar_mass")
    mode = panel.findChild(QComboBox, "molar_mass_mode")
    form = mass.parentWidget().layout()
    note = QLabel()
    note.setWordWrap(True)
    note.setProperty("role", "muted")
    form.insertRow(form.getWidgetPosition(mass)[0] + 1, note)
    manual_value = mass.text()

    def refresh():
        automatic = mode.currentData() == "automatic"
        mass.setReadOnly(automatic)
        try:
            calculated = molar_mass(formula.text())
        except ValueError as exc:
            if automatic:
                mass.clear()
            message = str(exc) if formula.text().strip() or automatic else ""
        else:
            if automatic:
                mass.setText(f"{calculated:.10g}")
            message = "" if automatic else f"Formula gives {calculated:.6g} g/mol. Manual value is in use."
        note.setText(message)
        note.setVisible(bool(message))

    def change_mode():
        nonlocal manual_value
        if mode.currentData() == "automatic":
            manual_value = mass.text()
        elif manual_value:
            mass.setText(manual_value)
        refresh()

    formula.textChanged.connect(refresh)
    mode.currentIndexChanged.connect(change_mode)
    refresh()


def edit_material(parent, material, mass=None):
    return edit_fields(parent, "Composition parameters", MATERIAL_FIELDS, _material_values(material, mass),
                       _material, configure=_mass_preview)


def edit_profile(parent, axes, material, mass):
    angles = axes.model_dump()
    chemistry = _material_values(material, mass)
    field_group = {"Horizontal axes": list(angles), "Composition parameters": list(chemistry)}
    def validate(changes):
        axis_updates = {key: val for key, val in changes.items() if key in angles}
        material_updates = {key: val for key, val in changes.items() if key in chemistry}
        return (ProfileAxes.model_validate(angles | axis_updates),
                _material(chemistry | material_updates) if material_updates else material)
    return edit_fields(parent, "Profile axes and composition", (*AXES_FIELDS, *MATERIAL_FIELDS),
                       angles | chemistry, validate, changed_only=True, tabs=field_group, configure=_mass_preview)


def edit_axes(parent, axes):
    return edit_fields(parent, "Composition axis settings", AXES_FIELDS, axes.model_dump(), ProfileAxes.model_validate)


class CompositionTopAxis(AxisItem):
    def __init__(self):
        super().__init__("top")
        self.mapping = None
        self.precision = 3
        self.intervals = None
        self.mapping_scale = None
        self.enableAutoSIPrefix(False)

    def tickValues(self, lo, hi, size):
        if self.mapping is None:
            return super().tickValues(lo, hi, size)
        _, forward, inverse = self.mapping
        primary_log = self.linkedView().state["logMode"][0]
        left, right = sorted(float(v) for v in forward(np.power(10., [lo, hi]) if primary_log else [lo, hi]))
        options = self._cyclara_axis_options if getattr(self, "_cyclara_linked_range", False) else None
        if options is not None and options.low is not None:
            left, right = max(left, options.low), min(right, options.high)
        if right <= left:
            return []
        if options is not None and options.logarithmic:
            if right <= 0:
                return []
            floor = max(left, right / 1e12)
            decades = np.arange(np.ceil(np.log10(floor)), np.floor(np.log10(right)) + 1)
            ticks = [(1., np.power(10., decades))]
        elif self.intervals and self.intervals[0] and (right - left) / min(x for x in self.intervals if x) <= 500:
            ticks = [(step, np.arange(np.ceil(left / step), np.floor(right / step) + 1) * step)
                     for step in self.intervals if step]
            if len(ticks) > 1:
                step, minor = ticks[1]
                ratio = minor / ticks[0][0]
                ticks[1] = (step, minor[~np.isclose(ratio, np.round(ratio), rtol=0, atol=1e-9)])
        else:
            ticks = super().tickValues(left, right, size)
        scale = self.mapping_scale or abs(float(forward(1) - forward(0)))
        if primary_log:
            return [(spacing / scale, sorted(np.log10([v for v in inverse(values) if v > 0])))
                    for spacing, values in ticks]
        return [(spacing / scale, sorted(inverse(values))) for spacing, values in ticks]

    def tickStrings(self, values, scale, spacing):
        if self.mapping is None:
            return super().tickStrings(values, scale, spacing)
        if self.linkedView().state["logMode"][0]:
            values = np.power(10., values)
        return [f"{value:.{self.precision}f}" for value in self.mapping[1](values)]


def configure_axes(plot, axes, transform, *, title, frame=True, fit=True):
    pi = plot.getPlotItem()
    bottom, top = pi.getAxis("bottom"), pi.getAxis("top")
    mapping = secondary_mapping(transform, axes.mode) if transform is not None else None
    if isinstance(top, CompositionTopAxis):
        top.mapping = mapping
        top.mapping_scale = (abs(transform.slope) if axes.mode == "capacity_bottom" else 1 / abs(transform.slope)
                             ) if transform is not None else None
        top.precision = axes.precision
        top.intervals = axes.top_major, axes.top_minor
        top.setStyle(showValues=mapping is not None)
        top.showLabel(mapping is not None)
        top.picture = None
        top.update()
    pi.showAxis("top", mapping is not None or frame)
    pi.getViewBox().invertX(axes.reverse if axes.mode != "capacity" else False)
    if axes.mode == "capacity":
        return
    font = QFont(axes.font_family) if axes.font_family else QFont()
    font.setPointSize(axes.font_size)
    for axis in (bottom, top):
        axis.setTickFont(font)
    label_style = {"font-size": f"{axes.font_size}pt"}
    if axes.font_family:
        label_style["font-family"] = axes.font_family
    bottom.setLabel(text=escape(axes.label or title), **label_style)
    if mapping is not None:
        top.setLabel(text=escape(axes.top_label or mapping[0]), **label_style)
    bottom.tick_precision = axes.precision
    major, minor = axes.major, axes.minor
    lo, hi = pi.getViewBox().viewRange()[0] if axes.low is None else (axes.low, axes.high)
    if major and abs(hi - lo) / (minor or major) <= 500:
        bottom.setTickSpacing(levels=[(major, 0)] + ([(minor, 0)] if minor else []))
    if fit and axes.low is not None:
        plot.setXRange(axes.low, axes.high, padding=0)
