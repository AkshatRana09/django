"""Unit tests for core/runoff.py."""
import numpy as np
import pytest

from core.runoff import (
    SubcatchmentParams,
    adjust_cn_amc,
    compute_subcatchment_hydrograph,
    kirpich_tc_min,
    rational_runoff_m3s,
    scs_cumulative_runoff_mm,
)


def test_amc_adjustment_monotonicity():
    cn_ii = 78.0
    cn_i = adjust_cn_amc(cn_ii, amc=1)
    cn_iii = adjust_cn_amc(cn_ii, amc=3)
    assert cn_i < cn_ii < cn_iii


def test_scs_initial_abstraction_and_monotonicity():
    # For CN=80, S = 25400/80 - 254 = 63.5 mm, Ia = 0.2 * 63.5 = 12.7 mm
    q = scs_cumulative_runoff_mm([5.0, 12.0, 25.0, 60.0], cn_ii=80.0, amc=2, ia_ratio=0.2, imperviousness=0.0)
    assert q[0] == 0.0
    assert q[1] == 0.0
    assert q[2] > 0.0
    assert q[3] > q[2]


def test_kirpich_tc_increases_with_length_and_decreases_with_slope():
    tc_short = kirpich_tc_min(200.0, 0.01)
    tc_long = kirpich_tc_min(1000.0, 0.01)
    tc_steep = kirpich_tc_min(500.0, 0.05)
    tc_flat = kirpich_tc_min(500.0, 0.002)
    assert tc_long > tc_short
    assert tc_flat > tc_steep


def test_rational_method_fallback():
    # 10 ha, C_imp=1.0 -> C=0.95, i=36 mm/hr -> Q = 0.95 * 36 * 10 / 360 = 0.95 m³/s
    q = rational_runoff_m3s(36.0, area_ha=10.0, imperviousness=1.0)
    assert q == pytest.approx(0.95, rel=1e-6)


def test_subcatchment_hydrograph_scs_and_rational():
    sub = SubcatchmentParams(
        subcatchment_id=1,
        area_ha=20.0,
        imperviousness=0.6,
        curve_number=82.0,
        slope=0.01,
    )
    rain = [40.0, 60.0, 30.0, 10.0, 0.0, 0.0, 0.0, 0.0]
    q_scs = compute_subcatchment_hydrograph(sub, rain, dt_min=10.0, method="scs")
    q_rat = compute_subcatchment_hydrograph(sub, rain, dt_min=10.0, method="rational")

    assert len(q_scs) == len(rain)
    assert np.all(q_scs >= 0.0)
    assert np.max(q_scs) > 0.0
    # Zero rain -> zero runoff
    q_dry = compute_subcatchment_hydrograph(sub, [0.0] * 6, dt_min=10.0, method="scs")
    assert np.allclose(q_dry, 0.0)
    assert np.max(q_rat) > 0.0
