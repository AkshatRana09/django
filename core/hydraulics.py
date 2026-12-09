"""
Core drainage network hydraulic routing module (pure Python, no Django imports).

Implements:
- Directed graph representation via networkx.DiGraph
- Manning's full-pipe capacity with blockage reduction factor
- Muskingum and kinematic-wave channel/pipe routing with internal sub-stepping
- Node depth tracking, surcharge, and street-level flooding when depth > max_depth
- Two-way surface-to-network coupling (flooded volume drains back when capacity frees up)
- Strict mass-balance verification
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import networkx as nx
import numpy as np

logger = logging.getLogger("core.hydraulics")


@dataclass(frozen=True)
class HydraulicNode:
    """Drainage network node (junction, outfall, or storage)."""

    node_id: int | str
    node_type: str  # "junction", "outfall", "storage"
    invert_elev: float
    ground_elev: float
    max_depth: float
    shaft_area_m2: float = 4.0  # Manhole / storage shaft cross-section area (m²)
    ponding_area_m2: float = 50.0  # Street surface ponding area when surcharged (m²)


@dataclass(frozen=True)
class HydraulicConduit:
    """Drainage network pipe / conduit connecting two nodes."""

    conduit_id: int | str
    from_node: int | str
    to_node: int | str
    length_m: float
    diameter_m: float
    manning_n: float = 0.013
    slope: float = 0.005
    blockage: float = 0.0  # 0.0 (clear) to 1.0 (fully blocked)


@dataclass
class SimulationState:
    """Aggregate simulation outputs across all timesteps and nodes/conduits."""

    # Shapes: node_depths[node_id][t], etc.
    node_depths: dict[int | str, list[float]] = field(default_factory=dict)
    node_flooding_rates: dict[int | str, list[float]] = field(default_factory=dict)
    node_is_flooded: dict[int | str, list[bool]] = field(default_factory=dict)
    node_surface_volume: dict[int | str, list[float]] = field(default_factory=dict)

    conduit_flows: dict[int | str, list[float]] = field(default_factory=dict)
    conduit_capacity_ratios: dict[int | str, list[float]] = field(default_factory=dict)
    conduit_capacities: dict[int | str, float] = field(default_factory=dict)

    # Mass balance metrics (m³)
    total_inflow_m3: float = 0.0
    total_outfall_m3: float = 0.0
    final_network_storage_m3: float = 0.0
    final_surface_flood_m3: float = 0.0
    mass_balance_error_m3: float = 0.0
    mass_balance_rel_error: float = 0.0


def manning_full_pipe_capacity(
    diameter_m: float,
    slope: float,
    manning_n: float = 0.013,
    blockage: float = 0.0,
) -> tuple[float, float]:
    """
    Compute full-pipe flow capacity Q_full (m³/s) and full-flow velocity v_full (m/s)
    using Manning's equation for a circular conduit, accounting for blockage.

    Blockage reduces effective flow diameter: d_eff = diameter_m * (1 - blockage).
    Returns (q_full_m3s, v_full_ms).
    """
    blk = float(np.clip(blockage, 0.0, 1.0))
    if blk >= 0.999 or diameter_m <= 0.0 or slope <= 0.0 or manning_n <= 0.0:
        return (0.0, 0.0)

    d_eff = diameter_m * (1.0 - blk)
    area = math.pi * (0.5 * d_eff) ** 2
    hydraulic_radius = d_eff / 4.0
    v_full = (1.0 / manning_n) * (hydraulic_radius ** (2.0 / 3.0)) * math.sqrt(slope)
    q_full = area * v_full
    return (q_full, v_full)


def build_network_graph(
    nodes: list[HydraulicNode],
    conduits: list[HydraulicConduit],
) -> nx.DiGraph:
    """
    Build a directed networkx graph of the drainage network and validate it is a DAG.
    """
    graph = nx.DiGraph()
    for n in nodes:
        graph.add_node(n.node_id, data=n)

    for c in conduits:
        if c.from_node not in graph or c.to_node not in graph:
            raise ValueError(
                f"Conduit {c.conduit_id} references missing node ({c.from_node} -> {c.to_node})."
            )
        graph.add_edge(c.from_node, c.to_node, data=c)

    if not nx.is_directed_acyclic_graph(graph):
        raise ValueError("Drainage network graph contains a cycle; tree/DAG topology required.")

    return graph


def compute_muskingum_coefficients(
    k_sec: float,
    x: float,
    dt_sec: float,
) -> tuple[float, float, float]:
    """
    Compute Muskingum routing coefficients (C0, C1, C2) satisfying C0 + C1 + C2 = 1.

        denom = 2*K*(1 - X) + dt
        C0 = (dt - 2*K*X) / denom
        C1 = (dt + 2*K*X) / denom
        C2 = (2*K*(1 - X) - dt) / denom

    If parameters violate stability bounds (negative C0 or C2), clamps K/X safely
    so all coefficients stay non-negative and sum strictly to 1.0.
    """
    if k_sec <= 1e-6:
        # Pure translation / instantaneous passage
        return (1.0, 0.0, 0.0)

    x_clamped = float(np.clip(x, 0.0, 0.49))
    # Enforce 2*K*X <= dt <= 2*K*(1-X) stability window when possible
    # If dt > 2*K*(1-X), channel responds faster than dt -> reduce K or use C2=0
    denom = 2.0 * k_sec * (1.0 - x_clamped) + dt_sec
    c0 = (dt_sec - 2.0 * k_sec * x_clamped) / denom
    c1 = (dt_sec + 2.0 * k_sec * x_clamped) / denom
    c2 = (2.0 * k_sec * (1.0 - x_clamped) - dt_sec) / denom

    if c0 < 0.0 or c2 < 0.0:
        # Fallback to linear reservoir (X=0) which is unconditionally non-negative
        denom_res = 2.0 * k_sec + dt_sec
        c0 = dt_sec / denom_res
        c1 = dt_sec / denom_res
        c2 = max(0.0, (2.0 * k_sec - dt_sec) / denom_res)
        total = c0 + c1 + c2
        return (c0 / total, c1 / total, c2 / total)

    return (c0, c1, c2)


def route_network(
    nodes: list[HydraulicNode],
    conduits: list[HydraulicConduit],
    inflows_m3s: dict[int | str, list[float] | np.ndarray],
    n_steps: int,
    dt_min: float = 10.0,
    routing_method: str = "muskingum",
    muskingum_x: float = 0.2,
    substeps: int = 10,
) -> SimulationState:
    """
    Route subcatchment runoff through the drainage network over `n_steps` timesteps.

    Features:
    - Topological upstream-to-downstream traversal per internal substep
    - Manning capacity constraints on outgoing conduits (creates node surcharge)
    - Flooding when raw node depth exceeds `max_depth`
    - Two-way coupling: stored surface flood volume re-enters node when capacity frees up
    - Exact mass-balance calculation across inflows, outfalls, pipe storage, node storage,
      and surface flooding

    Args:
        nodes: List of HydraulicNode objects.
        conduits: List of HydraulicConduit objects.
        inflows_m3s: Mapping from node_id -> sequence of external lateral inflows (m³/s).
        n_steps: Number of coarse timesteps (matching nowcast frames).
        dt_min: Duration of each coarse timestep (minutes).
        routing_method: "muskingum" or "kinematic_wave".
        muskingum_x: Muskingum weighting factor (0.0 to 0.5).
        substeps: Internal hydraulic substeps per coarse timestep for stability.

    Returns:
        SimulationState containing per-step depths, flooding, flows, capacity ratios,
        and mass balance summary.
    """
    graph = build_network_graph(nodes, conduits)
    topo_order = list(nx.topological_sort(graph))
    node_map: dict[int | str, HydraulicNode] = {n.node_id: n for n in nodes}

    dt_sec = dt_min * 60.0
    sub_dt_sec = dt_sec / max(1, substeps)

    # Precompute conduit capacities and routing coefficients
    conduit_qfull: dict[int | str, float] = {}
    conduit_coeffs: dict[int | str, tuple[float, float, float]] = {}
    out_edges: dict[int | str, list[HydraulicConduit]] = {n.node_id: [] for n in nodes}
    in_edges: dict[int | str, list[HydraulicConduit]] = {n.node_id: [] for n in nodes}

    for c in conduits:
        q_full, v_full = manning_full_pipe_capacity(
            c.diameter_m, c.slope, c.manning_n, c.blockage
        )
        conduit_qfull[c.conduit_id] = q_full
        out_edges[c.from_node].append(c)
        in_edges[c.to_node].append(c)

        # Wave celerity ~ 1.3 * v_full in circular storm sewers
        celerity = max(0.5, 1.3 * v_full) if v_full > 0 else 0.5
        k_sec = c.length_m / celerity
        x_val = 0.45 if routing_method == "kinematic_wave" else muskingum_x
        conduit_coeffs[c.conduit_id] = compute_muskingum_coefficients(k_sec, x_val, sub_dt_sec)

    # Dynamic state variables (updated every substep)
    node_storage_m3: dict[int | str, float] = {n.node_id: 0.0 for n in nodes}
    surface_flood_m3: dict[int | str, float] = {n.node_id: 0.0 for n in nodes}

    pipe_prev_in: dict[int | str, float] = {c.conduit_id: 0.0 for c in conduits}
    pipe_prev_out: dict[int | str, float] = {c.conduit_id: 0.0 for c in conduits}
    pipe_storage_m3: dict[int | str, float] = {c.conduit_id: 0.0 for c in conduits}

    state = SimulationState(conduit_capacities=conduit_qfull)
    for n in nodes:
        state.node_depths[n.node_id] = []
        state.node_flooding_rates[n.node_id] = []
        state.node_is_flooded[n.node_id] = []
        state.node_surface_volume[n.node_id] = []
    for c in conduits:
        state.conduit_flows[c.conduit_id] = []
        state.conduit_capacity_ratios[c.conduit_id] = []

    total_inflow_m3 = 0.0
    total_outfall_m3 = 0.0

    for step in range(n_steps):
        # Accumulators over substeps for coarse-step reporting
        step_node_flood_vol = {n.node_id: 0.0 for n in nodes}
        step_node_is_flooded = {n.node_id: False for n in nodes}
        step_conduit_flow_sum = {c.conduit_id: 0.0 for c in conduits}

        for _sub in range(max(1, substeps)):
            # Track inflow arriving at each node during this substep from upstream pipes
            pipe_curr_out: dict[int | str, float] = {}

            for nid in topo_order:
                node = node_map[nid]
                ext_series = inflows_m3s.get(nid)
                ext_q = float(ext_series[step]) if (ext_series is not None and step < len(ext_series)) else 0.0
                ext_vol = max(0.0, ext_q) * sub_dt_sec
                total_inflow_m3 += ext_vol

                # Sum inflows from all incoming pipes
                upstream_q = sum(pipe_curr_out[c.conduit_id] for c in in_edges[nid])
                inflow_vol = ext_vol + upstream_q * sub_dt_sec

                # Available volume inside manhole/node
                vol_in_node = node_storage_m3[nid] + inflow_vol

                outgoing = out_edges[nid]
                if not outgoing or node.node_type == "outfall":
                    # Outfall discharges all water freely out of the system
                    if node.node_type == "outfall":
                        total_outfall_m3 += vol_in_node
                        node_storage_m3[nid] = 0.0
                        # Outfalls don't surcharge in simplified 1D model
                        surface_flood_m3[nid] = 0.0
                    else:
                        # Dead-end junction with no outgoing pipes retains volume
                        node_storage_m3[nid] = vol_in_node
                    continue

                # Determine total downstream capacity out of this node
                total_q_cap = sum(conduit_qfull[c.conduit_id] for c in outgoing)
                max_node_vol = node.max_depth * max(node.shaft_area_m2, 0.5)

                # Two-way coupling: if there is spare capacity and surface flood volume exists,
                # drain surface water back into the node up to spare capacity
                potential_out_rate = vol_in_node / sub_dt_sec
                if surface_flood_m3[nid] > 0.0 and potential_out_rate < total_q_cap:
                    spare_vol = (total_q_cap - potential_out_rate) * sub_dt_sec
                    # Also don't exceed max_node_vol
                    headroom = max(0.0, max_node_vol + total_q_cap * sub_dt_sec - vol_in_node)
                    return_vol = min(surface_flood_m3[nid], spare_vol, headroom)
                    if return_vol > 0.0:
                        surface_flood_m3[nid] -= return_vol
                        vol_in_node += return_vol

                # Actual discharge leaving node to outgoing pipes (limited by pipe capacity)
                desired_out_rate = vol_in_node / sub_dt_sec
                actual_out_rate = min(desired_out_rate, total_q_cap)
                actual_out_vol = actual_out_rate * sub_dt_sec

                remaining_vol = max(0.0, vol_in_node - actual_out_vol)

                # Surcharge / street flooding check when depth > max_depth
                if remaining_vol > max_node_vol:
                    excess_vol = remaining_vol - max_node_vol
                    node_storage_m3[nid] = max_node_vol
                    surface_flood_m3[nid] += excess_vol
                    step_node_flood_vol[nid] += excess_vol
                    step_node_is_flooded[nid] = True
                else:
                    node_storage_m3[nid] = remaining_vol
                    if surface_flood_m3[nid] > 1e-6:
                        step_node_is_flooded[nid] = True

                # Distribute actual_out_rate proportionally among outgoing pipes
                for c in outgoing:
                    q_cap_c = conduit_qfull[c.conduit_id]
                    share = (q_cap_c / total_q_cap) if total_q_cap > 0 else 0.0
                    q_in_pipe = actual_out_rate * share

                    c0, c1, c2 = conduit_coeffs[c.conduit_id]
                    q_out_pipe = (
                        c0 * q_in_pipe
                        + c1 * pipe_prev_in[c.conduit_id]
                        + c2 * pipe_prev_out[c.conduit_id]
                    )
                    q_out_pipe = max(0.0, q_out_pipe)

                    # Exact volume tracking inside pipe ensures strict mass conservation
                    delta_pipe_vol = (q_in_pipe - q_out_pipe) * sub_dt_sec
                    if pipe_storage_m3[c.conduit_id] + delta_pipe_vol < 0.0:
                        # Clamp outflow so pipe storage never goes negative
                        q_out_pipe = max(0.0, q_in_pipe + pipe_storage_m3[c.conduit_id] / sub_dt_sec)
                        pipe_storage_m3[c.conduit_id] = 0.0
                    else:
                        pipe_storage_m3[c.conduit_id] += delta_pipe_vol

                    pipe_prev_in[c.conduit_id] = q_in_pipe
                    pipe_prev_out[c.conduit_id] = q_out_pipe
                    pipe_curr_out[c.conduit_id] = q_out_pipe
                    step_conduit_flow_sum[c.conduit_id] += q_out_pipe

        # Record end-of-coarse-step observables
        for n in nodes:
            nid = n.node_id
            shaft_depth = node_storage_m3[nid] / max(n.shaft_area_m2, 0.5)
            surface_depth = surface_flood_m3[nid] / max(n.ponding_area_m2, 1.0)
            total_depth = shaft_depth + surface_depth
            flood_rate = step_node_flood_vol[nid] / dt_sec

            state.node_depths[nid].append(float(total_depth))
            state.node_flooding_rates[nid].append(float(flood_rate))
            state.node_is_flooded[nid].append(bool(step_node_is_flooded[nid] or total_depth > n.max_depth))
            state.node_surface_volume[nid].append(float(surface_flood_m3[nid]))

        for c in conduits:
            cid = c.conduit_id
            avg_flow = step_conduit_flow_sum[cid] / max(1, substeps)
            q_cap = conduit_qfull[cid]
            ratio = (avg_flow / q_cap) if q_cap > 0 else (1.0 if avg_flow > 0 else 0.0)
            state.conduit_flows[cid].append(float(avg_flow))
            state.conduit_capacity_ratios[cid].append(float(ratio))

    # Final mass balance check
    final_pipe_vol = sum(pipe_storage_m3.values())
    final_node_vol = sum(node_storage_m3.values())
    final_surface_vol = sum(surface_flood_m3.values())

    state.total_inflow_m3 = float(total_inflow_m3)
    state.total_outfall_m3 = float(total_outfall_m3)
    state.final_network_storage_m3 = float(final_pipe_vol + final_node_vol)
    state.final_surface_flood_m3 = float(final_surface_vol)

    accounted = state.total_outfall_m3 + state.final_network_storage_m3 + state.final_surface_flood_m3
    state.mass_balance_error_m3 = float(abs(state.total_inflow_m3 - accounted))
    state.mass_balance_rel_error = (
        state.mass_balance_error_m3 / state.total_inflow_m3
        if state.total_inflow_m3 > 1e-6
        else 0.0
    )

    logger.info(
        "Routing complete: inflow=%.2f m³, outfall=%.2f m³, net_stor=%.2f m³, "
        "surface_flood=%.2f m³, rel_err=%.6f",
        state.total_inflow_m3,
        state.total_outfall_m3,
        state.final_network_storage_m3,
        state.final_surface_flood_m3,
        state.mass_balance_rel_error,
    )
    return state
