from django.contrib.gis import admin

from .models import Boulevard, Plot


@admin.register(Boulevard)
class BoulevardAdmin(admin.GISModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


@admin.register(Plot)
class PlotAdmin(admin.GISModelAdmin):
    list_display = ("plot_id", "sector", "category", "status", "area_marla", "distance_m")
    list_filter = ("sector", "category", "status")
    search_fields = ("plot_id", "overture_id")
