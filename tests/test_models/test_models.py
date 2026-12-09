"""Tests for Django models across rainfall, drainage, and coupling apps."""
import json

import numpy as np
import pytest
from django.utils import timezone

from apps.coupling.models import ConduitResult, NodeResult, RiskZone, SimulationRun
from apps.drainage.models import Conduit, Node, Subcatchment
from apps.rainfall.models import GaugeReading, NowcastFrame, NowcastRun, RainfallGrid, RainGauge


@pytest.mark.django_db
def test_rainfall_models_and_grid_roundtrip():
    gauge = RainGauge.objects.create(name="RG-TEST", lat=12.96, lon=77.59, elevation_m=100.0)
    now = timezone.now()
    reading = GaugeReading.objects.create(
        gauge=gauge, timestamp=now, intensity_mm_hr=42.5, cumulative_mm=7.1
    )
    assert "RG-TEST" in str(reading)

    arr = np.array([[1.0, 2.5], [3.0, 4.5]])
    grid = RainfallGrid.from_numpy(arr, now, 12.95, 77.58, 12.98, 77.61, resolution_m=500.0)
    assert np.allclose(grid.to_numpy(), arr)

    run = NowcastRun.objects.create(method="advection", horizon_min=120, step_min=10)
    frame = NowcastFrame.objects.create(run=run, lead_time_min=10, grid=grid)
    assert frame.run == run
    assert "+10 min" in str(frame)


@pytest.mark.django_db
def test_drainage_topology_models():
    n1 = Node.objects.create(
        name="J1", node_type=Node.NodeType.JUNCTION, invert_elev=10.0, ground_elev=12.5, max_depth=2.5, lat=12.96, lon=77.59
    )
    n2 = Node.objects.create(
        name="OUT1", node_type=Node.NodeType.OUTFALL, invert_elev=8.0, ground_elev=10.5, max_depth=2.5, lat=12.95, lon=77.59
    )
    c1 = Conduit.objects.create(
        name="C1", from_node=n1, to_node=n2, length_m=250.0, diameter_m=0.8, slope=0.008, blockage=0.1
    )
    sub = Subcatchment.objects.create(
        name="SUB1",
        area_ha=45.0,
        imperviousness=0.7,
        curve_number=85.0,
        slope=0.01,
        centroid_lat=12.96,
        centroid_lon=77.59,
        outlet_node=n1,
        geojson=json.dumps({"type": "Polygon", "coordinates": []}),
    )
    assert c1.from_node == n1
    assert sub.outlet_node == n1


@pytest.mark.django_db
def test_coupling_result_models():
    n1 = Node.objects.create(
        name="J1", node_type=Node.NodeType.JUNCTION, invert_elev=10.0, ground_elev=12.0, max_depth=2.0, lat=12.96, lon=77.59
    )
    n2 = Node.objects.create(
        name="O1", node_type=Node.NodeType.OUTFALL, invert_elev=8.0, ground_elev=10.0, max_depth=2.0, lat=12.95, lon=77.59
    )
    c1 = Conduit.objects.create(name="C1", from_node=n1, to_node=n2, length_m=200.0, diameter_m=0.5, slope=0.01)
    sub = Subcatchment.objects.create(
        name="S1", area_ha=20.0, imperviousness=0.6, curve_number=82.0, slope=0.01, centroid_lat=12.96, centroid_lon=77.59, outlet_node=n1
    )
    nr = NowcastRun.objects.create(method="persistence")
    sim = SimulationRun.objects.create(nowcast_run=nr, status=SimulationRun.Status.COMPLETED)
    nres = NodeResult.objects.create(sim_run=sim, node=n1, lead_time_min=30, depth_m=2.3, flooding_rate_m3s=0.4, is_flooded=True)
    cres = ConduitResult.objects.create(sim_run=sim, conduit=c1, lead_time_min=30, flow_m3s=0.5, capacity_ratio=1.0)
    rz = RiskZone.objects.create(sim_run=sim, subcatchment=sub, lead_time_min=30, risk_level=RiskZone.RiskLevel.HIGH, flood_volume_m3=250.0)

    assert nres.is_flooded is True
    assert cres.capacity_ratio == 1.0
    assert rz.risk_level == RiskZone.RiskLevel.HIGH
