from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/sector-analytics/", views.sector_analytics, name="sector_analytics"),
    # Static map layers (computed with raw spatial SQL in PostGIS)
    path("api/layers/sectors/", views.sectors_layer, name="sectors_layer"),
    path("api/layers/boulevards/", views.boulevards_layer, name="boulevards_layer"),
    path("api/layers/buffer/", views.buffer_layer, name="buffer_layer"),
    # Click-button analysis tools
    path("api/area-analysis/", views.area_analysis, name="area_analysis"),
    path("api/nearest-boulevard/", views.nearest_boulevard, name="nearest_boulevard"),
    path("api/export.csv", views.export_csv, name="export_csv"),
]
