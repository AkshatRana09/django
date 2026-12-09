"""
Core rainfall nowcasting module (pure Python, no Django imports).

Provides:
- Inverse Distance Weighting (IDW) gauge-to-grid interpolation
- Extensible method registry (persistence, advection, ensemble)
- Phase-correlation storm motion estimation + semi-Lagrangian extrapolation
- Exponential intensity decay and ensemble perturbation (mean + P90)
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates

logger = logging.getLogger("core.nowcast")

# Approximate meters per degree latitude at mid-latitudes
METERS_PER_DEG_LAT = 111_320.0


@dataclass(frozen=True)
class GridSpec:
    """Spatial definition of a regular lat/lon rainfall grid."""

    min_lat: float
    min_lon: float
    max_lat: float
    max_lon: float
    rows: int
    cols: int
    resolution_m: float

    @property
    def center_lat(self) -> float:
        return 0.5 * (self.min_lat + self.max_lat)

    @property
    def dlat(self) -> float:
        return (self.max_lat - self.min_lat) / self.rows

    @property
    def dlon(self) -> float:
        return (self.max_lon - self.min_lon) / self.cols

    def cell_centers(self) -> tuple[np.ndarray, np.ndarray]:
        """Return 2D meshgrids (lat_grid, lon_grid) of cell center coordinates."""
        lats = np.linspace(
            self.min_lat + 0.5 * self.dlat,
            self.max_lat - 0.5 * self.dlat,
            self.rows,
        )
        lons = np.linspace(
            self.min_lon + 0.5 * self.dlon,
            self.max_lon - 0.5 * self.dlon,
            self.cols,
        )
        # Row 0 = south (min_lat) or north? Keep row 0 = min_lat (south-to-north)
        # so positive dy shifts northward (increasing lat).
        lat_grid, lon_grid = np.meshgrid(lats, lons, indexing="ij")
        return lat_grid, lon_grid

    def to_bbox_dict(self) -> dict[str, float]:
        return {
            "min_lat": self.min_lat,
            "min_lon": self.min_lon,
            "max_lat": self.max_lat,
            "max_lon": self.max_lon,
        }


@dataclass
class NowcastOutput:
    """Output produced by any registered nowcast method."""

    method: str
    lead_times_min: list[int]
    frames: list[np.ndarray]  # Mean or deterministic intensity frames (mm/hr)
    p90_frames: list[np.ndarray] | None = None
    motion_vector_cells_per_step: tuple[float, float] = (0.0, 0.0)
    metadata: dict[str, object] = field(default_factory=dict)


def build_grid_spec(
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    resolution_m: float = 200.0,
) -> GridSpec:
    """Build a GridSpec from a bounding box and target cell resolution in meters."""
    if max_lat <= min_lat or max_lon <= min_lon:
        raise ValueError("Invalid bounding box: max coordinates must exceed min coordinates.")
    if resolution_m <= 0:
        raise ValueError("resolution_m must be positive.")

    center_lat = 0.5 * (min_lat + max_lat)
    meters_per_deg_lon = METERS_PER_DEG_LAT * math.cos(math.radians(center_lat))

    height_m = (max_lat - min_lat) * METERS_PER_DEG_LAT
    width_m = (max_lon - min_lon) * meters_per_deg_lon

    rows = max(4, int(round(height_m / resolution_m)))
    cols = max(4, int(round(width_m / resolution_m)))

    return GridSpec(
        min_lat=min_lat,
        min_lon=min_lon,
        max_lat=max_lat,
        max_lon=max_lon,
        rows=rows,
        cols=cols,
        resolution_m=resolution_m,
    )


def idw_interpolate(
    gauge_lats: np.ndarray | list[float],
    gauge_lons: np.ndarray | list[float],
    gauge_values: np.ndarray | list[float],
    grid_spec: GridSpec,
    power: float = 2.0,
    eps_m: float = 1e-3,
) -> np.ndarray:
    """
    Interpolate point rain-gauge values onto a 2D grid using Inverse Distance Weighting.

    Distances are computed in approximate local Cartesian meters.
    Returns a 2D array of shape (grid_spec.rows, grid_spec.cols) clipped at >= 0.
    """
    lats = np.asarray(gauge_lats, dtype=float)
    lons = np.asarray(gauge_lons, dtype=float)
    vals = np.asarray(gauge_values, dtype=float)

    if len(lats) == 0:
        return np.zeros((grid_spec.rows, grid_spec.cols), dtype=float)
    if not (len(lats) == len(lons) == len(vals)):
        raise ValueError("gauge_lats, gauge_lons, and gauge_values must have equal length.")

    lat_grid, lon_grid = grid_spec.cell_centers()
    meters_per_deg_lon = METERS_PER_DEG_LAT * math.cos(math.radians(grid_spec.center_lat))

    # Shape: (n_gauges, rows, cols)
    dy_m = (lat_grid[None, :, :] - lats[:, None, None]) * METERS_PER_DEG_LAT
    dx_m = (lon_grid[None, :, :] - lons[:, None, None]) * meters_per_deg_lon
    dist_m = np.sqrt(dy_m**2 + dx_m**2)

    # Handle exact gauge hits cleanly
    exact_hit = dist_m < eps_m
    weights = np.where(exact_hit, 1.0, 1.0 / np.maximum(dist_m, eps_m) ** power)

    # If a cell coincides with a gauge, zero out non-exact gauges at that cell
    has_exact = np.any(exact_hit, axis=0)
    weights = np.where(has_exact[None, :, :] & (~exact_hit), 0.0, weights)

    weight_sum = np.sum(weights, axis=0)
    interpolated = np.sum(weights * vals[:, None, None], axis=0) / np.maximum(weight_sum, 1e-12)
    return np.maximum(interpolated, 0.0)


# ---------------------------------------------------------------------------
# Method Registry
# ---------------------------------------------------------------------------

NowcastCallable = Callable[..., NowcastOutput]
NOWCAST_METHODS: dict[str, NowcastCallable] = {}


def register_method(name: str) -> Callable[[NowcastCallable], NowcastCallable]:
    """Decorator to register a nowcasting method by name."""

    def decorator(fn: NowcastCallable) -> NowcastCallable:
        NOWCAST_METHODS[name.lower()] = fn
        return fn

    return decorator


def get_method(name: str) -> NowcastCallable:
    """Retrieve a registered nowcasting method by name."""
    key = name.lower()
    if key not in NOWCAST_METHODS:
        available = ", ".join(sorted(NOWCAST_METHODS))
        raise KeyError(f"Unknown nowcast method '{name}'. Available: {available}")
    return NOWCAST_METHODS[key]


def list_methods() -> list[str]:
    """Return sorted list of registered nowcasting method names."""
    return sorted(NOWCAST_METHODS.keys())


# ---------------------------------------------------------------------------
# Motion Estimation & Semi-Lagrangian Advection
# ---------------------------------------------------------------------------


def estimate_motion_phase_correlation(
    prev_grid: np.ndarray,
    curr_grid: np.ndarray,
    max_shift_cells: int | None = None,
    smooth_sigma: float = 1.2,
) -> tuple[float, float]:
    """
    Estimate 2D translational shift (dy_rows, dx_cols) from prev_grid to curr_grid
    using normalized FFT phase correlation with parabolic sub-pixel refinement.

    Positive dy means pattern shifted toward higher row indices (northward);
    positive dx means pattern shifted toward higher col indices (eastward).
    """
    a = np.asarray(prev_grid, dtype=float)
    b = np.asarray(curr_grid, dtype=float)
    if a.shape != b.shape:
        raise ValueError("Input grids must have the same shape.")

    if np.max(a) < 1e-4 or np.max(b) < 1e-4:
        return (0.0, 0.0)

    if smooth_sigma > 0.0:
        a = gaussian_filter(a, sigma=smooth_sigma)
        b = gaussian_filter(b, sigma=smooth_sigma)

    rows, cols = a.shape
    # Zero-pad to avoid wrap-around aliasing without attenuating corner gauges
    pad_r, pad_c = rows * 2, cols * 2
    a_pad = np.zeros((pad_r, pad_c), dtype=float)
    b_pad = np.zeros((pad_r, pad_c), dtype=float)
    a_pad[:rows, :cols] = np.maximum(a - np.mean(a), 0.0)
    b_pad[:rows, :cols] = np.maximum(b - np.mean(b), 0.0)

    if np.allclose(a_pad, 0.0) or np.allclose(b_pad, 0.0):
        return (0.0, 0.0)

    fa = np.fft.fft2(a_pad)
    fb = np.fft.fft2(b_pad)
    cross_power = fb * np.conj(fa)
    mag = np.abs(cross_power)
    # Spectral regularization suppresses high-frequency edge/IDW-cusp locking
    reg = max(1e-9, 0.05 * float(np.max(mag)))
    norm_cross = cross_power / (mag + reg)
    corr = np.real(np.fft.ifft2(norm_cross))

    # Shift zero-lag to center of padded array
    corr_shifted = np.fft.fftshift(corr)
    center_r, center_c = pad_r // 2, pad_c // 2

    max_r = max_shift_cells if max_shift_cells is not None else max(2, rows // 2)
    max_c = max_shift_cells if max_shift_cells is not None else max(2, cols // 2)

    mask = np.zeros_like(corr_shifted, dtype=bool)
    r0 = max(0, center_r - max_r)
    r1 = min(pad_r, center_r + max_r + 1)
    c0 = max(0, center_c - max_c)
    c1 = min(pad_c, center_c + max_c + 1)
    mask[r0:r1, c0:c1] = True
    masked_corr = np.where(mask, corr_shifted, -np.inf)
    peak_r, peak_c = np.unravel_index(np.argmax(masked_corr), corr_shifted.shape)

    # Parabolic 3-point sub-pixel refinement
    dy_sub = 0.0
    dx_sub = 0.0
    if 0 < peak_r < pad_r - 1:
        denom = corr_shifted[peak_r - 1, peak_c] - 2.0 * corr_shifted[peak_r, peak_c] + corr_shifted[peak_r + 1, peak_c]
        if denom < -1e-9:
            dy_sub = 0.5 * (corr_shifted[peak_r - 1, peak_c] - corr_shifted[peak_r + 1, peak_c]) / denom
            dy_sub = float(np.clip(dy_sub, -0.5, 0.5))
    if 0 < peak_c < pad_c - 1:
        denom = corr_shifted[peak_r, peak_c - 1] - 2.0 * corr_shifted[peak_r, peak_c] + corr_shifted[peak_r, peak_c + 1]
        if denom < -1e-9:
            dx_sub = 0.5 * (corr_shifted[peak_r, peak_c - 1] - corr_shifted[peak_r, peak_c + 1]) / denom
            dx_sub = float(np.clip(dx_sub, -0.5, 0.5))

    dy = (peak_r + dy_sub) - center_r
    dx = (peak_c + dx_sub) - center_c
    return (float(dy), float(dx))


def semi_lagrangian_advect(
    grid: np.ndarray,
    dy: float,
    dx: float,
) -> np.ndarray:
    """
    Advect a 2D field by (dy, dx) grid cells using semi-Lagrangian backward lookup.

    Value at output[r, c] is bilinearly interpolated from input[r - dy, c - dx].
    Out-of-bounds areas receive 0.0 (storm leaves/enters domain cleanly).
    """
    rows, cols = grid.shape
    r_idx, c_idx = np.meshgrid(np.arange(rows, dtype=float), np.arange(cols, dtype=float), indexing="ij")
    coords = np.array([r_idx - dy, c_idx - dx])
    advected = map_coordinates(grid, coords, order=1, mode="constant", cval=0.0)
    return np.maximum(advected, 0.0)


# ---------------------------------------------------------------------------
# Registered Nowcasting Methods
# ---------------------------------------------------------------------------


@register_method("persistence")
def nowcast_persistence(
    grids: list[np.ndarray],
    horizon_min: int = 120,
    step_min: int = 10,
    obs_step_min: int = 10,
    decay_rate: float = 0.0,
) -> NowcastOutput:
    """Eulerian persistence: repeat the latest observed rainfall grid."""
    if not grids:
        raise ValueError("At least one observed rainfall grid is required.")
    latest = np.maximum(np.asarray(grids[-1], dtype=float), 0.0)
    lead_times = list(range(step_min, horizon_min + 1, step_min))
    frames = [latest.copy() * math.exp(-decay_rate * t) for t in lead_times]
    return NowcastOutput(
        method="persistence",
        lead_times_min=lead_times,
        frames=frames,
        motion_vector_cells_per_step=(0.0, 0.0),
    )


@register_method("advection")
def nowcast_advection(
    grids: list[np.ndarray],
    horizon_min: int = 120,
    step_min: int = 10,
    obs_step_min: int = 10,
    decay_rate: float = 0.005,
    max_shift_cells: int | None = None,
) -> NowcastOutput:
    """
    Lagrangian advection nowcast:
    1. Estimate storm motion vector via phase correlation across recent grids.
    2. Extrapolate latest grid via semi-Lagrangian backward trajectory.
    3. Apply exponential intensity decay I(t) = I0 * exp(-decay_rate * t).
    """
    if not grids:
        raise ValueError("At least one observed rainfall grid is required.")

    latest = np.maximum(np.asarray(grids[-1], dtype=float), 0.0)
    if len(grids) >= 2:
        first = np.maximum(np.asarray(grids[0], dtype=float), 0.0)
        n_intervals = len(grids) - 1
        dy_total, dx_total = estimate_motion_phase_correlation(
            first, latest, max_shift_cells=max_shift_cells
        )
        scale = (step_min / max(obs_step_min, 1)) / n_intervals
        dy_step = dy_total * scale
        dx_step = dx_total * scale
    else:
        dy_step, dx_step = 0.0, 0.0

    logger.info(
        "Advection motion estimate: dy=%.3f cells/step, dx=%.3f cells/step",
        dy_step,
        dx_step,
    )

    lead_times = list(range(step_min, horizon_min + 1, step_min))
    frames: list[np.ndarray] = []
    for idx, t in enumerate(lead_times, start=1):
        shifted = semi_lagrangian_advect(latest, dy_step * idx, dx_step * idx)
        decayed = shifted * math.exp(-decay_rate * t)
        frames.append(np.maximum(decayed, 0.0))

    return NowcastOutput(
        method="advection",
        lead_times_min=lead_times,
        frames=frames,
        motion_vector_cells_per_step=(dy_step, dx_step),
        metadata={"decay_rate": decay_rate},
    )


@register_method("ensemble")
def nowcast_ensemble(
    grids: list[np.ndarray],
    horizon_min: int = 120,
    step_min: int = 10,
    obs_step_min: int = 10,
    decay_rate: float = 0.005,
    n_members: int = 10,
    motion_noise_std: float = 0.3,
    intensity_noise_std: float = 0.2,
    seed: int | None = 42,
    max_shift_cells: int | None = None,
) -> NowcastOutput:
    """
    Probabilistic ensemble advection nowcast:
    Generates `n_members` perturbed trajectories (velocity + multiplicative intensity noise)
    and outputs ensemble mean and 90th-percentile (P90) frames.
    """
    if not grids:
        raise ValueError("At least one observed rainfall grid is required.")
    if n_members < 2:
        raise ValueError("n_members must be at least 2 for ensemble statistics.")

    base = nowcast_advection(
        grids,
        horizon_min=horizon_min,
        step_min=step_min,
        obs_step_min=obs_step_min,
        decay_rate=decay_rate,
        max_shift_cells=max_shift_cells,
    )
    latest = np.maximum(np.asarray(grids[-1], dtype=float), 0.0)
    dy_base, dx_base = base.motion_vector_cells_per_step
    speed = math.hypot(dy_base, dx_base)
    vel_sigma = max(0.25, speed * motion_noise_std)

    rng = np.random.default_rng(seed)
    lead_times = base.lead_times_min
    n_steps = len(lead_times)

    # Shape: (n_members, n_steps, rows, cols)
    rows, cols = latest.shape
    ensemble_cube = np.zeros((n_members, n_steps, rows, cols), dtype=float)

    for m in range(n_members):
        dy_m = dy_base + rng.normal(0.0, vel_sigma)
        dx_m = dx_base + rng.normal(0.0, vel_sigma)
        intensity_mult = max(0.2, float(rng.normal(1.0, intensity_noise_std)))

        for s_idx, t in enumerate(lead_times, start=1):
            shifted = semi_lagrangian_advect(latest, dy_m * s_idx, dx_m * s_idx)
            ensemble_cube[m, s_idx - 1] = np.maximum(
                shifted * intensity_mult * math.exp(-decay_rate * t),
                0.0,
            )

    mean_frames = [ensemble_cube[:, i, :, :].mean(axis=0) for i in range(n_steps)]
    p90_frames = [np.percentile(ensemble_cube[:, i, :, :], 90, axis=0) for i in range(n_steps)]

    return NowcastOutput(
        method="ensemble",
        lead_times_min=lead_times,
        frames=mean_frames,
        p90_frames=p90_frames,
        motion_vector_cells_per_step=(dy_base, dx_base),
        metadata={
            "n_members": n_members,
            "decay_rate": decay_rate,
            "motion_noise_std": motion_noise_std,
            "intensity_noise_std": intensity_noise_std,
        },
    )


def run_nowcast(
    method_name: str,
    grids: list[np.ndarray],
    horizon_min: int = 120,
    step_min: int = 10,
    obs_step_min: int = 10,
    **kwargs: object,
) -> NowcastOutput:
    """Dispatch helper to invoke a registered nowcast method."""
    fn = get_method(method_name)
    return fn(
        grids,
        horizon_min=horizon_min,
        step_min=step_min,
        obs_step_min=obs_step_min,
        **kwargs,
    )
