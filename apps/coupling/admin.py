from django.contrib import admin

from .models import ConduitResult, NodeResult, RiskZone, SimulationRun


@admin.register(SimulationRun)
class SimulationRunAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "nowcast_run",
        "status",
        "started_at",
        "completed_at",
        "total_inflow_m3",
        "mass_balance_rel_error",
    )
    list_filter = ("status",)


@admin.register(NodeResult)
class NodeResultAdmin(admin.ModelAdmin):
    list_display = ("sim_run", "node", "lead_time_min", "depth_m", "flooding_rate_m3s", "is_flooded")
    list_filter = ("is_flooded", "lead_time_min", "sim_run")


@admin.register(ConduitResult)
class ConduitResultAdmin(admin.ModelAdmin):
    list_display = ("sim_run", "conduit", "lead_time_min", "flow_m3s", "capacity_ratio")
    list_filter = ("lead_time_min", "sim_run")


@admin.register(RiskZone)
class RiskZoneAdmin(admin.ModelAdmin):
    list_display = ("sim_run", "subcatchment", "lead_time_min", "risk_level", "flood_volume_m3")
    list_filter = ("risk_level", "lead_time_min", "sim_run")
