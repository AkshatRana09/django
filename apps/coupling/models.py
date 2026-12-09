"""Flood simulation coupling and risk result models."""
from __future__ import annotations

from django.db import models
from django.utils import timezone

from apps.drainage.models import Conduit, Node, Subcatchment
from apps.rainfall.models import NowcastRun


class SimulationRun(models.Model):
    """Coupled runoff + hydraulic routing run linked to a NowcastRun."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    nowcast_run = models.ForeignKey(
        NowcastRun, on_delete=models.CASCADE, related_name="simulations"
    )
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    total_inflow_m3 = models.FloatField(default=0.0)
    total_outfall_m3 = models.FloatField(default=0.0)
    mass_balance_rel_error = models.FloatField(default=0.0)
    error_msg = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"SimRun #{self.pk} (Nowcast #{self.nowcast_run_id}, {self.status})"


class NodeResult(models.Model):
    """Predicted hydraulic state at a node for a specific lead time."""

    sim_run = models.ForeignKey(
        SimulationRun, on_delete=models.CASCADE, related_name="node_results"
    )
    node = models.ForeignKey(Node, on_delete=models.CASCADE, related_name="results")
    lead_time_min = models.PositiveIntegerField(db_index=True)
    depth_m = models.FloatField()
    flooding_rate_m3s = models.FloatField(default=0.0)
    surface_volume_m3 = models.FloatField(default=0.0)
    is_flooded = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["lead_time_min", "node__name"]
        indexes = [
            models.Index(fields=["sim_run", "lead_time_min"]),
            models.Index(fields=["sim_run", "node"]),
        ]

    def __str__(self) -> str:
        return f"{self.node.name} +{self.lead_time_min}m: depth={self.depth_m:.2f}m"


class ConduitResult(models.Model):
    """Predicted flow and capacity utilization in a conduit for a lead time."""

    sim_run = models.ForeignKey(
        SimulationRun, on_delete=models.CASCADE, related_name="conduit_results"
    )
    conduit = models.ForeignKey(Conduit, on_delete=models.CASCADE, related_name="results")
    lead_time_min = models.PositiveIntegerField(db_index=True)
    flow_m3s = models.FloatField()
    capacity_ratio = models.FloatField()

    class Meta:
        ordering = ["lead_time_min", "conduit__name"]
        indexes = [
            models.Index(fields=["sim_run", "lead_time_min"]),
        ]

    def __str__(self) -> str:
        return f"{self.conduit.name} +{self.lead_time_min}m: cap={self.capacity_ratio:.2f}"


class RiskZone(models.Model):
    """Subcatchment-level street flood risk assessment at a lead time."""

    class RiskLevel(models.TextChoices):
        LOW = "low", "Low"
        MODERATE = "moderate", "Moderate"
        HIGH = "high", "High"
        SEVERE = "severe", "Severe"

    sim_run = models.ForeignKey(
        SimulationRun, on_delete=models.CASCADE, related_name="risk_zones"
    )
    subcatchment = models.ForeignKey(
        Subcatchment, on_delete=models.CASCADE, related_name="risk_zones"
    )
    lead_time_min = models.PositiveIntegerField(db_index=True)
    risk_level = models.CharField(
        max_length=20, choices=RiskLevel.choices, default=RiskLevel.LOW, db_index=True
    )
    flood_volume_m3 = models.FloatField(default=0.0)
    geojson = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["lead_time_min", "-flood_volume_m3"]
        indexes = [
            models.Index(fields=["sim_run", "lead_time_min"]),
        ]

    def __str__(self) -> str:
        return (
            f"{self.subcatchment.name} +{self.lead_time_min}m: "
            f"{self.risk_level} ({self.flood_volume_m3:.1f} m³)"
        )
