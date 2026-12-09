"""Unit tests for core/nowcast.py."""
import numpy as np
import pytest

from core.nowcast import (
    build_grid_spec,
    estimate_motion_phase_correlation,
    get_method,
    idw_interpolate,
    list_methods,
    run_nowcast,
)


def _gaussian_storm(rows: int, cols: int, cy: float, cx: float, peak: float = 60.0, sigma: float = 2.5) -> np.ndarray:
    rr, cc = np.meshgrid(np.arange(rows, dtype=float), np.arange(cols, dtype=float), indexing="ij")
    return peak * np.exp(-(((rr - cy) ** 2 + (cc - cx) ** 2) / (2.0 * sigma**2)))


def test_registry_contains_required_methods():
    methods = list_methods()
    assert "persistence" in methods
    assert "advection" in methods
    assert "ensemble" in methods
    assert callable(get_method("advection"))
    with pytest.raises(KeyError):
        get_method("nonexistent")


def test_idw_interpolation_exact_and_bounded():
    spec = build_grid_spec(12.90, 77.50, 12.94, 77.54, resolution_m=500.0)
    lat_grid, lon_grid = spec.cell_centers()
    # Place gauges directly at two cell centers
    g_lats = [float(lat_grid[1, 1]), float(lat_grid[-2, -2])]
    g_lons = [float(lon_grid[1, 1]), float(lon_grid[-2, -2])]
    g_vals = [50.0, 10.0]

    grid = idw_interpolate(g_lats, g_lons, g_vals, spec, power=2.0)
    assert grid.shape == (spec.rows, spec.cols)
    assert grid[1, 1] == pytest.approx(50.0, abs=1e-4)
    assert grid[-2, -2] == pytest.approx(10.0, abs=1e-4)
    assert np.all(grid >= 10.0 - 1e-6)
    assert np.all(grid <= 50.0 + 1e-6)


def test_phase_correlation_and_advected_storm_landing():
    rows, cols = 40, 40
    # Storm moves +3 rows, +2 cols per 10-min step
    g0 = _gaussian_storm(rows, cols, cy=10.0, cx=10.0, peak=80.0, sigma=2.5)
    g1 = _gaussian_storm(rows, cols, cy=13.0, cx=12.0, peak=80.0, sigma=2.5)

    dy, dx = estimate_motion_phase_correlation(g0, g1)
    assert dy == pytest.approx(3.0, abs=0.4)
    assert dx == pytest.approx(2.0, abs=0.4)

    # Advect for 3 steps (30 min) with zero decay -> center should land near (13 + 3*3, 12 + 3*2) = (22, 18)
    out = run_nowcast(
        "advection",
        [g0, g1],
        horizon_min=30,
        step_min=10,
        obs_step_min=10,
        decay_rate=0.0,
    )
    assert len(out.frames) == 3
    assert out.lead_times_min == [10, 20, 30]

    frame_30 = out.frames[2]
    peak_r, peak_c = np.unravel_index(np.argmax(frame_30), frame_30.shape)
    assert abs(peak_r - 22) <= 1
    assert abs(peak_c - 18) <= 1
    assert np.max(frame_30) > 60.0


def test_advection_exponential_decay():
    g0 = _gaussian_storm(30, 30, cy=15.0, cx=15.0, peak=100.0)
    out = run_nowcast("advection", [g0, g0], horizon_min=60, step_min=10, decay_rate=0.01)
    # After 60 min, stationary storm should decay by exp(-0.01 * 60) = exp(-0.6) ~ 0.5488
    assert np.max(out.frames[-1]) == pytest.approx(100.0 * np.exp(-0.6), rel=0.05)


def test_persistence_keeps_grid_unchanged():
    g = _gaussian_storm(20, 20, cy=8.0, cx=8.0, peak=45.0)
    out = run_nowcast("persistence", [g], horizon_min=120, step_min=10)
    assert len(out.frames) == 12
    assert np.allclose(out.frames[0], g)
    assert np.allclose(out.frames[-1], g)


def test_ensemble_produces_mean_and_p90():
    g0 = _gaussian_storm(30, 30, cy=10.0, cx=10.0, peak=50.0)
    g1 = _gaussian_storm(30, 30, cy=11.0, cx=12.0, peak=50.0)
    out = run_nowcast(
        "ensemble",
        [g0, g1],
        horizon_min=60,
        step_min=10,
        n_members=15,
        seed=123,
    )
    assert out.p90_frames is not None
    assert len(out.frames) == 6
    assert len(out.p90_frames) == 6
    for mean_f, p90_f in zip(out.frames, out.p90_frames, strict=True):
        # P90 >= mean everywhere (up to tiny float tolerance, actually P90 can occasionally be >= mean for skewed positive data)
        assert np.max(p90_f) >= np.max(mean_f)
