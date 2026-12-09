from django.contrib import admin

from .models import Conduit, Node, Subcatchment


@admin.register(Node)
class NodeAdmin(admin.ModelAdmin):
    list_display = ("name", "node_type", "invert_elev", "ground_elev", "max_depth", "lat", "lon")
    list_filter = ("node_type",)
    search_fields = ("name",)


@admin.register(Subcatchment)
class SubcatchmentAdmin(admin.ModelAdmin):
    list_display = ("name", "area_ha", "imperviousness", "curve_number", "slope", "outlet_node")
    search_fields = ("name",)


@admin.register(Conduit)
class ConduitAdmin(admin.ModelAdmin):
    list_display = ("name", "from_node", "to_node", "length_m", "diameter_m", "slope", "blockage")
    search_fields = ("name",)
