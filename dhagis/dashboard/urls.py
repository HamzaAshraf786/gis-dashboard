from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/sector-analytics/", views.sector_analytics, name="sector_analytics"),
]