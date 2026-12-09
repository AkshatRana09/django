"""Management command to simulate a moving convective storm across rain gauges."""
from __future__ import annotations

import math
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.rainfall.models import GaugeReading, RainGauge


class Command(BaseCommand):
    help = "Generate synthetic moving storm GaugeReadings over the last 30 minutes."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--peak",
            type=float,
            default=95.0,
            help="Peak storm rainfall intensity in mm/hr (default: 95.0).",
        )
        parser.add_argument(
            "--append",
            action="store_true",
            help="Append to existing readings instead of replacing recent readings.",
        )

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        gauges = list(RainGauge.objects.filter(is_active=True))
        if not gauges:
            raise CommandError("No active rain gauges found. Run 'python manage.py seed_demo' first.")

        if not options["append"]:
            GaugeReading.objects.all().delete()

        now = timezone.now().replace(second=0, microsecond=0)
        peak_intensity = float(options["peak"])

        lats = [g.lat for g in gauges]
        lons = [g.lon for g in gauges]
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)
        lat_span = max(max_lat - min_lat, 0.01)
        lon_span = max(max_lon - min_lon, 0.01)

        # Storm core starts SW and moves steadily NE over [-30, -20, -10, 0] min
        # At t=0 it enters the central urban core so advection carries it across the city
        start_lat = min_lat + 0.05 * lat_span
        start_lon = min_lon + 0.05 * lon_span
        end_lat = min_lat + 0.45 * lat_span
        end_lon = min_lon + 0.45 * lon_span

        sigma_lat = 0.25 * lat_span
        sigma_lon = 0.25 * lon_span

        offsets_min = [-30, -20, -10, 0]
        cum_by_gauge = {g.pk: 0.0 for g in gauges}
        readings_to_create: list[GaugeReading] = []

        for idx, offset in enumerate(offsets_min):
            frac = idx / max(1, len(offsets_min) - 1)
            storm_lat = start_lat + frac * (end_lat - start_lat)
            storm_lon = start_lon + frac * (end_lon - start_lon)
            ts = now + timedelta(minutes=offset)

            for g in gauges:
                d2 = ((g.lat - storm_lat) / sigma_lat) ** 2 + (
                    (g.lon - storm_lon) / sigma_lon
                ) ** 2
                # Light stratiform rain (2 mm/hr) + convective core
                intensity = 2.0 + peak_intensity * math.exp(-0.5 * d2)
                cum_by_gauge[g.pk] += intensity * (10.0 / 60.0)
                readings_to_create.append(
                    GaugeReading(
                        gauge=g,
                        timestamp=ts,
                        intensity_mm_hr=round(intensity, 2),
                        cumulative_mm=round(cum_by_gauge[g.pk], 2),
                    )
                )

        GaugeReading.objects.bulk_create(readings_to_create)
        self.stdout.write(
            self.style.SUCCESS(
                f"Simulated moving storm: created {len(readings_to_create)} gauge readings "
                f"across {len(gauges)} gauges (t-30m to t=now, peak ~{peak_intensity:.0f} mm/hr)."
            )
        )
