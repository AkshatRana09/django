"""Rainfall observation and nowcast models."""
from __future__ import annotations

import json

import numpy as np
from django.db import models
from django.utils import timezone


class RainGauge(models.Model):
    """Physical or synthetic rain gauge station."""

    name = models.CharField(max_length=100, unique=True)
    lat = models.FloatField()
    lon = models.FloatField()
    elevation_m = models.FloatField(default=0.0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.lat:.4f}, {self.lon:.4f})"


class GaugeReading(models.Model):
    """Time-stamped rainfall intensity reading from a gauge."""

    gauge = models.ForeignKey(RainGauge, on_delete=models.CASCADE, related_name="readings")
    timestamp = models.DateTimeField(db_index=True)
    intensity_mm_hr = models.FloatField()
    cumulative_mm = models.FloatField(default=0.0)

    class Meta:
        ordering = ["-timestamp", "gauge__name"]
        indexes = [
            models.Index(fields=["gauge", "timestamp"]),
        ]

    def __str__(self) -> str:
        return f"{self.gauge.name} @ {self.timestamp.isoformat()}: {self.intensity_mm_hr:.1f} mm/hr"


class RainfallGrid(models.Model):
    """2D gridded rainfall field stored as JSON array for SQLite compatibility."""

    timestamp = models.DateTimeField(db_index=True)
    min_lat = models.FloatField()
    min_lon = models.FloatField()
    max_lat = models.FloatField()
    max_lon = models.FloatField()
    resolution_m = models.FloatField(default=200.0)
    rows = models.PositiveIntegerField()
    cols = models.PositiveIntegerField()
    data_json = models.TextField(help_text="JSON-serialized 2D array of intensities (mm/hr)")

    class Meta:
        ordering = ["-timestamp"]

    def to_numpy(self) -> np.ndarray:
        """Deserialize JSON grid into a 2D numpy array."""
        return np.array(json.loads(self.data_json), dtype=float)

    @classmethod
    def from_numpy(
        cls,
        array: np.ndarray,
        timestamp,
        min_lat: float,
        min_lon: float,
        max_lat: float,
        max_lon: float,
        resolution_m: float = 200.0,
    ) -> RainfallGrid:
        """Create and save a RainfallGrid from a 2D numpy array."""
        rounded = np.round(np.asarray(array, dtype=float), 3)
        rows, cols = rounded.shape
        return cls.objects.create(
            timestamp=timestamp,
            min_lat=min_lat,
            min_lon=min_lon,
            max_lat=max_lat,
            max_lon=max_lon,
            resolution_m=resolution_m,
            rows=rows,
            cols=cols,
            data_json=json.dumps(rounded.tolist()),
        )

    def __str__(self) -> str:
        return f"Grid {self.rows}x{self.cols} @ {self.timestamp.isoformat()}"


class NowcastRun(models.Model):
    """Execution metadata for a rainfall nowcast run."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    method = models.CharField(max_length=50, default="advection")
    horizon_min = models.PositiveIntegerField(default=120)
    step_min = models.PositiveIntegerField(default=10)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    motion_dy = models.FloatField(default=0.0)
    motion_dx = models.FloatField(default=0.0)
    error_msg = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"NowcastRun #{self.pk} ({self.method}, {self.status})"


class NowcastFrame(models.Model):
    """Single lead-time forecast frame belonging to a NowcastRun."""

    run = models.ForeignKey(NowcastRun, on_delete=models.CASCADE, related_name="frames")
    lead_time_min = models.PositiveIntegerField()
    grid = models.ForeignKey(RainfallGrid, on_delete=models.CASCADE, related_name="nowcast_frames")
    p90_grid = models.ForeignKey(
        RainfallGrid,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="p90_nowcast_frames",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["lead_time_min"]
        unique_together = [("run", "lead_time_min")]

    def __str__(self) -> str:
        return f"Run #{self.run_id} +{self.lead_time_min} min"
