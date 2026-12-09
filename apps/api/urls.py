"""REST API URL routing including OpenAPI schema."""
from django.urls import path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from . import views

app_name = "api"

urlpatterns = [
    path("gauges/", views.RainGaugeListView.as_view(), name="gauge-list"),
    path("readings/", views.BulkGaugeReadingCreateView.as_view(), name="reading-bulk-create"),
    path("nowcast/latest/", views.LatestNowcastView.as_view(), name="nowcast-latest"),
    path("network/", views.DrainageNetworkView.as_view(), name="network"),
    path("flood/latest/", views.LatestFloodView.as_view(), name="flood-latest"),
    path("timeseries/node/<int:node_id>/", views.NodeTimeseriesView.as_view(), name="node-timeseries"),
    path("run/", views.TriggerRunView.as_view(), name="trigger-run"),
    path("schema/", SpectacularAPIView.as_view(), name="schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api:schema"), name="swagger-ui"),
]
