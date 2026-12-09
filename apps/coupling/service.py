"""Coupling service linking rainfall nowcasts to runoff and hydraulic network routing."""
from __future__ import annotations

import json
import logging
import math
from datetime import timedelta

import numpy as np
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.coupling.models import ConduitResult, NodeResult, RiskZone, SimulationRun
from apps.drainage.models import Conduit, Node, Subcatchment
from apps.rainfall.models import GaugeReading, NowcastRun
from core.hydraulics import HydraulicConduit, HydraulicNode, route_network
from core.nowcast import build_grid_spec
from core.runoff import SubcatchmentParams, compute_subcatchment_hydrograph

logger = logging.getLogger("apps.coupling.service")


def classify_risk_level(flood_volume_m3: float, capacity_ratio: float = 0.0) -> str:
    """
    Classify flood risk level based on configurable settings.FLOOD_RISK_THRESHOLDS.
    """
    thresholds = getattr(
        settings,
        "FLOOD_RISK_THRESHOLDS",
        {"low": 0.0, "moderate": 50.0, "high": 200.0, "severe": 500.0},
    )
    if flood_volume_m3 >= float(thresholds.get("severe", 500.0)):
        return RiskZone.RiskLevel.SEVERE
    if flood_volume_m3 >= float(thresholds.get("high", 200.0)):
        return RiskZone.RiskLevel.HIGH
    if flood_volume_m3 >= float(thresholds.get("moderate", 50.0)) or (
        flood_volume_m3 > 5.0 or capacity_ratio >= 0.95
    ):
        return RiskZone.RiskLevel.MODERATE
    return RiskZone.RiskLevel.LOW


def _sample_subcatchment_rainfall(
    sub: Subcatchment,
    grid_arr: np.ndarray,
    lat_grid: np.ndarray,
    lon_grid: np.ndarray,
) -> float:
    """
    Sample average rainfall intensity (mm/hr) over a subcatchment footprint.
    Falls back to nearest grid cell if subcatchment is smaller than grid spacing.
    """
    radius_m = math.sqrt(max(sub.area_ha, 1.0) * 10_000.0 / math.pi)
    deg_lat = radius_m / 111_320.0
    deg_lon = deg_lat / max(0.2, math.cos(math.radians(sub.centroid_lat)))

    mask = (np.abs(lat_grid - sub.centroid_lat) <= deg_lat) & (
        np.abs(lon_grid - sub.centroid_lon) <= deg_lon
    )
    if np.any(mask):
        return float(np.mean(grid_arr[mask]))

    dist2 = (lat_grid - sub.centroid_lat) ** 2 + (lon_grid - sub.centroid_lon) ** 2
    r, c = np.unravel_index(np.argmin(dist2), dist2.shape)
    return float(grid_arr[r, c])


def _estimate_prior_precip_mm(sub: Subcatchment, ref_time) -> float:
    """Estimate antecedent rainfall depth (mm) over the 60 min before nowcast start."""
    window_start = ref_time - timedelta(minutes=60)
    readings = GaugeReading.objects.filter(
        timestamp__gte=window_start, timestamp__lte=ref_time
    ).select_related("gauge")
    if not readings.exists():
        return 0.0

    # Nearest gauge to subcatchment centroid
    by_gauge: dict[int, list[float]] = {}
    gauge_coords: dict[int, tuple[float, float]] = {}
    for r in readings:
        by_gauge.setdefault(r.gauge_id, []).append(r.intensity_mm_hr)
        gauge_coords[r.gauge_id] = (r.gauge.lat, r.gauge.lon)

    nearest_gid = min(
        gauge_coords.keys(),
        key=lambda gid: (gauge_coords[gid][0] - sub.centroid_lat) ** 2
        + (gauge_coords[gid][1] - sub.centroid_lon) ** 2,
    )
    vals = by_gauge[nearest_gid]
    # Approximate depth over recent observations assuming ~10-min intervals
    return float(np.mean(vals) * (min(len(vals), 6) * (10.0 / 60.0)))


def run_pipeline(nowcast_run: NowcastRun) -> SimulationRun:
    """
    Execute the coupled rainfall -> runoff -> hydraulic routing pipeline for a NowcastRun.

    Persists SimulationRun, NodeResult, ConduitResult, and RiskZone records.
    """
    sim = SimulationRun.objects.create(
        nowcast_run=nowcast_run,
        status=SimulationRun.Status.RUNNING,
    )

    try:
        frames = list(nowcast_run.frames.select_related("grid").order_by("lead_time_min"))
        if not frames:
            raise ValueError(f"NowcastRun #{nowcast_run.pk} has no frames.")

        subcatchments = list(Subcatchment.objects.select_related("outlet_node").all())
        nodes = list(Node.objects.all())
        conduits = list(Conduit.objects.select_related("from_node", "to_node").all())

        if not nodes or not conduits:
            raise ValueError("Drainage network is empty; seed or load nodes and conduits first.")

        lead_times = [f.lead_time_min for f in frames]
        n_steps = len(frames)
        dt_min = float(nowcast_run.step_min)

        first_grid = frames[0].grid
        grid_spec = build_grid_spec(
            first_grid.min_lat,
            first_grid.min_lon,
            first_grid.max_lat,
            first_grid.max_lon,
            resolution_m=first_grid.resolution_m,
        )
        # Re-match exact rows/cols if needed
        if grid_spec.rows != first_grid.rows or grid_spec.cols != first_grid.cols:
            from core.nowcast import GridSpec

            grid_spec = GridSpec(
                min_lat=first_grid.min_lat,
                min_lon=first_grid.min_lon,
                max_lat=first_grid.max_lat,
                max_lon=first_grid.max_lon,
                rows=first_grid.rows,
                cols=first_grid.cols,
                resolution_m=first_grid.resolution_m,
            )
        lat_grid, lon_grid = grid_spec.cell_centers()
        grid_arrays = [f.grid.to_numpy() for f in frames]

        # 1. Compute per-subcatchment rainfall -> SCS-CN runoff hydrographs
        amc = int(getattr(settings, "DEFAULT_AMC", 2))
        ia_ratio = float(getattr(settings, "SCS_IA_RATIO", 0.2))
        node_inflows: dict[int, np.ndarray] = {
            n.pk: np.zeros(n_steps, dtype=float) for n in nodes
        }

        for sub in subcatchments:
            rain_series = [
                _sample_subcatchment_rainfall(sub, arr, lat_grid, lon_grid)
                for arr in grid_arrays
            ]
            prior_mm = _estimate_prior_precip_mm(sub, nowcast_run.created_at)
            params = SubcatchmentParams(
                subcatchment_id=sub.pk,
                area_ha=sub.area_ha,
                imperviousness=sub.imperviousness,
                curve_number=sub.curve_number,
                slope=sub.slope,
            )
            q_hydro = compute_subcatchment_hydrograph(
                params,
                rain_series,
                dt_min=dt_min,
                amc=amc,
                ia_ratio=ia_ratio,
                prior_precip_mm=prior_mm,
            )
            node_inflows[sub.outlet_node_id] += q_hydro

        # 2. Convert DB models -> pure-Python hydraulic objects and route
        h_nodes = [
            HydraulicNode(
                node_id=n.pk,
                node_type=n.node_type,
                invert_elev=n.invert_elev,
                ground_elev=n.ground_elev,
                max_depth=n.max_depth,
                shaft_area_m2=n.shaft_area_m2,
                ponding_area_m2=n.ponding_area_m2,
            )
            for n in nodes
        ]
        h_conduits = [
            HydraulicConduit(
                conduit_id=c.pk,
                from_node=c.from_node_id,
                to_node=c.to_node_id,
                length_m=c.length_m,
                diameter_m=c.diameter_m,
                manning_n=c.manning_n,
                slope=c.slope,
                blockage=c.blockage,
            )
            for c in conduits
        ]

        routing_method = str(getattr(settings, "ROUTING_METHOD", "muskingum"))
        muskingum_x = float(getattr(settings, "MUSKINGUM_X", 0.2))

        state = route_network(
            h_nodes,
            h_conduits,
            inflows_m3s=node_inflows,
            n_steps=n_steps,
            dt_min=dt_min,
            routing_method=routing_method,
            muskingum_x=muskingum_x,
        )

        # Map outgoing conduits per node for risk assessment
        node_outgoing_conduits: dict[int, list[int]] = {n.pk: [] for n in nodes}
        for c in conduits:
            node_outgoing_conduits[c.from_node_id].append(c.pk)

        # 3. Bulk-persist results
        node_results_to_create: list[NodeResult] = []
        conduit_results_to_create: list[ConduitResult] = []
        risk_zones_to_create: list[RiskZone] = []

        for t_idx, lead_min in enumerate(lead_times):
            for n in nodes:
                node_results_to_create.append(
                    NodeResult(
                        sim_run=sim,
                        node=n,
                        lead_time_min=lead_min,
                        depth_m=round(state.node_depths[n.pk][t_idx], 4),
                        flooding_rate_m3s=round(state.node_flooding_rates[n.pk][t_idx], 4),
                        surface_volume_m3=round(state.node_surface_volume[n.pk][t_idx], 2),
                        is_flooded=state.node_is_flooded[n.pk][t_idx],
                    )
                )

            for c in conduits:
                conduit_results_to_create.append(
                    ConduitResult(
                        sim_run=sim,
                        conduit=c,
                        lead_time_min=lead_min,
                        flow_m3s=round(state.conduit_flows[c.pk][t_idx], 4),
                        capacity_ratio=round(state.conduit_capacity_ratios[c.pk][t_idx], 4),
                    )
                )

            for sub in subcatchments:
                nid = sub.outlet_node_id
                flood_vol = state.node_surface_volume[nid][t_idx]
                out_cids = node_outgoing_conduits.get(nid, [])
                max_cap_ratio = (
                    max(state.conduit_capacity_ratios[cid][t_idx] for cid in out_cids)
                    if out_cids
                    else 0.0
                )
                risk = classify_risk_level(flood_vol, max_cap_ratio)
                risk_zones_to_create.append(
                    RiskZone(
                        sim_run=sim,
                        subcatchment=sub,
                        lead_time_min=lead_min,
                        risk_level=risk,
                        flood_volume_m3=round(flood_vol, 2),
                        geojson=sub.geojson or json.dumps({}),
                    )
                )

        with transaction.atomic():
            NodeResult.objects.bulk_create(node_results_to_create, batch_size=500)
            ConduitResult.objects.bulk_create(conduit_results_to_create, batch_size=500)
            RiskZone.objects.bulk_create(risk_zones_to_create, batch_size=500)

            sim.status = SimulationRun.Status.COMPLETED
            sim.completed_at = timezone.now()
            sim.total_inflow_m3 = round(state.total_inflow_m3, 2)
            sim.total_outfall_m3 = round(state.total_outfall_m3, 2)
            sim.mass_balance_rel_error = state.mass_balance_rel_error
            sim.save()

        logger.info(
            "SimulationRun #%d completed: inflow=%.1f m³, outfall=%.1f m³, rel_err=%.6f",
            sim.pk,
            sim.total_inflow_m3,
            sim.total_outfall_m3,
            sim.mass_balance_rel_error,
        )
        return sim

    except Exception as exc:
        sim.status = SimulationRun.Status.FAILED
        sim.error_msg = str(exc)
        sim.completed_at = timezone.now()
        sim.save(update_fields=["status", "error_msg", "completed_at"])
        logger.exception("SimulationRun #%d failed: %s", sim.pk, exc)
        raise
