"""Dataset settings and shared plot series for the GITT workspace."""
from typing import Literal

import numpy as np
from pydantic import Field

from .. import gitt
from ..cleaning import exclude_voltage
from ..table import with_potential
from .plot_edit import AxisOptions, Options, PlotAppearance


PLOTS = {
    "raw": "Potential vs. time",
    "pulse": "Pulse and relaxation",
    "sqrt_time": "Potential vs. √t",
    "diffusion": "Apparent chemical diffusivity (D_app)",
    "equilibrium": "Equilibrium potential",
    "instantaneous": "Instantaneous/apparent resistance",
    "polarisation": "Polarisation resistance",
    "slope": "Relaxation slope",
}
AXES = {"step": "GITT step", "capacity": "Specific capacity", "equilibrium": "Equilibrium potential",
        "alkali": "Alkali content"}
DIFFUSION_METHODS = {"original": "Conventional GITT", "sqrt_time": "√t fitting", "both": "Compare both methods"}
DIFFUSION_LABELS = {"original": "Conventional GITT", "sqrt_time": "√t fit"}
LEGACY_DIFFUSION_LABELS = {"original": "Legacy notebook", "sqrt_time": "Legacy √t fit"}
LEGACY_DIFFUSION_METHODS = LEGACY_DIFFUSION_LABELS | {"both": "Compare legacy methods"}
METRICS = {
    "diffusion": ("Apparent chemical diffusivity D_app", "cm²/s", lambda pulse: pulse.summary.diffusion_cm2_s),
    "equilibrium": ("Equilibrium potential", "V", lambda pulse: pulse.summary.equilibrium_V),
    "instantaneous": ("Instantaneous/apparent resistance", "Ω", lambda pulse: pulse.kinetic.instantaneous_ohm),
    "polarisation": ("Total pulse polarisation resistance", "Ω", lambda pulse: pulse.kinetic.polarisation_ohm),
    "slope": ("Relaxation slope", "mV/h", lambda pulse: pulse.relaxation.slope_mV_h),
}


def trend_axes(ion, kinetic):
    return {
        "step": ("GITT step", "", lambda row: row.step),
        "capacity": ("Specific capacity", "mAh/g", lambda row: row.accumulated_mAh_g),
        "equilibrium": ("Equilibrium potential", "V", lambda row: row.equilibrium_V),
        "alkali": (f"{ion} content " + ("before pulse" if kinetic else "after pulse"), "x",
                   lambda row: row.alkali_before_pulse if kinetic else row.alkali_after_pulse),
    }


def trend_methods(rec, metric, method, steps, display):
    """Return labels and getters for cached GITT results, including the requested diffusivity methods."""
    _, _, original = METRICS[metric]
    if metric != "diffusion":
        return (("", original),), {}
    methods = [("original", original)] if method != "sqrt_time" else []
    fits = {}
    if method != "original":
        fits = {step: fit.summary for step, fit in dataset_sqrt_fits(rec, display, steps).items()}
        methods.append(("sqrt_time", lambda pulse: fits[pulse.summary.step].sqrt_diffusion_cm2_s))
    return methods, fits


class Display(Options):
    plot: Literal["raw", "pulse", "sqrt_time", "diffusion", "equilibrium", "instantaneous", "polarisation", "slope"] = "raw"
    axis: Literal["step", "capacity", "equilibrium", "alkali"] = "step"
    direction: Literal["both", "charge", "discharge"] = "both"
    pulse: int = Field(default=1, ge=1)
    current: bool = False
    fit: bool = True
    relative_time: bool = True
    diffusion_method: Literal["original", "sqrt_time", "both"] = "original"
    shared_interval: gitt.FitInterval = Field(default_factory=gitt.FitInterval)
    pulse_intervals: dict[str, gitt.FitInterval] = Field(default_factory=dict)

    @property
    def appearance_key(self):
        return f"gitt:{self.plot}" if self.plot in {"raw", "pulse", "sqrt_time"} else f"gitt:{self.plot}:{self.axis}"

    def interval_for(self, pulse):
        return self.pulse_intervals.get(str(pulse.summary.pulse_start_row), self.shared_interval)


def effective_parameters(rec):
    params, composition, settings = rec.gitt_parameters, rec.composition, rec.effective_settings()
    inherited = {"mass_mg": settings.active_mass_mg, "area_cm2": settings.area_cm2,
                 "molar_mass": settings.molar_mass_g_mol or (composition.molar_mass if composition else None),
                 "reference_molar_mass": composition.molar_mass if composition else None,
                 "ion": composition.ion if composition else "Na",
                 "initial_x": composition.x0 if composition else None,
                 "electrons": composition.electrons if composition else (settings.electrons or 1.),
                 "charge_decreases_x": composition.charge_reaction == "extraction" if composition else True}
    return params.model_copy(update={key: value for key, value in inherited.items() if getattr(params, key) is None})


def dataset_analysis(rec):
    if rec.loaded is None or rec.loaded.tab is None:
        return None, gitt.Analysis()
    params, settings = effective_parameters(rec), rec.effective_settings()
    source = rec.loaded.tab
    key = (settings.charge, settings.potential_role, rec.voltage_exclusions, params)
    cached = rec._gitt_cache
    if cached is None or cached[0] is not source or cached[1] != key:
        table = with_potential(source, settings.potential_role)
        if table.e is not None and rec.voltage_exclusions:
            table = exclude_voltage(table, rec.voltage_exclusions)
        sign = {"ox": 1, "red": -1, "positive": 1, "negative": -1}.get(settings.charge)
        cached = rec._gitt_cache = source, key, table, gitt.analyse(table, params, sign), {}
    return cached[2], cached[3]


def dataset_sqrt_fits(rec, display, steps):
    table, analysis = dataset_analysis(rec)
    cache = rec._gitt_cache[4]
    length = rec._gitt_cache[1][-1].diffusion_length_cm
    legacy = rec.gitt_parameters.diffusion_version == "legacy"
    fits = {}
    for step in steps:
        pulse = analysis.pulses[step - 1]
        interval = display.interval_for(pulse)
        cached = cache.get(step)
        if cached is None or cached[0] != interval:
            reference = analysis.legacy_preceding_equilibria[step - 1] if legacy else None
            fit = gitt.fit_sqrt_time(table, pulse, interval, length, reference)
            cached = cache[step] = interval, fit
        fits[step] = cached[1]
    return fits


def appearance_for(rec, display):
    return rec.plot_appearance.get(display.appearance_key) or PlotAppearance(
        y=AxisOptions(logarithmic=display.plot == "diffusion"))


def plot_data(rec, display, appearance=None):
    from .comparison import ComparisonData, Series

    table, analysis = dataset_analysis(rec)
    appearance = appearance or appearance_for(rec, display)
    ions = effective_parameters(rec).ion
    legacy = rec.gitt_parameters.diffusion_version == "legacy"
    series = []

    def add(target, label, track, x, y, numbers, *, branch="", color=None, marker="none", line="-", scope="row:"):
        x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        if not (np.isfinite(x) & np.isfinite(y)).any():
            return
        excluded = (np.array([f"{scope}{row}" in rec.plot_masks for row in numbers])
                    if rec.plot_masks else np.zeros(len(x), dtype=bool))
        target.append(Series(rec.dataset_id, label, color or rec.display_color, rec.source_name,
                             rec.source_fingerprint, None, branch, x, y, line, plot="gitt", point_scope=scope,
                             point_numbers=np.asarray(numbers), excluded=excluded, default_symbol=marker, track_id=track))

    voltage_title = "Cell voltage" if rec.effective_settings().terminal_voltage else (
        f"Potential vs. {rec.effective_settings().reference}" if rec.effective_settings().reference else "Measured potential")
    exclusions = ({rec.dataset_id: [gitt.original_row(table, row) for row in sorted(table.excluded_voltage_rows)]}
                  if table is not None and table.excluded_voltage_rows else {})
    if display.plot == "raw":
        extra, auxiliary = [], None
        if table is not None:
            # Keep raw measurements in acquisition order and visibly break at known interruptions.
            gaps = np.flatnonzero(gitt.measurement_breaks(table)) + 1
            x = np.insert(table.t, gaps, np.nan) if len(gaps) else table.t
            rows = np.insert(np.arange(table.n), gaps, -1) if len(gaps) else np.arange(table.n)
            if table.e is not None:
                add(series, voltage_title, "potential", x, np.insert(table.e, gaps, np.nan) if len(gaps) else table.e, rows)
            if display.current and table.i is not None:
                current = table.i * 1000
                add(extra, "Current", "current", x, np.insert(current, gaps, np.nan) if len(gaps) else current,
                    rows, color="#D55E00")
            if extra:
                right = appearance.model_copy(update={"y": appearance.right, "legend_layout": type(appearance.legend_layout)()})
                auxiliary = ComparisonData("gitt", "Time", "s", "Current", "mA", tuple(extra), appearance=right)
        return ComparisonData("gitt", "Time", "s", voltage_title, "V", tuple(series), analysis.warnings,
                              appearance, exclusions, auxiliary=auxiliary)

    if display.plot == "sqrt_time":
        if display.pulse > len(analysis.pulses):
            return ComparisonData("gitt", "√t from pulse start", "√s", voltage_title, "V",
                                  warnings=("Select a detected pulse.",), appearance=appearance)
        pulse = analysis.pulses[display.pulse - 1]
        fit = dataset_sqrt_fits(rec, display, (display.pulse,))[display.pulse]
        summary = fit.summary
        x = np.sqrt(table.t[pulse.start:pulse.end + 1] - table.t[pulse.start])
        if table.e is not None:
            add(series, "Measured potential", "sqrt_measurements", x, table.e[pulse.start:pulse.end + 1],
                np.arange(pulse.start, pulse.end + 1), marker="circle", line="none")
        points = gitt.sqrt_fit_points(table, pulse, fit)
        if points:
            add(series, "Linear fit", "sqrt_fit", [point.sqrt_time_sqrt_s for point in points], fit.predicted,
                [-1] * len(points), color="#D55E00")
        interval = f"{summary.fit_start_s:g}–{summary.fit_end_s:g} s"
        detail = summary.fit_status
        if summary.slope_V_sqrt_s is not None:
            r2 = "unavailable" if summary.r_squared is None else f"{summary.r_squared:.5g}"
            detail = (f"Slope {summary.slope_V_sqrt_s:.6g} V/√s · intercept {summary.intercept_V:.6g} V "
                      f"· R² {r2} · {summary.points} points")
        warnings = (f"Fit interval {interval}. {detail}", summary.diffusion_status)
        if legacy:
            warnings += (gitt.LEGACY_WARNING,)
        return ComparisonData("gitt", "√t from pulse start", "√s", voltage_title, "V", tuple(series),
                              warnings, appearance, exclusions,
                              gitt_sqrt_fits=(summary,), gitt_sqrt_points=points)

    if display.plot == "pulse":
        pulse = analysis.pulses[display.pulse - 1] if display.pulse <= len(analysis.pulses) else None
        time_title = "Time from pulse start" if display.relative_time else "Time"
        warnings = ("Select a detected pulse.",) if pulse is None else (pulse.summary.reason or "Pulse and relaxation.",)
        if pulse is not None and table.e is not None:
            zero = table.t[pulse.start] if display.relative_time else 0.
            regions = [("Pulse", "pulse", pulse.start, pulse.end + 1, "#0072B2")]
            if pulse.stop > pulse.end + 1:
                regions.append(("Relaxation", "relaxation", pulse.end, pulse.stop, "#009E73"))
            for label, track, start, stop, color in regions:
                rows = np.arange(start, stop)
                add(series, label, track, table.t[rows] - zero, table.e[rows], rows, color=color)
            for index, row in enumerate(pulse.points, 1):
                if row is None:
                    continue
                add(series, f"E{index}", f"e{index}", [table.t[row] - zero], [table.e[row]], [row],
                    marker="circle", line="none", color=("#CC79A7", "#D55E00", "#009E73", "#0072B2")[index - 1])
            if display.fit and pulse.fitted is not None and not pulse.summary.excluded:
                x, y = pulse.fitted
                add(series, "Relaxation tail fit", "fit", np.asarray(x) - zero, y, [-1, -1], line="--", color="#777777")
        return ComparisonData("gitt", time_title, "s", voltage_title, "V", tuple(series), warnings, appearance, exclusions)

    kinetic = display.plot in {"instantaneous", "polarisation"}
    horizontal, x_unit, get_x = trend_axes(ions, kinetic)[display.axis]
    vertical, y_unit, _ = METRICS[display.plot]
    if legacy and display.plot == "diffusion":
        vertical = "Legacy diffusivity"
    groups = {}
    for pulse in analysis.pulses:
        row = pulse.summary
        if display.direction == "both" or display.direction == row.direction:
            groups.setdefault((row.direction, row.segment), []).append(pulse)
    steps = (pulse.summary.step for pulses in groups.values() for pulse in pulses)
    methods, fits = trend_methods(rec, display.plot, display.diffusion_method, steps, display)
    for (branch, segment), pulses in groups.items():
        for method, getter in methods:
            title = f"{branch.capitalize()} · segment {segment}"
            if method:
                title += " · " + (LEGACY_DIFFUSION_LABELS if legacy else DIFFUSION_LABELS)[method]
            add(series, title, f"sqrt:{segment}" if method == "sqrt_time" else str(segment),
                [get_x(pulse.summary) for pulse in pulses],
                [None if pulse.summary.excluded else getter(pulse) for pulse in pulses],
                [pulse.summary.step for pulse in pulses], color="#0072B2" if branch in {"charge", "positive"} else "#D55E00",
                marker="square" if method == "sqrt_time" else "circle", line="--" if method == "sqrt_time" else "-", scope="")
    warnings = analysis.warnings
    if display.plot == "diffusion":
        if not legacy:
            warnings += ("D_app uses E4 − E0 with an initial or immediately preceding valid equilibrium.",)
        warnings += ("See GITT summary or √t fits for unavailable values.",)
    if not series:
        warnings += (f"No valid {vertical.lower()} values on the selected horizontal axis.",)
    if appearance.y.logarithmic and any(np.any(trace.y <= 0.) for trace in series):
        warnings += ("Non-positive values are visible on a linear axis.",)
    return ComparisonData("gitt", horizontal, x_unit, vertical, y_unit, tuple(series), warnings, appearance, exclusions,
                          gitt_sqrt_fits=tuple(sorted(fits.values(), key=lambda fit: fit.step)))


def collect_study(records, settings):
    from .comparison import ComparisonData

    display = settings.gitt_display or Display()
    selected = [rec for rec in records if rec.dataset_id in settings.members and settings.members[rec.dataset_id].enabled]
    if len(selected) != 1:
        return ComparisonData("gitt", "", "", "", "", warnings=("Select one dataset for the GITT plot.",))
    return plot_data(selected[0], display, settings.appearance.get(display.appearance_key))
