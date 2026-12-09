"""REST API views for FloodNow."""
from __future__ import annotations

from django.db.models import Max
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.coupling.models import ConduitResult, NodeResult, RiskZone, SimulationRun
from apps.coupling.service import run_pipeline
from apps.drainage.models import Conduit, Node, Subcatchment
from apps.rainfall.models import GaugeReading, NowcastRun, RainGauge
from apps.rainfall.service import generate_nowcast_run

from .serializers import (
    ConduitResultSerializer,
    ConduitSerializer,
    GaugeReadingInputSerializer,
    NodeResultSerializer,
    NodeSerializer,
    NowcastRunSerializer,
    RainGaugeSerializer,
    RiskZoneSerializer,
    RunTriggerSerializer,
    SimulationRunSummarySerializer,
    SubcatchmentSerializer,
)


class RainGaugeListView(generics.ListAPIView):
    """List rain gauges with optional `is_active` filter and pagination."""

    serializer_class = RainGaugeSerializer

    def get_queryset(self):
        qs = RainGauge.objects.all()
        is_active = self.request.query_params.get("is_active")
        if is_active is not None:
            qs = qs.filter(is_active=is_active.lower() == "true")
        return qs


class BulkGaugeReadingCreateView(APIView):
    """Bulk ingest gauge readings as a JSON list or `{"readings": [...]}`."""

    @extend_schema(
        request=GaugeReadingInputSerializer(many=True),
        responses={201: dict},
    )
    def post(self, request):
        payload = request.data.get("readings") if isinstance(request.data, dict) else request.data
        if not isinstance(payload, list) or not payload:
            return Response(
                {"detail": "Provide a non-empty list of readings or {'readings': [...]}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = GaugeReadingInputSerializer(data=payload, many=True)
        serializer.is_valid(raise_exception=True)
        objs = [GaugeReading(**item) for item in serializer.validated_data]
        created = GaugeReading.objects.bulk_create(objs)
        return Response({"created": len(created)}, status=status.HTTP_201_CREATED)


class LatestNowcastView(APIView):
    """Return the latest completed rainfall nowcast run and its forecast frames."""

    @extend_schema(
        parameters=[
            OpenApiParameter(name="lead", type=int, required=False, description="Filter by lead_time_min"),
        ],
        responses={200: NowcastRunSerializer},
    )
    def get(self, request):
        run = (
            NowcastRun.objects.filter(status=NowcastRun.Status.COMPLETED)
            .prefetch_related("frames__grid", "frames__p90_grid")
            .order_by("-created_at")
            .first()
        )
        if run is None:
            return Response({"detail": "No completed nowcast run found."}, status=status.HTTP_404_NOT_FOUND)

        data = NowcastRunSerializer(run).data
        lead_param = request.query_params.get("lead")
        if lead_param is not None:
            try:
                lead_val = int(lead_param)
            except ValueError:
                return Response({"detail": "Invalid 'lead' integer."}, status=status.HTTP_400_BAD_REQUEST)
            data["frames"] = [f for f in data["frames"] if f["lead_time_min"] == lead_val]
        return Response(data)


class DrainageNetworkView(APIView):
    """Return the complete drainage network topology (nodes, conduits, subcatchments)."""

    @extend_schema(responses={200: dict})
    def get(self, request):
        nodes = Node.objects.all()
        conduits = Conduit.objects.select_related("from_node", "to_node").all()
        subcatchments = Subcatchment.objects.select_related("outlet_node").all()
        return Response(
            {
                "nodes": NodeSerializer(nodes, many=True).data,
                "conduits": ConduitSerializer(conduits, many=True).data,
                "subcatchments": SubcatchmentSerializer(subcatchments, many=True).data,
            }
        )


class LatestFloodView(APIView):
    """
    Return the latest coupled flood simulation results, optionally filtered by `lead` (minutes)
    and `risk_level`, along with top 10 highest-risk locations and ETA to flooding.
    """

    @extend_schema(
        parameters=[
            OpenApiParameter(name="lead", type=int, required=False, description="Lead time in minutes (e.g. 30)"),
            OpenApiParameter(name="risk_level", type=str, required=False, description="Filter risk zones by level"),
        ],
        responses={200: dict},
    )
    def get(self, request):
        sim = (
            SimulationRun.objects.filter(status=SimulationRun.Status.COMPLETED)
            .select_related("nowcast_run")
            .order_by("-started_at")
            .first()
        )
        if sim is None:
            return Response({"detail": "No completed simulation run found."}, status=status.HTTP_404_NOT_FOUND)

        lead_param = request.query_params.get("lead")
        lead_val: int | None = None
        if lead_param is not None:
            try:
                lead_val = int(lead_param)
            except ValueError:
                return Response({"detail": "Invalid 'lead' parameter."}, status=status.HTTP_400_BAD_REQUEST)

        node_qs = NodeResult.objects.filter(sim_run=sim).select_related("node")
        conduit_qs = ConduitResult.objects.filter(sim_run=sim).select_related("conduit")
        risk_qs = RiskZone.objects.filter(sim_run=sim).select_related("subcatchment")

        if lead_val is not None:
            node_qs = node_qs.filter(lead_time_min=lead_val)
            conduit_qs = conduit_qs.filter(lead_time_min=lead_val)
            risk_qs = risk_qs.filter(lead_time_min=lead_val)

        risk_level = request.query_params.get("risk_level")
        if risk_level:
            risk_qs = risk_qs.filter(risk_level=risk_level.lower())

        # Compute Top 10 highest-risk locations across forecast horizon + ETA to flooding
        from django.db.models import Min

        eta_by_node = {
            row["node_id"]: row["eta_min"]
            for row in NodeResult.objects.filter(sim_run=sim, is_flooded=True)
            .values("node_id")
            .annotate(eta_min=Min("lead_time_min"))
        }

        peak_risks = (
            RiskZone.objects.filter(sim_run=sim)
            .select_related("subcatchment", "subcatchment__outlet_node")
            .values(
                "subcatchment_id",
                "subcatchment__name",
                "subcatchment__outlet_node_id",
                "subcatchment__centroid_lat",
                "subcatchment__centroid_lon",
            )
            .annotate(
                peak_volume_m3=Max("flood_volume_m3"),
            )
            .order_by("-peak_volume_m3")[:10]
        )

        # Map peak risk_level from the lead time where peak occurred
        top_locations = []
        for item in peak_risks:
            sid = item["subcatchment_id"]
            peak_row = (
                RiskZone.objects.filter(sim_run=sim, subcatchment_id=sid)
                .order_by("-flood_volume_m3", "lead_time_min")
                .first()
            )
            eta = eta_by_node.get(item["subcatchment__outlet_node_id"])
            top_locations.append(
                {
                    "subcatchment_id": sid,
                    "name": item["subcatchment__name"],
                    "lat": item["subcatchment__centroid_lat"],
                    "lon": item["subcatchment__centroid_lon"],
                    "peak_flood_volume_m3": round(item["peak_volume_m3"], 2),
                    "peak_risk_level": peak_row.risk_level if peak_row else "low",
                    "peak_lead_min": peak_row.lead_time_min if peak_row else None,
                    "eta_to_flood_min": eta,
                }
            )

        available_leads = list(
            NodeResult.objects.filter(sim_run=sim)
            .values_list("lead_time_min", flat=True)
            .distinct()
            .order_by("lead_time_min")
        )

        return Response(
            {
                "simulation": SimulationRunSummarySerializer(sim).data,
                "lead_time_min": lead_val,
                "available_leads": available_leads,
                "nodes": NodeResultSerializer(node_qs, many=True).data,
                "conduits": ConduitResultSerializer(conduit_qs, many=True).data,
                "risk_zones": RiskZoneSerializer(risk_qs, many=True).data,
                "top_risk_locations": top_locations,
            }
        )


class NodeTimeseriesView(APIView):
    """Return depth and flooding time-series across forecast lead times for a node."""

    @extend_schema(responses={200: dict})
    def get(self, request, node_id: int):
        node = get_object_or_404(Node, pk=node_id)
        sim = (
            SimulationRun.objects.filter(status=SimulationRun.Status.COMPLETED)
            .order_by("-started_at")
            .first()
        )
        if sim is None:
            return Response({"detail": "No completed simulation run found."}, status=status.HTTP_404_NOT_FOUND)

        results = NodeResult.objects.filter(sim_run=sim, node=node).order_by("lead_time_min")
        return Response(
            {
                "node": NodeSerializer(node).data,
                "simulation_id": sim.pk,
                "series": NodeResultSerializer(results, many=True).data,
            }
        )


class TriggerRunView(APIView):
    """Trigger a new rainfall nowcast and coupled flood simulation run."""

    @extend_schema(
        request=RunTriggerSerializer,
        responses={201: SimulationRunSummarySerializer},
    )
    def post(self, request):
        serializer = RunTriggerSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data

        nowcast_run = generate_nowcast_run(
            method=params.get("method", "advection"),
            horizon_min=params.get("horizon_min", 120),
            step_min=params.get("step_min", 10),
        )
        sim_run = run_pipeline(nowcast_run)
        return Response(
            SimulationRunSummarySerializer(sim_run).data,
            status=status.HTTP_201_CREATED,
        )
