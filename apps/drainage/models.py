"""Drainage network and urban subcatchment models."""
from __future__ import annotations

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class Node(models.Model):
    """Drainage network node (junction manhole, outfall, or storage unit)."""

    class NodeType(models.TextChoices):
        JUNCTION = "junction", "Junction"
        OUTFALL = "outfall", "Outfall"
        STORAGE = "storage", "Storage"

    name = models.CharField(max_length=100, unique=True)
    node_type = models.CharField(
        max_length=20, choices=NodeType.choices, default=NodeType.JUNCTION
    )
    invert_elev = models.FloatField(help_text="Pipe invert elevation (m)")
    ground_elev = models.FloatField(help_text="Ground / street surface elevation (m)")
    max_depth = models.FloatField(help_text="Maximum surcharge depth before flooding (m)")
    shaft_area_m2 = models.FloatField(default=4.0)
    ponding_area_m2 = models.FloatField(default=50.0)
    lat = models.FloatField()
    lon = models.FloatField()

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.node_type})"


class Subcatchment(models.Model):
    """Urban drainage subcatchment draining into an outlet node."""

    name = models.CharField(max_length=100, unique=True)
    area_ha = models.FloatField(validators=[MinValueValidator(0.01)])
    imperviousness = models.FloatField(
        validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
        help_text="Impervious fraction 0.0 to 1.0",
    )
    curve_number = models.FloatField(
        validators=[MinValueValidator(30.0), MaxValueValidator(99.5)],
        help_text="SCS Curve Number (AMC II)",
    )
    slope = models.FloatField(
        validators=[MinValueValidator(0.0001)],
        help_text="Average overland slope (m/m)",
    )
    centroid_lat = models.FloatField()
    centroid_lon = models.FloatField()
    outlet_node = models.ForeignKey(
        Node, on_delete=models.CASCADE, related_name="subcatchments"
    )
    geojson = models.TextField(blank=True, default="", help_text="GeoJSON Polygon geometry")

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.area_ha:.1f} ha -> {self.outlet_node.name})"


class Conduit(models.Model):
    """Drainage pipe or channel connecting two nodes."""

    name = models.CharField(max_length=100, unique=True)
    from_node = models.ForeignKey(
        Node, on_delete=models.CASCADE, related_name="outgoing_conduits"
    )
    to_node = models.ForeignKey(
        Node, on_delete=models.CASCADE, related_name="incoming_conduits"
    )
    length_m = models.FloatField(validators=[MinValueValidator(1.0)])
    diameter_m = models.FloatField(validators=[MinValueValidator(0.05)])
    manning_n = models.FloatField(default=0.013, validators=[MinValueValidator(0.005)])
    slope = models.FloatField(validators=[MinValueValidator(0.0001)])
    blockage = models.FloatField(
        default=0.0,
        validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
        help_text="Blockage fraction 0.0 (clear) to 1.0 (fully blocked)",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name}: {self.from_node.name} -> {self.to_node.name}"
