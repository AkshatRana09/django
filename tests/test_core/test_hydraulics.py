"""Unit tests for core/hydraulics.py."""
import pytest

from core.hydraulics import (
    HydraulicConduit,
    HydraulicNode,
    manning_full_pipe_capacity,
    route_network,
)


def test_manning_capacity_and_blockage():
    q_clear, v_clear = manning_full_pipe_capacity(1.0, slope=0.01, manning_n=0.013, blockage=0.0)
    q_half, _ = manning_full_pipe_capacity(1.0, slope=0.01, manning_n=0.013, blockage=0.5)
    q_full_blk, _ = manning_full_pipe_capacity(1.0, slope=0.01, manning_n=0.013, blockage=1.0)

    assert q_clear > 0.0
    assert v_clear > 0.0
    assert 0.0 < q_half < q_clear
    assert q_full_blk == 0.0


def test_single_pipe_routing_and_mass_balance():
    nodes = [
        HydraulicNode("N1", "junction", invert_elev=10.0, ground_elev=13.0, max_depth=3.0),
        HydraulicNode("OUT", "outfall", invert_elev=8.0, ground_elev=11.0, max_depth=3.0),
    ]
    conduits = [
        HydraulicConduit("C1", "N1", "OUT", length_m=300.0, diameter_m=1.0, manning_n=0.013, slope=0.0067),
    ]
    # Moderate pulse well below full-pipe capacity
    inflows = {"N1": [0.5, 0.8, 0.4, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]}
    state = route_network(nodes, conduits, inflows, n_steps=12, dt_min=10.0)

    assert max(state.conduit_flows["C1"]) > 0.3
    assert not any(state.node_is_flooded["N1"])
    assert state.mass_balance_rel_error < 1e-4


def test_branched_network_aggregation_and_mass_balance():
    # Two upstream branches merge at J3 -> OUT
    nodes = [
        HydraulicNode("J1", "junction", 12.0, 15.0, 3.0),
        HydraulicNode("J2", "junction", 12.0, 15.0, 3.0),
        HydraulicNode("J3", "junction", 10.0, 13.0, 3.0),
        HydraulicNode("OUT", "outfall", 8.0, 11.0, 3.0),
    ]
    conduits = [
        HydraulicConduit("C1", "J1", "J3", 200.0, 0.8, slope=0.01),
        HydraulicConduit("C2", "J2", "J3", 200.0, 0.8, slope=0.01),
        HydraulicConduit("C3", "J3", "OUT", 250.0, 1.2, slope=0.008),
    ]
    inflows = {
        "J1": [0.4, 0.6, 0.2, 0.0, 0.0, 0.0],
        "J2": [0.3, 0.5, 0.2, 0.0, 0.0, 0.0],
    }
    state = route_network(nodes, conduits, inflows, n_steps=6, dt_min=10.0)

    # Trunk conduit C3 peak flow should exceed either branch peak
    assert max(state.conduit_flows["C3"]) > max(state.conduit_flows["C1"])
    assert max(state.conduit_flows["C3"]) > max(state.conduit_flows["C2"])
    assert state.mass_balance_rel_error < 1e-4


def test_over_capacity_floods_and_drains_back():
    # Small 0.3 m pipe cannot carry 2.0 m³/s -> node J1 floods, then drains back when rain stops
    nodes = [
        HydraulicNode("J1", "junction", 10.0, 12.0, max_depth=2.0, shaft_area_m2=2.0, ponding_area_m2=50.0),
        HydraulicNode("OUT", "outfall", 8.0, 10.0, max_depth=2.0),
    ]
    conduits = [
        HydraulicConduit("C1", "J1", "OUT", length_m=200.0, diameter_m=0.3, slope=0.005),
    ]
    inflows = {"J1": [2.0, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]}
    state = route_network(nodes, conduits, inflows, n_steps=12, dt_min=10.0)

    # First steps must flood (depth > max_depth)
    assert state.node_is_flooded["J1"][0] is True
    assert state.node_depths["J1"][0] > 2.0
    assert state.node_flooding_rates["J1"][0] > 0.0
    assert state.conduit_capacity_ratios["C1"][0] > 0.5
    assert state.conduit_capacity_ratios["C1"][1] == pytest.approx(1.0, abs=0.05)

    # Later dry steps: two-way coupling returns surface flood volume back into network
    assert state.node_surface_volume["J1"][-1] < state.node_surface_volume["J1"][1]
    assert state.mass_balance_rel_error < 1e-4
