"""Regression with an externally supplied EC-Lab text export.

Set CYCLARA_GITT_REGRESSION_FILE to the original measurement file. The
experimental data and the user's project settings are kept outside the repo.
"""
import math
import os
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from electrochem import gitt, workflow
from electrochem.readers import Conventions
from electrochem.studio.gitt_data import Display
from electrochem.studio.gitt_view import GittView
from electrochem.studio.model import Answers, Record
from electrochem.studio.tables import Results
from test_studio import app


def test_gitt_real_delayed_rest_and_adjacent_equilibrium(app):
    filename = os.getenv("CYCLARA_GITT_REGRESSION_FILE")
    if not filename:
        pytest.skip("Set CYCLARA_GITT_REGRESSION_FILE to the original experimental dataset")
    path = Path(filename)
    conventions = Conventions(current_sign="charge_positive", direction_source="current_sign",
                              capacity_semantics="none", cycle_base=1,
                              evidence="Confirmed time, potential and signed current from the EC-Lab export")
    proposal = workflow.open_file(path).proposal
    profile = proposal.to_profile("GITT experimental regression", "EC-Lab text", conventions)
    loaded = workflow.open_file(path, profile=profile)
    assert loaded.tab.n == 25165

    # A reference length isolates the timing regression from unreported geometry.
    params = gitt.Parameters(mass_mg=3.78, density_g_cm3=3.78, area_cm2=1.)
    record = Record(path, loaded=loaded, answers=Answers(charge="ox", configuration="half", reference="Na⁺/Na"),
                    gitt_parameters=params, gitt_display=Display(plot="diffusion", direction="both"))
    view, results = GittView(), Results()
    view.qualityResultsChanged.connect(results.set_gitt_quality_results)
    view.show_record(record, [], None)
    view.redraw()
    try:
        # The previous revision produced 0 charge and 163 discharge values.
        rows = results.gitt_tables[0].model_.rows
        assert Counter(row["direction"] for row in rows if row["diffusion_cm2_s"] is not None) == {
            "charge": 200, "discharge": 200}
        assert {trace.label.split(maxsplit=1)[0].casefold(): np.count_nonzero(np.isfinite(trace.item.yData))
                for trace in view.plot_tools.entries(view.plot)} == {"charge": 200, "discharge": 200}
        charge, discharge = (view.result.pulses[index].summary for index in (1, 221))
        assert charge.pulse_duration_source == "Terminal current drop and voltage rebound"
        assert discharge.pulse_duration_source == "First zero-current sample"
        for pulse, endpoint in ((charge, charge.pulse_end_row), (discharge, discharge.relaxation_start_row)):
            # Recover the voltage differences and duration from the original rows.
            raw = loaded.tab
            duration = raw.t[endpoint - 1] - raw.t[pulse.pulse_start_row - 1]
            e0, e1, e2, e4 = (raw.e[row - 1] for row in
                              (pulse.e0_row, pulse.e1_row, pulse.e2_row, pulse.e4_row))
            expected = 4 * (0.001 ** 2) / (math.pi * duration) * ((e4 - e0) / (e2 - e1)) ** 2
            assert pulse.pulse_duration_s == pytest.approx(duration, rel=1e-10)
            assert pulse.diffusion_cm2_s == pytest.approx(expected, rel=1e-10, abs=0)
            assert not pulse.diffusion_status

        # Excluding the pre-switch voltage removes timing evidence, while the
        # same pulse's independently measured E4 remains available to its successor.
        short_pulse = view.result.pulses[384].summary
        assert short_pulse.pulse_duration_s < short_pulse.programmed_s
        record.voltage_exclusions = frozenset({short_pulse.e2_row - 1})
        view.redraw()
        rejected, successor = (view.result.pulses[index].summary for index in (384, 385))
        assert rejected.pulse_duration_s is None and rejected.diffusion_cm2_s is None
        assert rejected.diffusion_status == "A measured pulse duration with a supported current interruption is required."
        assert successor.e0_row == rejected.e4_row and successor.e0_V == rejected.equilibrium_V
        assert successor.diffusion_cm2_s is not None
    finally:
        view.close()
        results.close()
