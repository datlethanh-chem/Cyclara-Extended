"""Comparison settings and scientific series shared by the plot and both exports."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field, replace
from math import isfinite

import numpy as np

from .. import plotting
from ..cycling import CAPACITY_UNITS, capacity_basis, cumulative_charge, cycle_capacity
from ..table import CELL_NAMES
from ..workflow import parse_cycles
from .views import ref_text

PLOTS = {
    "profiles": "Potential / voltage vs. capacity",
    "capacity": "Capacity vs. cycle",
    "efficiency": "Coulombic efficiency vs. cycle",
    "retention": "Capacity retention vs. cycle",
    "differential": "Differential capacity vs. potential",
}
BASES = {"absolute": "Absolute", "specific": "Gravimetric", "areal": "Areal"}
BRANCHES = {"both": ("charge", "discharge"), "charge": ("charge",), "discharge": ("discharge",)}
CURVES = {"profiles", "differential"}
DQU = {"absolute": "mAh/V", "specific": "mAh/(g V)", "areal": "mAh/(cm2 V)"}
LINE_STYLES = ("-", "--", "-.", ":")


@dataclass
class Member:
    enabled: bool = True
    cycles: str = "1"
    branch: str = "both"
    label: str = ""
    color: str = ""


@dataclass
class ComparisonSettings:
    members: dict[str, Member] = field(default_factory=dict)
    plot: str = "profiles"
    normalization: str = "absolute"
    complete_history: bool = True
    journal: str = "nature"
    formats: tuple[str, ...] = ("pdf", "svg", "png")

    def to_dict(self):
        data = asdict(self)
        data["formats"] = list(self.formats)
        return data

    @classmethod
    def from_dict(cls, data):
        fields = dict(data)
        fields["members"] = {key: Member(**member) for key, member in fields.get("members", {}).items()}
        if "formats" in fields:
            fields["formats"] = tuple(fields["formats"])
        return cls(**fields)


@dataclass(frozen=True)
class Series:
    dataset_id: str
    label: str
    color: str
    source: str
    sha256: str
    cycle: int | None
    branch: str
    x: np.ndarray
    y: np.ndarray
    style: str = "-"
    reference_cycle: int | None = None
    bin_mV: float | None = None

    @property
    def legend(self):
        cycle = f" · cycle {self.cycle}" if self.cycle is not None else ""
        branch = f" · {self.branch}" if self.branch else ""
        return f"{self.label}{cycle}{branch}"


@dataclass(frozen=True)
class ComparisonData:
    plot: str
    x_quantity: str
    x_unit: str
    y_quantity: str
    y_unit: str
    series: tuple[Series, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def xlabel(self):
        return axis_title(self.x_quantity, self.x_unit)

    @property
    def ylabel(self):
        return axis_title(self.y_quantity, self.y_unit)


def axis_title(quantity, unit):
    return f"{quantity} ({unit})" if unit else quantity


def _capacity_settings(settings, basis):
    mass, area = settings.active_mass_mg, settings.area_cm2
    if basis == "specific" and not (mass is not None and isfinite(mass) and mass > 0):
        return None
    if basis == "areal" and not (area is not None and isfinite(area) and area > 0):
        return None
    return replace(settings, active_mass_mg=mass if basis == "specific" else None,
                   area_cm2=area if basis == "areal" else None)


def _denominator(settings):
    basis = capacity_basis(settings)
    if basis == "specific":
        return settings.active_mass_mg * 1e-3
    if basis == "areal":
        return settings.area_cm2
    return 1.0


def _potential_conflict(run):
    """Require the user's configuration and reject a contradictory known EC-Lab channel."""
    column = run.tab.labels.get("potential", "")
    if run.tab.e is None or not column:
        return "no resolved potential/voltage signal"
    if column in ("Ece/V", "<Ece>/V"):
        return "the selected channel is counter-electrode potential"
    if not run.settings.terminal_voltage and (column in CELL_NAMES or column.startswith("derived:")):
        return "the resolved channel is cell voltage, incompatible with the half-cell answer"
    if (run.settings.terminal_voltage and column in ("Ewe/V", "<Ewe>/V")
            and any(name in run.tab.potentials for name in ("Ece/V", "<Ece>/V", *CELL_NAMES))):
        return "the resolved working-electrode channel is ambiguous for terminal voltage"
    return None


def _profile(run, branch, settings):
    x = plotting.capacity_basis(cumulative_charge(run.tab, run.seg, branch, run.settings.use_instrument_dq), settings)
    y = run.tab.e[branch.rows]
    gaps = np.flatnonzero(~run.seg.edges.supported[branch.start:branch.end]) + 1
    if gaps.size:
        x, y = np.insert(x, gaps, np.nan), np.insert(y, gaps, np.nan)
    return x, y


def _describe(items):
    return ", ".join(map(str, items[:12])) + ("…" if len(items) > 12 else "")


def collect(records, options: ComparisonSettings) -> ComparisonData:
    """Read existing runs. Never change the active dataset, its inputs or its selected cycles."""
    plot, basis = options.plot, options.normalization
    curves = plot in CURVES
    needs_capacity = plot in {"profiles", "capacity", "differential"}
    warnings, inputs, series = [], [], []
    potential = "Potential"
    counts = {}
    for rec in records:
        member = options.members.get(rec.dataset_id)
        if member is not None and member.enabled:
            label = member.label.strip() or rec.label
            counts[label] = counts.get(label, 0) + 1

    for rec in records:
        member = options.members.get(rec.dataset_id)
        if member is None or not member.enabled:
            continue
        label = member.label.strip() or rec.label
        if counts[label] > 1:
            label = f"{label} [{rec.dataset_id[:8]}]"
        run = rec.valid_run()
        if run is None:
            warnings.append(f"{label}: results unavailable ({rec.analysis_status}).")
            continue
        if not (run.settings.terminal_voltage or run.settings.reference):
            warnings.append(f"{label}: confirm the cell configuration and, for half-cells, the reference.")
            continue
        if curves and (problem := _potential_conflict(run)):
            warnings.append(f"{label}: {problem}.")
            continue
        settings = _capacity_settings(run.settings, basis) if needs_capacity else run.settings
        if settings is None:
            required = "active-material mass" if basis == "specific" else "electrode area"
            warnings.append(f"{label}: {BASES[basis].lower()} capacity requires a confirmed positive {required}.")
            continue
        available = run.all_cycles
        missing = []
        selected = (available if not curves and options.complete_history
                    else parse_cycles(member.cycles, available, missing, report_ranges=True))
        if missing:
            warnings.append(f"{label}: missing cycles, clipped ranges or invalid entries: {_describe(missing)}.")
        if not selected:
            warnings.append(f"{label}: no available cycles for this selection.")
            continue
        inputs.append((rec, member, label, run, settings, selected))

    configurations = {run.settings.terminal_voltage for _, _, _, run, _, _ in inputs}
    references = {ref_text(run.settings.reference) for _, _, _, run, _, _ in inputs if run.settings.reference}
    references_cycles = {run.settings.reference_cycle for _, _, _, run, _, _ in inputs}
    blocked = False
    if len(configurations) > 1:
        warnings.append("Incompatible cell configurations. Enable only half-cells or only full cells.")
        blocked = True
    if len(references) > 1:
        warnings.append("Different potential reference scales: " + ", ".join(sorted(references)) + ".")
        blocked |= curves
    if plot == "retention" and len(references_cycles) > 1:
        detail = ", ".join(f"{label}: {run.settings.reference_cycle}" for _, _, label, run, _, _ in inputs)
        warnings.append(f"Incompatible retention baselines ({detail}). Select cells with the same reference cycle.")
        blocked = True
    if configurations == {True}:
        potential = "Cell voltage"
    elif len(references) == 1 and configurations == {False}:
        potential = f"Potential vs. {next(iter(references))}"
    if plot == "differential":
        bins = sorted({run.dqde_mv for _, _, _, run, _, _ in inputs})
        if len(bins) > 1:
            warnings.append("Different dQ/dE bin widths (mV): " + ", ".join(f"{v:g}" for v in bins) + ".")

    if not blocked:
        for rec, member, label, run, settings, cycles in inputs:
            _collect_cell(series, warnings, plot, basis, rec, member, label, run, settings, cycles)
        if plot == "retention" and series:
            warnings.append(f"Retention uses each cell’s own discharge capacity at reference cycle "
                            f"{next(iter(references_cycles))}.")

    cap = CAPACITY_UNITS[basis]
    quantities = {
        "profiles": ("Capacity", cap, potential, "V"),
        "capacity": ("Cycle", "", "Capacity", cap),
        "efficiency": ("Cycle", "", "Coulombic efficiency", "%"),
        "retention": ("Cycle", "", "Capacity retention", "%"),
        "differential": (potential, "V", "dQ/dV" if configurations == {True} else "dQ/dE", DQU[basis]),
    }
    return ComparisonData(plot, *quantities[plot], tuple(series), tuple(warnings))


def _collect_cell(series, warnings, plot, basis, rec, member, label, run, settings, cycles):
    branches = BRANCHES[member.branch]
    before = len(series)

    def add(x, y, *, cycle=None, branch="", style="-", ref=None, bin_width=None):
        if np.any(np.isfinite(x) & np.isfinite(y)):
            series.append(Series(rec.dataset_id, label, member.color or rec.display_color, rec.source_name,
                                 rec.source_fingerprint, cycle, branch, np.array(x), np.array(y), style, ref, bin_width))

    if plot in CURVES:
        pairs = {pair.index: pair for pair in run.seg.pairs}
        differential = {}
        withheld = set()
        if plot == "differential":
            resolved, withheld = run.dqde_and_withheld(cycles)
            differential = {(cycle, cv.direction): cv for cycle, cv in resolved}
        unavailable, partial, no_dqde = [], [], []
        for index, cycle in enumerate(cycles):
            for side in branches:
                branch = getattr(pairs[cycle], side)
                if branch is None:
                    unavailable.append(f"{cycle} {side}")
                    continue
                style = LINE_STYLES[(index * 2 + (side == "discharge") + index // 2) % len(LINE_STYLES)]
                if plot == "profiles":
                    x, y = _profile(run, branch, settings)
                    if not branch.complete or branch.unsupported_edges:
                        partial.append(f"{cycle} {side}")
                    add(x, y, cycle=cycle, branch=side, style=style)
                elif (cycle, side) in withheld:
                    no_dqde.append(f"{cycle} {side}")
                else:
                    cv = differential[(cycle, side)]
                    if cv.basis != DQU[capacity_basis(run.settings)]:
                        no_dqde.append(f"{cycle} {side} (unexpected units)")
                        continue
                    factor = _denominator(run.settings) / _denominator(settings)
                    add(cv.voltage_V, cv.dqdv * factor, cycle=cycle, branch=side, style=style, bin_width=cv.bin_mV)
        for entries, reason in ((unavailable, "branches unavailable"), (partial, "partial profiles or unsupported intervals"),
                                (no_dqde, "dQ/dE withheld")):
            if entries:
                warnings.append(f"{label}: {reason}: {_describe(entries)}.")
    else:
        rows = {row.cycle: row for row in run.an.cycles}
        xs = np.array(sorted(cycles))
        if plot == "capacity":
            for side in branches:
                values = [cycle_capacity(rows[c], side, settings) if c in rows and rows[c].complete else None for c in xs]
                add(xs, np.array(values, dtype=float), branch=side)
                missing = [c for c, value in zip(xs, values) if value is None]
                if missing:
                    warnings.append(f"{label}: {side} capacity unavailable at cycles {_describe(missing)}.")
        else:
            name = "coulombic_efficiency_pct" if plot == "efficiency" else "capacity_retention_pct"
            values = [getattr(rows[c], name, None) if c in rows else None for c in xs]
            add(xs, np.array(values, dtype=float), ref=settings.reference_cycle if plot == "retention" else None)
            missing = [c for c, value in zip(xs, values) if value is None]
            if missing:
                warnings.append(f"{label}: {PLOTS[plot].split(' vs.')[0]} unavailable at cycles {_describe(missing)}.")
    if len(series) == before:
        warnings.append(f"{label}: no plottable data for these cycles and branches.")


def write_csv(path, data: ComparisonData):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("dataset_id", "dataset_label", "source_file", "source_sha256", "cycle", "branch",
                         "x_quantity", "x_unit", "x", "y_quantity", "y_unit", "y", "reference_cycle", "bin_mV"))
        for trace in data.series:
            for x, y in zip(trace.x, trace.y):
                cycle = trace.cycle if trace.cycle is not None else int(x)
                writer.writerow((trace.dataset_id, trace.label, trace.source, trace.sha256, cycle, trace.branch,
                                 data.x_quantity, data.x_unit, x if np.isfinite(x) else "",
                                 data.y_quantity, data.y_unit, y if np.isfinite(y) else "",
                                 trace.reference_cycle, trace.bin_mV))


def build_figure(data: ComparisonData, journal):
    """Use Cyclara's publication style and the same numeric arrays as PyQtGraph and CSV."""
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    plotting.apply_style(journal)
    width = plotting.col_width("double", journal)
    fig, ax = plt.subplots(figsize=(width, width * 0.63), layout="constrained")
    for trace in data.series:
        if data.plot in CURVES:
            ax.plot(trace.x, trace.y, color=trace.color, linestyle=trace.style, label=trace.legend)
        else:
            charge = trace.branch == "charge"
            ax.plot(trace.x, trace.y, linestyle="none", marker="o" if charge else "s",
                    color=trace.color, markerfacecolor="none" if charge else trace.color,
                    label=trace.legend)
    plotting.box(ax, data.xlabel, data.ylabel)
    ax.xaxis.label.set_parse_math(False)
    ax.yaxis.label.set_parse_math(False)
    if data.plot not in CURVES:
        ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    if data.series:
        legend = ax.legend(loc="lower left", bbox_to_anchor=(0, 1.01), ncols=min(3, len(data.series)))
        for label in legend.get_texts():
            label.set_parse_math(False)
    return fig
