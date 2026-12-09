"""Integration tests for all FloodNow REST API endpoints."""
import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.drainage.models import Node
from apps.rainfall.models import RainGauge


@pytest.fixture
def seeded_system(db):
    call_command("seed_demo")
    call_command("simulate_storm")
    call_command("run_nowcast")
    return APIClient()


@pytest.mark.django_db
def test_gauges_and_bulk_readings_api(seeded_system):
    client = seeded_system
    res = client.get("/api/gauges/")
    assert res.status_code == 200
    assert res.data["count"] == 7

    gauge = RainGauge.objects.first()
    payload = [
        {
            "gauge": gauge.pk,
            "timestamp": timezone.now().isoformat(),
            "intensity_mm_hr": 55.0,
            "cumulative_mm": 12.0,
        }
    ]
    post_res = client.post("/api/readings/", data=payload, format="json")
    assert post_res.status_code == 201
    assert post_res.data["created"] == 1


@pytest.mark.django_db
def test_nowcast_network_flood_and_timeseries_apis(seeded_system):
    client = seeded_system

    nc_res = client.get("/api/nowcast/latest/")
    assert nc_res.status_code == 200
    assert nc_res.data["method"] == "advection"
    assert len(nc_res.data["frames"]) == 13  # lead 0..120 step 10

    net_res = client.get("/api/network/")
    assert net_res.status_code == 200
    assert len(net_res.data["subcatchments"]) == 20
    assert len(net_res.data["nodes"]) == 62
    assert len(net_res.data["conduits"]) == 68

    flood_res = client.get("/api/flood/latest/?lead=30")
    assert flood_res.status_code == 200
    assert flood_res.data["lead_time_min"] == 30
    assert len(flood_res.data["nodes"]) == 62
    assert len(flood_res.data["top_risk_locations"]) == 10

    node = Node.objects.filter(node_type=Node.NodeType.JUNCTION).first()
    ts_res = client.get(f"/api/timeseries/node/{node.pk}/")
    assert ts_res.status_code == 200
    assert len(ts_res.data["series"]) == 13


@pytest.mark.django_db
def test_trigger_run_and_openapi_schema(seeded_system):
    client = seeded_system

    run_res = client.post("/api/run/", data={"method": "ensemble", "horizon_min": 60, "step_min": 10}, format="json")
    assert run_res.status_code == 201
    assert run_res.data["method"] == "ensemble"
    assert run_res.data["status"] == "completed"
    assert run_res.data["mass_balance_rel_error"] < 0.05

    schema_res = client.get("/api/schema/?format=json")
    assert schema_res.status_code == 200
    assert b"FloodNow" in schema_res.content
