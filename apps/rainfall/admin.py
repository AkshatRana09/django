from django.contrib import admin

from .models import GaugeReading, NowcastFrame, NowcastRun, RainfallGrid, RainGauge


@admin.register(RainGauge)
class RainGaugeAdmin(admin.ModelAdmin):
    list_display = ("name", "lat", "lon", "elevation_m", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name",)


@admin.register(GaugeReading)
class GaugeReadingAdmin(admin.ModelAdmin):
    list_display = ("gauge", "timestamp", "intensity_mm_hr", "cumulative_mm")
    list_filter = ("gauge",)
    date_hierarchy = "timestamp"


@admin.register(RainfallGrid)
class RainfallGridAdmin(admin.ModelAdmin):
    list_display = ("id", "timestamp", "rows", "cols", "resolution_m")
    date_hierarchy = "timestamp"


@admin.register(NowcastRun)
class NowcastRunAdmin(admin.ModelAdmin):
    list_display = ("id", "created_at", "method", "horizon_min", "step_min", "status")
    list_filter = ("method", "status")


@admin.register(NowcastFrame)
class NowcastFrameAdmin(admin.ModelAdmin):
    list_display = ("id", "run", "lead_time_min", "grid", "created_at")
    list_filter = ("run",)
