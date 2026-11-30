from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/sector-analytics/", views.sector_analytics, name="sector_analytics"),
    # Static map layers (computed with raw spatial SQL in PostGIS)
    path("api/layers/sectors/", views.sectors_layer, name="sectors_layer"),
    path("api/layers/boulevards/", views.boulevards_layer, name="boulevards_layer"),
    path("api/layers/buffer/", views.buffer_layer, name="buffer_layer"),
]
