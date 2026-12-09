"""End-to-end pipeline, authentication, and dashboard smoke tests."""
import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client

from apps.coupling.models import RiskZone, SimulationRun
from apps.rainfall.models import NowcastRun


@pytest.mark.django_db
def test_full_pipeline_advection_persistence_ensemble():
    call_command("seed_demo")
    call_command("simulate_storm", peak=95.0)

    for method in ("advection", "persistence", "ensemble"):
        call_command("run_nowcast", method=method, horizon=120, step=10)
        sim = SimulationRun.objects.order_by("-started_at").first()
        nr = NowcastRun.objects.order_by("-created_at").first()

        assert nr.method == method
        assert nr.status == NowcastRun.Status.COMPLETED
        assert nr.frames.count() == 13
        assert sim.status == SimulationRun.Status.COMPLETED
        assert sim.total_inflow_m3 > 0
        assert sim.mass_balance_rel_error < 0.01
        assert sim.node_results.filter(is_flooded=True).exists()
        assert RiskZone.objects.filter(sim_run=sim).count() == 20 * 13


@pytest.mark.django_db
def test_auth_and_dashboard_page_renders():
    client = Client()

    # Unauthenticated request redirects to login page
    anon_res = client.get("/")
    assert anon_res.status_code == 302
    assert "/login/" in anon_res.url

    # Login page renders
    login_get = client.get("/login/")
    assert login_get.status_code == 200
    assert b"Sign In" in login_get.content

    # Create user and log in via POST /login/
    user_model = get_user_model()
    user_model.objects.create_user(username="op1", password="StrongPassword!99")
    login_post = client.post("/login/", {"username": "op1", "password": "StrongPassword!99"})
    assert login_post.status_code == 302
    assert login_post.url == "/"

    # Authenticated dashboard renders
    dash_res = client.get("/")
    assert dash_res.status_code == 200
    assert b"FloodNow" in dash_res.content
    assert b"lead-slider" in dash_res.content
    assert b"op1" in dash_res.content

    # Logout redirects back to login
    logout_res = client.post("/logout/")
    assert logout_res.status_code == 302
    assert "/login/" in logout_res.url
    assert client.get("/").status_code == 302

    # Register page renders and creates an operator user
    reg_get = client.get("/register/")
    assert reg_get.status_code == 200
    reg_post = client.post(
        "/register/",
        {
            "username": "op2",
            "password1": "StrongPassword!99",
            "password2": "StrongPassword!99",
        },
    )
    assert reg_post.status_code == 302
    assert client.get("/").status_code == 200
