"""DRF serializers for the FloodNow REST API."""
from __future__ import annotations

import json

from rest_framework import serializers

from apps.coupling.models import ConduitResult, NodeResult, RiskZone, SimulationRun
from apps.drainage.models import Conduit, Node, Subcatchment
from apps.rainfall.models import GaugeReading, NowcastFrame, NowcastRun, RainfallGrid, RainGauge


class RainGaugeSerializer(serializers.ModelSerializer):
    latest_intensity_mm_hr = serializers.SerializerMethodField()

    class Meta:
        model = RainGauge
        fields = ["id", "name", "lat", "lon", "elevation_m", "is_active", "latest_intensity_mm_hr"]

    def get_latest_intensity_mm_hr(self, obj: RainGauge) -> float | None:
        latest = obj.readings.order_by("-timestamp").first()
        return latest.intensity_mm_hr if latest else None


class GaugeReadingInputSerializer(serializers.ModelSerializer):
    gauge = serializers.PrimaryKeyRelatedField(queryset=RainGauge.objects.all(), required=False)
    gauge_name = serializers.CharField(write_only=True, required=False)

    class Meta:
        model = GaugeReading
        fields = ["id", "gauge", "gauge_name", "timestamp", "intensity_mm_hr", "cumulative_mm"]

    def validate(self, attrs):
        if "gauge" not in attrs:
            gname = attrs.pop("gauge_name", None)
            if not gname:
                raise serializers.ValidationError("Either 'gauge' id or 'gauge_name' is required.")
            try:
                attrs["gauge"] = RainGauge.objects.get(name=gname)
            except RainGauge.DoesNotExist as exc:
                raise serializers.ValidationError(f"RainGauge '{gname}' not found.") from exc
        else:
            attrs.pop("gauge_name", None)
        return attrs


class RainfallGridSerializer(serializers.ModelSerializer):
    data = serializers.SerializerMethodField()

    class Meta:
        model = RainfallGrid
        fields = [
            "id",
            "timestamp",
            "min_lat",
            "min_lon",
            "max_lat",
            "max_lon",
            "resolution_m",
            "rows",
            "cols",
            "data",
        ]

    def get_data(self, obj: RainfallGrid) -> list[list[float]]:
        return json.loads(obj.data_json)


class NowcastFrameSerializer(serializers.ModelSerializer):
    grid = RainfallGridSerializer(read_only=True)
    p90_grid = RainfallGridSerializer(read_only=True)

    class Meta:
        model = NowcastFrame
        fields = ["id", "lead_time_min", "grid", "p90_grid"]


class NowcastRunSerializer(serializers.ModelSerializer):
    frames = NowcastFrameSerializer(many=True, read_only=True)

    class Meta:
        model = NowcastRun
        fields = [
            "id",
            "created_at",
            "method",
            "horizon_min",
            "step_min",
            "status",
            "motion_dy",
            "motion_dx",
            "frames",
        ]


class NodeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Node
        fields = [
            "id",
            "name",
            "node_type",
            "invert_elev",
            "ground_elev",
            "max_depth",
            "lat",
            "lon",
        ]


class ConduitSerializer(serializers.ModelSerializer):
    from_node_name = serializers.CharField(source="from_node.name", read_only=True)
    to_node_name = serializers.CharField(source="to_node.name", read_only=True)
    from_lat = serializers.FloatField(source="from_node.lat", read_only=True)
    from_lon = serializers.FloatField(source="from_node.lon", read_only=True)
    to_lat = serializers.FloatField(source="to_node.lat", read_only=True)
    to_lon = serializers.FloatField(source="to_node.lon", read_only=True)

    class Meta:
        model = Conduit
        fields = [
            "id",
            "name",
            "from_node",
            "to_node",
            "from_node_name",
            "to_node_name",
            "from_lat",
            "from_lon",
            "to_lat",
            "to_lon",
            "length_m",
            "diameter_m",
            "manning_n",
            "slope",
            "blockage",
        ]


class SubcatchmentSerializer(serializers.ModelSerializer):
    outlet_node_name = serializers.CharField(source="outlet_node.name", read_only=True)
    geometry = serializers.SerializerMethodField()

    class Meta:
        model = Subcatchment
        fields = [
            "id",
            "name",
            "area_ha",
            "imperviousness",
            "curve_number",
            "slope",
            "centroid_lat",
            "centroid_lon",
            "outlet_node",
            "outlet_node_name",
            "geometry",
        ]

    def get_geometry(self, obj: Subcatchment) -> dict | None:
        if not obj.geojson:
            return None
        return json.loads(obj.geojson)


class NodeResultSerializer(serializers.ModelSerializer):
    node_name = serializers.CharField(source="node.name", read_only=True)
    lat = serializers.FloatField(source="node.lat", read_only=True)
    lon = serializers.FloatField(source="node.lon", read_only=True)
    max_depth = serializers.FloatField(source="node.max_depth", read_only=True)

    class Meta:
        model = NodeResult
        fields = [
            "node_id",
            "node_name",
            "lat",
            "lon",
            "max_depth",
            "lead_time_min",
            "depth_m",
            "flooding_rate_m3s",
            "surface_volume_m3",
            "is_flooded",
        ]


class ConduitResultSerializer(serializers.ModelSerializer):
    conduit_name = serializers.CharField(source="conduit.name", read_only=True)

    class Meta:
        model = ConduitResult
        fields = [
            "conduit_id",
            "conduit_name",
            "lead_time_min",
            "flow_m3s",
            "capacity_ratio",
        ]


class RiskZoneSerializer(serializers.ModelSerializer):
    subcatchment_name = serializers.CharField(source="subcatchment.name", read_only=True)
    centroid_lat = serializers.FloatField(source="subcatchment.centroid_lat", read_only=True)
    centroid_lon = serializers.FloatField(source="subcatchment.centroid_lon", read_only=True)

    class Meta:
        model = RiskZone
        fields = [
            "subcatchment_id",
            "subcatchment_name",
            "centroid_lat",
            "centroid_lon",
            "lead_time_min",
            "risk_level",
            "flood_volume_m3",
        ]


class SimulationRunSummarySerializer(serializers.ModelSerializer):
    method = serializers.CharField(source="nowcast_run.method", read_only=True)

    class Meta:
        model = SimulationRun
        fields = [
            "id",
            "nowcast_run_id",
            "method",
            "started_at",
            "completed_at",
            "status",
            "total_inflow_m3",
            "total_outfall_m3",
            "mass_balance_rel_error",
        ]


class RunTriggerSerializer(serializers.Serializer):
    method = serializers.ChoiceField(
        choices=["persistence", "advection", "ensemble"],
        default="advection",
        required=False,
    )
    horizon_min = serializers.IntegerField(min_value=10, max_value=240, default=120, required=False)
    step_min = serializers.IntegerField(min_value=5, max_value=30, default=10, required=False)
