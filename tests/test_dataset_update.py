"""Focused live updates using shortened copies of a public experimental recording."""
from dataclasses import replace
from pathlib import Path
from struct import pack_into

import numpy as np
import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from electrochem import workflow
from electrochem.gitt import FitInterval
from electrochem.studio.comparison import ComparisonSettings, Member, collect
from electrochem.studio.dataset_update import match_rows
from electrochem.studio.gitt_data import dataset_analysis
from electrochem.studio.model import DifferentialSettings
from test_projects import workspace
from test_studio import app, pump, win

PUBLIC = Path(__file__).resolve().parents[1] / "data/public/mpr/020-formation_CB5.mpr"


def shortened_mpr(rows):
    reader = pytest.importorskip("galvani.BioLogic")
    mpr = reader.MPRfile(str(PUBLIC))
    module = next(item for item in mpr.modules if item["shortname"] == b"VMP data  ")
    original = PUBLIC.read_bytes()
    offset, length = int(module["offset"]), int(module["length"])
    header_size = reader.VMPmodule_hdr_v1.itemsize
    assert original[offset - header_size - 6:offset - header_size] == b"MODULE"
    retained_length = length - (len(mpr.data) - rows) * mpr.data.dtype.itemsize
    leading = bytearray(original[:offset + retained_length])
    pack_into("<I", leading, offset - header_size + reader.VMPmodule_hdr_v1.fields["length"][1], retained_length)
    pack_into("<I", leading, offset, rows)
    return bytes(leading) + original[offset + length:]


def test_match_rows_uses_measurements_instead_of_position():
    pytest.importorskip("galvani.BioLogic")
    source = workflow.open_file(PUBLIC).tab
    # A corrected export changed one existing value and omitted its first measurement.
    # Other measurements can be traced to their new positions.
    keep = np.arange(1, source.n)
    potential = source.e[keep].copy()
    potential[10] += .005
    def select(values):
        return None if values is None else values[keep]

    from electrochem.studio.dataset_update import ROW_FIELDS

    columns = {name: select(getattr(source, name)) for name in ROW_FIELDS}
    columns["e"] = potential
    replacement = replace(source, **columns, potentials={name: select(data) for name, data in source.potentials.items()})
    mapping, prefix, same_channels = match_rows(source, replacement)
    assert not prefix and same_channels
    assert mapping[0] == mapping[11] == -1
    assert mapping[1] == 0 and mapping[12] == 11 and mapping[-1] == replacement.n - 1


def test_update_growing_mpr_preserves_dataset_and_saved_figure(workspace, win, app, tmp_path, monkeypatch):
    control, messages = workspace
    control.new()
    source = tmp_path / "growing.mpr"
    source.write_bytes(shortened_mpr(1000))
    win.open_paths([source])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 4., "area_cm2": 1.})
    pump(app)
    rec = win.rec
    assert rec.complete_cycles() == [1]
    dataset_id = rec.dataset_id
    win.set_dataset_presentation(dataset_id, label="Ongoing cell", color="#4477AA")
    win.set_cycles_spec("1")
    win.set_differential_settings(dataset_id, DifferentialSettings(bin_mV=8., method="linear"))
    rec.draft_voltage_exclusions = frozenset({64})
    win._apply_cleaning(rec)
    pump(app)
    previous = rec.run
    prior_cycle = previous.an.cycles[0]
    previous.dqde_curves([1])
    pulses = dataset_analysis(rec)[1].pulses
    pulse = next(item for item in pulses if item.end > item.start + 1 and item.stop < rec.loaded.tab.n)
    key = pulse.summary.pulse_start_row
    rec.gitt_parameters = rec.gitt_parameters.model_copy(update={"point_overrides": {key: {"e1": key}}})
    rec.gitt_display = rec.gitt_display.model_copy(update={"pulse": pulse.summary.step,
                                                          "pulse_intervals": {str(key): FitInterval(end_s=2.)}})
    gitt_parameters, gitt_display = rec.gitt_parameters, rec.gitt_display
    preview_text = []

    def approve(dialog):
        preview_text.append(dialog.text())
        next(button for button in dialog.buttons() if button.text() == "Update dataset").click()

    monkeypatch.setattr(QMessageBox, "exec", approve)
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, detail: messages.append((title, detail)))
    settings = ComparisonSettings({dataset_id: Member(group="Batch A")}, plot="capacity")
    win.comparison.set_settings(settings)
    control.save_comparison("Live comparison")
    win._comparison_figure()
    pump(app)
    control.save_figure("Before update")
    pump(app)
    old_figure = win.studio.editable_page().panels[0].series
    source.write_bytes(PUBLIC.read_bytes())

    assert rec.valid_run() is not None and not rec.analysing
    win.update_dataset(rec)
    pump(app)
    assert not messages and preview_text, (messages, win.status_text.text())
    assert "1,000 → 1,323" in preview_text[0] and "Complete cycles   1 → 2" in preview_text[0]
    assert win.rec is rec and rec.dataset_id == dataset_id
    assert rec.answers.mass_mg == 4. and rec.label == "Ongoing cell" and rec.color == "#4477aa"
    assert rec.complete_cycles() == [1, 2] and rec.selected_cycles() == [1]
    assert rec.voltage_exclusions == {64} and rec.draft_voltage_exclusions == {64}
    assert rec.differential.method == "linear" and rec.differential.bin_mV == 8.
    assert rec.gitt_parameters == gitt_parameters and rec.gitt_display == gitt_display
    assert next(row for row in rec.run.an.cycles if row.cycle == 1) == prior_cycle
    cached = {cache_key: curve for cache_key, curve in previous._curve_cache.items() if cache_key[0] == 1}
    assert cached and all(rec.run._curve_cache[cache_key] is curve for cache_key, curve in cached.items())
    updated = collect(win.records, settings)
    assert any(np.isfinite(trace.y[trace.x == 2]).any() for trace in updated.series)
    assert control.comparisons["Live comparison"].members[dataset_id].group == "Batch A"
    assert control.figures["Before update"].frozen_inputs
    for old, frozen in zip(old_figure, win.studio.editable_page().panels[0].series, strict=True):
        np.testing.assert_array_equal(old.y, frozen.y)

    win.undo.undo()
    assert rec.loaded.tab.n == 1000 and rec.selected_cycles() == [1]
    win.undo.redo()
    assert rec.loaded.tab.n == 1323
    target = tmp_path / "updated.cyclara"
    assert control.save(target), messages
    original = source.read_bytes()
    source.unlink()
    assert control.open(target), messages
    pump(app)
    assert win.rec.dataset_id == dataset_id and win.rec.loaded.tab.n == 1323
    assert win.rec.update_source == source
    assert win.rec.voltage_exclusions == {64}
    assert win.rec.gitt_parameters == gitt_parameters and win.rec.gitt_display == gitt_display
    for old, frozen in zip(old_figure, win.studio.editable_page().panels[0].series, strict=True):
        np.testing.assert_array_equal(old.y, frozen.y)
    control.refresh_saved_figure("Before update")
    pump(app)
    assert not control.figures["Before update"].frozen_inputs
    for live, fresh in zip(updated.series, win.studio.editable_page().panels[0].series, strict=True):
        np.testing.assert_array_equal(live.y, fresh.y)
    assert original == PUBLIC.read_bytes()

    invalid = tmp_path / "damaged.mpr"
    invalid.write_bytes(b"Invalid source")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(invalid), ""))
    last_run = win.rec.run
    win.update_dataset(win.rec, choose_file=True)
    pump(app)
    assert messages[-1][0] == "Dataset update failed"
    assert win.rec.run is last_run and win.rec.dataset_id == dataset_id


def test_update_from_extended_text_keeps_single_figure_and_all_cycles(workspace, win, app, tmp_path, monkeypatch):
    from uuid import UUID

    from electrochem.studio import project

    control, messages = workspace
    control.new()
    public_text = PUBLIC.parent.parent / "mpt" / PUBLIC.with_suffix(".mpt").name
    data = public_text.read_bytes()
    lines = data.splitlines(keepends=True)
    header = int(lines[1].split(b":")[1])
    shorter, newer = tmp_path / "short.mpt", tmp_path / "extended.mpt"
    previous_bytes = b"".join(lines[:header + 842])
    shorter.write_bytes(previous_bytes)
    newer.write_bytes(data)
    win.open_paths([shorter])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 4.})
    pump(app)
    rec = win.rec
    win.set_cycles_spec("all")
    assert rec.cycles_spec == ":" and rec.selected_cycles() == [1]
    figure = project.Figure(dataset_id=UUID(rec.dataset_id), cycles=[1],
                            appearance=project.Appearance(picked="overview_time"))
    control.figures["Previous timeline"] = figure
    control.open_figure("Previous timeline")
    pump(app)
    assert win.studio.rec.loaded.tab.n == 842
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(newer), ""))

    def select(dialog, name):
        next(button for button in dialog.buttons() if button.text() == name).click()

    monkeypatch.setattr(QMessageBox, "exec", lambda dialog: select(dialog, "Cancel"))
    win.update_dataset(rec, choose_file=True)
    pump(app)
    assert rec.path == shorter and rec.loaded.tab.n == 842
    assert not control.figures["Previous timeline"].frozen_inputs
    monkeypatch.setattr(QMessageBox, "exec", lambda dialog: select(dialog, "Update dataset"))
    win.update_dataset(rec, choose_file=True)
    pump(app)
    assert not messages and rec.path == newer
    assert rec.label == shorter.stem and rec.selected_cycles() == [1, 2]
    assert win.studio.rec is not rec and win.studio.rec.loaded.tab.n == 842
    assert shorter.read_bytes() == previous_bytes and newer.read_bytes() == data

    control.refresh_saved_figure("Previous timeline")
    pump(app)
    assert win.studio.rec is rec and win.studio.rec.loaded.tab.n == 1323
