"""Rainfall grid generation and nowcast orchestration service."""
from __future__ import annotations

import logging
from datetime import timedelta

import numpy as np
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.drainage.models import Node, Subcatchment
from apps.rainfall.models import (
    GaugeReading,
    NowcastFrame,
    NowcastRun,
    RainfallGrid,
    RainGauge,
)
from core.nowcast import GridSpec, build_grid_spec, idw_interpolate, run_nowcast

logger = logging.getLogger("apps.rainfall.service")


def get_domain_grid_spec() -> GridSpec:
    """Compute the spatial GridSpec covering all subcatchments, nodes, and gauges."""
    lats: list[float] = []
    lons: list[float] = []

    for g in RainGauge.objects.filter(is_active=True):
        lats.append(g.lat)
        lons.append(g.lon)
    for n in Node.objects.all():
        lats.append(n.lat)
        lons.append(n.lon)
    for s in Subcatchment.objects.all():
        lats.append(s.centroid_lat)
        lons.append(s.centroid_lon)

    if not lats:
        # Default 4x4 km domain
        min_lat, min_lon, max_lat, max_lon = 12.950, 77.580, 12.986, 77.617
    else:
        pad = 0.0025
        min_lat = min(lats) - pad
        max_lat = max(lats) + pad
        min_lon = min(lons) - pad
        max_lon = max(lons) + pad

    resolution_m = float(getattr(settings, "NOWCAST_GRID_RESOLUTION_M", 200.0))
    return build_grid_spec(min_lat, min_lon, max_lat, max_lon, resolution_m=resolution_m)


def build_observed_grids(
    grid_spec: GridSpec,
    obs_step_min: int = 10,
    lookback_steps: int = 3,
) -> tuple[list[np.ndarray], object]:
    """
    Aggregate recent GaugeReadings into a sequence of IDW-interpolated observed grids.

    Returns (list_of_2d_arrays_oldest_to_newest, latest_timestamp).
    """
    gauges = list(RainGauge.objects.filter(is_active=True))
    latest_reading = GaugeReading.objects.order_by("-timestamp").first()

    if not gauges or latest_reading is None:
        now = timezone.now()
        return [np.zeros((grid_spec.rows, grid_spec.cols), dtype=float)], now

    latest_ts = latest_reading.timestamp
    power = float(getattr(settings, "IDW_POWER", 2.0))

    grids: list[np.ndarray] = []
    # Build from oldest (lookback_steps - 1 ago) to newest (latest_ts)
    for step_back in range(lookback_steps - 1, -1, -1):
        target_ts = latest_ts - timedelta(minutes=step_back * obs_step_min)
        window_start = target_ts - timedelta(minutes=obs_step_min / 2)
        window_end = target_ts + timedelta(minutes=obs_step_min / 2)

        g_lats: list[float] = []
        g_lons: list[float] = []
        g_vals: list[float] = []

        for g in gauges:
            readings = GaugeReading.objects.filter(
                gauge=g,
                timestamp__gte=window_start,
                timestamp__lte=window_end,
            )
            if readings.exists():
                avg_val = float(np.mean([r.intensity_mm_hr for r in readings]))
                g_lats.append(g.lat)
                g_lons.append(g.lon)
                g_vals.append(avg_val)

        if g_lats:
            grid = idw_interpolate(g_lats, g_lons, g_vals, grid_spec, power=power)
        else:
            grid = np.zeros((grid_spec.rows, grid_spec.cols), dtype=float)
        grids.append(grid)

    return grids, latest_ts


def generate_nowcast_run(
    method: str | None = None,
    horizon_min: int | None = None,
    step_min: int | None = None,
) -> NowcastRun:
    """
    Execute a full rainfall nowcast from recent gauge observations and persist
    NowcastRun + NowcastFrame + RainfallGrid records.
    """
    method_name = method or getattr(settings, "NOWCAST_DEFAULT_METHOD", "advection")
    horizon = int(horizon_min or getattr(settings, "NOWCAST_HORIZON_MIN", 120))
    step = int(step_min or getattr(settings, "NOWCAST_STEP_MIN", 10))

    run = NowcastRun.objects.create(
        method=method_name,
        horizon_min=horizon,
        step_min=step,
        status=NowcastRun.Status.RUNNING,
    )

    try:
        grid_spec = get_domain_grid_spec()
        obs_grids, base_ts = build_observed_grids(grid_spec, obs_step_min=step, lookback_steps=4)

        kwargs: dict[str, object] = {}
        if method_name in ("advection", "ensemble"):
            kwargs["decay_rate"] = float(getattr(settings, "ADVECTION_DECAY_RATE", 0.005))
        if method_name == "ensemble":
            kwargs["n_members"] = int(getattr(settings, "ENSEMBLE_MEMBERS", 10))
            kwargs["motion_noise_std"] = float(
                getattr(settings, "ENSEMBLE_MOTION_NOISE_STD", 0.3)
            )
            kwargs["intensity_noise_std"] = float(
                getattr(settings, "ENSEMBLE_INTENSITY_NOISE_STD", 0.2)
            )

        output = run_nowcast(
            method_name,
            obs_grids,
            horizon_min=horizon,
            step_min=step,
            obs_step_min=step,
            **kwargs,
        )

        with transaction.atomic():
            # Save lead=0 observed grid as well? Requirement specifies lead 0-120 min on dashboard.
            # Let's store lead=0 (current observed grid) + lead 10..120 so slider 0..120 has all frames!
            zero_grid = RainfallGrid.from_numpy(
                obs_grids[-1],
                timestamp=base_ts,
                min_lat=grid_spec.min_lat,
                min_lon=grid_spec.min_lon,
                max_lat=grid_spec.max_lat,
                max_lon=grid_spec.max_lon,
                resolution_m=grid_spec.resolution_m,
            )
            NowcastFrame.objects.create(
                run=run,
                lead_time_min=0,
                grid=zero_grid,
                p90_grid=zero_grid if output.p90_frames is not None else None,
            )

            for idx, lead_min in enumerate(output.lead_times_min):
                frame_ts = base_ts + timedelta(minutes=lead_min)
                grid_obj = RainfallGrid.from_numpy(
                    output.frames[idx],
                    timestamp=frame_ts,
                    min_lat=grid_spec.min_lat,
                    min_lon=grid_spec.min_lon,
                    max_lat=grid_spec.max_lat,
                    max_lon=grid_spec.max_lon,
                    resolution_m=grid_spec.resolution_m,
                )
                p90_obj = None
                if output.p90_frames is not None:
                    p90_obj = RainfallGrid.from_numpy(
                        output.p90_frames[idx],
                        timestamp=frame_ts,
                        min_lat=grid_spec.min_lat,
                        min_lon=grid_spec.min_lon,
                        max_lat=grid_spec.max_lat,
                        max_lon=grid_spec.max_lon,
                        resolution_m=grid_spec.resolution_m,
                    )
                NowcastFrame.objects.create(
                    run=run,
                    lead_time_min=lead_min,
                    grid=grid_obj,
                    p90_grid=p90_obj,
                )

            run.motion_dy, run.motion_dx = output.motion_vector_cells_per_step
            run.status = NowcastRun.Status.COMPLETED
            run.save()

        logger.info(
            "NowcastRun #%d (%s) completed with %d frames (dy=%.2f, dx=%.2f).",
            run.pk,
            method_name,
            run.frames.count(),
            run.motion_dy,
            run.motion_dx,
        )
        return run

    except Exception as exc:
        run.status = NowcastRun.Status.FAILED
        run.error_msg = str(exc)
        run.save(update_fields=["status", "error_msg"])
        logger.exception("NowcastRun #%d failed: %s", run.pk, exc)
        raise
