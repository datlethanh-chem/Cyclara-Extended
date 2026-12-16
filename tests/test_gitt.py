from dataclasses import replace

import numpy as np
import pytest

from electrochem import gitt
from electrochem.cleaning import exclude_voltage
from electrochem.table import Table


def measurements():
    time, current, voltage, mode, steps = [0.], [0.], [3.], [3], [0]
    for step, sign in enumerate((1, 1, -1, -1)):
        base = 3. + step * .1
        current.extend([sign * .001] * 4 + [0.] * 6)
        voltage.extend(base + np.array([.32, .36, .39, .41, .22, .21, .20, .19, .18, .17]))
        mode.extend([1] * 4 + [3] * 6)
        steps.extend([step * 2 + 1] * 4 + [step * 2 + 2] * 6)
        time.extend(range((step * 10 + 1) * 150, (step * 10 + 11) * 150, 150))
    return Table("synthetic.mpt", "0" * 64, "text", (), np.asarray(time), np.asarray(current), np.asarray(voltage),
                 np.asarray(steps), np.asarray(mode), None, None, None, None, None, None)


def parameters():
    return gitt.Parameters(mass_mg=10., molar_mass=100., molar_volume=20., density_g_cm3=5., area_cm2=1., initial_x=1.)


def sqrt_measurements():
    table = measurements()
    voltage = table.e.copy()
    for pulse in gitt.analyse(table, parameters(), charge_sign=1).pulses:
        rows = slice(pulse.start, pulse.end + 1)
        voltage[rows] = 3.2 + .01 * np.sqrt(table.t[rows] - table.t[pulse.start])
    return replace(table, e=voltage)


def test_sqrt_fit_diffusivity_uses_preceding_equilibrium():
    table = sqrt_measurements()
    params = parameters()
    analysis = gitt.analyse(table, params, charge_sign=1)
    first, second, third, _ = analysis.pulses
    bounds = gitt.FitInterval(start_s=150., end_s=450.)
    fit = gitt.fit_sqrt_time(table, second, bounds, params.diffusion_length_cm)
    row = fit.summary
    assert row.points == 3 and row.reference_step == 1
    assert row.slope_V_sqrt_s == pytest.approx(.01)
    assert row.intercept_V == pytest.approx(3.2)
    assert row.r_squared == pytest.approx(1.)
    assert row.delta_es_V == pytest.approx(.1)
    assert row.sqrt_diffusion_cm2_s == pytest.approx(4 / np.pi * .002**2 * (.1 / (.01 * 600))**2)
    assert row.conventional_diffusion_cm2_s == second.summary.diffusion_cm2_s
    np.testing.assert_allclose(fit.predicted, table.e[list(fit.rows)])
    assert gitt.fit_sqrt_time(table, first, bounds, params.diffusion_length_cm).summary.delta_es_V == pytest.approx(.19)
    outside = gitt.fit_sqrt_time(table, second, gitt.FitInterval(end_s=500.), params.diffusion_length_cm, first.summary)
    assert outside.summary.slope_V_sqrt_s is None and "outside" in outside.summary.fit_status
    excluded = exclude_voltage(table, {second.start + 1})
    incomplete = gitt.fit_sqrt_time(excluded, second, bounds, params.diffusion_length_cm, first.summary)
    assert incomplete.summary.points == 2 and incomplete.summary.sqrt_diffusion_cm2_s is None
    flat = replace(table, e=np.full(table.n, 3.2))
    constant = gitt.fit_sqrt_time(flat, second, bounds, params.diffusion_length_cm, first.summary)
    assert constant.summary.slope_V_sqrt_s == 0.
    assert constant.summary.r_squared is None and constant.summary.sqrt_diffusion_cm2_s is None
    no_e4 = exclude_voltage(table, {second.summary.e4_row - 1})
    reanalysed = gitt.analyse(no_e4, params, charge_sign=1)
    assert reanalysed.pulses[third.summary.step - 1].summary.e0_V is None


def test_notebook_equations_for_charge_discharge_and_relaxation():
    table = measurements()
    result = gitt.analyse(table, parameters(), charge_sign=1)
    first, second, third, fourth = result.pulses
    assert [pulse.summary.direction for pulse in result.pulses] == ["charge", "charge", "discharge", "discharge"]
    row = first.summary
    assert row.valid and row.detected_s == 600.
    assert (row.e1_row, row.e2_row, row.e3_row, row.e4_row) == (3, 4, 6, 9)
    assert (row.e1_V, row.e2_V, row.e3_V, row.equilibrium_V) == pytest.approx((3.36, 3.39, 3.22, 3.19))
    assert row.e0_row == 1 and row.e0_V == 3.
    assert row.et_V == pytest.approx(.03) and row.es_V == pytest.approx(.19)
    assert row.diffusion_cm2_s == pytest.approx(4 * .002**2 / (np.pi * 600) * (.19 / .03)**2)
    assert second.kinetic.instantaneous_ohm == pytest.approx(270.)
    assert second.kinetic.polarisation_ohm == pytest.approx(300.)
    assert first.kinetic.instantaneous_ohm is None
    capacity = 1. * 600. / 3600. / .01
    assert row.increment_mAh_g == pytest.approx(capacity)
    assert third.summary.accumulated_mAh_g == pytest.approx(capacity)
    assert row.alkali_after_pulse == pytest.approx(1. - capacity * 100. / gitt.F_MAH_PER_MOL)
    assert fourth.summary.alkali_after_pulse == pytest.approx(1.)
    assert first.relaxation.slope_mV_h == pytest.approx(-240.)
    assert first.relaxation.r_squared == pytest.approx(1.)
    assert result.energy[0].average_equilibrium_V == pytest.approx((3.19 * 3 + 3.29) / 4)
    assert result.energy[0].specific_energy_Wh_kg == pytest.approx(2 * capacity * result.energy[0].average_equilibrium_V)


def test_missing_points_and_interruptions_keep_supported_measurements():
    source = measurements()
    table = exclude_voltage(source, {2})
    result = gitt.analyse(table, parameters(), charge_sign=1)
    first, second = result.pulses[:2]
    assert not first.summary.valid and first.summary.e1_V is None
    assert first.summary.increment_mAh_g == pytest.approx(100 / 6)
    assert first.summary.equilibrium_V == pytest.approx(3.19)
    assert second.kinetic.instantaneous_ohm is None
    assert source.e[2] == pytest.approx(3.36)
    result = gitt.analyse(replace(source, paused=np.array([7])), parameters(), charge_sign=1)
    assert not result.pulses[0].summary.valid
    assert result.pulses[1].kinetic.polarisation_ohm is None
    assert result.pulses[1].summary.alkali_after_pulse is None
    result = gitt.analyse(source, gitt.Parameters(e2=gitt.Point(anchor="start", offset=1)), charge_sign=1)
    assert "overlapping" in result.pulses[0].summary.reason
    assert result.pulses[0].summary.diffusion_cm2_s is None


def test_manual_characteristics_exclude_kinetics_but_preserve_charge():
    table = sqrt_measurements()
    params = parameters()
    automatic = gitt.analyse(table, params, charge_sign=1)
    first, second, third, fourth = automatic.pulses
    # Move E1 and E4 to measured rows in different regions, retaining the other automatic points.
    key = second.summary.pulse_start_row
    overrides = {key: {"e1": second.summary.e1_row - 1, "e4": second.summary.e4_row + 1}}
    manual = params.model_copy(update={"point_overrides": overrides})
    changed = gitt.analyse(table, manual, charge_sign=1).pulses[1]
    assert changed.summary.e1_V == table.e[overrides[key]["e1"] - 1]
    assert changed.summary.equilibrium_V == table.e[overrides[key]["e4"] - 1]
    assert changed.summary.diffusion_cm2_s != second.summary.diffusion_cm2_s
    assert changed.kinetic.instantaneous_ohm != second.kinetic.instantaneous_ohm
    masked = exclude_voltage(table, {overrides[key]["e1"] - 1})
    withheld = gitt.analyse(masked, manual, charge_sign=1).pulses[1].summary
    assert withheld.e1_V is None and withheld.diffusion_cm2_s is None

    excluded = manual.model_copy(update={"excluded_pulses": frozenset({key})})
    result = gitt.analyse(table, excluded, charge_sign=1)
    pulse = result.pulses[1]
    fit = gitt.fit_sqrt_time(table, pulse, gitt.FitInterval(), params.diffusion_length_cm, first.summary)
    assert pulse.summary.excluded and pulse.summary.diffusion_cm2_s is None
    assert pulse.kinetic.instantaneous_ohm is None and fit.summary.sqrt_diffusion_cm2_s is None
    assert pulse.summary.e1_V == changed.summary.e1_V
    assert result.pulses[2].kinetic.instantaneous_ohm is None
    assert result.pulses[2].summary.e0_V is None
    assert result.pulses[2].summary.diffusion_cm2_s is None
    assert result.energy[0].specific_energy_Wh_kg is None
    for before, after in zip(automatic.pulses, result.pulses):
        assert after.summary.increment_mAh_g == before.summary.increment_mAh_g
        assert after.summary.accumulated_mAh_g == before.summary.accumulated_mAh_g
        assert after.summary.alkali_after_pulse == before.summary.alkali_after_pulse


def test_quality_thresholds_flag_measurements_without_excluding():
    table = measurements()
    params = parameters().model_copy(update={"duration_s": 599.})
    analysis = gitt.analyse(table, params, charge_sign=1)
    pulse = analysis.pulses[0]
    fit = gitt.fit_sqrt_time(table, pulse, gitt.FitInterval(), params.diffusion_length_cm)
    thresholds = gitt.QualityThresholds(duration_tolerance_pct=.1, min_relaxation_s=900.,
                                        max_tail_slope_mV_h=10., min_sqrt_r_squared=1.)
    issues = " ".join(gitt.quality_issues(table, pulse, fit.summary, thresholds))
    for reason in ("Detected duration", "Measured relaxation", "relaxation-tail slope", "fit R²"):
        assert reason in issues
    assert pulse.summary.valid and not pulse.summary.excluded
    assert pulse.summary.diffusion_cm2_s is not None


def test_linear_pulse_matches_hand_calculated_diffusivity_and_measured_duration():
    time = np.array([0., 10., 10., 35., 74., 110., 110., 150., 180., 210., 250., 280.])
    current = np.array([0.] + [.001] * 5 + [0.] * 6)
    pulse_voltage = 3.03 + .01 * np.sqrt(time[1:6] - time[1])
    voltage = np.r_[3., pulse_voltage, [3.04, 3.025, 3.014, 3.01, 3.01, 3.01]]
    table = replace(measurements(), t=time, i=current, e=voltage, ns=None, mode=None)
    params = gitt.Parameters(mass_mg=10., density_g_cm3=5., area_cm2=2., duration_s=90.,
                             e2=gitt.Point(anchor="end", offset=0))
    pulse, = gitt.analyse(table, params, charge_sign=1).pulses
    row = pulse.summary
    fit = gitt.fit_sqrt_time(table, pulse, gitt.FitInterval(end_s=64.), params.diffusion_length_cm).summary
    assert row.e0_V == 3. and row.e0_row == 1
    assert (row.e1_V, row.e2_V, row.e3_V, row.e4_V) == pytest.approx((3.03, 3.13, 3.04, 3.01))
    assert (row.es_V, row.et_V, params.diffusion_length_cm) == pytest.approx((.01, .1, .001))
    assert row.pulse_duration_s == fit.pulse_duration_s == 100.
    assert fit.slope_V_sqrt_s == pytest.approx(.01)
    assert fit.fit_end_s == 64.
    # 4(0.001 cm)²/(π·100 s) × (0.01 V/0.1 V)²
    assert row.diffusion_cm2_s == pytest.approx(1.273239544735e-10, rel=1e-10, abs=0)
    assert fit.sqrt_diffusion_cm2_s == pytest.approx(row.diffusion_cm2_s, rel=1e-10, abs=0)
    interrupted = replace(table, t=np.r_[time[:6], time[6:] + 100])
    pulse, = gitt.analyse(interrupted, params, charge_sign=1).pulses
    assert pulse.summary.pulse_duration_s is None and pulse.summary.diffusion_cm2_s is None
