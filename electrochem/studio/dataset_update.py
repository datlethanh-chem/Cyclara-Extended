"""Stage dataset replacements and carry forward only traceable measurement references."""
from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass, replace

import numpy as np

from .. import workflow
from ..readers.profile import ImportProfile
from .gitt_data import dataset_analysis


UPDATE_FIELDS = (
    "path", "update_source", "captured_measurements", "loaded", "run", "run_settings", "profile",
    "display_label", "focus_cycle", "voltage_exclusions", "draft_voltage_exclusions",
    "automatic_voltage_exclusions", "draft_automatic_voltage_exclusions", "plot_masks",
    "differential", "gitt_parameters", "gitt_display", "_gitt_cache",
)
ROW_FIELDS = ("t", "i", "e", "ns", "mode", "oxred", "error", "half_cycle", "cycle",
              "q_instrument", "dq", "temperature")
MASK_FIELDS = ("voltage_exclusions", "draft_voltage_exclusions", "automatic_voltage_exclusions",
               "draft_automatic_voltage_exclusions")


def snapshot(rec):
    saved = copy(rec)
    saved.answers = replace(rec.answers)
    saved.plot_masks = set(rec.plot_masks)
    saved.plot_appearance = dict(rec.plot_appearance)
    if rec._gitt_cache is not None:
        saved._gitt_cache = (*rec._gitt_cache[:4], rec._gitt_cache[4].copy())
    if rec.run is not None:
        saved.run = replace(rec.run, selected=list(rec.run.selected), _curve_cache=rec.run._curve_cache.copy())
    return saved


def revision(rec):
    """Inputs that must still match when a background candidate is approved."""
    return (id(rec.loaded), rec._analysis_revision, rec.effective_settings(), rec.differential,
            rec.gitt_parameters, rec.gitt_display, rec.cycles_spec, rec._cycles_explicit,
            rec.focus_cycle, rec.label, frozenset(rec.plot_masks), rec.cleaning_auto_exclude, rec.cleaning_auto_pending,
            *(getattr(rec, key) for key in MASK_FIELDS))


def match_rows(old, new):
    """Prefer a verified prefix. Otherwise require unique, ordered measurement tuples."""
    columns = [(getattr(old, name), getattr(new, name)) for name in ROW_FIELDS]
    columns.extend((old.potentials[key], new.potentials[key]) for key in sorted(old.potentials.keys() & new.potentials.keys()))
    same_channels = (all((a is None) == (b is None) for a, b in columns)
                     and old.potentials.keys() == new.potentials.keys())
    pauses = tuple(np.isin(np.arange(table.n), table.paused) if table.paused is not None else np.zeros(table.n, dtype=bool)
                   for table in (old, new))
    common = [(a, b) for a, b in columns if a is not None and b is not None] + [pauses]
    if new.n >= old.n and all(np.array_equal(a, b[:old.n], equal_nan=True) for a, b in common):
        return np.arange(old.n), same_channels, same_channels

    positions = np.full(old.n, -1, dtype=int)
    if not any(a is not None and b is not None for a, b in columns[1:3]):
        return positions, False, same_channels

    def unique(table, side):
        arrays = [pair[side] for pair in common]
        rows = {}
        for index, values in enumerate(zip(*arrays)):
            if np.isfinite(table.t[index]):
                key = tuple(None if np.isnan(value) else value for value in values)
                rows[key] = index if key not in rows else -1
        return rows

    left, right = unique(old, 0), unique(new, 1)
    for key, index in left.items():
        if index >= 0:
            positions[index] = right.get(key, -1)
    indices = np.flatnonzero(positions >= 0)
    if np.any(np.diff(positions[indices]) <= 0):
        positions[:] = -1            # ambiguous reordered histories cannot anchor edits safely
    return positions, False, same_channels


@dataclass
class Update:
    candidate: object
    previous_rows: int
    previous_cycles: int
    matched: int
    prefix: bool
    same_channels: bool
    hours_added: float
    losses: Counter
    examples: dict

    def preview(self):
        new = self.candidate
        text = (f"Measurements   {self.previous_rows:,} → {new.loaded.tab.n:,}\n"
                f"Complete cycles   {self.previous_cycles:,} → {len(new.complete_cycles()):,}\n"
                f"Experimental duration change   {self.hours_added:+.3g} h\n")
        if self.prefix:
            text += "The previous measurements match the beginning of the replacement."
        else:
            missing = self.previous_rows - self.matched
            text += (f"{self.matched:,} previous measurements could be matched. "
                     f"{missing:,} changed, disappeared, or could not be matched reliably.")
            if not self.same_channels:
                text += "\nThe available measurement channels differ."
            text += "\n\nConfirm that this replacement belongs to the same experiment."
        if self.losses:
            text += "\n\nEntries that could not be carried forward\n"
            text += "\n".join(f"• {label}   {count}" for label, count in sorted(self.losses.items()))
        return text

    def loss_details(self):
        return "\n".join(f"{label} · {', '.join(entries)}" + (" …" if len(entries) < self.losses[label] else "")
                         for label, entries in sorted(self.examples.items()))


def _keep_curve_cache(old, new, prefix):
    previous, current = old.run, new.run
    if (not prefix or previous.settings != current.settings or previous.interpolation != current.interpolation
            or previous.dqde_mv != current.dqde_mv or previous.tab.excluded_voltage_rows != current.tab.excluded_voltage_rows):
        return
    complete = set(old.complete_cycles()) & set(new.complete_cycles())
    pairs = {pair.index: pair for pair in previous.seg.pairs}
    reusable = set()
    for pair in current.seg.pairs:
        earlier = pairs.get(pair.index)
        if pair.index in complete and earlier == pair:
            for branch in (pair.charge, pair.discharge):
                if branch is not None:
                    edges = slice(max(0, branch.start - 1), branch.end)
                    if np.array_equal(previous.seg.edges.supported[edges], current.seg.edges.supported[edges]):
                        reusable.add((pair.index, branch.index))
    current._curve_cache = {key: value for key, value in previous._curve_cache.items() if key[:2] in reusable}
    current._cached_grid_points = sum(len(curve.voltage_V) for curve in current._curve_cache.values() if curve is not None)


def prepare_update(old, path):
    from .project import file_stamp

    if old.loaded.compact_seg is not None:
        raise ValueError("This dataset has permanently deleted cycles. Keep the reduced dataset and open the newer file separately.")
    mapping = old.import_mapping
    profile = ImportProfile.model_validate(mapping) if mapping and "bindings" in mapping else None
    stamp = file_stamp(path)
    # Prefer the user's confirmed mapping, then let the ordinary reader recognize
    # an independently supported format if the replacement has a different layout.
    try:
        loaded = workflow.open_file(path, profile=profile)
    except (OSError, ValueError, RuntimeError):
        if profile is None:
            raise
        loaded = workflow.open_file(path)
    if stamp != file_stamp(path):
        raise ValueError("The measurement file changed while it was being read. Try the update again.")
    if loaded.tab is None or not loaded.tab.n:
        raise ValueError("The replacement needs a confirmed import mapping or contains no measurements.")

    positions, prefix, same_channels = match_rows(old.loaded.tab, loaded.tab)
    losses = Counter()
    examples = defaultdict(list)

    def lost(category, reference):
        losses[category] += 1
        if len(examples[category]) < 12:
            examples[category].append(reference)

    def row(index, category):
        if 0 <= index < len(positions) and positions[index] >= 0:
            return int(positions[index])
        lost(category, f"row {index + 1}")
        return None

    new = snapshot(old)
    new.path, new.update_source, new.loaded = path, path, loaded
    new.captured_measurements = True
    new.profile = loaded.meta.get("profile")
    if old.label != new.label:
        new.display_label = old.label

    for name in MASK_FIELDS:
        setattr(new, name, frozenset(mapped for value in getattr(old, name)
                                    if (mapped := row(value, name.replace("_", " "))) is not None))
    new.differential = replace(old.differential, keep_rows=tuple(
        mapped for index in old.differential.keep_rows if (mapped := row(index, "dQ/dV keep points")) is not None))
    if smoothing := old.differential.smoothing:
        new.differential = replace(new.differential, smoothing=replace(smoothing, rows=tuple(
            mapped for index in smoothing.rows if (mapped := row(index, "manual voltage smoothing")) is not None)))
    new.plot_masks = set()
    for key in old.plot_masks:
        scope, _, index = key.partition(":")
        if scope == "row":
            if (mapped := row(int(index), "display measurement masks")) is not None:
                new.plot_masks.add(f"row:{mapped}")
        elif old.source_fingerprint == new.source_fingerprint:
            new.plot_masks.add(key)
        else:
            lost("derived curve display masks", f"point {index} on curve {scope[:8]}")

    settings = new.effective_settings()
    new.run = workflow.analyse_file(loaded, settings, dqde_mv=new.differential.bin_mV,
                                   excluded_voltage_rows=new.voltage_exclusions, interpolation=new.analysis_interpolation())
    new.run_settings = replace(new.run.settings)
    new.run.selected = new.selected_cycles()
    if new.focus_cycle not in new.available_cycles():
        new.focus_cycle = next(iter(new.run.selected), None)
    if old.run is not None:
        _keep_curve_cache(old, new, prefix)

    # Locate GITT pulse starts in the replacement before attaching any manual edits.
    params = old.gitt_parameters
    new.gitt_parameters = params.model_copy(update={"point_overrides": {}, "excluded_pulses": frozenset()})
    _, old_analysis = dataset_analysis(old)
    _, analysis = dataset_analysis(new)
    pulses = {item.summary.pulse_start_row: item for item in analysis.pulses}

    def pulse_at(key, category):
        start = int(key) - 1
        if 0 <= start < len(positions):
            mapped = positions[start]
            if mapped >= 0 and mapped + 1 in pulses:
                return pulses[mapped + 1]
        lost(category, f"pulse starting at row {key}")
        return None

    overrides = {}
    for key, points in params.point_overrides.items():
        pulse = pulse_at(key, "GITT overrides whose pulse start could not be matched")
        if pulse is None:
            continue
        for name, value in points.items():
            index = row(value - 1, "GITT characteristic points")
            if index is None:
                continue
            start, end = (pulse.start, pulse.end + 1) if name in {"e1", "e2"} else (pulse.end + 1, pulse.stop)
            if start <= index < end:
                overrides.setdefault(pulse.summary.pulse_start_row, {})[name] = index + 1
            else:
                lost("GITT characteristic points outside the updated pulse or relaxation", f"{name.upper()} at row {value}")
    excluded = frozenset(pulse.summary.pulse_start_row for key in params.excluded_pulses
                         if (pulse := pulse_at(key, "GITT pulse exclusions")) is not None)
    new.gitt_parameters = params.model_copy(update={"point_overrides": overrides, "excluded_pulses": excluded})
    display = old.gitt_display
    intervals = {str(pulse.summary.pulse_start_row): interval for key, interval in display.pulse_intervals.items()
                 if (pulse := pulse_at(key, "GITT fit intervals")) is not None}
    selected = 1
    if old_analysis.pulses and display.pulse <= len(old_analysis.pulses):
        key = old_analysis.pulses[display.pulse - 1].summary.pulse_start_row
        if (pulse := pulse_at(key, "selected GITT pulse")) is not None:
            selected = pulse.summary.step
    new.gitt_display = display.model_copy(update={"pulse_intervals": intervals, "pulse": selected})
    if overrides or excluded:
        dataset_analysis(new)

    hours = new.run.an.summary.total_test_time_h - old.run.an.summary.total_test_time_h
    return Update(new, old.loaded.tab.n, len(old.complete_cycles()), int(np.count_nonzero(positions >= 0)),
                  prefix, same_channels, hours, losses, examples)
