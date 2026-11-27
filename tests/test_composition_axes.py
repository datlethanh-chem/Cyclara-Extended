"""Coulometric composition, synchronised axes, and project round-trip."""
import csv
from dataclasses import replace
from types import SimpleNamespace

import matplotlib.pyplot as plt
import numpy as np
import pytest

from electrochem import workflow
from electrochem.composition import Composition, ProfileAxes, Transform, chronology, profile_coordinates
from electrochem.cycling import F, Settings
from electrochem.segment import CURRENT_INVALID, Edge, Pair
from electrochem.studio.comparison import ComparisonSettings, Member, build_figure, collect, write_csv
from electrochem.studio.composition_controls import CompositionTopAxis
from electrochem.studio import views
from test_comparison import records
from test_projects import workspace
from test_studio import app, pump, win


def test_faraday_convention_and_carry_forward():
    # One coulomb per edge and a one-gram electrode: x changes by 0.1 per edge.
    branches = [SimpleNamespace(index=k + 1, start=3*k, end=3*k + 2, rows=slice(3*k, 3*k+3),
                                direction="discharge" if k % 2 else "charge") for k in range(4)]
    pairs = [Pair(1, *branches[:2], True, 1), Pair(2, *branches[2:], True, 2)]
    edges = Edge(np.ones(11, dtype=bool), {}, [])
    seg = SimpleNamespace(edges=edges, pairs=pairs, branches=branches)
    tab = SimpleNamespace(t=np.arange(12), i=np.ones(12), dq=None, paused=None)
    settings = Settings(charge="ox", active_mass_mg=1000)
    material = Composition(molar_mass=F/10, x0=.8, charge_reaction="extraction", reference="continuous")
    entries = chronology(tab, seg, settings, material)

    def x(k, history=entries):
        return profile_coordinates(tab, seg, settings, branches[k-1], history[k])[1]

    np.testing.assert_allclose(x(1), [.8, .7, .6])
    np.testing.assert_allclose(x(2), [.6, .7, .8])
    assert x(3)[0] == pytest.approx(.8)
    insertion = material.model_copy(update={"charge_reaction": "insertion", "x0": .2, "electrons": 2})
    np.testing.assert_allclose(x(1, chronology(tab, seg, settings, insertion)), [.2, .25, .3])

    # Unknown transferred charge invalidates the trace after the first unsupported edge.
    edges.supported[1] = False
    edges.reason[1] = CURRENT_INVALID
    broken = chronology(tab, seg, settings, material)
    assert set(broken) == {1} and np.isnan(x(1, broken)[-1])
    override = material.model_copy(update={"overrides": [(2, 1.3)]})
    reanchored = chronology(tab, seg, settings, override)
    assert reanchored[3][0].origin == 1.3 and reanchored[3][0].anchor_cycle == 2


def test_comparison_axes_compatibility_and_export(records, tmp_path, app):
    first, second = records
    material = Composition(ion="Li", molar_mass=120., x0=.8, charge_reaction="extraction")
    first.composition = second.composition = material
    options = ComparisonSettings({rec.dataset_id: Member(cycles="1", branch="both") for rec in records},
                                 profile_axes=ProfileAxes(mode="capacity_bottom", low=-5, high=10, top_major=.01))
    ordinary = collect(records, replace(options, normalization="specific", profile_axes=ProfileAxes()))
    data = collect(records, options)
    assert data.secondary is not None
    assert ordinary.series and data.series
    np.testing.assert_array_equal(data.series[0].original_profile_capacity, ordinary.series[0].x)
    np.testing.assert_array_equal(data.series[0].y, ordinary.series[0].y)
    for trace in data.series:
        np.testing.assert_allclose(data.secondary.forward(trace.x), trace.apparent_content)
    fig = build_figure(data, "nature")
    try:
        fig.canvas.draw()
        primary = fig.axes[0]
        top, = primary.child_axes
        for q in (-5., 0., 10.):
            assert top.transData.transform((data.secondary.forward(q), 0))[0] == pytest.approx(
                primary.transData.transform((q, 0))[0])
        assert "Apparent Li" in top.get_xlabel()
        axis = CompositionTopAxis()
        from electrochem.composition import secondary_mapping
        axis.mapping = secondary_mapping(data.secondary, options.profile_axes.mode)
        assert axis.tickStrings([0], 1, 1) == ["0.800"]
    finally:
        plt.close(fig)

    path = tmp_path / "comparison.csv"
    write_csv(path, data)
    with path.open() as file:
        row = next(csv.DictReader(file))
    assert float(row["anchor_x0"]) == .8
    assert float(row["reference_molar_mass_g_mol"]) == 120
    second.composition = material.model_copy(update={"x0": .3})
    incompatible = collect(records, options)
    assert incompatible.series and incompatible.secondary is None
    assert any("shared top axis" in msg for msg in incompatible.warnings)
    options.profile_axes = ProfileAxes(mode="composition")
    values = collect(records, options)
    starts = {trace.dataset_id: trace.x[0] for trace in values.series if trace.branch == "charge"}
    assert starts == {first.dataset_id: .8, second.dataset_id: .3}
    assert Transform(.8, material.slope, material.label).inverse(.8) == 0


def test_composition_project_restores_single_comparison_and_named_figure(win, app, workspace, tmp_path):
    controller, messages = workspace
    import plateau_cell
    path = plateau_cell.write(tmp_path / "profile.mpt")
    win.open_paths([path])
    pump(app)
    win._answer({"charge": "ox", "configuration": "full", "mass_mg": 5.0})
    pump(app)
    rec = win.rec
    material = Composition(molar_mass=120., x0=.65, charge_reaction="insertion", reference="continuous",
                           overrides=[(3, .25)])
    win.set_cycles_spec("1")
    rec.composition = material
    rec.profile_axes = ProfileAxes(mode="composition_bottom", reverse=True,
                                   low=.2, high=1., precision=2, top_label="Net specific charge")
    win._show_record()
    profile_view = next(view for view in win.views if isinstance(view, views.ProfilesView))
    assert profile_view.plot.getViewBox().state["xInverted"]
    assert profile_view.plot.getAxis("top").mapping is not None
    win.comparison.settings.profile_axes = ProfileAxes(mode="composition")
    win.studio.current = "potential_capacity"
    controller.save_figure("Profiles")
    out = tmp_path / "composition.cyclara"
    assert controller.save(out), messages
    assert controller.open(out), messages
    restored = win.rec
    assert restored.composition == material and restored.profile_axes == rec.profile_axes
    assert win.comparison.settings.profile_axes.mode == "composition"
    assert controller.figures["Profiles"].appearance.profile_axes == rec.profile_axes
    assert win.studio.options().profile_axes == rec.profile_axes
    run = replace(restored.run, selected=[1])
    options = workflow.ExportOptions(plots={"potential_capacity"}, formats=("svg",), origin=False,
                                     profile_axes=restored.profile_axes, composition=restored.composition)
    workflow.export(run, tmp_path / "export", options)
    with (tmp_path / "export" / "curves_potential_composition.csv").open() as file:
        row = next(csv.DictReader(file))
    assert float(row["apparent_alkali_content"]) == pytest.approx(.65)
    svg = (tmp_path / "export" / "fig1_potential_capacity.svg").read_text()
    assert "Net specific charge" in svg and "Apparent Na content" in svg
